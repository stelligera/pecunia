"""Tests of the Pecunia runtime (`pecunia.app`): local server lifecycle and instance lock.

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -m unittest tests.test_app -v

Process tests start the real entry point `python -m pecunia.app --data-dir <temporary folder>` and read its
"listening" line (an explicit barrier, no sleeps). They stop it with CTRL_BREAK_EVENT sent to its own process group
(Windows), which raises SIGBREAK in the child: the same path as a real stop signal. A watchdog kills any child
still alive after 60 seconds so a failing test never leaves a server behind. In-process tests call `app.run()`
in a thread to observe the order of the shutdown steps. Only synthetic files; nothing outside the temporary folder.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from pecunia import app
from pecunia.profiles import acquire_instance_lock
from pecunia.storage import StorageError
from tests.test_profiles import broad_allow_aces, grant_users_read

NEW_DIR = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"


def fingerprint(folder: Path) -> dict[str, str]:
    result = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.name != "instance.lock":  # the locked byte cannot be read while held
            result[path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def lock_state(data_dir: Path) -> str:
    """'free' if this process can take the instance lock right now (and gives it back), else the error code."""
    try:
        acquire_instance_lock(data_dir).release()
        return "free"
    except StorageError as error:
        return error.code


def request(port: int, method: str = "GET", path: str = "/", body: bytes | None = None,
            headers: dict[str, str] | None = None) -> tuple[int, dict, bytes]:
    connection = http.client.HTTPConnection(app.HOST, port, timeout=10)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def raw_request(port: int, data: bytes) -> bytes:
    with socket.create_connection((app.HOST, port), timeout=10) as connection:
        connection.sendall(data)
        chunks = []
        while chunk := connection.recv(65536):
            chunks.append(chunk)
    return b"".join(chunks)


# Real processes


class AppProcess:
    """A `python -m pecunia.app` child in its own process group, with a watchdog."""

    def __init__(self, data_dir: Path, browser_record: Path | None = None) -> None:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0
        # Each child owns its test override; the production channel remains configured in the build.
        program = ("import sys; from pecunia import app, updates; updates.product_channel=lambda:None; "
                   "raise SystemExit(app.main(sys.argv[1:], browser_open=lambda url: True))")
        extra = []
        if browser_record is not None:
            program = ("import sys; from pathlib import Path; from pecunia import app, updates; "
                       "updates.product_channel=lambda:None; "
                       "from tests.test_app import record_browser; record=Path(sys.argv.pop(1)); "
                       "raise SystemExit(app.main(sys.argv[1:], browser_open=lambda url: record_browser(url,record)))")
            extra = [str(browser_record)]
        self.process = subprocess.Popen(
            [sys.executable, "-B", "-E", "-s", "-c", program, *extra, "--data-dir", str(data_dir)],
            cwd=NEW_DIR, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=flags,
        )
        self.watchdog = threading.Timer(60, self.process.kill)
        self.watchdog.start()

    def wait_listening(self) -> int:
        line = self.process.stdout.readline().strip()  # returns "" if the child ends instead
        prefix = f"Pecunia is listening on http://{app.HOST}:"
        if not line.startswith(prefix):
            raise AssertionError(f"no listening line: {line!r} / {self.process.stderr.read()!r}")
        return int(line[len(prefix):].rstrip("/"))

    def stop(self) -> int:
        """Ordinary stop through the signal path (SIGBREAK on Windows), then wait for the exit code."""
        self.process.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)
        return self.finish()

    def finish(self) -> int:
        """Wait for the exit code and keep what the child still wrote (stdout_text, stderr_text)."""
        try:
            code = self.process.wait(timeout=30)
            self.stdout_text = self.process.stdout.read()
            self.stderr_text = self.process.stderr.read()
            return code
        finally:
            self.watchdog.cancel()
            self.process.stdout.close()
            self.process.stderr.close()

    def kill(self) -> None:
        self.process.kill()  # a real crash: no cleanup code runs in the child
        self.finish()


@unittest.skipUnless(WINDOWS, "process stop uses CTRL_BREAK_EVENT; only Windows is qualified")
class RuntimeProcessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-app-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"

    def start(self, data_dir: Path | None = None) -> AppProcess:
        child = AppProcess(data_dir or self.data_dir)
        self.addCleanup(lambda: child.process.poll() is None and child.kill())  # never leave a server behind
        return child

    def test_serves_on_loopback_holds_the_lock_and_stops_cleanly(self) -> None:
        child = self.start()
        port = child.wait_listening()
        instance = json.loads((self.data_dir / "instance.json").read_text(encoding="utf-8"))
        self.assertEqual(set(instance), {"pid", "port", "token", "started_at"})
        self.assertEqual(instance["port"], port)
        self.assertRegex(instance["token"], r"^[0-9a-f]{64}$")
        self.assertRegex(instance["started_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        status, _, about = request(port, path="/api/public/updates", headers={"X-Pecunia-Token": instance["token"]})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(about)["updates"]["configured"], "the child cannot use the public update channel")
        status, _, body = request(port)
        self.assertEqual(status, 200)
        self.assertNotIn(instance["token"].encode(), body)
        # The definitive document admits only its native ES entrypoint.
        self.assertEqual(__import__("re").findall(rb'<script[^>]*>', body),
                         [b'<script type="module" src="/app.js">'])
        self.assertEqual(lock_state(self.data_dir), "instance.locked")
        self.assertEqual(child.stop(), 0)
        self.assertFalse((self.data_dir / "instance.json").exists(), "own instance.json removed")
        self.assertTrue((self.data_dir / "instance.lock").exists(), "the lock file is never deleted")
        self.assertEqual(lock_state(self.data_dir), "free")
        with self.assertRaises(OSError):  # nobody listens any more
            socket.create_connection((app.HOST, port), timeout=5).close()

    def test_second_launch_starts_nothing_and_other_folders_are_independent(self) -> None:
        first = self.start()
        first.wait_listening()
        before = fingerprint(self.data_dir)
        second = self.start()
        self.assertEqual(second.finish(), 0)
        self.assertEqual((second.stdout_text, second.stderr_text), ("", ""))
        self.assertEqual(fingerprint(self.data_dir), before, "the running instance's files are untouched")
        other = self.start(self.root / "other")
        other_port = other.wait_listening()
        self.assertEqual(request(other_port)[0], 200)
        self.assertEqual(other.stop(), 0)
        self.assertEqual(first.stop(), 0)

    def test_crash_frees_the_lock_and_the_next_run_replaces_the_stale_file(self) -> None:
        crashed = self.start()
        crashed.wait_listening()
        crashed_pid = crashed.process.pid
        crashed.kill()
        stale = json.loads((self.data_dir / "instance.json").read_text(encoding="utf-8"))
        self.assertEqual(lock_state(self.data_dir), "free", "the operating system released the lock")
        restarted = self.start()
        port = restarted.wait_listening()
        current = json.loads((self.data_dir / "instance.json").read_text(encoding="utf-8"))
        self.assertEqual(current["port"], port)
        self.assertNotEqual(current["token"], stale["token"])
        self.assertNotEqual(crashed_pid, None)
        self.assertEqual(restarted.stop(), 0)


# In-process: app.run() in a thread


class RunInThread:
    """app.run() in a thread, with hooks that tell when the server listens and when it starts closing."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.stop_requested = threading.Event()
        self.listening = threading.Event()
        self.closing = threading.Event()
        self.accepted = threading.Event()  # set when the server hands a connection to its request thread
        self.server = None
        self.expected_client_port = None
        self.error: BaseException | None = None
        self.thread = threading.Thread(target=self._run)

    def _bind(self, context=None):
        server = real_bind(context)
        real_close = server.server_close

        def close_and_mark() -> None:
            self.closing.set()
            real_close()

        server.server_close = close_and_mark
        real_process_request = server.process_request

        def process_and_mark(request, client_address) -> None:
            real_process_request(request, client_address)
            if self.expected_client_port is None or client_address[1] == self.expected_client_port:
                self.accepted.set()

        server.process_request = process_and_mark
        self.server = server
        return server

    def _publish(self, data_dir: Path, port: int, **options) -> dict:
        # The port must already accept connections when instance.json is published.
        socket.create_connection((app.HOST, port), timeout=5).close()
        content = real_publish(data_dir, port, **options)
        self.listening.set()
        return content

    def _run(self) -> None:
        try:
            # Keep isolation until this runtime ends, including callers from other test modules.
            with mock.patch.object(app.updates, "product_channel", return_value=None):
                app.run(self.data_dir, self.stop_requested)
        except BaseException as error:
            self.error = error
        finally:
            self.listening.set()  # wake a waiting test also after a startup failure

    def __enter__(self) -> RunInThread:
        self.patches = [mock.patch.object(app, "_bind_loopback_server", self._bind),
                        mock.patch.object(app, "_publish_instance_file", self._publish)]
        for patch in self.patches:
            patch.start()
        self.thread.start()
        self.listening.wait(30)
        return self

    def __exit__(self, *exception: object) -> None:
        self.stop_requested.set()
        self.thread.join(30)
        for patch in self.patches:
            patch.stop()

    @property
    def port(self) -> int:
        return self.server.server_address[1]


real_bind = app._bind_loopback_server
real_publish = app._publish_instance_file


class RuntimeInProcessTests(unittest.TestCase):
    def setUp(self) -> None:
        channel_patch = mock.patch.object(app.updates, "product_channel", return_value=None)
        channel_patch.start()
        self.addCleanup(channel_patch.stop)
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-app-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"

    @unittest.skipUnless(WINDOWS, "Windows access lists; only Windows is qualified")
    def test_instance_file_is_private_in_a_new_data_folder(self) -> None:
        # Private folder rule: the token file inherits the private list of the new data folder, not the parent's broad
        # entry.
        parent = self.root / "parent"
        parent.mkdir()
        grant_users_read(parent)  # only this test's own new folder
        with RunInThread(parent / "data") as running:
            self.assertIsNone(running.error)
            self.assertEqual(broad_allow_aces(parent / "data" / "instance.json"), [])

    def test_bound_to_loopback_only_and_published_after_listening(self) -> None:
        with RunInThread(self.data_dir) as running:
            self.assertIsNone(running.error)
            self.assertFalse(running.server.context.updates.configured())
            address = running.server.socket.getsockname()
            self.assertEqual(address[0], "127.0.0.1")
            self.assertEqual(running.server.socket.family, socket.AF_INET)
            self.assertEqual(running.server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR), 0)
            if WINDOWS:
                self.assertEqual(running.server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE), 1)
            self.assertFalse(running.server.daemon_threads)
            self.assertTrue((self.data_dir / "instance.json").exists())

    def test_every_request_is_refused_without_exposing_anything(self) -> None:
        profile_id = "a" * 32
        (self.data_dir / "profiles").mkdir(parents=True)
        (self.data_dir / "staging").mkdir()
        (self.data_dir / "profiles" / f"{profile_id}.json").write_text('{"name": "SENTINEL-PROFILE"}', encoding="utf-8")
        (self.data_dir / "profiles" / f"{profile_id}.db").write_bytes(b"SENTINEL-DATABASE" * 300)
        (self.data_dir / "staging" / "notes.txt").write_text("SENTINEL-STAGING", encoding="utf-8")
        with RunInThread(self.data_dir) as running:
            before = fingerprint(self.data_dir)
            port = running.port
            cases = [
                ("GET", "/", None, {}, 200, None),
                ("GET", "/instance.json", None, {}, 404, "request.invalid"),
                ("GET", f"/profiles/{profile_id}.json", None, {}, 404, "request.invalid"),
                ("GET", f"/profiles/{profile_id}.db", None, {}, 404, "request.invalid"),
                ("GET", "/../profiles/" + profile_id + ".json", None, {}, 404, "request.invalid"),
                ("GET", "/%2e%2e/staging/notes.txt", None, {}, 404, "request.invalid"),
                ("GET", "/api/public/bootstrap", None, {}, 403, "auth.token"),
                ("POST", "/api/public/open", b'{"id": "' + profile_id.encode() + b'"}',
                 {"Content-Type": "application/json"}, 403, "request.origin"),
                ("PUT", "/", b"x", {}, 405, "request.invalid"),
                ("DELETE", f"/profiles/{profile_id}.json", None, {}, 404, "request.invalid"),
                ("OPTIONS", "*", None, {}, 404, "request.invalid"),
                ("HEAD", "/", None, {}, 405, None),
                ("GET", "/", None, {"Host": "evil.example:80"}, 403, "request.host"),
            ]
            for method, path, body, headers, status, code in cases:
                with self.subTest(f"{method} {path[:40]}"):
                    got_status, got_headers, got_body = request(port, method, path, body, headers)
                    self.assertEqual(got_status, status)
                    self.assertEqual(got_headers.get("X-Content-Type-Options"), "nosniff")
                    self.assertEqual(got_headers.get("Cache-Control"), "no-store")
                    self.assertNotIn("Python", got_headers.get("Server", ""))
                    if code is not None:
                        self.assertEqual(json.loads(got_body), {"error": {"code": code, "field": None, "params": {}}})
                    self.assertNotIn(b"SENTINEL", got_body)
                    self.assertNotIn(b"Traceback", got_body)
            with self.subTest("malformed request line"):
                answer = raw_request(port, b"NOT A REQUEST\r\n\r\n")
                self.assertTrue(answer.startswith(b"HTTP/1.1 400"), answer[:40])
                self.assertIn(b'"request.invalid"', answer)
            with self.subTest("request line longer than the library limit"):
                try:  # the server reads at most 65537 bytes, answers 414 and closes: the client may see a reset
                    answer = raw_request(port, b"GET /" + b"x" * 70000 + b" HTTP/1.0\r\n\r\n")
                    self.assertTrue(answer.startswith(b"HTTP/1.1 414"), answer[:40])
                except ConnectionResetError:
                    pass  # accepted outcome: nothing was buffered beyond the limit
                self.assertEqual(request(port)[0], 200, "the server is still serving")
            with self.subTest("announced huge body is never read"):
                answer = raw_request(port, b"POST /api/public/open HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n"
                                           b"Content-Length: 1000000000\r\n\r\n" % port)
                self.assertTrue(answer.startswith(b"HTTP/1.1 403"), answer[:40])
            self.assertEqual(fingerprint(self.data_dir), before, "no request touched a file")

    def test_lock_and_instance_file_outlive_a_running_request(self) -> None:
        with RunInThread(self.data_dir) as running:
            slow_client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            slow_client.settimeout(10)
            slow_client.bind((app.HOST,0))
            running.expected_client_port = slow_client.getsockname()[1]
            running.accepted.clear()
            slow_client.connect((app.HOST,running.port))
            self.addCleanup(slow_client.close)
            slow_client.sendall(b"GET / HTTP/1.0\r\n")  # incomplete: its handler thread waits for the rest
            # Barrier: stop only once the connection is accepted and its thread runs. A connection still waiting in
            # the listen queue is reset when the listener closes, which is the intended "no new connections".
            self.assertTrue(running.accepted.wait(10))
            running.stop_requested.set()
            self.assertTrue(running.closing.wait(10), "the loop stopped and server_close() is waiting")
            self.assertEqual(lock_state(self.data_dir), "instance.locked", "lock held while a request runs")
            self.assertTrue((self.data_dir / "instance.json").exists())
            slow_client.sendall(b"Host: 127.0.0.1:%d\r\n\r\n" % running.port)  # the request completes, its thread ends
            self.assertIn(b"200", slow_client.recv(1024))
            slow_client.close()
            running.thread.join(30)
            self.assertFalse(running.thread.is_alive())
            self.assertIsNone(running.error)
        self.assertFalse((self.data_dir / "instance.json").exists())
        self.assertEqual(lock_state(self.data_dir), "free")

    def test_instance_file_of_someone_else_is_never_removed(self) -> None:
        with RunInThread(self.data_dir):
            (self.data_dir / "instance.json").write_text('{"pid": 1, "port": 1, "token": "other"}', encoding="utf-8")
        self.assertEqual(json.loads((self.data_dir / "instance.json").read_text(encoding="utf-8"))["token"], "other")
        self.assertEqual(lock_state(self.data_dir), "free")

    def test_startup_failures_leave_no_listener_no_file_and_no_lock(self) -> None:
        self.data_dir.mkdir()
        (self.data_dir / "instance.json").write_text('{"pid": 1, "port": 1, "token": "stale"}', encoding="utf-8")
        before = fingerprint(self.data_dir)
        with mock.patch.object(app, "_bind_loopback_server", side_effect=OSError("synthetic bind failure")):
            with self.assertRaises(StorageError):
                app.run(self.data_dir, threading.Event())
        self.assertEqual(fingerprint(self.data_dir), before, "stale file kept, nothing published")
        self.assertEqual(lock_state(self.data_dir), "free")
        with mock.patch.object(app.os, "replace", side_effect=OSError("synthetic rename failure")):
            with self.assertRaises(StorageError):
                app.run(self.data_dir, threading.Event())
        self.assertEqual(fingerprint(self.data_dir), before)
        self.assertEqual(lock_state(self.data_dir), "free")

    def test_command_line_refusals(self) -> None:
        saved = {name: signal.getsignal(getattr(signal, name)) for name in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, name)}
        self.addCleanup(lambda: [signal.signal(getattr(signal, name), handler) for name, handler in saved.items()])
        missing = self.root / "missing" / "data"
        self.assertEqual(main_quietly(["--data-dir", str(missing)]), (1, "storage.io"))
        self.assertFalse((self.root / "missing").exists())
        with acquire_instance_lock(self.data_dir):  # another holder of the same folder
            self.assertEqual(main_quietly(["--data-dir", str(self.data_dir)]), (1, "storage.io"))
        self.assertFalse((self.data_dir / "instance.json").exists())
        # Private folder rule: an existing folder readable by other accounts: no lock file, no token, no server
        if WINDOWS:
            parent = self.root / "broad-parent"
            parent.mkdir()
            grant_users_read(parent)  # this test's own folder only
            broad = parent / "data"
            broad.mkdir()
            already_stopped = threading.Event()
            already_stopped.set()  # if the refusal ever broke, run() would return at once instead of serving forever
            with self.assertRaises(StorageError) as caught:
                app.run(broad, already_stopped)
            self.assertEqual(caught.exception.code, "storage.io")
            self.assertEqual(main_quietly(["--data-dir", str(broad)]), (1, "storage.io"))
            self.assertEqual(list(broad.iterdir()), [], "nothing written in the refused folder")


def _record_browser_sync(url, record_path):
    """Synthetic browser recorder: exercise handshake, persist only booleans/hash, never raw credentials."""
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    code = parts.fragment.removeprefix("c=")
    first = request(parts.port, "POST", "/api/public/handshake", json.dumps({"code":code}).encode(),
                    {"Origin": f"http://{app.HOST}:{parts.port}", "Content-Type":"application/json"})
    again = request(parts.port, "POST", "/api/public/handshake", json.dumps({"code":code}).encode(),
                    {"Origin": f"http://{app.HOST}:{parts.port}", "Content-Type":"application/json"})
    token = json.loads(first[2]).get("token")
    record_path.write_text(json.dumps({"digest":hashlib.sha256(code.encode()).hexdigest(),
        "first":first[0],"reused":again[0],"valid_fragment":len(code)==64,
        "distinct":token is not None and token not in url}),encoding="utf-8")
    return True


def record_browser(url, record_path):
    # A real browser returns before making its first HTTP request. Mirror that
    # order: the runtime cannot handle handshake before its opener returns.
    def work():
        try:
            _record_browser_sync(url, record_path)
        except Exception:
            record_path.write_text('{"error":"recorder failed"}',encoding="utf-8")
        finally:
            print("browser-recorded",flush=True)  # public checkpoint, never a credential
    threading.Thread(target=work).start()  # non-daemon; child shutdown joins it
    return True


def terminal_fault_child(data_dir, temporary):
    """The real command-line runtime owns its connections; the temporary fault starts in a real HTTP worker."""
    import sqlcipher3
    from pecunia import session,storage
    managers=[];held={};clients=[]
    native_manager=app.SessionManager
    def manager_factory(*args,**kwargs):
        manager=native_manager(*args,**kwargs);managers.append(manager);return manager
    target=storage._TemporaryConnection if temporary else session._SessionConnection
    method="_native_close" if temporary else "close"
    native_close=getattr(target,method)
    def close(connection):
        if temporary:
            if "connection" not in held:
                held["connection"]=connection
                held["creator_thread"]=threading.get_ident()
                raise sqlcipher3.OperationalError("synthetic initial temporary close")
            if connection is held["connection"]:
                held["release_thread"]=threading.get_ident()
                try:
                    return native_close(connection)  # real driver thread-check refusal, not a second mock
                except sqlcipher3.ProgrammingError:
                    held["native_thread_refusal"]=True
                    raise
            return native_close(connection)
        if connection is not held.get("connection"):
            return native_close(connection)
        connection.close_attempted=True;connection.unreliable=True
        raise sqlcipher3.OperationalError("synthetic terminal close")
    def browser(url):
        manager=managers[0]
        if temporary:
            descriptor=app._read_instance_file(data_dir)
            port=descriptor["port"]
            def client():
                try:
                    response=request(port,"POST","/api/public/profiles/create",
                        b'{"name":"Synthetic","password":null,"currency_code":"EUR"}',
                        {"Origin":f"http://{app.HOST}:{port}","X-Pecunia-Token":descriptor["token"],"Content-Type":"application/json"})
                    held["http_response"]=response[0]
                finally:manager._stop_requested.set()
            worker=threading.Thread(target=client);clients.append(worker);worker.start()
        else:
            manager.create_and_open("Synthetic",None,"EUR")
            held["connection"]=manager._connection
            manager._stop_requested.set()
        return True
    with (mock.patch.object(app,"SessionManager",side_effect=manager_factory),
          mock.patch.object(target,method,close),
          mock.patch.object(app.updates,"product_channel",return_value=None)):
        exit_code=app.main(["--data-dir",str(data_dir)],browser_open=browser)
    for client in clients:
        client.join(30)
        if client.is_alive():raise AssertionError("owned HTTP client did not finish")
    manager=managers[0]
    if exit_code != 1 or not hasattr(manager._stop_requested,"_pecunia_resources"):
        raise AssertionError("terminal ownership not retained")
    if manager.terminal_resources_closed():raise AssertionError("uncertain close reported confirmed")
    if temporary:
        if not held.get("native_thread_refusal") or held["creator_thread"]==held["release_thread"]:
            raise AssertionError("native foreign-thread final release not observed")
        if "http_response" not in held:raise AssertionError("real HTTP create did not finish")
    print("uncertain-held",flush=True)
    # Parent owns an outer watchdog and sends a bounded explicit release marker.
    if sys.stdin.readline().strip()!="exit":raise AssertionError("missing exit checkpoint")
    raise SystemExit(exit_code)  # OS release is not a successful product close


class RuntimeLifecycleTests(unittest.TestCase):
    def setUp(self):
        channel_patch = mock.patch.object(app.updates, "product_channel", return_value=None)
        channel_patch.start()
        self.addCleanup(channel_patch.stop)
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-runtime-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"
        saved = {name:signal.getsignal(getattr(signal,name)) for name in ("SIGINT","SIGTERM","SIGBREAK") if hasattr(signal,name)}
        self.addCleanup(lambda:[signal.signal(getattr(signal,name),handler) for name,handler in saved.items()])

    def child(self, record=None):
        child = AppProcess(self.data_dir, browser_record=record)
        self.addCleanup(lambda:child.process.poll() is None and child.kill())
        return child

    def test_two_real_launches_use_distinct_consumable_fragments_and_preserve_first_files(self):
        first_record, second_record = self.root/"first.json", self.root/"second.json"
        first = self.child(first_record)
        first.wait_listening()
        self.assertEqual(first.process.stdout.readline().strip(),"browser-recorded")
        before = fingerprint(self.data_dir)
        second = self.child(second_record)
        self.assertEqual(second.finish(),0)
        one,two = (json.loads(p.read_text()) for p in (first_record,second_record))
        self.assertNotEqual(one["digest"],two["digest"])
        for outcome in (one,two):
            self.assertEqual(outcome["first"],200)
            self.assertEqual(outcome["reused"],403)
            self.assertTrue(outcome["valid_fragment"] and outcome["distinct"])
        self.assertEqual(fingerprint(self.data_dir),before)
        self.assertEqual((second.stdout_text,second.stderr_text),("browser-recorded\n",""))
        self.assertEqual(first.stop(),0)

    def test_browser_failure_first_stops_and_second_does_not_stop_first(self):
        with mock.patch("sys.stderr"):
            self.assertEqual(app.main(["--data-dir",str(self.data_dir)],browser_open=lambda url:False),1)
        self.assertFalse((self.data_dir/"instance.json").exists())
        self.assertEqual(lock_state(self.data_dir),"free")
        first = self.child()
        port = first.wait_listening()
        before = fingerprint(self.data_dir)
        with mock.patch("sys.stderr"):
            self.assertEqual(app.main(["--data-dir",str(self.data_dir)],browser_open=lambda url:False),1)
        self.assertEqual(request(port)[0],200)
        self.assertEqual(fingerprint(self.data_dir),before)
        self.assertEqual(first.stop(),0)

    def test_without_a_console_a_startup_failure_is_shown_in_one_message_box(self):
        # The packaged Pecunia.exe is windowed: sys.stderr is None, so the reason must reach the user another way.
        with mock.patch("sys.stderr", None), mock.patch.object(app, "_message_box") as box:
            self.assertEqual(app.main(["--data-dir",str(self.data_dir)],browser_open=lambda url:False),1)
        box.assert_called_once_with("storage.io: The local runtime operation could not complete.")
        self.assertFalse((self.data_dir/"instance.json").exists())
        self.assertEqual(lock_state(self.data_dir),"free")

    def test_with_a_console_a_startup_failure_is_printed_and_no_window_opens(self):
        with mock.patch("sys.stderr") as stderr, mock.patch.object(app, "_message_box") as box:
            self.assertEqual(app.main(["--data-dir",str(self.data_dir)],browser_open=lambda url:False),1)
        box.assert_not_called()
        self.assertIn("storage.io: The local runtime operation could not complete.",
                      "".join(call.args[0] for call in stderr.write.call_args_list))

    def test_real_exit_route_closes_listener_and_releases_ownership(self):
        child = self.child()
        port = child.wait_listening()
        instance = json.loads((self.data_dir/"instance.json").read_text())
        headers={"Origin":f"http://{app.HOST}:{port}","X-Pecunia-Token":instance["token"],"Content-Type":"application/json"}
        self.assertEqual(request(port,"POST","/api/app/exit",b"{}",headers)[0],202)
        self.assertEqual(child.finish(),0)
        self.assertFalse((self.data_dir/"instance.json").exists())
        self.assertEqual(lock_state(self.data_dir),"free")

    def test_invalid_descriptor_values_are_refused_without_any_file_change(self):
        first=self.child();first.wait_listening()
        path=self.data_dir/"instance.json";original=path.read_bytes();base=json.loads(original)
        cases=[]
        for key,bad in (("pid",True),("port",True),("port",65536),("token","non-ascii-\u00e9"),("started_at","not a timestamp")):
            case=dict(base);case[key]=bad;cases.append(json.dumps(case).encode())
        cases.extend([b'{"pid":1,"pid":2}',b'\xff',b'[]'])
        try:
            for raw in cases:
                path.write_bytes(raw)
                with self.assertRaises(StorageError) as caught:app._read_instance_file(self.data_dir)
                self.assertEqual(caught.exception.code,"storage.io")
                with mock.patch.object(app,"SessionManager") as manager, mock.patch("sys.stderr") as stderr:
                    browser=mock.Mock()
                    self.assertEqual(app.main(["--data-dir",str(self.data_dir)],browser_open=browser),1)
                    browser.assert_not_called()
                    manager.assert_not_called()
                message="".join(call.args[0] for call in stderr.write.call_args_list)
                self.assertIn("Pecunia is already running but does not respond.",message)
                self.assertNotIn(base["token"],message)
                self.assertEqual(path.read_bytes(),raw)
        finally:path.write_bytes(original)
        self.assertEqual(first.stop(),0)

    def test_second_launch_access_and_transport_failures_leave_first_instance_untouched(self):
        from http.server import BaseHTTPRequestHandler,HTTPServer
        first=self.child();port=first.wait_listening()
        path=self.data_dir/"instance.json";original=path.read_bytes();base=json.loads(original)
        browser=mock.Mock()
        def refused(expected,check_live=True):
            before=fingerprint(self.data_dir)
            with mock.patch.object(app,"SessionManager") as manager, mock.patch("sys.stderr") as stderr:
                self.assertEqual(app.main(["--data-dir",str(self.data_dir)],browser_open=browser),1)
                manager.assert_not_called()
            message="".join(call.args[0] for call in stderr.write.call_args_list)
            self.assertTrue(message.startswith(expected+":"))
            self.assertIn("Pecunia is already running and is stopping." if expected=="instance.stopping"
                          else "Pecunia is already running but does not respond.",message)
            self.assertNotIn(base["token"],message)
            browser.assert_not_called()
            self.assertEqual(fingerprint(self.data_dir),before)
            if check_live:self.assertEqual(request(port)[0],200)
        try:
            with mock.patch.object(app.private_folder,"require_private_folder",side_effect=PermissionError("synthetic private sentinel")):
                refused("storage.io")
            with mock.patch("http.client.HTTPConnection.request",side_effect=TimeoutError("synthetic private sentinel")):
                refused("instance.unresponsive",check_live=False)
            self.assertEqual(request(port)[0],200)
            # A real loopback peer supplies the documented stopping envelope.
            # Its listener accepts exactly one request, so redirects/retries
            # would fail instead of silently producing a successful launch.
            class StoppingPeer(BaseHTTPRequestHandler):
                def do_POST(self):
                    self.rfile.read(int(self.headers["Content-Length"]))
                    payload=b'{"error":{"code":"instance.stopping","field":null,"params":{}}}'
                    self.send_response(503)
                    self.send_header("Content-Type","application/json")
                    self.send_header("Content-Length",str(len(payload)))
                    self.end_headers();self.wfile.write(payload)
                def log_message(self,*args):
                    return
            with HTTPServer((app.HOST,0),StoppingPeer) as peer:
                peer.timeout=10
                thread=threading.Thread(target=peer.handle_request)
                thread.start()
                try:
                    current=dict(base);current["port"]=peer.server_port
                    path.write_text(json.dumps(current),encoding="utf-8")
                    refused("instance.stopping")
                finally:
                    thread.join(15)
                self.assertFalse(thread.is_alive())
        finally:path.write_bytes(original)
        self.assertEqual(first.stop(),0)

    def test_terminal_uncertainty_cli_exits_nonzero_and_os_releases_only_after_exit(self):
        from tests.test_backup import checkpoint
        for temporary in (False,True):
            with self.subTest(temporary=temporary):
                data=self.root/("temporary" if temporary else "final")
                program="from pathlib import Path; import sys; from tests.test_app import terminal_fault_child; terminal_fault_child(Path(sys.argv[1]),sys.argv[2]=='1')"
                child=subprocess.Popen([sys.executable,"-B","-E","-s","-c",program,str(data),str(int(temporary))],
                    cwd=NEW_DIR,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                watchdog=threading.Timer(60,child.kill);watchdog.start()
                try:
                    # The first line is public listening origin; credentials never appear.
                    first=child.stdout.readline()
                    self.assertTrue(first.startswith("Pecunia is listening on http://127.0.0.1:"))
                    checkpoint(child,"uncertain-held")
                    self.assertEqual(lock_state(data),"instance.locked")
                    self.assertTrue((data/"instance.json").exists())
                    child.stdin.write("exit\n");child.stdin.flush()
                    stdout,stderr=child.communicate(timeout=30)
                    self.assertEqual(child.returncode,1)
                    self.assertNotIn("Traceback",stderr)
                    self.assertIn("storage.io" if temporary else "session.unavailable",stderr)
                    self.assertEqual(lock_state(data),"free")
                    self.assertTrue((data/"instance.json").exists(),"uncertain shutdown keeps stale descriptor")
                finally:
                    if child.poll() is None:child.kill();child.wait(30)
                    watchdog.cancel()
                    for stream in (child.stdin,child.stdout,child.stderr):stream.close()

    def test_descriptor_cleanup_io_error_releases_confirmed_resources_without_quarantine(self):
        with RunInThread(self.data_dir) as running:
            resources=running.stop_requested._pecunia_resources
            with mock.patch.object(app,"_remove_own_instance_file",side_effect=OSError("synthetic private path")):
                running.stop_requested.set();running.thread.join(30)
            self.assertFalse(running.thread.is_alive())
            self.assertIsInstance(running.error,StorageError)
            self.assertEqual(running.error.code,"storage.io")
            self.assertIsNone(resources.manager._connection)
            self.assertIsNone(resources.manager._quarantined)
            self.assertTrue(resources.lock.temporary_connections.can_release)
            self.assertFalse(hasattr(running.stop_requested,"_pecunia_resources"))
            self.assertEqual(lock_state(self.data_dir),"free")
            self.assertTrue((self.data_dir/"instance.json").exists())

    def test_real_absence_timer_stops_the_runtime_loop_and_releases_resources(self):
        with RunInThread(self.data_dir) as running:
            resources=running.stop_requested._pecunia_resources
            context=running.server.context
            ticks=[]
            def clock():
                ticks.append(1)
                return len(ticks)*100.0
            with context._mutex:
                context._clock=clock
                context._last_contact=0.0
                context._last_check=0.0
            running.thread.join(15)
            self.assertFalse(running.thread.is_alive())
            self.assertIsNone(running.error)
            self.assertTrue(running.stop_requested.is_set())
            self.assertGreaterEqual(len(ticks),6)
            self.assertIsNone(resources.manager._connection)
            self.assertTrue(resources.lock.temporary_connections.can_release)
        self.assertFalse((self.data_dir/"instance.json").exists())
        self.assertEqual(lock_state(self.data_dir),"free")

    def test_preexisting_quarantine_can_finish_once_then_release_normally(self):
        import sqlcipher3
        from pecunia import session,storage
        for temporary in (False,True):
            with self.subTest(temporary=temporary):
                with RunInThread(self.data_dir) as running:
                    resources=running.stop_requested._pecunia_resources
                    handles=[]
                    def prepare_and_stop():
                        # Same actual runtime thread creates and finally closes the
                        # ordinary temporary: its default thread policy is intact.
                        access=resources.manager.create_and_open("Synthetic",None,"EUR")
                        owner=resources.lock.temporary_connections
                        c=storage._connect(resources.lock.profiles_dir/(access.profile_id+".db"),"ro",None,owner=owner) if temporary else resources.manager._connection
                        handles.append(c)
                        if temporary:
                            with mock.patch.object(storage._TemporaryConnection,"_native_close",side_effect=sqlcipher3.OperationalError("synthetic")):
                                with self.assertRaises(sqlcipher3.Error):c.close()
                        else:
                            def failed_close(connection):
                                connection.close_attempted=True
                                connection.unreliable=True
                                raise sqlcipher3.OperationalError("synthetic close")
                            with mock.patch.object(session._SessionConnection,"close",failed_close):
                                with self.assertRaises(StorageError):resources.manager.close(access.session.session_id)
                        running.stop_requested.set()
                    running.server.context.check_timers=prepare_and_stop
                    running.thread.join(30)
                    self.assertFalse(running.thread.is_alive())
                    self.assertIsNone(running.error)
                    self.assertTrue(handles[0]._temporary_closed if temporary else handles[0].closed)
                    self.assertFalse(hasattr(running.stop_requested,"_pecunia_resources"))
                self.assertEqual(lock_state(self.data_dir),"free")
                self.assertFalse((self.data_dir/"instance.json").exists())
                self.data_dir=self.root/"next-finish"

    def test_uncertain_real_final_and_temporary_handles_keep_external_owner_and_lock(self):
        import gc
        import sqlcipher3
        from pecunia import session,storage
        for temporary in (False,True):
            with self.subTest(temporary=temporary):
                with RunInThread(self.data_dir) as running:
                    resources=running.stop_requested._pecunia_resources
                    access=resources.manager.create_and_open("Synthetic",None,"EUR")
                    final=resources.manager._connection
                    owner=resources.lock.temporary_connections
                    c=storage._connect(resources.lock.profiles_dir/(access.profile_id+".db"),"ro",None,owner=owner) if temporary else final
                    def fail_close(connection):
                        if not temporary:
                            connection.close_attempted=True;connection.unreliable=True
                        raise sqlcipher3.OperationalError("synthetic close sentinel")
                    target=storage._TemporaryConnection if temporary else session._SessionConnection
                    name="_native_close" if temporary else "close"
                    with mock.patch.object(target,name,fail_close):
                        if temporary:
                            with self.assertRaises(sqlcipher3.Error):c.close()
                        running.stop_requested.set();running.thread.join(30)
                        self.assertFalse(running.thread.is_alive())
                    self.assertIsInstance(running.error,StorageError)
                    # Absorbing the error must not lose track of who owns the connection
                    running.error=None;gc.collect()
                    self.assertIs(running.stop_requested._pecunia_resources,resources)
                    self.assertTrue((self.data_dir/"instance.json").exists())
                    self.assertEqual(lock_state(self.data_dir),"instance.locked")
                    self.assertFalse(resources.manager.terminal_resources_closed())
                    # Fixture-only native release. This does not prove that the product closes it.
                    sqlcipher3.Connection.close(c)
                    if temporary:owner._connection=None
                    for handle in (resources.manager._connection,resources.manager._quarantined):
                        if handle is not None:
                            sqlcipher3.Connection.close(handle);handle.closed=True
                    resources.manager._connection=None;resources.manager._quarantined=None
                    resources.lock.release()
                    del running.stop_requested._pecunia_resources
                # Keep profiles but choose a different synthetic data folder for next branch.
                self.data_dir=self.root/"next-data"


def main_quietly(arguments: list[str]) -> tuple[int, str]:
    with mock.patch("sys.stderr") as stderr:
        code = app.main(arguments, browser_open=lambda url: True)
    written = "".join(call.args[0] for call in stderr.write.call_args_list)
    return code, written.split(":")[0]


if __name__ == "__main__":
    unittest.main()
