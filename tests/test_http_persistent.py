"""HTTP/1.1 persistent connections on the real loopback server.

Policy under test (pecunia.api.RequestHandler): a connection stays open only after a successful (2xx) admitted GET
from an HTTP/1.1 client, without a request body and without a "close" connection option. Every POST, refusal,
error, download, HTTP/1.0 request or stopping server answers with "Connection: close" and the server closes.

The tests talk to the real bound server through raw sockets, so a connection can never be reopened behind the
test's back; the server also counts the connections it accepts. Synchronization uses events set by the server's
own methods, never sleeps.
"""
from __future__ import annotations

import contextlib
import io
import json
import socket
import struct
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from pecunia import api
from tests import test_app, test_http_access, test_http_files

LOCALE = "/locales/it-IT.json"
SVG = sorted(path for path in api.STATIC_FILES if path.endswith(".svg"))[0]
WAIT = 10


def request(method, path, port, headers=(), body=b"", version="HTTP/1.1", host=True):
    lines = [f"{method} {path} {version}"] + ([f"Host: 127.0.0.1:{port}"] if host else []) + list(headers)
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


def read_responses(sock, methods):
    """Read one response per request method, delimited as HTTP/1.1 requires (RFC 9112 §6.3).

    HEAD, 1xx, 204 and 304 responses never have content; every other response here must carry exactly one
    decimal Content-Length. Returns the responses and the bytes read beyond them (they must be none).
    """
    data, responses = b"", []
    while len(responses) < len(methods):
        end = data.find(b"\r\n\r\n")
        if end < 0:
            piece = sock.recv(65536)
            if not piece:
                break
            data += piece
            continue
        head = data[:end].decode("latin-1").split("\r\n")
        version, status = head[0].split(" ", 2)[:2]
        headers = {}
        for line in head[1:]:
            name, separator, value = line.partition(":")
            assert separator and name == name.strip(), line
            headers.setdefault(name.lower(), []).append(value.strip())
        status = int(status)
        if methods[len(responses)] == "HEAD" or status in (204, 304) or 100 <= status < 200:
            length = 0
        else:
            values = headers.get("content-length", [])
            assert len(values) == 1 and values[0].isdecimal(), headers
            length = int(values[0])
        while len(data) < end + 4 + length:
            piece = sock.recv(65536)
            assert piece, "the connection closed inside a response"
            data += piece
        responses.append((version, status, headers, data[end + 4:end + 4 + length]))
        data = data[end + 4 + length:]
    return responses, data


def closed_by_server(sock):
    """True when the server has closed: end of stream, or a reset of a connection with unread request bytes."""
    try:
        return sock.recv(65536) == b""
    except ConnectionResetError:
        return True


def handler_threads():
    return [thread for thread in threading.enumerate() if "process_request_thread" in thread.name]


class PersistentConnectionTests(unittest.TestCase):
    # The real server, manager and synthetic profiles of tests/test_http_access.py, without their test cases.
    setUp = test_http_access.HttpAccessTests.setUp
    finish = test_http_access.HttpAccessTests.finish
    call = test_http_access.HttpAccessTests.call
    parsed = test_http_access.HttpAccessTests.parsed
    create = test_http_access.HttpAccessTests.create
    fingerprint = test_http_access.HttpAccessTests.fingerprint

    def count_accepted_connections(self):
        accepted = []
        original = self.server.process_request
        def counting(request_socket, client_address):
            accepted.append(client_address)
            return original(request_socket, client_address)
        self.server.process_request = counting
        return accepted

    def connect(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=WAIT)
        self.addCleanup(sock.close)
        return sock

    def exchange(self, sock, *requests):
        """Send requests (method, path, headers[, body]) on `sock` and read exactly one response for each."""
        data = b"".join(request(r[0], r[1], self.port, r[2] if len(r) > 2 else (), r[3] if len(r) > 3 else b"")
                        for r in requests)
        sock.sendall(data)
        responses, rest = read_responses(sock, [r[0] for r in requests])
        self.assertEqual(len(responses), len(requests), "one response per request")
        self.assertEqual(rest, b"", "no bytes beyond the responses")
        return responses

    def token_header(self, value=None):
        return f"X-Pecunia-Token: {self.token if value is None else value}"

    def assert_persistent(self, response):
        self.assertEqual(response[0], "HTTP/1.1")
        self.assertNotIn("connection", response[2])

    def assert_closes(self, sock, response):
        self.assertEqual(response[2].get("connection"), ["close"])
        self.assertTrue(closed_by_server(sock))

    def join_handler_threads(self):
        for thread in handler_threads():
            thread.join(WAIT)
        self.assertEqual(handler_threads(), [], "no handler thread outlives its connection")

    def smuggled_create(self):
        # A complete, valid profile creation: if the server ever parsed it as a request, a profile would appear.
        body = json.dumps({"name": "Smuggled", "password": None, "currency_code": "EUR"}).encode()
        return request("POST", "/api/public/profiles/create", self.port, [
            f"Origin: http://127.0.0.1:{self.port}", self.token_header(), "Content-Type: application/json",
            f"Content-Length: {len(body)}"], body)

    def test_successful_gets_share_one_connection_with_exact_lengths_and_a_bodiless_204(self):
        access = self.create()
        session = f"X-Pecunia-Session: {access['session']['session_id']}"
        accepted = self.count_accepted_connections()
        sock = self.connect()
        sequence = [("GET", "/", ()), ("GET", "/css/foundation.css", ()), ("GET", SVG, ()), ("GET", LOCALE, ()),
                    ("GET", "/api/public/bootstrap", (self.token_header(),)),
                    ("GET", "/api/state?year=2026", (self.token_header(), session)),
                    ("GET", "/api/public/avatar?profile_id=" + access["profile_id"], (self.token_header(),)),
                    ("GET", "/api/state?year=2026", (self.token_header(), session))]
        for method, path, headers in sequence:
            with self.subTest(path=path.partition("?")[0]):
                response = self.exchange(sock, (method, path, headers))[0]
                self.assert_persistent(response)
                if path.startswith("/api/public/avatar"):
                    self.assertEqual(response[1], 204)
                    self.assertNotIn("content-length", response[2], "a 204 has no Content-Length (RFC 9110 §8.6)")
                    self.assertEqual(response[3], b"")
                else:
                    self.assertEqual(response[1], 200)
                    self.assertEqual(int(response[2]["content-length"][0]), len(response[3]))
                if path == LOCALE:
                    self.assertGreater(len(response[3]), len(response[3].decode("utf-8")), "multi-byte UTF-8 framed in bytes")
                if path.startswith("/api/state"):
                    self.assertEqual(json.loads(response[3])["state"]["profile"]["id"], access["profile_id"])
        self.assertEqual(len(accepted), 1, "eight requests, one accepted TCP connection")

    def test_pipelined_and_partial_requests_are_answered_in_order(self):
        accepted = self.count_accepted_connections()
        started = threading.Event()
        original = api.RequestHandler._next_request_started
        def observed(handler):
            result = original(handler)
            if result:
                started.set()
            return result
        with patch.object(api.RequestHandler, "_next_request_started", observed):
            sock = self.connect()
            responses = self.exchange(sock, ("GET", "/", ()), ("GET", LOCALE, ()), ("GET", SVG, ()))
            self.assertEqual([r[1] for r in responses], [200, 200, 200])
            self.assertEqual([r[2]["content-type"][0].split(";")[0] for r in responses],
                             ["text/html", "application/json", "image/svg+xml"])
            # A request whose first bytes arrive alone: the server has seen it start before the rest is sent.
            started.clear()  # set for the pipelined requests, before their responses were written
            whole = request("GET", LOCALE, self.port)
            sock.sendall(whole[:7])
            self.assertTrue(started.wait(WAIT))
            sock.sendall(whole[7:])
            response = read_responses(sock, ["GET"])[0][0]
        self.assertEqual(response[1], 200)
        self.assert_persistent(response)
        self.assertEqual(len(accepted), 1)

    def test_close_requests_http10_and_every_refusal_close_after_one_response(self):
        cases = [
            ("Connection: close", "GET", "/", ["Connection: close"], 200),
            ("Connection: CLOSE", "GET", "/", ["Connection: CLOSE"], 200),
            ("close in a list", "GET", "/", ["Connection: foo, close"], 200),
            ("close in a second field", "GET", "/", ["Connection: keep-alive", "Connection: Close"], 200),
            ("unknown route", "GET", "/missing", [], 404),
            ("HEAD", "HEAD", "/", [], 405),
            ("OPTIONS", "OPTIONS", "/", [], 405),
            ("PUT", "PUT", "/", [], 405),
            ("foreign Host", "GET", "/", None, 403),
            ("foreign Origin", "GET", "/", ["Origin: http://evil.example"], 403),
            ("missing token", "GET", "/api/public/bootstrap", [], 403),
        ]
        for name, method, path, headers, status in cases:
            for reused in (False, True):
                with self.subTest(name, reused=reused):
                    sock = self.connect()
                    if reused:
                        self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
                    if headers is None:
                        sock.sendall(request(method, path, self.port, ["Host: evil.example"], host=False))
                        response = read_responses(sock, [method])[0][0]
                    else:
                        response = self.exchange(sock, (method, path, headers))[0]
                    self.assertEqual(response[1], status)
                    self.assert_closes(sock, response)
        for name, data in (("HTTP/1.0", request("GET", "/", self.port, version="HTTP/1.0")),
                           ("HTTP/1.0 keep-alive", request("GET", "/", self.port, ["Connection: keep-alive"], version="HTTP/1.0"))):
            with self.subTest(name):
                sock = self.connect()
                sock.sendall(data)
                response = read_responses(sock, ["GET"])[0][0]
                self.assertEqual((response[0], response[1]), ("HTTP/1.1", 200))
                self.assert_closes(sock, response)
        with self.subTest("keep-alive option of an HTTP/1.1 client"):
            sock = self.connect()
            self.assert_persistent(self.exchange(sock, ("GET", "/", ["Connection: keep-alive"]))[0])

    def test_parser_errors_close_even_after_a_persistent_get(self):
        cases = [("malformed request line", b"NOT A REQUEST\r\n\r\n", 400),
                 ("HTTP/2.0", b"GET / HTTP/2.0\r\n\r\n", 505),
                 ("too many headers", b"GET / HTTP/1.1\r\n" + b"".join(b"X-%d: 1\r\n" % i for i in range(101)) + b"\r\n", 431),
                 ("request line too long", b"GET /" + b"x" * 70000 + b" HTTP/1.1\r\n\r\n", 414)]
        for name, data, status in cases:
            with self.subTest(name):
                sock = self.connect()
                self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
                with contextlib.suppress(ConnectionResetError):  # 414: the server may close before reading it all
                    sock.sendall(data)
                    response = read_responses(sock, ["GET"])[0][0]
                    self.assertEqual(response[1], status)
                    self.assertEqual(json.loads(response[3])["error"]["code"], "request.invalid")
                    self.assert_closes(sock, response)

    def test_refused_requests_leave_no_bytes_to_parse_as_a_next_request(self):
        self.create("Existing")
        before = self.fingerprint()
        smuggled = self.smuggled_create()
        chunk = b"%x\r\n" % len(smuggled) + smuggled + b"\r\n0\r\n\r\n"
        origin = f"Origin: http://127.0.0.1:{self.port}"
        cases = {
            "POST refused before its body": ("POST", "/api/presence", ["Origin: http://evil.example",
                "Content-Type: application/json", f"Content-Length: {len(smuggled)}"], smuggled, 403),
            "POST with an invalid Content-Length": ("POST", "/api/presence", [origin, self.token_header(),
                "Content-Type: application/json", "Content-Length: +2"], b"{}" + smuggled, 400),
            "POST with a negative Content-Length": ("POST", "/api/presence", [origin, self.token_header(),
                "Content-Type: application/json", "Content-Length: -2"], b"{}" + smuggled, 400),
            "POST with two Content-Length": ("POST", "/api/presence", [origin, self.token_header(),
                "Content-Type: application/json", "Content-Length: 2", "Content-Length: 2"], b"{}" + smuggled, 400),
            "GET with a body": ("GET", "/", [f"Content-Length: {len(smuggled)}"], smuggled, 400),
            "GET chunked": ("GET", "/", ["Transfer-Encoding: chunked"], chunk, 400),
            "Transfer-Encoding with Content-Length": ("GET", "/", ["Content-Length: 0",
                "Transfer-Encoding: chunked"], chunk, 400),
            "duplicate Content-Length on a GET": ("GET", "/", ["Content-Length: 0",
                f"Content-Length: {len(smuggled)}"], smuggled, 400),
            "Expect 100-continue": ("POST", "/api/presence", [origin, self.token_header(), "Expect: 100-continue",
                "Content-Type: application/json", f"Content-Length: {len(smuggled)}"], smuggled, 400),
        }
        for name, (method, path, headers, body, status) in cases.items():
            for reused in (False, True):
                with self.subTest(name, reused=reused):
                    sock = self.connect()
                    if reused:
                        self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
                    sock.sendall(request(method, path, self.port, headers, body))
                    responses, _ = read_responses(sock, [method, "POST"])
                    self.assertEqual([r[1] for r in responses], [status], "one response, nothing else answered")
                    self.assertEqual(responses[0][2].get("connection"), ["close"])
        self.join_handler_threads()
        self.assertEqual(self.fingerprint(), before, "no smuggled profile creation")
        status, _, data = self.parsed("/api/public/bootstrap", method="GET")
        self.assertEqual([p["name"] for p in data["profiles"]], ["Existing"])

    def test_errors_after_admission_and_interrupted_responses_close(self):
        first = self.create("First")
        stale = f"X-Pecunia-Session: {first['session']['session_id']}"
        self.create("Second")  # opening another profile makes the first session stale
        cases = [("stale session", "/api/state?year=2026", [self.token_header(), stale], 409),
                 ("invalid state query", "/api/state?year=x", [self.token_header(), stale], 400),
                 ("invalid avatar query", "/api/public/avatar?profile_id=x", [self.token_header()], 400)]
        for name, path, headers, status in cases:
            with self.subTest(name):
                sock = self.connect()
                self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
                response = self.exchange(sock, ("GET", path, headers))[0]
                self.assertEqual(response[1], status)
                self.assert_closes(sock, response)
        with self.subTest("engine error"), patch.object(self.manager, "read_state", side_effect=RuntimeError("synthetic")):
            sock = self.connect()
            response = self.exchange(sock, ("GET", "/api/state?year=2026", [self.token_header(), stale]))[0]
            self.assertEqual(response[1], 500)
            self.assert_closes(sock, response)
        with self.subTest("response interrupted while sending"):
            sock = self.connect()
            self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
            original = api.RequestHandler.end_headers
            def failing(handler):
                raise ConnectionAbortedError("synthetic send failure")
            with patch.object(api.RequestHandler, "end_headers", failing):
                sock.sendall(request("GET", "/", self.port))
                self.assertTrue(closed_by_server(sock), "no partial response, and the connection is not reused")
            self.assertIs(api.RequestHandler.end_headers, original)

    def test_every_request_on_a_reused_connection_is_authorized_again(self):
        first = self.create("First")
        first_session = f"X-Pecunia-Session: {first['session']['session_id']}"
        state = "/api/state?year=2026"
        sock = self.connect()
        response = self.exchange(sock, ("GET", state, [self.token_header(), first_session]))[0]
        self.assertEqual(json.loads(response[3])["state"]["profile"]["id"], first["profile_id"])
        # A profile change made elsewhere: the same socket gets the new profile only with the new session,
        # and the old session is refused (and closes) on it.
        second = self.create("Second")
        second_session = f"X-Pecunia-Session: {second['session']['session_id']}"
        response = self.exchange(sock, ("GET", state, [self.token_header(), second_session]))[0]
        self.assert_persistent(response)
        self.assertEqual(json.loads(response[3])["state"]["profile"]["id"], second["profile_id"])
        response = self.exchange(sock, ("GET", state, [self.token_header(), first_session]))[0]
        self.assertEqual((response[1], json.loads(response[3])["error"]["code"]), (409, "session.stale"))
        self.assert_closes(sock, response)
        refusals = [("wrong token", [self.token_header("0" * 64), second_session], 403),
                    ("missing session", [self.token_header()], 409),
                    ("foreign Origin", [self.token_header(), second_session, "Origin: http://evil.example"], 403)]
        for name, headers, status in refusals:
            with self.subTest(name):
                sock = self.connect()
                self.assert_persistent(self.exchange(sock, ("GET", state, [self.token_header(), second_session]))[0])
                response = self.exchange(sock, ("GET", state, headers))[0]
                self.assertEqual(response[1], status)
                self.assert_closes(sock, response)
        with self.subTest("POST on a reused connection is admitted from scratch and closes"):
            sock = self.connect()
            self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
            origin = f"Origin: http://127.0.0.1:{self.port}"
            response = self.exchange(sock, ("POST", "/api/presence", [origin, "Content-Type: application/json",
                                                                      "Content-Length: 2"], b"{}"))[0]
            self.assertEqual(response[1], 403, "no token: the earlier GET grants nothing")
            self.assert_closes(sock, response)
            sock = self.connect()
            self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
            response = self.exchange(sock, ("POST", "/api/session/close", [origin, self.token_header(), second_session,
                "Content-Type: application/json", "Content-Length: 2"], b"{}"))[0]
            self.assertEqual(response[1], 200)
            self.assert_closes(sock, response)
        with self.subTest("logged-out session and revoked instance token"):
            sock = self.connect()
            self.assert_persistent(self.exchange(sock, ("GET", "/api/public/bootstrap", [self.token_header()]))[0])
            response = self.exchange(sock, ("GET", state, [self.token_header(), second_session]))[0]
            self.assertEqual(response[1], 409)
            self.assert_closes(sock, response)
            sock = self.connect()
            self.assert_persistent(self.exchange(sock, ("GET", "/api/public/bootstrap", [self.token_header()]))[0])
            self.context.revoke()
            response = self.exchange(sock, ("GET", "/api/public/bootstrap", [self.token_header()]))[0]
            self.assertEqual((response[1], json.loads(response[3])["error"]["code"]), (403, "auth.token"))
            self.assert_closes(sock, response)

    def test_idle_connection_closes_after_the_timeout_without_busy_waiting(self):
        calls = []
        real_select = api.select.select
        def counting_select(*arguments):
            calls.append(arguments[3])
            return real_select(*arguments)
        with patch.object(api.RequestHandler, "timeout", 1), patch.object(api, "select", types.SimpleNamespace(select=counting_select)):
            sock = self.connect()
            self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
            started = time.monotonic()
            self.assertTrue(closed_by_server(sock))
            idle = time.monotonic() - started
            self.join_handler_threads()
        self.assertGreater(idle, 0.8)
        self.assertLess(idle, 1 + api.IDLE_CHECK_SECONDS + 1)
        self.assertLessEqual(len(calls), 3, "the idle wait sleeps in select, at most one second at a time")
        self.assertTrue(all(0 < timeout <= api.IDLE_CHECK_SECONDS for timeout in calls))

    def test_client_end_of_stream_and_reset_of_an_idle_connection_are_quiet(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            sock = self.connect()
            self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
            sock.shutdown(socket.SHUT_WR)  # end of stream from the client
            self.assertTrue(closed_by_server(sock))
            sock = self.connect()
            self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH" if sys.platform == "win32" else "ii", 1, 0))
            sock.close()  # linger 0: the client resets the idle connection
            self.join_handler_threads()
        self.assertEqual(stderr.getvalue(), "")

    def test_stop_closes_idle_connections_and_finishes_a_started_request(self):
        started = threading.Event()
        original = api.RequestHandler._next_request_started
        def observed(handler):
            result = original(handler)
            if result:
                started.set()
            return result
        with patch.object(api.RequestHandler, "_next_request_started", observed):
            idle, busy = self.connect(), self.connect()
            self.assert_persistent(self.exchange(idle, ("GET", "/", ()))[0])
            self.assert_persistent(self.exchange(busy, ("GET", "/", ()))[0])
            whole = request("GET", "/", self.port)
            busy.sendall(whole[:16])  # the next request has begun on this connection
            self.assertTrue(started.wait(WAIT))
            began = time.monotonic()
            self.stop.set()
            self.assertTrue(closed_by_server(idle), "the idle connection is closed by the stop")
            idle_closed = time.monotonic() - began
            busy.sendall(whole[16:])
            response = read_responses(busy, ["GET"])[0][0]
        self.assertEqual(response[1], 200, "a started request is served, not cut")
        self.assert_closes(busy, response)
        self.thread.join(WAIT)
        self.assertFalse(self.thread.is_alive())
        self.assertLess(idle_closed, api.IDLE_CHECK_SECONDS + 1)
        self.join_handler_threads()

    def test_stop_with_a_next_request_already_buffered_never_enters_the_engine(self):
        access = self.create()
        session = f"X-Pecunia-Session: {access['session']['session_id']}"
        original = api.RequestHandler._next_request_started
        def stop_first(handler):
            self.stop.set()  # the stop arrives while the next request already waits in the buffer
            return original(handler)
        with patch.object(api.RequestHandler, "_next_request_started", stop_first), \
                patch.object(self.manager, "read_state", wraps=self.manager.read_state) as read_state:
            sock = self.connect()
            responses = self.exchange(sock, ("GET", "/", ()), ("GET", "/api/state?year=2026", [self.token_header(), session]))
        self.assertEqual([r[1] for r in responses], [200, 503])
        self.assertEqual(json.loads(responses[1][3])["error"]["code"], "instance.stopping")
        self.assert_closes(sock, responses[1])
        self.assertEqual(read_state.call_count, 0, "refused before the engine")

    def test_stop_during_the_idle_wait_with_a_request_arriving_never_enters_the_engine(self):
        access = self.create()
        session = f"X-Pecunia-Session: {access['session']['session_id']}"
        waiting = threading.Event()
        real_select = api.select.select
        def stop_then_select(*arguments):
            self.stop.set()  # the stop and the next request reach an idle connection together
            waiting.set()
            return real_select(*arguments)
        sock = self.connect()
        self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
        with patch.object(api, "select", types.SimpleNamespace(select=stop_then_select)), \
                patch.object(self.manager, "read_state", wraps=self.manager.read_state) as read_state:
            self.assertTrue(waiting.wait(WAIT))
            with contextlib.suppress(OSError):  # the server may already have closed: that is a valid outcome
                sock.sendall(request("GET", "/api/state?year=2026", self.port, [self.token_header(), session]))
            responses, _ = read_responses(sock, ["GET"])
            self.thread.join(WAIT)
        self.assertEqual(read_state.call_count, 0, "refused before the engine")
        self.assertIn([(r[1], json.loads(r[3])["error"]["code"]) for r in responses],
                      ([], [(503, "instance.stopping")]))

    def test_stop_while_idle_closes_before_any_later_request_is_read(self):
        self.create()
        sock = self.connect()
        self.assert_persistent(self.exchange(sock, ("GET", "/", ()))[0])
        with patch.object(self.manager, "public_bootstrap", wraps=self.manager.public_bootstrap) as bootstrap:
            self.stop.set()
            self.assertTrue(closed_by_server(sock))
            with contextlib.suppress(OSError):
                sock.sendall(request("GET", "/api/public/bootstrap", self.port, [self.token_header()]))
            self.thread.join(WAIT)
        self.assertEqual(bootstrap.call_count, 0)


class PersistentConnectionDownloadAndWriteTests(unittest.TestCase):
    """Downloads and financial writes on a connection that served a GET first (fixtures of the accounting and file HTTP
    tests)."""
    for _name in ("setUp", "finish", "call", "raw", "raw_headers", "parsed", "open", "state", "seed", "execute",
                  "revision", "tables", "post", "success", "create", "configuration"):
        locals()[_name] = getattr(test_http_files.FileHttpTests, _name)
    del _name

    def reused_socket(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=WAIT)
        self.addCleanup(sock.close)
        sock.sendall(request("GET", "/api/state?year=2026", self.port, [f"X-Pecunia-Token: {self.token}",
                                                                          f"X-Pecunia-Session: {self.sid}"]))
        response = read_responses(sock, ["GET"])[0][0]
        self.assertEqual((response[1], response[2].get("connection")), (200, None))
        return sock

    def post_on(self, sock, path, body):
        raw = json.dumps(body).encode()
        sock.sendall(request("POST", path, self.port, [f"Origin: http://127.0.0.1:{self.port}",
            f"X-Pecunia-Token: {self.token}", f"X-Pecunia-Session: {self.sid}", "Content-Type: application/json",
            f"Content-Length: {len(raw)}"], raw))
        responses, rest = read_responses(sock, ["POST"])
        self.assertEqual(rest, b"")
        self.assertEqual(responses[0][2].get("connection"), ["close"])
        self.assertTrue(closed_by_server(sock))
        return responses[0]

    def test_download_after_a_get_is_complete_and_closes(self):
        self.seed()
        sock = self.reused_socket()
        response = self.post_on(sock, "/api/models/export", {"models": [self.configuration()]})
        self.assertEqual(response[1], 200)
        self.assertTrue(response[2]["content-disposition"][0].startswith("attachment;"))
        self.assertEqual(int(response[2]["content-length"][0]), len(response[3]))
        self.assertEqual(set(json.loads(response[3])), {"format", "format_version", "templates"})

    def test_financial_write_after_a_get_runs_once_and_a_repeated_body_is_refused(self):
        self.seed()
        before, revision = self.tables(), self.revision()
        body = {"expected_revision": revision, "product_id": self.ids["A"], "kind": "income", "amount_minor": 12345,
                "date": "2026-11-03", "description": "Synthetic once"}
        response = self.post_on(self.reused_socket(), "/api/transactions/save", body)
        self.assertEqual(response[1], 200, response[3])
        after = self.tables()
        self.assertEqual(self.revision(), revision + 1)
        self.assertNotEqual(after, before)
        # The same request sent again, deliberately (as a client retransmission would): refused by the expected
        # revision, nothing written.
        response = self.post_on(self.reused_socket(), "/api/transactions/save", body)
        self.assertEqual((response[1], json.loads(response[3])["error"]["code"]), (409, "data.conflict"))
        self.assertEqual(self.tables(), after)
        self.assertEqual(self.revision(), revision + 1)


class PersistentConnectionLifecycleTests(unittest.TestCase):
    def test_idle_connection_never_holds_the_instance_lock_after_stop(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary) / "private"
            with test_app.RunInThread(data_dir) as running:
                sock = socket.create_connection(("127.0.0.1", running.port), timeout=WAIT)
                self.addCleanup(sock.close)
                sock.sendall(request("GET", "/", running.port))
                response = read_responses(sock, ["GET"])[0][0]
                self.assertEqual((response[1], response[2].get("connection")), (200, None))
                began = time.monotonic()
                running.stop_requested.set()
                running.thread.join(WAIT * 3)
                stopped = time.monotonic() - began
                self.assertFalse(running.thread.is_alive())
                self.assertIsNone(running.error)
                self.assertTrue(closed_by_server(sock))
            self.assertLess(stopped, api.RequestHandler.timeout / 2, "not held until the idle timeout")
            self.assertEqual(test_app.lock_state(data_dir), "free")
            self.assertFalse((data_dir / "instance.json").exists())
        for thread in handler_threads():
            thread.join(WAIT)
        self.assertEqual(handler_threads(), [])


if __name__ == "__main__":
    unittest.main()
