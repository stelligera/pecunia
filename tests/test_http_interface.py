"""The single operational interface on the real loopback server.

Policy under test (pecunia.api: ApiContext.claim_interface, Handler._hold_interface): one browser page at a time
holds the interface, through a claim request whose answer stays open. While it is held, every authorised request
other than the claim, the bootstrap and the launch code must carry the holder's identifier. Closing or resetting the
held connection, or stopping Pecunia, ends the hold at once: no timer or heartbeat decides it.

Synchronization uses the server's own state and barriers, never sleeps; waits are bounded only to fail cleanly.
"""
from __future__ import annotations

import json
import socket
import struct
import threading
import time
import unittest

from pecunia import api
from pecunia.storage import StorageError
from tests import test_http_access

WAIT = 10


class InterfaceTests(unittest.TestCase):
    # The real server, manager and synthetic profiles of tests/test_http_access.py, without their test cases.
    setUp = test_http_access.HttpAccessTests.setUp
    finish = test_http_access.HttpAccessTests.finish
    call = test_http_access.HttpAccessTests.call
    parsed = test_http_access.HttpAccessTests.parsed
    create = test_http_access.HttpAccessTests.create

    def claim(self):
        """Send a claim on a new raw connection; return (socket, status, headers, body read so far)."""
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=WAIT)
        self.addCleanup(sock.close)
        lines = ["POST /api/public/interface HTTP/1.1", f"Host: 127.0.0.1:{self.port}",
                 f"Origin: http://127.0.0.1:{self.port}", f"X-Pecunia-Token: {self.token}",
                 "Content-Type: application/json", "Content-Length: 2"]
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n{}").encode("latin-1"))
        data = b""
        while b"\r\n\r\n" not in data:
            piece = sock.recv(65536)
            self.assertTrue(piece, "the claim answer must start")
            data += piece
        head, _, rest = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers.setdefault(name.lower(), []).append(value.strip())
        return sock, int(lines[0].split(" ")[1]), headers, rest

    def held(self):
        sock, status, headers, rest = self.claim()
        self.assertEqual(status, 200)
        self.assertEqual(rest, b"", "the hold sends no body")
        identifier = headers["x-pecunia-interface"][0]
        self.assertTrue(api.valid_credential(identifier))
        return sock, identifier

    def refused_claim(self):
        sock, status, headers, rest = self.claim()
        while True:  # the refusal is an ordinary closed JSON answer
            piece = sock.recv(65536)
            if not piece:
                break
            rest += piece
        return status, json.loads(rest)

    def wait_released(self):
        deadline = time.monotonic() + WAIT
        while self.context._interface is not None:
            self.assertLess(time.monotonic(), deadline, "the hold must end once its connection is gone")
            time.sleep(0.01)

    def test_first_claim_holds_and_a_second_is_refused_without_disturbing_the_first(self):
        holder, identifier = self.held()
        self.assertEqual(self.refused_claim(), (409, {"error": {"code": "interface.busy", "field": None, "params": {}}}))
        status, _, _ = self.call("/api/presence", headers={"X-Pecunia-Interface": identifier})
        self.assertEqual(status, 200, "the holder keeps working after a refused claim")
        holder.setblocking(False)
        with self.assertRaises(BlockingIOError):
            holder.recv(1)  # still open: nothing was sent to the holder and its answer has not ended

    def test_requests_need_the_holders_identifier_while_the_interface_is_held(self):
        _, identifier = self.held()
        for headers in ({}, {"X-Pecunia-Interface": "0" * 64}, {"X-Pecunia-Interface": identifier[:-1]},
                        {"X-Pecunia-Interface": identifier.upper()}):
            status, _, body = self.parsed("/api/presence", headers=headers)
            self.assertEqual((status, body["error"]["code"]), (409, "interface.required"), headers)
        self.assertEqual(self.call("/api/presence", headers={"X-Pecunia-Interface": identifier})[0], 200)

    def test_profile_open_by_another_page_is_refused_while_held(self):
        # A duplicated tab copies the token and the session reference from session storage, never the identifier.
        access = self.create()
        _, identifier = self.held()
        status, _, body = self.parsed("/api/public/open", {"profile_id": access["profile_id"], "password": None})
        self.assertEqual((status, body["error"]["code"]), (409, "interface.required"))
        status, _, body = self.parsed("/api/state?year=2026", method="GET",
                                      session_id=access["session"]["session_id"])
        self.assertEqual((status, body["error"]["code"]), (409, "interface.required"))
        status, _, _ = self.parsed("/api/state?year=2026", method="GET", session_id=access["session"]["session_id"],
                                   headers={"X-Pecunia-Interface": identifier})
        self.assertEqual(status, 200, "the session itself is untouched and stays usable by the holder")

    def test_claim_bootstrap_and_launch_code_need_no_interface(self):
        self.held()
        self.assertEqual(self.call("/api/public/bootstrap", method="GET")[0], 200)
        self.assertEqual(self.call("/api/instance/launch-code", {})[0], 200)

    def test_interface_does_not_replace_the_token(self):
        _, identifier = self.held()
        status, _, body = self.parsed("/api/presence", token=False, headers={"X-Pecunia-Interface": identifier})
        self.assertEqual((status, body["error"]["code"]), (403, "auth.token"))
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=WAIT)
        self.addCleanup(sock.close)
        sock.sendall((f"POST /api/public/interface HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                      f"Origin: http://127.0.0.1:{self.port}\r\nContent-Type: application/json\r\n"
                      "Content-Length: 2\r\n\r\n{}").encode("latin-1"))
        self.assertIn(b" 403 ", sock.recv(65536).split(b"\r\n", 1)[0])

    def test_closing_the_held_connection_lets_a_new_page_claim(self):
        holder, first = self.held()
        holder.close()
        self.wait_released()
        _, second = self.held()
        self.assertNotEqual(first, second)
        self.assertEqual(self.parsed("/api/presence", headers={"X-Pecunia-Interface": first})[0], 409,
                         "an identifier ends with its hold")

    def test_claim_sees_a_closed_holder_connection_without_waiting_for_its_thread(self):
        # A reload sends the new claim right after the old page closed its connection. The claim checks that
        # connection itself, so it never depends on the holder's thread waking first. No thread holds these.
        holder, browser_side = socket.socketpair()
        other, _ = socket.socketpair()
        for item in (holder, browser_side, other, _):
            self.addCleanup(item.close)
        first = self.context.claim_interface(holder)
        with self.assertRaises(StorageError) as refused:
            self.context.claim_interface(other)
        self.assertEqual(refused.exception.code, "interface.busy")
        browser_side.close()
        second = self.context.claim_interface(other)
        self.assertNotEqual(first, second)
        self.context.release_interface(first)
        self.assertEqual(self.context._interface[0], second, "a late release of the old hold changes nothing")
        self.context.release_interface(second)

    def test_abrupt_reset_of_the_holder_releases_the_interface(self):
        holder, _ = self.held()
        # SO_LINGER 0 makes close() send a reset, as when the browser process is killed.
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        holder.close()
        self.wait_released()
        self.held()

    def test_simultaneous_claims_admit_exactly_one(self):
        count = 8
        barrier = threading.Barrier(count)
        results = []
        def contender():
            barrier.wait(WAIT)
            sock, status, headers, _ = self.claim()
            results.append((status, sock))
        threads = [threading.Thread(target=contender) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(WAIT)
        self.assertEqual(sorted(status for status, _ in results), [200] + [409] * (count - 1))

    def test_stopping_pecunia_ends_the_hold(self):
        holder, _ = self.held()
        self.stop.set()
        self.thread.join(WAIT)
        self.assertFalse(self.thread.is_alive(), "server_close must not wait on a held interface")
        holder.settimeout(WAIT)
        self.assertEqual(holder.recv(1), b"", "the held answer ends when Pecunia stops")
        self.assertIsNone(self.context._interface)

    def test_without_a_holder_requests_are_admitted_on_the_token_alone(self):
        # Clients that are not a browser page (the HTTP tests, for example) never claim the interface.
        self.assertEqual(self.call("/api/presence")[0], 200)
        status, _, body = self.parsed("/api/presence", headers={"X-Pecunia-Interface": "a" * 64})
        self.assertEqual((status, body["error"]["code"]), (409, "interface.required"),
                         "an identifier is never accepted when no page holds the interface")

    def test_claim_takes_exactly_an_empty_object(self):
        for body in (b"[]", b'{"force":true}', b"null"):
            status, _, _ = self.call("/api/public/interface", body)
            self.assertEqual(status, 400, body)
        self.assertIsNone(self.context._interface)

    def test_claim_is_refused_with_the_other_admission_checks(self):
        status, _, _ = self.call("/api/public/interface", {}, headers={"Origin": "http://localhost"})
        self.assertEqual(status, 403)
        self.assertIsNone(self.context._interface)


if __name__ == "__main__":
    unittest.main()
