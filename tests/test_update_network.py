"""Real Windows worker lifetime and bounded IPC, with synthetic local inputs only."""
import ctypes
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from pecunia import releases, update_network
from tests.test_updates import LocalServer

FIXTURE = Path(__file__).with_name("network_worker_fixture.py")


class NetworkProcess(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def transport(self, mode, *arguments):
        return update_network.ProcessTransport(self.root, command=[getattr(sys, "_base_executable", sys.executable), "-I", "-B", str(FIXTURE), mode,
                                                                    *map(str, arguments)])

    def get(self, transport, **arguments):
        return transport.get("https://api.github.com/synthetic", accept="application/octet-stream", limit=4096,
                             deadline=arguments.pop("deadline", time.monotonic() + 5), **arguments)

    def test_child_has_no_financial_imports_or_inherited_credentials(self):
        with mock.patch.dict(os.environ, {"SYNTHETIC_CREDENTIAL": "never pass this"}):
            result = json.loads(self.get(self.transport("inspect")))
        self.assertEqual(result, {"credential_present": False, "modules": []})

    def test_raw_local_bytes_cross_the_process_boundary_and_scratch_is_removed(self):
        server = LocalServer({"/synthetic": (200, {}, b"synthetic bytes")})
        self.addCleanup(server.close)
        transport = self.transport("local", server.server.server_address[1])
        self.assertEqual(self.get(transport), b"synthetic bytes")
        self.assertIsNone(transport.process)
        self.assertEqual(list((self.root / "updates").iterdir()), [])

    def test_malformed_or_wrong_generation_results_and_worker_crashes_fail_closed(self):
        for mode in ("wrong-job", "wrong-schema", "wrong-type", "unknown-code", "oversized", "truncated", "large-result", "crash"):
            with self.subTest(mode=mode):
                transport = self.transport(mode)
                with self.assertRaises(releases.ReleaseError):
                    self.get(transport)
                self.assertIsNone(transport.process)
                self.assertEqual(list((self.root / "updates").iterdir()), [])

    def test_resolver_in_the_child_is_terminated_at_the_parent_deadline(self):
        transport = self.transport("resolver")
        start = time.monotonic()
        with self.assertRaises(releases.ReleaseError) as caught:
            self.get(transport, deadline=start + 0.5)
        self.assertEqual(caught.exception.code, "update.timeout")
        self.assertLess(time.monotonic() - start, 2.5)
        self.assertIsNone(transport.process)

    def test_four_cancellations_collect_each_child_before_the_next_start(self):
        transport = self.transport("hold")
        for _ in range(4):
            cancel = threading.Event()
            entered = threading.Event()
            errors = []
            def transfer():
                try:
                    self.get(transport, cancelled=cancel.is_set)
                except releases.ReleaseError as error:
                    errors.append(error.code)
            thread = threading.Thread(target=transfer)
            thread.start()
            try:
                end = time.monotonic() + 5
                while not list(self.root.glob("updates/network-*/entered")):
                    if time.monotonic() >= end:
                        self.fail("The isolated worker did not enter")
                    entered.wait(0.01)
                child = transport.process
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
                kernel.OpenProcess.restype = ctypes.c_void_p
                handle = kernel.OpenProcess(0x100000, False, child.pid)
                self.assertTrue(handle)
                cancel.set()
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(child._kernel.WaitForSingleObject(handle, 0), 0)
                child._kernel.CloseHandle(handle)
                self.assertEqual(errors, ["update.cancelled"])
                self.assertIsNone(transport.process)
            finally:
                cancel.set()
                thread.join(2)

    def test_stop_prevents_new_network_admission(self):
        transport = self.transport("hold")
        transport.stop()
        with self.assertRaises(releases.ReleaseError) as caught:
            self.get(transport)
        self.assertEqual(caught.exception.code, "update.stopping")

    def test_unqualified_platform_has_no_synchronous_fallback(self):
        transport = self.transport("hold")
        with mock.patch.object(update_network.os, "name", "posix"):
            with self.assertRaises(releases.ReleaseError):
                self.get(transport)
        self.assertIsNone(transport.process)

    def test_failed_creation_leaves_no_child_or_reusable_untrusted_result(self):
        transport = update_network.ProcessTransport(self.root, command=[str(self.root / "absent.exe")])
        with self.assertRaises(releases.ReleaseError):
            self.get(transport)
        self.assertIsNone(transport.process)
        self.assertEqual(list((self.root / "updates").iterdir()), [])

    def test_parent_death_before_creation_after_creation_and_with_active_nested_child_leaves_no_orphan(self):
        from pecunia.update_process_windows import WorkerProcess
        for phase in ("before", "created", "active"):
            with self.subTest(phase=phase):
                folder = self.root / phase
                folder.mkdir()
                releases._write_new(folder / "request.json", b"{}")
                outer = WorkerProcess([getattr(sys, "_base_executable", sys.executable), "-I", "-B", str(FIXTURE.with_name("network_parent_fixture.py")),
                                       phase], folder, update_network.worker_environment())
                try:
                    self.assertTrue(outer.wait(5))
                    self.assertEqual(outer.exit_code(), 23)
                    result = json.loads((folder / "parent-result.json").read_text())
                    if result["pid"] is not None:
                        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                        kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
                        kernel.OpenProcess.restype = ctypes.c_void_p
                        handle = kernel.OpenProcess(0x100000, False, result["pid"])
                        if handle:
                            try:
                                self.assertEqual(outer._kernel.WaitForSingleObject(handle, 2000), 0)
                            finally:
                                outer._kernel.CloseHandle(handle)
                        else:
                            self.assertEqual(ctypes.get_last_error(), 87)
                finally:
                    outer.close()

    def test_scratch_write_failure_does_not_start_a_worker(self):
        transport = self.transport("hold")
        with mock.patch.object(releases, "_write_new", side_effect=OSError("synthetic disk failure")):
            with self.assertRaises(releases.ReleaseError):
                self.get(transport)
        self.assertIsNone(transport.process)
        self.assertEqual(list((self.root / "updates").iterdir()), [])

    def test_hard_link_payload_is_refused_without_changing_the_other_file(self):
        sentinel = self.root / "sentinel"
        sentinel.write_bytes(b"outside scratch, synthetic")
        with self.assertRaises(releases.ReleaseError):
            self.get(self.transport("hard-link"))
        self.assertEqual(sentinel.read_bytes(), b"outside scratch, synthetic")

    def test_stop_never_reports_idle_while_a_new_worker_is_being_registered(self):
        from pecunia import update_process_windows
        real_process = update_process_windows.WorkerProcess
        transport = self.transport("hold")
        available, created, finish_creation = threading.Event(), threading.Event(), threading.Event()
        mutex = threading.Lock()
        class Admission:
            def acquire(self, blocking):
                return mutex.acquire(blocking=blocking)
            def release(self):
                mutex.release()
                if not available.is_set():
                    available.set()
                    if not created.wait(5):
                        raise RuntimeError("New job did not enter the registration boundary")
        transport._slot = Admission()
        calls = []
        class Completed:
            def wait(self, seconds): return True
            def exit_code(self): return 0
            def close(self): return None
        def start(arguments, folder, environment):
            calls.append(True)
            if len(calls) == 1:
                request = json.loads((folder / "request.json").read_text())
                releases._write_new(folder / "payload.raw", b"synthetic")
                releases._write_new(folder / "result.json", json.dumps({"job": request["job"], "error": None}).encode())
                return Completed()
            process = real_process(arguments, folder, environment)
            created.set()
            if not finish_creation.wait(5):
                process.close()
                raise RuntimeError("Registration gate not released")
            return process
        outcomes = []
        def transfer():
            try:
                self.get(transport)
            except releases.ReleaseError as error:
                outcomes.append(error.code)
        with mock.patch.object(update_process_windows, "WorkerProcess", side_effect=start):
            first = threading.Thread(target=transfer)
            second = threading.Thread(target=transfer)
            first.start()
            try:
                self.assertTrue(available.wait(5))
                second.start()
                self.assertTrue(created.wait(5))
                first.join(5)
                self.assertFalse(first.is_alive())
                with self.assertRaises(releases.ReleaseError):
                    transport.stop()
            finally:
                finish_creation.set()
                first.join(5)
                if second.ident is not None:
                    second.join(5)
        self.assertFalse(second.is_alive())
        self.assertIsNone(transport.process)
        self.assertEqual(outcomes, ["update.cancelled"])

    def test_job_assignment_failure_prevents_child_execution(self):
        from pecunia import update_process_windows as native
        original_kernel = native.kernel
        class InvalidJobKernel:
            def __init__(self):
                self.actual = original_kernel()
                self.invalid = (ctypes.c_void_p * 1)(None)
            def __getattr__(self, name):
                return getattr(self.actual, name)
            def UpdateProcThreadAttribute(self, attributes, flags, kind, value, size, previous, returned):
                if kind == 0x2000D:
                    value = self.invalid
                return self.actual.UpdateProcThreadAttribute(attributes, flags, kind, value, size, previous, returned)
        transport = self.transport("hold")
        with mock.patch.object(native, "kernel", InvalidJobKernel):
            with self.assertRaises(releases.ReleaseError):
                self.get(transport)
        self.assertIsNone(transport.process)
        self.assertEqual(list((self.root / "updates").iterdir()), [])

    def test_connect_and_native_tls_stalls_are_collected_by_the_parent_deadline(self):
        import socket
        with self.subTest(stage="connect"):
            with self.assertRaises(releases.ReleaseError) as caught:
                self.get(self.transport("connect"), deadline=time.monotonic() + 0.5)
            self.assertEqual(caught.exception.code, "update.timeout")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(2)
            entered, closed = threading.Event(), threading.Event()
            def hold_handshake():
                peer, _ = listener.accept()
                with peer:
                    if peer.recv(4096):
                        entered.set()
                        try:
                            end = peer.recv(1)
                        except ConnectionResetError:
                            # Windows may reset TLS when its contained process is terminated; the peer is closed.
                            closed.set()
                        else:
                            if end == b"":
                                closed.set()
            server = threading.Thread(target=hold_handshake)
            server.start()
            try:
                transport = self.transport("tls", listener.getsockname()[1])
                with self.assertRaises(releases.ReleaseError) as caught:
                    self.get(transport, deadline=time.monotonic() + 0.5)
                self.assertEqual(caught.exception.code, "update.timeout")
                self.assertTrue(entered.is_set())
                self.assertTrue(closed.wait(2))
                self.assertIsNone(transport.process)
            finally:
                server.join(2)
            self.assertFalse(server.is_alive())
