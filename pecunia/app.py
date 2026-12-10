"""Pecunia runtime: one local HTTP server per data folder.

    python -m pecunia.app [--data-dir FOLDER]       (--data-dir is meant for tests)

Lifecycle, top to bottom in `run()`:

    instance lock (profiles.acquire_instance_lock)   -> a second Pecunia on the same folder stops here
    -> clean our own residues of interrupted operations
    -> bind 127.0.0.1 on a free port
    -> publish <data>/instance.json {pid, port, token, started_at}   (only once the port really listens)
    -> serve until a stop signal (SIGINT, SIGTERM, SIGBREAK)
    -> stop listening and wait for running requests -> remove our own instance.json -> release the lock LAST

All requests reach one SessionManager through the API layer. Browser presence and the inactivity lock of a
protected profile are separate timers. The browser is opened with a single-use launch code in the address
fragment, so a second launch reuses the running instance; only the non-secret listening address is printed.
"""

from __future__ import annotations

import sys

# Dispatch before financial imports, instance locks, signals or browser initialisation.
if __name__ == "__main__" and sys.argv[1:] == ["--update-network-worker"]:
    from pecunia.update_network import worker_main
    raise SystemExit(worker_main())

import argparse
import hmac
import json
import os
import secrets
import signal
import socket
import sys
import threading
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

from pecunia.profiles import acquire_instance_lock, default_data_dir, remove_creation_residues
from pecunia.storage import StorageError

HOST = "127.0.0.1"  # loopback only: never 0.0.0.0, :: or a LAN address
INSTANCE_FILE_NAME = "instance.json"
REQUEST_READ_TIMEOUT = 10  # seconds a client may take to send its request
LOOP_TIMEOUT = 1.0  # handle_request() returns at least once a second, so a stop is noticed quickly


from pecunia import api, distribution, private_folder, profiles, updates
from pecunia.releases import ReleaseError
from pecunia.session import SessionManager



class _RuntimeResources:
    """The lock, session manager, API context and server owned by one run.

    They are attached to the caller's stop Event. If the run cannot prove that every native resource was released,
    the Event keeps them referenced until the process exits, so the instance lock is never released while a
    database connection may still be open. A new run on the same Event is refused in that state.
    """
    def __init__(self, lock, stop_requested):
        self.lock = lock
        self.manager = SessionManager(lock, stop_requested=stop_requested)
        self.updates = updates.UpdateService(self.manager, lock.data_dir, stop_requested,
                                             channel=updates.product_channel())
        self.context = api.ApiContext(self.manager, stop_requested, secrets.token_hex(32), updates=self.updates)
        self.server = None
        self.instance = None


def run(data_dir: Path, stop_requested: threading.Event, *, browser_open=None) -> None:
    """Run one local instance until `stop_requested` is set.

    `browser_open` is `webbrowser.open` for the command line; None starts without a browser, as tests do. If release
    is uncertain the caller must keep `stop_requested`: its `_pecunia_resources` attribute owns the lock and the
    session manager until the process exits, even if the raised error is caught and discarded.
    """
    if hasattr(stop_requested, "_pecunia_resources"):
        raise StorageError("instance.stopping", "The previous runtime still owns resources.")
    lock = acquire_instance_lock(data_dir)
    stop_requested._pecunia_resources = lock  # attached first, so ownership survives a constructor failure
    resources = None
    failure = None
    try:
        resources = _RuntimeResources(lock, stop_requested)
        stop_requested._pecunia_resources = resources
        remove_creation_residues(lock)
        resources.updates.remove_residues()  # only our own finished update work folders; one in use stays
        resources.server = _bind_loopback_server(resources.context)
        port = resources.server.server_address[1]
        resources.instance = _publish_instance_file(lock.data_dir, port, token=resources.context._token)
        if browser_open is not None:
            code = resources.context.issue_launch_code()
            if not browser_open(f"http://{HOST}:{port}/#c={code}"):
                raise StorageError("storage.io", "The browser could not be opened.")
        print(f"Pecunia is listening on http://{HOST}:{port}/", flush=True)
        while not stop_requested.is_set():
            resources.server.handle_request()
            resources.context.check_timers()
    except Exception as error:
        failure = _runtime_failure(error)
    finally:
        stop_requested.set()
        joined = True
        if resources is not None:
            try:
                resources.updates.stop()
            except Exception as error:
                if failure is None:
                    failure = _runtime_failure(error)
        if resources is not None and resources.server is not None:
            try:
                resources.server.server_close()  # joins request threads; no engine or transport lock is held here
            except Exception:
                joined = False
                if failure is None:
                    failure = StorageError("storage.io", "The server could not close safely.")
        if resources is not None:
            resources.context.revoke()
            if joined:
                try:
                    resources.manager.shutdown()  # closes sessions and connections, exactly once
                except Exception as error:
                    if failure is None:
                        failure = _runtime_failure(error)
            try:
                closed = joined and resources.manager.terminal_resources_closed()
            except Exception as error:
                closed = False
                if failure is None:
                    failure = _runtime_failure(error)
        else:
            closed = lock.temporary_connections.can_release
        if closed:
            try:
                if resources is not None and resources.instance is not None:
                    _remove_own_instance_file(lock.data_dir, resources.instance)
            except Exception as error:
                if failure is None:
                    failure = _runtime_failure(error)
            finally:
                try:
                    lock.release()  # every connection is closed here; a failure is a file error only
                except Exception as error:
                    if failure is None:
                        failure = _runtime_failure(error)
                else:
                    if hasattr(stop_requested, "_pecunia_resources"):
                        del stop_requested._pecunia_resources
                    # Only a run that released everything may hand over to the update installer (see main).
                    if failure is None and resources is not None and resources.updates.handoff() is not None:
                        stop_requested._pecunia_update = resources.updates
        elif failure is None:
            failure = StorageError("storage.io", "Runtime resources remain owned; instance lock retained.")
    if failure is not None:
        raise failure


def _runtime_failure(error):
    code = error.code if isinstance(error, StorageError) else "storage.io" if isinstance(error, OSError) else "internal"
    return StorageError(code, "The runtime operation could not complete safely.")


def main(argv: list[str] | None = None, *, browser_open=None) -> int:
    """Command-line entry point. Tests inject `browser_open` so that no real browser starts."""
    import webbrowser
    parser = argparse.ArgumentParser(prog="python -m pecunia.app", description="Run the local Pecunia server.")
    parser.add_argument("--data-dir", type=Path, help="data folder for tests (default: the Pecunia user folder)")
    arguments = parser.parse_args(argv)
    stop_requested = threading.Event()
    # A signal only sets the event: no exception interrupts an operation half-way.
    for signal_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, signal_name):
            signal.signal(getattr(signal, signal_name), lambda signal_number, frame: stop_requested.set())
    opener = webbrowser.open if browser_open is None else browser_open
    data_dir = arguments.data_dir or default_data_dir()
    failure = None
    failure_message = "The local runtime operation could not complete."
    try:
        # Released as soon as the runtime has stopped, so an update installer started below sees no running copy.
        with distribution.program_mutex():
            # Checked only after our own mutex exists (see distribution.SETUP_MUTEX): while our Setup or Uninstall
            # replaces program files or removes data, Pecunia stops here, before it touches the data folder.
            if distribution.installer_running():
                _report_problem("setup.running: Pecunia is being installed, updated or removed. "
                                "Start it again when that has finished.")
                return 1
            run(data_dir, stop_requested, browser_open=opener)
        handoff = getattr(stop_requested, "_pecunia_update", None)
        if handoff is not None:
            try:
                handoff.launch_installer()
                print("Pecunia closed to start the update installer.", flush=True)
            except ReleaseError as error:
                _report_problem(updates.launch_failure_message(error))
                return 1
    except StorageError as error:
        if error.code == "instance.locked":
            try:
                _second_launch(data_dir, opener)
            except Exception as secondary:
                failure = _runtime_failure(secondary)
                failure_message = ("Pecunia is already running and is stopping."
                                   if failure.code == "instance.stopping"
                                   else "Pecunia is already running but does not respond.")
        else:
            failure = _runtime_failure(error)
    except Exception as error:
        failure = _runtime_failure(error)
    if failure is not None:
        _report_problem(f"{failure.code}: {failure_message}")
        return 1
    return 0


def _report_problem(message: str) -> None:
    """Tell the user why Pecunia stopped: on the console, or in a Windows message box when there is none.

    The packaged Pecunia.exe is a windowed program, so sys.stderr is None and print() would show nothing. The
    messages are the fixed texts above: an error code and a sentence, never paths, data or credentials.
    """
    if sys.stderr is not None:
        print(message, file=sys.stderr, flush=True)
    elif sys.platform == "win32":
        _message_box(message)


def _message_box(message: str) -> None:
    import ctypes
    # MB_OK | MB_ICONERROR | MB_SETFOREGROUND: one modal box owned by no window, on top so that it is seen.
    ctypes.WinDLL("user32").MessageBoxW(None, message, "Pecunia", 0x00000010 | 0x00010000)


# Helpers


def _bind_loopback_server(context=None) -> ThreadingHTTPServer:
    """Bind a threading HTTP server to 127.0.0.1 on a port chosen by the system."""
    server = _LocalServer((HOST, 0), api.RequestHandler, bind_and_activate=False)
    server.context = context
    # http.server enables SO_REUSEADDR "for testing"; on Windows it would let another program bind the same port.
    server.allow_reuse_address = False
    server.daemon_threads = False  # server_close() waits for running requests (the library default is True)
    server.block_on_close = True
    server.timeout = LOOP_TIMEOUT
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: no other socket may bind this address and port
            server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        server.server_bind()
        server.server_activate()
    except BaseException:
        server.server_close()
        raise
    return server


def _publish_instance_file(data_dir: Path, port: int, *, token: str | None = None) -> dict:
    """Write <data>/instance.json atomically (temporary file, fsync, os.replace) and return its content.

    A file left by a crashed instance is replaced: holding the lock proves that nobody uses it.
    The token authenticates instance requests such as a second launch. instance.json is never proof of a
    running instance: only the lock is.
    """
    content = {"pid": os.getpid(), "port": port, "token": token if token is not None else secrets.token_hex(32), "started_at": _utc_timestamp()}
    target = data_dir / INSTANCE_FILE_NAME
    temporary = data_dir / f"{INSTANCE_FILE_NAME}.tmp-{secrets.token_hex(16)}"
    try:
        with open(temporary, "x", encoding="utf-8") as file:
            json.dump(content, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)  # our own temporary file, never published
        raise
    return content


def _remove_own_instance_file(data_dir: Path, instance: dict) -> None:
    """Delete instance.json only if it is still ours (same pid and token); otherwise keep it."""
    try:
        current = _read_instance_file(data_dir)
    except StorageError:
        return  # not demonstrably ours: keep it, even if it is malformed or belongs to someone else
    if current["pid"] == instance["pid"] and hmac.compare_digest(current["token"], instance["token"]):
        (data_dir / INSTANCE_FILE_NAME).unlink()


class _LocalServer(ThreadingHTTPServer):
    # socketserver passes this to listen() in server_activate(). Its default of 5 refused
    # loopback connections in bursts: a page opens many connections at once, and every POST
    # still closes its own. 128 is a request to the operating system, which may cap it; it limits
    # connections waiting to be accepted, not concurrent work (the engine lock still serializes).
    request_queue_size = 128

    def handle_error(self, request, client_address):
        # The library's default prints the traceback and the request, which may hold private data. The
        # runtime's output never contains request details or exception contents.
        print("internal: A local request ended unexpectedly.", file=sys.stderr)


def _read_instance_file(data_dir: Path) -> dict:
    """Read and validate instance.json: size limit, private permissions, exact keys and value formats."""
    from datetime import datetime
    path = data_dir / INSTANCE_FILE_NAME
    try:
        private_folder.require_private_folder(data_dir)
        info = os.lstat(path)
        if not profiles._is_plain_regular_file(info) or info.st_size > 4096:
            raise ValueError("descriptor")
        if sys.platform == "win32":
            private = private_folder.sddl_is_private(private_folder._windows_owner_and_dacl_sddl(path),
                                                     private_folder._current_user_sid())
        else:
            private = info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0
        if not private:
            raise ValueError("descriptor")
        raw = profiles._read_plain_file(path, info, 4096)
        current = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                             parse_constant=_reject_constant)
        if type(current) is not dict or set(current) != {"pid", "port", "token", "started_at"}:
            raise ValueError("descriptor")
        if type(current["pid"]) is not int or current["pid"] <= 0:
            raise ValueError("descriptor")
        if type(current["port"]) is not int or not 1 <= current["port"] <= 65535:
            raise ValueError("descriptor")
        if not _credential(current["token"]): raise ValueError("descriptor")
        stamp = current["started_at"]
        if type(stamp) is not str or len(stamp) != 20 or not stamp.isascii(): raise ValueError("descriptor")
        if datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%dT%H:%M:%SZ") != stamp:
            raise ValueError("descriptor")
        return current
    except (OSError, ValueError, TypeError, UnicodeError, StorageError):
        failure = StorageError("storage.io", "The running instance descriptor cannot be verified.")
    raise failure


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("Non-JSON constant")


def _credential(value):
    return type(value) is str and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _second_launch(data_dir: Path, browser_open) -> None:
    """Ask the running instance for a launch code and open the browser with it.

    One bounded loopback request that never follows redirects and is never retried.
    """
    import http.client
    descriptor = _read_instance_file(data_dir)
    port = descriptor["port"]
    connection = http.client.HTTPConnection(HOST, port, timeout=10)
    failure = None
    try:
        connection.request("POST", "/api/instance/launch-code", body=b"{}", headers={
            "Host": f"{HOST}:{port}", "Origin": f"http://{HOST}:{port}",
            "X-Pecunia-Token": descriptor["token"], "Content-Type": "application/json"})
        response = connection.getresponse()
        raw = response.read(4097)
        if len(raw) > 4096 or response.getheader("Content-Type") != "application/json":
            raise ValueError("response")
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
        if response.status == 503 and payload == {"error":{"code":"instance.stopping","field":None,"params":{}}}:
            raise StorageError("instance.stopping", "Pecunia is stopping.")
        if response.status != 200 or type(payload) is not dict or set(payload) != {"code"} or not _credential(payload["code"]):
            raise ValueError("response")
        if not browser_open(f"http://{HOST}:{port}/#c={payload['code']}"):
            raise ValueError("browser")
    except StorageError as error:
        failure = _runtime_failure(error)
    except Exception:
        failure = StorageError("instance.unresponsive", "Pecunia is already running but does not respond.")
    finally:
        connection.close()
    if failure is not None: raise failure


def _utc_timestamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


if __name__ == "__main__":
    sys.exit(main())
