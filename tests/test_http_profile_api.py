"""Real loopback HTTP for the application state, the profile operations and the personal settings.

Synthetic data only, in private temporary folders. Native SQLite/SQLCipher and the real SessionManager are used;
the few injections (named "injection" below) stand only for boundaries that cannot be produced natively on demand.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unicodedata
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sqlcipher3

from pecunia import backup, api, profiles, reports, session, settings, storage
from pecunia.storage import StorageError
from tests.test_avatar import png
from tests import test_http_access  # module import: its TestCase must not be collected here
from tests.test_profile_protection import oracle_profile

WAIT = 30
PASSWORD = "SyntheticHttp-80!"
NEW_PASSWORD = "SyntheticHttp-81!"
ACCESS_ROUTES = {("GET", "/api/public/bootstrap"), ("POST", "/api/public/handshake"),
              ("POST", "/api/instance/launch-code"), ("POST", "/api/public/profiles/create"),
              ("POST", "/api/public/open"), ("POST", "/api/session/activity"), ("POST", "/api/session/close"),
              ("POST", "/api/presence"), ("POST", "/api/app/exit"), ("POST", "/api/public/interface")}
PROFILE_ROUTES = {("GET", "/api/state"), ("POST", "/api/public/preferences"), ("POST", "/api/public/profiles/forget"),
              ("POST", "/api/profile/maintenance"),
              ("POST", "/api/profile/rename"), ("POST", "/api/profile/protect"), ("POST", "/api/profile/password"),
              ("POST", "/api/profile/lock-minutes"), ("POST", "/api/profile/delete"),
              ("POST", "/api/backups/settings"), ("POST", "/api/backups/auto/run")}
ACCOUNTING_ROUTES = {("POST", "/api/settings/preview"), ("POST", "/api/settings/save"),
    ("POST", "/api/settings/opening-balance/calculate"),
    ("POST", "/api/transactions/save"), ("POST", "/api/transactions/delete/preview"),
    ("POST", "/api/transactions/delete/confirm"), ("POST", "/api/transfers/save"),
    ("POST", "/api/transfers/link"), ("POST", "/api/transfers/unlink"),
    ("POST", "/api/plans/save"), ("POST", "/api/plans/delete"), ("POST", "/api/plans/confirm"),
    ("POST", "/api/plans/match"), ("POST", "/api/plans/unmatch"), ("GET", "/api/plans/candidates"),
    ("GET", "/api/imports"), ("POST", "/api/imports/delete/preview"), ("POST", "/api/imports/delete/confirm")}
SESSION_ROUTES = {path for _, path in PROFILE_ROUTES} - {"/api/public/preferences", "/api/public/profiles/forget"}
FILE_ROUTES = {("POST", "/api/files"), ("POST", "/api/import/inspect"), ("POST", "/api/import/preview"),
    ("POST", "/api/import/commit"), ("POST", "/api/models/validate"), ("POST", "/api/models/test"),
    ("POST", "/api/models/export"), ("POST", "/api/models/import-preview"), ("POST", "/api/export"),
    ("POST", "/api/transactions/print"),
    ("POST", "/api/backups/download"), ("POST", "/api/public/backups/inspect"),
    ("POST", "/api/public/backups/restore"), ("GET", "/api/public/avatar"), ("POST", "/api/profile/avatar")}
UPDATE_ROUTES = {("GET", "/api/public/updates"), ("GET", "/api/public/licences"),
    ("POST", "/api/public/updates/check"), ("POST", "/api/public/updates/preference"),
    ("POST", "/api/public/updates/download"), ("POST", "/api/public/updates/cancel"),
    ("POST", "/api/public/updates/deliver"), ("POST", "/api/public/updates/install")}


def no_float(text):
    raise AssertionError(f"float in the JSON response: {text}")


class ProfileApiHttp(unittest.TestCase):
    """The fixture of tests/test_http_access.py (real server thread, controlled clock), without its test cases."""

    setUp = test_http_access.HttpAccessTests.setUp
    finish = test_http_access.HttpAccessTests.finish
    call = test_http_access.HttpAccessTests.call
    raw = test_http_access.HttpAccessTests.raw
    raw_headers = test_http_access.HttpAccessTests.raw_headers

    def parsed(self, *args, **kwargs):
        status, headers, body = self.call(*args, **kwargs)
        return status, headers, json.loads(body, parse_float=no_float)  # every number must be an integer

    def create(self, name="Synthetic", password=None, currency="EUR"):
        status, _, response = self.parsed("/api/public/profiles/create",
                                          {"name": name, "password": password, "currency_code": currency})
        self.assertEqual(status, 200)
        return response["access"]["profile_id"], response["access"]["session"]["session_id"]

    def open(self, profile_id, password=None):
        status, _, response = self.parsed("/api/public/open", {"profile_id": profile_id, "password": password})
        self.assertEqual(status, 200, response)
        return response["access"]["session"]["session_id"]

    def state(self, token, query="year=2026"):
        return self.parsed(f"/api/state?{query}", method="GET", session_id=token)

    def files(self):
        return {p.relative_to(self.lock.data_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.lock.data_dir.rglob("*")) if p.is_file() and p.name != "instance.lock"}

    def refused_from_headers(self, path, body, session_id):
        """POST without X-Pecunia-Token that declares its JSON body but never sends it; returns (status, code).

        A refusal decided from the headers arrives complete without the body, so this also proves that the
        server did not wait for it: a server reading the body first would never answer, and the 5 s client
        timeout of raw() fails the test. Sending the body as well (http.client does it with a second send())
        races with the server's close: a body arriving after the close makes Windows reset the connection and
        drop the response already received (WinError 10053, TEST-HTTP-EARLY-REJECT-10053).
        """
        declared = json.dumps(body).encode()
        headers = [f"Host: 127.0.0.1:{self.port}", f"Origin: http://127.0.0.1:{self.port}",
                   "Content-Type: application/json", f"Content-Length: {len(declared)}",
                   f"X-Pecunia-Session: {session_id}"]
        status, response = self.raw(headers, path=path)
        payload = json.loads(response.partition(b"\r\n\r\n")[2], parse_float=no_float)
        return status, payload["error"]["code"]


class TransportAndAdmission(ProfileApiHttp):
    def test_exact_route_inventory_and_query_only_on_state(self):
        routes = {("GET", path) for path in api.GET_ROUTES} | {("POST", path) for path in api.POST_ROUTES}
        self.assertEqual(routes - {("GET", "/")},
                         ACCESS_ROUTES | PROFILE_ROUTES | ACCOUNTING_ROUTES | FILE_ROUTES | UPDATE_ROUTES)  # 62 APIs plus inert root
        _, token = self.create()
        for path in ("/api/presence?x=1", "/api/public/bootstrap?year=2026", "/api/state/?year=2026",
                     "/api/%73tate?year=2026", "/api/State?year=2026", "/api/state?year=2026#x"):
            method = "POST" if path.startswith("/api/presence") else "GET"
            # The POST body is only declared: the query is refused from the request line (TEST-HTTP-EARLY-REJECT-10053).
            sent = {"body": b"", "headers": {"Content-Length": "2"}} if method == "POST" else {}
            status, _, response = self.parsed(path, method=method, session_id=token, **sent)
            self.assertIn(status, (400, 404), path)
            self.assertEqual(response["error"]["code"], "request.invalid")
        self.assertEqual(self.raw(self.raw_headers(), path="http://127.0.0.1/api/state?year=2026",
                                  method="GET")[0], 404)  # absolute-form target; body declared, never sent
        # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
        # from the request line and headers, so no late body can race the server's close; a server that read the body
        # first would wait for it and the 5 s client timeout would fail the test.
        self.assertEqual(self.parsed("/api/state", b"", session_id=token, headers={"Content-Length": "2"})[0],
                         405)  # POST on a GET route
        self.assertEqual(self.parsed("/api/profile/rename", method="GET", session_id=token)[0], 405)
        for query in ("", "year=2026&year=2027", "year=20%326", "year=2026&unknown=1", "year=", "month=1",
                      "year=2026&include_planned=True", "year=+2026", "year=2026;month=1", "year=99999"):
            status, _, response = self.state(token, query)
            self.assertEqual((status, response["error"]["code"]), (400, "request.invalid"), query)
        for query in ("year=1800", "year=2026&month=13", "year=2026&product_id=xyz",
                      "year=2026&horizon_date=2026-12-31"):  # values: refused by the validators of `state` themselves
            self.assertEqual(self.state(token, query)[2]["error"]["code"], "data.invalid", query)

    def test_new_routes_need_token_session_and_exact_bodies_without_effects(self):
        profile_id, token = self.create(password=PASSWORD)
        before, activity = self.files(), self.manager._last_activity
        self.clock.value += 5
        bodies = {"/api/public/preferences": {"theme": "dark", "language": "en-GB"},
                  "/api/public/profiles/forget": {"profile_id": profile_id}, "/api/profile/rename": {"new_name": "N"},
                  "/api/profile/protect": {"new_password": NEW_PASSWORD},
                  "/api/profile/password": {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
                  "/api/profile/lock-minutes": {"lock_minutes": 5, "expected_revision": 0},
                  "/api/profile/delete": {"password": PASSWORD, "confirmation_name": "Synthetic", "consent": True},
                  "/api/backups/settings": {"auto_enabled": False, "frequency": "daily", "copies": 3, "folder": None},
                  "/api/backups/auto/run": {}, "/api/profile/maintenance": {"consent": True}}
        for path, body in bodies.items():
            with self.subTest(path):
                self.assertEqual(self.refused_from_headers(path, body, token), (403, "auth.token"))
                if path in SESSION_ROUTES:
                    self.assertEqual(self.parsed(path, body)[2]["error"]["code"], "session.required")
                    self.assertEqual(self.parsed(path, body, session_id="0" * 64)[2]["error"]["code"], "session.stale")
                for wrong in ({**body, "profile_id": profile_id}, {**body, "extra": 1}):
                    if wrong != body:
                        self.assertEqual(self.parsed(path, wrong, session_id=token)[2]["error"]["code"],
                                         "request.invalid")
                for key, value in body.items():
                    bad = True if type(value) is int else 1 if type(value) is bool else None if type(value) is str \
                        and key not in ("password", "folder") else 7
                    status, _, response = self.parsed(path, {**body, key: bad}, session_id=token)
                    self.assertEqual((status, response["error"]["code"]), (400, "request.invalid"), (key, bad))
        self.assertEqual(self.parsed("/api/profile/rename", b'{"new_name":"A","new_name":"B"}', session_id=token)[0], 400)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.manager._last_activity, activity, "a refused request never renews the session")
        self.assertEqual(self.parsed("/api/session/activity", session_id=token)[0], 200)  # the session is intact

    def test_queued_requests_cannot_enter_after_stop(self):
        profile_id, token = self.create()
        before = self.files()
        queued, results = threading.Semaphore(0), {}

        class ObservedLock:
            """Observe a waiting acquisition of the native lock, without replacing its behaviour."""
            def __init__(self, native):
                self.native = native

            def acquire(self, blocking=True, timeout=-1):
                if self.native.acquire(False):
                    return True
                queued.release()
                return self.native.acquire(blocking, timeout)

            def release(self):
                self.native.release()

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *args):
                self.release()

        # Both requests are admitted and wait for the engine lock before one single stop. The stop is never
        # cleared: the fixture's serve loop may see it at any moment and close the listener, after which no
        # new connection is accepted; reusing the server after stop.clear() made the test depend on timing.
        native = self.manager._engine_lock
        requests = {"/api/public/preferences": {"theme": "dark", "language": "en-GB"},
                    "/api/profile/rename": {"new_name": "Mai"}}
        clients = [threading.Thread(target=lambda path=path, body=body: results.__setitem__(
            path, self.parsed(path, body, session_id=token))) for path, body in requests.items()]
        native.acquire()
        with patch.object(self.manager, "_engine_lock", ObservedLock(native)):
            try:
                for client in clients:
                    client.start()
                for _ in clients:
                    self.assertTrue(queued.acquire(timeout=WAIT))
                self.stop.set()
            finally:
                native.release()
                for client in clients:
                    client.join(WAIT)
        for path in requests:
            self.assertEqual((results[path][0], results[path][2]["error"]["code"]), (503, "instance.stopping"), path)
        self.assertEqual(self.files(), before)
        self.assertFalse((self.lock.data_dir / "preferences.json").exists())

    def test_errors_never_reflect_private_values(self):
        _, token = self.create(password=PASSWORD)
        sentinel = "PRIVATE-SYNTHETIC-PROFILE-API-PATH"
        with patch.object(self.manager, "read_state", side_effect=RuntimeError(sentinel)):
            status, headers, body = self.call("/api/state?year=2026", method="GET", session_id=token)
        self.assertEqual(status, 500)
        self.assertTrue(sentinel.encode() not in body and token.encode() not in body and PASSWORD.encode() not in body)
        for name, value in api.SECURITY_HEADERS.items():
            self.assertEqual(headers[name], value)
        status, _, body = self.call("/api/profile/protect", {"new_password": "x"}, session_id=token)
        self.assertEqual(json.loads(body)["error"], {"code": "password.policy", "field": None, "params": {}})


class StateJson(ProfileApiHttp):
    def test_plain_and_protected_state_match_the_engine_with_exact_values(self):
        profile, ids = oracle_profile(SimpleNamespace(lock_object=self.lock))
        token = self.open(profile.id)
        query = "year=2026&include_planned=true&horizon_date=2199-12-31"
        before = self.files()
        status, _, response = self.state(token, query)
        self.assertEqual(status, 200)
        data = response["state"]
        self.assertEqual(data["global_deduction_minor"], 3000)
        direct = api._state_json(self.manager.read_state(token, year=2026, include_planned=True,
                                                              horizon_date="2199-12-31"))
        self.assertEqual({k: v for k, v in data.items() if k != "reference_time"},
                         {k: v for k, v in direct.items() if k != "reference_time"})
        self.assertEqual(self.files(), before, "a state read writes nothing")
        # Independent oracles (the reference example of oracle_profile).
        balances = {item["product_id"]: item["balance_minor"] for item in data["balances"]["product_balances"]}
        self.assertEqual((balances[ids["A"]], balances[ids["B"]]), (145_000, 35_000))
        self.assertIn(-10**13, [plan["amount_minor"] for plan in data["plans"]])
        self.assertIn(unicodedata.normalize("NFC", "x\x00y e\u0301 \U0001F600 a;b|c\nd"),
                      [movement["note"] for movement in data["movements"]])  # the note of test_profile_protection, stored NFC
        self.assertEqual(data["profile"], {"id": profile.id, "name": "Completo", "currency_code": "EUR",
                                           "protected": False, "has_avatar": False})
        self.assertEqual(data["backup_settings"]["folder"], "C:\\Sintetico\\Backup")
        self.assertIsNotNone(data["projected_balances"])
        rates = [period["savings_rate"] for report in data["savings_reports"]
                 for period in [report["year_actual"], report["year_scenario"]]
                 + [m[kind] for m in report["months"] for kind in ("actual", "scenario")]]
        self.assertTrue(rates and all(rate is None or type(rate) is str for rate in rates))
        self.assertTrue(any(type(rate) is str for rate in rates))
        for rate in rates:
            if rate is not None:
                self.assertEqual(format(Decimal(rate), "f"), rate)
        for key in ("token", "session_id", "password", "data_dir", "path", "digest"):
            self.assertNotIn(f'"{key}"', json.dumps(data))
        # Scope narrows the reports, never the general lists.
        scoped = self.state(token, f"year=2026&product_id={ids['A']}")[2]["state"]
        self.assertEqual(scoped["movements"], data["movements"])
        self.assertEqual(scoped["plans"], data["plans"])
        self.assertEqual(scoped["product_id"], ids["A"])
        self.assertNotEqual(scoped["annual_report"], self.state(token)[2]["state"]["annual_report"])
        # The same snapshot through a protected profile.
        status, _, protected = self.parsed("/api/profile/protect", {"new_password": PASSWORD}, session_id=token)
        self.assertEqual(status, 200)
        new_token = protected["result"]["session"]["session_id"]
        again = self.state(new_token, query)[2]["state"]
        self.assertTrue(again["profile"]["protected"])
        self.assertEqual(again["movements"], data["movements"])
        self.assertEqual(again["revision"], data["revision"])
        self.check_with_javascript(again)

    def check_with_javascript(self, data):
        """Node parses the real response: every number must be a safe integer, every savings rate a string or null."""
        script = ("let s='';process.stdin.on('data',d=>s+=d).on('end',()=>{"
                  "const bad=[];const walk=(v,k)=>{if(typeof v==='number'&&!Number.isSafeInteger(v))bad.push(k);"
                  "if(k==='savings_rate'&&v!==null&&typeof v!=='string')bad.push(k);"
                  "if(v&&typeof v==='object')for(const [x,y] of Object.entries(v))walk(y,x);};"
                  "walk(JSON.parse(s),'');process.stdout.write(JSON.stringify(bad));});")
        result = subprocess.run(["node", "-e", script], input=json.dumps(data, ensure_ascii=True), text=True,
                                capture_output=True, timeout=WAIT, check=True)
        self.assertEqual(json.loads(result.stdout), [])

    def test_state_is_not_activity_and_needs_the_current_session(self):
        _, token = self.create(password=PASSWORD)
        activity = self.manager._last_activity
        self.clock.value += 899
        with patch.object(sqlcipher3, "connect", side_effect=AssertionError("no new connection")), \
                patch.object(backup, "run_auto_backup", side_effect=AssertionError("no backup")):
            self.assertEqual(self.state(token)[0], 200)
        self.assertEqual(self.manager._last_activity, activity)
        self.clock.value += 1  # 15 minutes after the last real activity: the threshold is inclusive
        self.assertEqual(self.state(token)[2]["error"]["code"], "session.expired")

    def test_number_and_rate_boundaries_of_the_map(self):
        limit = 2**53 - 1
        for value in (limit, -limit, 0, None, True, False, "e\u0301"):
            self.assertEqual(api._scalar(value), value)
        for value in (limit + 1, -limit - 1, 1.5, Decimal("1"), "\ud800", b"x", [1]):
            with self.assertRaises(StorageError) as caught:
                api._scalar(value)
            self.assertEqual(caught.exception.code, "internal")
        for value, text in ((Decimal("18.3"), "18.3"), (Decimal("-12.5"), "-12.5"), (Decimal("0.0"), "0.0"),
                            (Decimal("100.0"), "100.0"), (None, None),
                            (Decimal("123456789012345678901234567890.5"), "123456789012345678901234567890.5")):
            self.assertEqual(api._rate(value), text)
        for value in (Decimal("-0.0"), Decimal("18.30"), Decimal("18"), Decimal("NaN"), Decimal("Infinity"), 18.3,
                      "18.3"):
            with self.assertRaises(StorageError):
                api._rate(value)
        for value in (reports._savings_rate(183, 1000), reports._savings_rate(-1, 3), reports._savings_rate(0, 7)):
            self.assertEqual(api._rate(value), format(value, "f"))  # savings report values exactly as computed

    def test_a_refused_value_returns_no_partial_state(self):
        _, token = self.create()
        profile_id = self.manager.state().profile_id
        self.manager.execute(token, lambda c: settings.save_settings(c, 0, product_layout=settings.ProductLayout(
            groups=[], ungrouped_products=[settings.ProductInput(name="R", type="checking", savings_mode="percentage",
                                                                 savings_bps=1000)], ungrouped_position=0)))
        product = self.manager.execute(token, lambda c: c.execute("SELECT id FROM products").fetchone()[0])
        from pecunia import ledger
        self.manager.execute(token, lambda c: ledger.save_movement(c, 1, product_id=product, kind="income",
                                                                   amount_minor=1000, date="2026-01-05",
                                                                   description="Entrata"))
        with patch.object(reports, "_savings_rate", return_value=Decimal("1.25")):  # injection: contract violated
            status, _, body = self.call("/api/state?year=2026", method="GET", session_id=token)
        self.assertEqual((status, json.loads(body)), (500, {"error": {"code": "internal", "field": None,
                                                                       "params": {}}}))
        with patch.object(reports, "_read_global_deduction",
                          side_effect=StorageError("amount.aggregate_limit", "Synthetic aggregate refusal")):
            status, _, response = self.state(token)
        self.assertEqual(status, 400)
        self.assertEqual(response["error"]["code"], "amount.aggregate_limit")
        self.assertNotIn("state", response)
        self.assertEqual(self.state(token)[0], 200)
        self.assertEqual(self.manager.state().profile_id, profile_id)


class PreferencesAndReferences(ProfileApiHttp):
    def test_preferences_are_published_atomically_and_read_back(self):
        _, token = self.create(password=PASSWORD)
        activity, path = self.manager._last_activity, self.lock.data_dir / "preferences.json"
        with patch.object(storage, "_connect", side_effect=AssertionError("no database")):
            status, _, response = self.parsed("/api/public/preferences", {"theme": "dark", "language": "en-GB"})
        self.assertEqual((status, response), (200, {"preferences": {"theme": "dark", "language": "en-GB", "sidebar_collapsed": False}}))
        expected = b'{"format":"pecunia-preferences","format_version":1,"theme":"dark","language":"en-GB"}'
        self.assertEqual(path.read_bytes(), expected)
        self.assertEqual(self.parsed("/api/public/bootstrap", method="GET")[2]["preferences"],
                         {"theme": "dark", "language": "en-GB", "sidebar_collapsed": False})
        self.assertEqual(session.SessionManager(self.lock).public_bootstrap()["preferences"],
                         {"theme": "dark", "language": "en-GB", "sidebar_collapsed": False}, "a new runtime reads the file, not a cache")
        identity = os.stat(path)
        self.assertEqual(self.parsed("/api/public/preferences", {"theme": "dark", "language": "en-GB"})[0], 200)
        self.assertEqual((os.stat(path).st_ino, os.stat(path).st_mtime_ns), (identity.st_ino, identity.st_mtime_ns))
        for body in ({"theme": "blue", "language": "en-GB"}, {"theme": "dark", "language": "fr"}):
            self.assertEqual(self.parsed("/api/public/preferences", body)[2]["error"]["code"], "data.invalid")
        self.assertEqual(path.read_bytes(), expected)
        self.assertEqual(self.manager._last_activity, activity, "public preferences never renew a session")
        self.assertEqual([p.name for p in self.lock.data_dir.iterdir() if ".tmp-" in p.name], [])

    def test_preferences_refuse_odd_targets_and_keep_the_original_on_failure(self):
        path = self.lock.data_dir / "preferences.json"
        path.write_bytes(b"not json")  # invalid: read as defaults, never rewritten by a read
        self.assertEqual(self.parsed("/api/public/bootstrap", method="GET")[2]["preferences"],
                         {"theme": "system", "language": "system", "sidebar_collapsed": False})
        self.assertEqual(path.read_bytes(), b"not json")
        with patch.object(session.os, "replace", side_effect=PermissionError(5, "synthetic")):  # injection
            status, _, response = self.parsed("/api/public/preferences", {"theme": "light", "language": "it-IT"})
        self.assertEqual((status, response["error"]["code"]), (400, "storage.io"))
        self.assertEqual(path.read_bytes(), b"not json")
        self.assertEqual([p.name for p in self.lock.data_dir.iterdir() if ".tmp-" in p.name], [])
        self.assertEqual(self.parsed("/api/public/preferences", {"theme": "light", "language": "it-IT"})[0], 200)
        path.unlink()
        path.mkdir()
        self.assertEqual(self.parsed("/api/public/preferences", {"theme": "dark", "language": "it-IT"})[2]
                         ["error"]["code"], "storage.io")
        self.assertTrue(path.is_dir() and not any(path.iterdir()))
        path.rmdir()
        real, calls = self.manager._require_instance, []

        # Injection: the instance is no longer valid after the temporary file is written
        def lost_before_replace(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise StorageError("internal", "synthetic: authority lost")
            return real(*args, **kwargs)

        with patch.object(self.manager, "_require_instance", side_effect=lost_before_replace):
            status, _, response = self.parsed("/api/public/preferences", {"theme": "dark", "language": "it-IT"})
        self.assertEqual((status, len(calls)), (500, 2), "the replace must wait for the authority recheck")
        self.assertEqual(response["error"]["code"], "internal")
        self.assertFalse(path.exists())
        self.assertEqual([p.name for p in self.lock.data_dir.iterdir() if ".tmp-" in p.name], [])

    def test_rename_only_the_session_profile(self):
        other = profiles.create_profile(self.lock, "Altro", None, "EUR")
        profile_id, token = self.create(name="Primo", password=PASSWORD)
        database = self.lock.profiles_dir / f"{profile_id}.db"
        other_files = {p.name: p.read_bytes() for p in self.lock.profiles_dir.iterdir() if p.stem == other.id}
        database_bytes = database.read_bytes()
        status, _, response = self.parsed("/api/profile/rename", {"new_name": "  altro  "}, session_id=token)
        self.assertEqual((status, response["error"]["code"]), (400, "profile.name_conflict"))
        status, _, response = self.parsed("/api/profile/rename", {"new_name": "  Nuovo nome  "}, session_id=token)
        self.assertEqual(status, 200)
        self.assertEqual(response["profile"], {"id": profile_id, "name": "Nuovo nome", "status": "available",
                                               "currency_code": "EUR", "created_at": response["profile"]["created_at"],
                                               "protected": True, "has_avatar": False})
        self.assertEqual(self.state(token)[2]["state"]["profile"]["name"], "Nuovo nome")
        names = {entry["id"]: entry["name"] for entry in self.parsed("/api/public/bootstrap", method="GET")[2]["profiles"]}
        self.assertEqual(names, {profile_id: "Nuovo nome", other.id: "Altro"})
        self.assertEqual({p.name: p.read_bytes() for p in self.lock.profiles_dir.iterdir() if p.stem == other.id},
                         other_files)
        self.assertEqual(database.read_bytes(), database_bytes, "the database and its revision are not touched")
        self.assertEqual(self.parsed("/api/session/close", session_id=token)[0], 200)
        self.assertEqual(self.parsed("/api/profile/rename", {"new_name": "Tardi"}, session_id=token)[2]
                         ["error"]["code"], "session.stale")

    def test_forget_only_a_really_missing_reference(self):
        missing = profiles.create_profile(self.lock, "Mancante", None, "EUR", avatar_png=png())
        present = profiles.create_profile(self.lock, "Presente", None, "EUR")
        (self.lock.profiles_dir / f"{missing.id}.db").unlink()  # synthetic: the database is gone
        open_id, token = self.create(name="Aperto")
        before = self.files()
        for profile_id in (present.id, open_id):
            status, _, response = self.parsed("/api/public/profiles/forget", {"profile_id": profile_id})
            self.assertEqual(status, 409)
            code = response["error"]["code"] if profile_id == open_id else response["reference"]["error_code"]
            self.assertEqual(code, "data.conflict")
        self.assertEqual(self.parsed("/api/public/profiles/forget", {"profile_id": "x"})[2]["error"]["code"],
                         "profile.unavailable")
        self.assertEqual(self.files(), before)
        # Injection: the database comes back between the image and the JSON (a partial outcome of the reference
        # removal).
        checks = [None, StorageError("data.conflict", "synthetic: the database is back")]
        with patch.object(profiles, "_require_missing_database", side_effect=checks):
            status, _, response = self.parsed("/api/public/profiles/forget", {"profile_id": missing.id})
        self.assertEqual((status, response["reference"]), (409, {"profile_id": missing.id, "removed": False,
                                                                 "avatar_removed": True, "error_code": "data.conflict"}))
        self.assertTrue((self.lock.profiles_dir / f"{missing.id}.json").exists())
        status, _, response = self.parsed("/api/public/profiles/forget", {"profile_id": missing.id})
        self.assertEqual((status, response["reference"]), (200, {"profile_id": missing.id, "removed": True,
                                                                 "avatar_removed": False, "error_code": None}))
        self.assertFalse((self.lock.profiles_dir / f"{missing.id}.json").exists())
        self.assertEqual(self.parsed("/api/session/activity", session_id=token)[0], 200, "the open session is intact")


class LockMinutes(ProfileApiHttp):
    def meta(self, profile_id, password):
        """Typed meta row by column name, and every other table's rows, from an independent connection."""
        with closing(profiles.open_profile(self.lock, profile_id, password)) as connection:
            cursor = connection.execute("SELECT * FROM meta")
            row = dict(zip([column[0] for column in cursor.description], cursor.fetchone()))
            others = {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                      for table in storage.DIGEST_TABLES if table != "meta"}
            checks = [connection.execute(pragma).fetchall() for pragma in (
                "PRAGMA integrity_check", "PRAGMA foreign_key_check", "PRAGMA cipher_integrity_check")]
        self.assertEqual(checks, [[("ok",)], [], []])
        return row, others

    def set(self, token, minutes, revision):
        return self.parsed("/api/profile/lock-minutes", {"lock_minutes": minutes, "expected_revision": revision},
                           session_id=token)

    def test_commit_then_new_threshold_and_persistence(self):
        profile_id, token = self.create(password=PASSWORD)
        self.assertEqual(self.parsed("/api/session/close", session_id=token)[0], 200)
        meta_before, others_before = self.meta(profile_id, PASSWORD)
        token = self.open(profile_id, PASSWORD)
        revision = self.state(token)[2]["state"]["revision"]
        status, _, response = self.set(token, 5, revision)
        self.assertEqual((status, response), (200, {"lock_minutes": 5, "revision": revision + 1,
                                                   "session_available": True, "session_error_code": None,
                                                   "session_warnings": []}))
        self.assertEqual(self.manager._lock_minutes, 5)
        self.assertEqual(self.state(token)[2]["state"]["lock_minutes"], 5)
        admitted = self.manager._last_activity
        self.clock.value = admitted + 299
        self.assertEqual(self.state(token)[0], 200)
        self.clock.value = admitted + 300  # inclusive threshold of the NEW interval, from the admission
        self.assertEqual(self.state(token)[2]["error"]["code"], "session.expired")
        token = self.open(profile_id, PASSWORD)
        revision = self.state(token)[2]["state"]["revision"]
        self.assertEqual(self.state(token)[2]["state"]["lock_minutes"], 5, "persisted across a new opening")
        status, _, response = self.set(token, 241, revision)
        self.assertEqual((status, response["error"]["code"]), (400, "data.invalid"))
        self.assertEqual(self.set(token, 60, revision)[0], 200)
        self.assertEqual(self.set(token, 60, revision)[2]["error"]["code"], "data.conflict")  # stale revision
        self.assertEqual(self.manager._lock_minutes, 60, "a refused write keeps the interval")
        self.assertEqual(self.set(token, 60, revision + 1)[2]["revision"], revision + 2)  # same value: still [T]
        self.clock.value += 3599
        self.assertEqual(self.state(token)[0], 200)
        self.assertEqual(self.parsed("/api/session/close", session_id=token)[0], 200)
        meta_after, others_after = self.meta(profile_id, PASSWORD)
        self.assertEqual(others_after, others_before, "no other table changes")
        self.assertEqual((meta_after["lock_minutes"], meta_after["data_revision"]), (60, meta_before["data_revision"] + 3))
        self.assertEqual({k: v for k, v in meta_after.items() if k not in ("lock_minutes", "data_revision")},
                         {k: v for k, v in meta_before.items() if k not in ("lock_minutes", "data_revision")})

    def test_the_setter_refuses_inexact_values_before_any_write(self):
        entry = profiles.create_profile(self.lock, "Diretto", None, "EUR")
        with closing(profiles.open_profile(self.lock, entry.id, None)) as connection:
            for minutes, revision in ((True, 0), (0, 0), ("5", 0), (5.0, 0), (5, True), (5, -1)):
                with self.assertRaises(StorageError) as caught:
                    settings.save_lock_minutes(connection, revision, minutes)
                self.assertEqual(caught.exception.code, "data.invalid", (minutes, revision))
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("SELECT lock_minutes, data_revision FROM meta").fetchone(), (15, 0))
            self.assertEqual(settings.save_lock_minutes(connection, 0, 30), 1)

    def test_plain_profile_stores_the_value_but_never_locks(self):
        _, token = self.create()
        self.assertEqual(self.set(token, 5, 0)[0], 200)
        self.clock.value += 3600
        self.assertEqual(self.state(token)[0], 200)
        self.assertEqual(self.state(token)[2]["state"]["lock_minutes"], 5)

    def test_rollback_keeps_the_old_interval_and_an_uncertain_commit_retires_the_session(self):
        profile_id, token = self.create(password=PASSWORD)
        connection = self.manager._connection

        def deny_meta_update(action, table, column, *_):
            return sqlcipher3.SQLITE_DENY if action == sqlcipher3.SQLITE_UPDATE and table == "meta" and \
                column == "lock_minutes" else sqlcipher3.SQLITE_OK

        connection.set_authorizer(deny_meta_update)  # native rollback: the UPDATE is refused by SQLite
        status, _, response = self.set(token, 5, 0)
        connection.set_authorizer(None)
        self.assertEqual((status, response["error"]["code"]), (500, "internal"))
        self.assertEqual(self.manager._lock_minutes, 15)
        self.assertEqual(self.state(token)[2]["state"]["revision"], 0)
        # Injection: COMMIT is executed natively, then reported as failed (unknowable outcome for the caller).
        native = type(connection).execute

        def commit_then_fail(sql, parameters=()):
            result = native(connection, sql, parameters)
            if sql.strip().upper() == "COMMIT":
                connection.unreliable = True  # what _SessionConnection records for a COMMIT error
                raise sqlcipher3.OperationalError("synthetic: commit outcome unknown")
            return result

        with patch.object(connection, "execute", side_effect=commit_then_fail):
            status, _, response = self.set(token, 5, 0)
        self.assertEqual(status, 500)
        self.assertIsNone(self.manager._connection)
        self.assertIsNone(self.manager._lock_minutes, "no session keeps a possibly divergent interval")
        self.assertEqual(self.state(token)[2]["error"]["code"], "session.stale")
        token = self.open(profile_id, PASSWORD)
        self.assertEqual(self.state(token)[2]["state"]["lock_minutes"], 5, "the committed fact is not undone")


    def test_native_sql_range_integral_storage_and_affinity(self):
        with closing(sqlcipher3.connect(":memory:", isolation_level=None)) as connection:
            connection.executescript(storage._schema_sql())
            connection.execute("INSERT INTO meta(singleton,currency_code,data_revision,ungrouped_position,created_at) "
                               "VALUES(1,'EUR',0,0,'2026-12-04T00:00:00Z')")
            self.assertEqual(connection.execute("SELECT lock_minutes FROM meta").fetchone(), (15,))
            self.assertEqual((storage.SCHEMA_VERSION, connection.execute("PRAGMA user_version").fetchone()[0]), (1, 1))
            for value in (5, 6, 37, 239):
                connection.execute("UPDATE meta SET lock_minutes=?", (value,))
                self.assertEqual(connection.execute("SELECT lock_minutes,typeof(lock_minutes) FROM meta").fetchone(),
                                 (value, "integer"))
            for value in (4, 241, 0, -1, 5.25, None, "invalid", "", float("inf"), float("nan")):
                before = connection.execute("SELECT * FROM meta").fetchall()
                with self.subTest(value=value), self.assertRaises(sqlcipher3.IntegrityError):
                    connection.execute("UPDATE meta SET lock_minutes=?", (value,))
                self.assertEqual(connection.execute("SELECT * FROM meta").fetchall(), before)
            # STRICT permits lossless affinity conversion. This differs deliberately
            # from the API contract, which refuses strings, floats and booleans.
            for value, expected in ((5.0, 5), ("37", 37), ("1.5e2", 150)):
                connection.execute("UPDATE meta SET lock_minutes=?", (value,))
                self.assertEqual(connection.execute("SELECT lock_minutes,typeof(lock_minutes) FROM meta").fetchone(),
                                 (expected, "integer"))
            self.assertEqual(connection.execute("SELECT data_revision FROM meta").fetchone(), (0,))

    def test_continuous_api_domain_rejects_bad_inputs_without_financial_changes(self):
        profile_id, token = self.create(password=PASSWORD)
        before_meta, before_rows = self.meta(profile_id, PASSWORD)
        revision = before_meta["data_revision"]
        for value in (37, 150, 180, 240):
            status, _, response = self.set(token, value, revision)
            revision += 1
            self.assertEqual((status, response["lock_minutes"], response["revision"]), (200, value, revision))
            self.assertEqual(self.state(token)[2]["state"]["lock_minutes"], value)
        for value in (4, 241, 0, -1, 10**40, 5.5, 5.0, None, True, False, "5", "", float("nan"), float("inf")):
            with self.subTest(value=value):
                status, _, response = self.set(token, value, revision)
                self.assertEqual(status, 400)
                expected = "data.invalid" if type(value) is int else "request.invalid"
                self.assertEqual(response["error"]["code"], expected)
                self.assertEqual(self.state(token)[2]["state"]["revision"], revision)
        self.assertEqual(self.parsed("/api/session/close", session_id=token)[0], 200)
        token = self.open(profile_id, PASSWORD)
        self.assertEqual(self.state(token)[2]["state"]["lock_minutes"], 240)
        after_meta, after_rows = self.meta(profile_id, PASSWORD)
        self.assertEqual(after_rows, before_rows)
        self.assertEqual({k:v for k,v in after_meta.items() if k not in ("lock_minutes", "data_revision")},
                         {k:v for k,v in before_meta.items() if k not in ("lock_minutes", "data_revision")})
        self.assertEqual((after_meta["lock_minutes"], after_meta["data_revision"]), (240, revision))

    def test_adjusted_deadline_activity_maximum_reduction_and_revocation(self):
        profile_id, token = self.create(password=PASSWORD)
        _, before_rows = self.meta(profile_id, PASSWORD)
        self.assertEqual(self.set(token, 150, 0)[0], 200)
        start = self.clock.value
        self.clock.value = start + 901
        self.assertEqual(self.state(token)[0], 200, "the former default deadline no longer applies")
        self.assertEqual(self.parsed("/api/session/activity", session_id=token)[0], 200)
        renewed = self.clock.value
        self.clock.value = renewed + 9000 - .01
        self.assertEqual(self.state(token)[0], 200)
        self.clock.value = renewed + 9000
        self.assertEqual(self.state(token)[2]["error"]["code"], "session.expired")
        old_token, token = token, self.open(profile_id, PASSWORD)
        self.assertEqual(self.set(old_token, 240, 1)[2]["error"]["code"], "session.stale")
        self.assertEqual(self.set(token, 240, 1)[0], 200)
        start = self.clock.value
        self.clock.value = start + 14400 - .01
        self.assertEqual(self.state(token)[0], 200)
        self.clock.value = start + 14400
        self.assertEqual(self.set(token, 5, 2)[2]["error"]["code"], "session.expired")
        token = self.open(profile_id, PASSWORD)
        self.assertEqual(self.set(token, 5, 2)[0], 200)
        start = self.clock.value
        self.clock.value = start + 299.99
        self.assertEqual(self.state(token)[0], 200)
        self.clock.value = start + 300
        self.assertEqual(self.state(token)[2]["error"]["code"], "session.expired")
        meta, rows = self.meta(profile_id, PASSWORD)
        self.assertEqual((meta["lock_minutes"], meta["data_revision"]), (5, 3))
        self.assertEqual(rows, before_rows)


class SensitiveAndBackups(ProfileApiHttp):
    def test_protect_change_password_and_delete(self):
        other = profiles.create_profile(self.lock, "Altro", None, "EUR")
        profile_id, token = self.create(name="Bersaglio")
        backups = self.lock.data_dir / "backups"
        backups.mkdir()
        (backups / "manual.pecunia").write_bytes(b"synthetic")
        untouched = {p: p.read_bytes() for p in [backups / "manual.pecunia", *self.lock.profiles_dir.glob(f"{other.id}*")]}
        status, _, response = self.parsed("/api/profile/protect", {"new_password": PASSWORD}, session_id=token)
        self.assertEqual((status, response["result"]["outcome"], response["result"]["operation"]), (200, "completed", "protect"))
        new_token = response["result"]["session"]["session_id"]
        self.assertNotEqual(new_token, token)
        self.assertEqual(self.state(token)[2]["error"]["code"], "session.stale")
        self.assertTrue(self.state(new_token)[2]["state"]["profile"]["protected"])
        status, _, response = self.parsed("/api/profile/password", {"current_password": NEW_PASSWORD,
                                                                    "new_password": NEW_PASSWORD}, session_id=new_token)
        self.assertEqual((status, response["result"]["outcome"], response["result"]["error_code"]),
                         (409, "failed", "profile.credentials"))
        token = self.open(profile_id, PASSWORD)
        status, _, response = self.parsed("/api/profile/password", {"current_password": PASSWORD,
                                                                    "new_password": NEW_PASSWORD}, session_id=token)
        self.assertEqual((status, response["result"]["outcome"]), (200, "completed"))
        token = response["result"]["session"]["session_id"]
        self.assertEqual(self.parsed("/api/public/open", {"profile_id": profile_id, "password": PASSWORD})[0], 403)
        token = self.open(profile_id, NEW_PASSWORD)
        for body in ({"password": NEW_PASSWORD, "confirmation_name": "Bersaglio", "consent": False},
                     {"password": NEW_PASSWORD, "confirmation_name": "bersaglio", "consent": True}):
            self.assertEqual(self.parsed("/api/profile/delete", body, session_id=token)[2]["error"]["code"],
                             "data.invalid")
        status, _, response = self.parsed("/api/profile/delete", {"password": NEW_PASSWORD,
                                                                  "confirmation_name": "Bersaglio", "consent": True},
                                          session_id=token)
        self.assertEqual((status, response["result"]["outcome"], response["result"]["session"]), (200, "completed", None))
        self.assertEqual(self.state(token)[2]["error"]["code"], "session.stale")
        self.assertEqual(sorted(p.name for p in self.lock.profiles_dir.iterdir() if p.stem == profile_id), [])
        self.assertEqual({p: p.read_bytes() for p in untouched}, untouched)

    def test_partial_and_confirmed_with_failed_reopening_keep_their_facts(self):
        profile_id, token = self.create(name="Parziale")
        native_open = profiles.open_profile
        opens = []

        def reopen_fails(*args, **kwargs):  # injection: only the reopening after the confirmed protection
            opens.append(1)
            raise StorageError("storage.io", "synthetic reopening failure")

        with patch.object(profiles, "open_profile", side_effect=reopen_fails):
            status, _, response = self.parsed("/api/profile/protect", {"new_password": PASSWORD}, session_id=token)
        self.assertEqual(status, 200)
        self.assertEqual({k: response["result"][k] for k in ("outcome", "session", "error_code", "session_error_code")},
                         {"outcome": "completed", "session": None, "error_code": None, "session_error_code": "storage.io"})
        self.assertEqual(opens, [1])
        token = self.open(profile_id, PASSWORD)
        with patch.object(profiles, "delete_profile", side_effect=StorageError(profiles.DELETION_INCOMPLETE, "synthetic")):
            status, _, response = self.parsed("/api/profile/delete", {"password": PASSWORD, "confirmation_name": "Parziale",
                                                                      "consent": True}, session_id=token)
        self.assertEqual((status, response["result"]["outcome"], response["result"]["error_code"]),
                         (409, "partial", "profile.deletion_incomplete"))
        self.assertIs(profiles.open_profile, native_open)

    def test_backup_settings_and_explicit_automatic_backup(self):
        profile_id, token = self.create(password=PASSWORD)
        folder = Path(tempfile.mkdtemp(prefix="pecunia-profile-api-backup-"))
        self.addCleanup(shutil.rmtree, folder, True)
        revision = self.state(token)[2]["state"]["revision"]
        status, _, response = self.parsed("/api/backups/settings", {"auto_enabled": True, "frequency": "daily",
                                                                    "copies": 2, "folder": str(folder)}, session_id=token)
        self.assertEqual(status, 200, response)
        self.assertEqual(response["backup_settings"], {"auto_enabled": True, "frequency": "daily", "copies": 2,
                                                       "folder": str(folder), "last_attempt_at": None,
                                                       "last_success_at": None, "last_error_code": None})
        self.assertTrue(response["session_available"])
        self.assertEqual(list(folder.iterdir()), [], "saving settings never touches the destination")
        state = self.state(token)[2]["state"]
        self.assertEqual((state["revision"], state["backup_due"]), (revision, True))
        self.assertEqual(self.parsed("/api/backups/settings", {"auto_enabled": True, "frequency": "daily",
                                                               "copies": 31, "folder": None}, session_id=token)[2]
                         ["error"]["code"], "data.invalid")
        activity = self.manager._last_activity
        self.clock.value += 10
        status, _, response = self.parsed("/api/backups/auto/run", {}, session_id=token)
        self.assertEqual((status, response["backup"]["status"], response["session_available"]), (200, "completed", True))
        self.assertEqual(self.manager._last_activity, activity, "an automatic backup is not user activity")
        archives = list(folder.iterdir())
        self.assertEqual(len(archives), 1)
        self.assertNotIn(archives[0].name, json.dumps(response))
        self.assertEqual(self.parsed("/api/backups/auto/run", {}, session_id=token)[2]["backup"]["status"], "not_due")
        inspected = backup.inspect_backup(self.lock, archives[0])  # the backup inspection verifies the real archive
        self.assertEqual((inspected.name, inspected.protected), ("Synthetic", True))
        state = self.state(token)[2]["state"]
        self.assertEqual((state["revision"], state["backup_due"]), (revision, False))
        self.assertIsNotNone(state["backup_settings"]["last_success_at"])
        self.assertEqual(self.parsed("/api/backups/settings", {"auto_enabled": False, "frequency": "daily",
                                                               "copies": 2, "folder": str(folder / "altro")},
                                     session_id=token)[2]["backup_settings"]["last_success_at"], None)
        self.assertEqual(self.parsed("/api/backups/auto/run", {}, session_id=token)[2]["backup"]["status"], "disabled")
        self.assertFalse((folder / "altro").exists(), "disabled performs no destination I/O")
        result = backup.AutoBackupResult("unconfirmed", "storage.io", ("backup.cleanup", "C:\\private\\copy.pecunia"))
        with patch.object(backup, "run_auto_backup", return_value=result):  # injection of a rare native outcome
            status, _, response = self.parsed("/api/backups/auto/run", {}, session_id=token)
        self.assertEqual((status, response["backup"]), (200, {"status": "unconfirmed", "error_code": "storage.io",
                                                             "warnings": ["backup.cleanup"]}))


if __name__ == "__main__":
    unittest.main()
