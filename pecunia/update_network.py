"""Interruptible update transport. Authority and financial resources stay in the parent.

The child receives a bounded JSON request in its private working folder. It streams raw bytes to payload.raw
and writes one bounded result. The parent collects the process before reading either result or payload.
These files never authorise an offer, a delivery or an installer: existing parent-side verification still does.
"""
from __future__ import annotations

# Source execution uses an absolute script with -I; frozen execution dispatches from app before financial imports.
if __name__ == "__main__" and not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import json
import os
import secrets
import stat
import sys
import threading
import time
from pathlib import Path

from pecunia import distribution, releases
from pecunia.releases import ReleaseError

IPC_LIMIT = 4096
RESULT_CODES = frozenset(("update.network", "update.timeout", "update.response_invalid",
                          "update.rate_limited", "update.package_invalid", "update.cancelled"))


def read_plain(path, limit):
    info = os.lstat(path)
    if (not stat.S_ISREG(info.st_mode) or distribution._is_reparse_point(info)
            or info.st_nlink != 1 or info.st_size > limit):
        raise ReleaseError("update.response_invalid")
    with open(path, "rb") as file:
        opened = os.fstat(file.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise ReleaseError("update.response_invalid")
        raw = file.read(limit + 1)
    if len(raw) > limit:
        raise ReleaseError("update.response_invalid")
    return raw


def worker_environment():
    # No proxy, Python import override, credential or application preference is passed. The frozen bootloader's
    # private bookkeeping only describes this same onedir executable; it is not application or financial data.
    return {name: value for name, value in os.environ.items()
            if name.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
            or name.startswith("_PYI_")}


def worker_command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--update-network-worker"]
    return [getattr(sys, "_base_executable", sys.executable), "-I", "-B", str(Path(__file__).resolve())]


class ProcessTransport:
    """One collected child at a time; stop/cancel are observed outside all application/financial locks."""
    def __init__(self, data_dir, *, command=None):
        self.data_dir = data_dir
        self.command = command or worker_command()
        self._slot = threading.Lock()
        self._stopping = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self.process = None  # retained on collection failure: never pretend the slot is safe to reuse

    def stop(self):
        self._stopping.set()
        if not self._idle.wait(2.0):
            raise ReleaseError("update.network")

    def get(self, url, *, accept, limit, deadline, allowed_redirect_hosts=frozenset(),
            expected_size=None, progress=None, cancelled=lambda: False):
        if self._stopping.is_set():
            raise ReleaseError("update.stopping")
        if not self._slot.acquire(blocking=False):
            raise ReleaseError("update.busy")
        self._idle.clear()
        folder = None
        try:
            if os.name != "nt":
                raise ReleaseError("update.network")  # no unqualified POSIX containment fallback
            if self.process is not None:
                raise ReleaseError("update.network")
            if cancelled() or self._stopping.is_set():
                raise ReleaseError("update.cancelled")
            if time.monotonic() >= deadline:
                raise ReleaseError("update.timeout")
            from pecunia.update_process_windows import WorkerProcess
            folder = releases.private_work_folder(releases.updates_folder(self.data_dir), "network")
            generation = secrets.token_hex(16)
            request = {"job": generation, "url": url, "accept": accept, "limit": limit,
                       "redirects": sorted(allowed_redirect_hosts), "expected_size": expected_size}
            encoded = json.dumps(request, separators=(",", ":")).encode("ascii")
            if len(encoded) > IPC_LIMIT:
                raise ReleaseError("update.response_invalid")
            releases._write_new(folder / "request.json", encoded)
            self.process = WorkerProcess(self.command, folder, worker_environment())
            while True:
                if cancelled() or self._stopping.is_set():
                    raise ReleaseError("update.cancelled")
                if time.monotonic() >= deadline:
                    raise ReleaseError("update.timeout")
                if self.process.wait(0.02):
                    break
                if progress is not None:
                    try:
                        info = os.lstat(folder / "payload.raw")
                    except FileNotFoundError:
                        continue
                    if (not stat.S_ISREG(info.st_mode) or distribution._is_reparse_point(info)
                            or info.st_nlink != 1 or info.st_size > limit):
                        raise ReleaseError("update.response_invalid")
                    progress(info.st_size)
            code = self.process.exit_code()
            self.process.close()
            self.process = None
            if cancelled() or self._stopping.is_set():
                raise ReleaseError("update.cancelled")
            if time.monotonic() >= deadline:
                raise ReleaseError("update.timeout")
            if code != 0:
                raise ReleaseError("update.network")
            result = releases._json(read_plain(folder / "result.json", IPC_LIMIT))
            if (type(result) is not dict or set(result) != {"job", "error"} or result["job"] != generation
                    or result["error"] is not None and
                    (type(result["error"]) is not str or result["error"] not in RESULT_CODES)):
                raise ReleaseError("update.response_invalid")
            if result["error"] is not None:
                raise ReleaseError(result["error"])
            raw = read_plain(folder / "payload.raw", limit)
            if expected_size is not None and len(raw) != expected_size:
                raise ReleaseError("update.package_invalid")
            if cancelled() or self._stopping.is_set():
                raise ReleaseError("update.cancelled")
            if time.monotonic() >= deadline:
                raise ReleaseError("update.timeout")
            return raw
        except OSError:
            raise ReleaseError("update.network") from None
        finally:
            # Do not publish idle or remove scratch until the child can no longer write.
            try:
                if self.process is not None:
                    self.process.close()
                    self.process = None
                if folder is not None:
                    releases.remove_work_folder(folder)
            finally:
                if self.process is None:
                    self._idle.set()
                self._slot.release()


def worker_main():
    """Private fixed entry point. No application, session, profile or signing-key import."""
    try:
        request = releases._json(read_plain(Path("request.json"), IPC_LIMIT))
        if type(request) is not dict or set(request) != {"job", "url", "accept", "limit", "redirects", "expected_size"}:
            return 1
        job, limit = request["job"], request["limit"]
        if (type(job) is not str or len(job) != 32 or any(c not in "0123456789abcdef" for c in job)
                or type(limit) is not int or not 0 < limit <= releases.PACKAGE_LIMIT
                or request["accept"] not in ("application/octet-stream", "application/vnd.github+json")
                or type(request["redirects"]) is not list
                or any(type(host) is not str for host in request["redirects"])
                or not set(request["redirects"]) <= releases.ASSET_STORAGE_HOSTS | {releases.API_HOST}
                or request["expected_size"] is not None and
                (type(request["expected_size"]) is not int or not 0 < request["expected_size"] <= limit)):
            return 1
        if releases._https_url(request["url"]).hostname not in (releases.API_HOST, releases.DOWNLOAD_HOST):
            return 1
        error = None
        try:
            with open("payload.raw", "xb") as file:
                releases.Transport().get(request["url"], accept=request["accept"], limit=limit,
                                         deadline=float("inf"), expected_size=request["expected_size"],
                                         allowed_redirect_hosts=frozenset(request["redirects"]), sink=file)
                file.flush()
                os.fsync(file.fileno())
        except ReleaseError as failure:
            error = failure.code if failure.code in RESULT_CODES else "update.network"
        result = json.dumps({"job": job, "error": error}, separators=(",", ":")).encode("ascii")
        releases._write_new(Path("result.json"), result)
        return 0
    except (OSError, ValueError, TypeError, ReleaseError):
        return 1


if __name__ == "__main__":
    raise SystemExit(worker_main())
