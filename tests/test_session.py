"""The SessionManager: who owns the SQLCipher session connection, bounded threads and real transactions.

Only synthetic profiles. Faults at rollback and close are injected explicitly; a real close and reopen, and an
independent look at every table, establish what actually happened.
"""

from __future__ import annotations

import hashlib
import secrets
import tempfile
import threading
import traceback
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import sqlcipher3

from pecunia import ledger, profiles, session, settings, storage
from pecunia.storage import StorageError

WAIT = 30
PASSWORD = "SyntheticSession-42!"


class Clock:
    value = 100.0

    def __call__(self):
        return self.value


class ObservedLock:
    """Instrument one real Lock; observe a waiting admission without sleeps/FIFO assumptions."""

    def __init__(self):
        self.lock = threading.Lock()
        self.attempted = threading.Event()

    def __enter__(self):
        self.attempted.set()
        self.lock.acquire()

    def __exit__(self, *args):
        self.lock.release()


def snapshot(connection):
    """Independent typed SQL oracle, not the product's digest or report computation."""
    tables = connection.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name").fetchall()
    return {name: tuple(sorted((tuple((type(v).__name__, v) for v in row)
                               for row in connection.execute('SELECT * FROM "' + name + '"')), key=repr))
            for (name,) in tables}


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lock = profiles.acquire_instance_lock(Path(self.temp.name) / "private")
        self.addCleanup(self.lock.release)
        self.plain = profiles.create_profile(self.lock, "Plain", None, "EUR")
        self.protected = profiles.create_profile(self.lock, "Protected", PASSWORD, "CHF")
        self.clock = Clock()
        self.manager = session.SessionManager(self.lock, clock=self.clock)
        self.addCleanup(self.cleanup_manager)

    def cleanup_manager(self):
        if self.lock.held:
            self.manager.shutdown()
        # Tests releasing the external lock observe revocation first; this is
        # fixture cleanup only, never proof that an injected close succeeded.
        for connection in (self.manager._connection, self.manager._quarantined):
            if connection is not None and not connection.closed:
                sqlcipher3.Connection.close(connection)

    def refused(self, code, function, *args, **kwargs):
        with self.assertRaises(StorageError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def open(self, protected=False):
        entry = self.protected if protected else self.plain
        return self.manager.open(entry.id, PASSWORD if protected else None).session_id

    def start(self, action):
        result, errors = [], []

        def run():
            try:
                result.append(action())
            except BaseException as error:
                errors.append(error)

        thread = threading.Thread(target=run)
        thread.start()
        return thread, result, errors

    def join(self, job):
        job[0].join(WAIT)
        self.assertFalse(job[0].is_alive(), "Owned thread did not finish")
        return job[1], job[2]

    def oracle(self, protected=False):
        entry = self.protected if protected else self.plain
        with closing(profiles.open_profile(self.lock, entry.id, PASSWORD if protected else None)) as c:
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
            if protected:
                self.assertEqual(c.execute("PRAGMA cipher_integrity_check").fetchall(), [])
            return snapshot(c)

    def seed(self, token):
        def populate(c):
            revision = settings.save_settings(c, storage.read_revision(c), product_layout=settings.ProductLayout(
                groups=[], ungrouped_products=[settings.ProductInput(name="Account", type="checking"),
                                               settings.ProductInput(name="Cash", type="cash")],
                ungrouped_position=0))
            ids = [r[0] for r in c.execute("SELECT id FROM products ORDER BY name")]
            saved = ledger.save_movement(c, revision, product_id=ids[0], kind="expense", amount_minor=125,
                                         date="2026-11-27", description="Synthetic expense")
            pair = ledger.save_transfer(c, saved.revision, from_product_id=ids[0], to_product_id=ids[1],
                                        amount_minor=200, date="2026-11-27", description="Synthetic transfer")
            return pair.revision
        return self.manager.execute(token, populate)

    def test_initial_lifecycle_tokens_and_secret_free_state(self):
        self.assertIsNone(self.manager.state().profile_id)
        self.refused("session.required", self.manager.execute, None, storage.read_revision)
        tokens = set()
        for protected in (False, True, False, True):
            token = self.open(protected)
            self.assertTrue(len(token) == 64 and all(c in "0123456789abcdef" for c in token))
            self.assertTrue(token not in tokens)
            tokens.add(token)
            state = self.manager.state()
            self.assertEqual(state.protected, protected)
            self.assertEqual(state.lock_minutes, 15)
            self.assertFalse(token in repr(self.manager) or token in repr(state))
            self.assertNotIn(PASSWORD, repr(self.manager))
            self.assertFalse(hasattr(self.manager, "connection"))
            self.manager.close(token)
            self.refused("session.stale", self.manager.activity, token)
        self.assertTrue(self.lock.held)

    def test_switch_closes_old_handle_before_native_open_and_revokes_token(self):
        token = self.open()
        old = self.manager._connection
        native_open = profiles.open_profile
        observed = []
        def opening(*args, **kwargs):
            self.assertIsNone(self.manager._token)
            with self.assertRaises(sqlcipher3.ProgrammingError):
                old.execute("SELECT 1")
            observed.append(True)
            return native_open(*args, **kwargs)
        with patch.object(profiles, "open_profile", side_effect=opening):
            new = self.open(True)
        self.assertEqual(observed, [True])
        for action in (self.manager.activity, self.manager.close):
            self.refused("session.stale", action, token)
        self.assertEqual(self.manager.execute(new, storage.read_revision), 0)

    def test_reopening_same_profile_rotates_token_and_closes_connection(self):
        first = self.open(True)
        old = self.manager._connection
        second = self.open(True)
        self.assertTrue(first != second)
        self.assertTrue(old.closed)
        self.refused("session.stale", self.manager.execute, first, storage.read_revision)
        self.assertEqual(self.manager.execute(second, storage.read_revision), 0)

    def test_structural_open_refusal_preserves_current_session(self):
        token = self.open()
        for profile_id, password, code in (("../bad", None, "profile.unavailable"),
                                           (self.protected.id, "bad password", "password.policy"),
                                           (self.plain.id, False, "password.policy")):
            self.refused(code, self.manager.open, profile_id, password)
            self.assertEqual(self.manager.execute(token, storage.read_revision), 0)

    def test_failed_switch_credentials_missing_damage_and_incompatibility_preserves_files(self):
        damaged = profiles.create_profile(self.lock, "Damaged", None, "EUR")
        incompatible = profiles.create_profile(self.lock, "Incompatible", None, "EUR")
        (self.lock.profiles_dir / (damaged.id + ".db")).write_bytes(b"synthetic damage")
        with closing(profiles.open_profile(self.lock, incompatible.id, None)) as c:
            c.execute("PRAGMA user_version=2")
        cases = [(self.protected.id, "WrongSynthetic-42!", "profile.credentials"),
                 (self.protected.id, None, "profile.credentials"),
                 (self.plain.id, PASSWORD, "profile.credentials"),
                 ("0" * 32, None, "profile.unavailable"),
                 (damaged.id, None, "profile.damaged"),
                 (incompatible.id, None, "profile.incompatible")]
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.lock.profiles_dir.iterdir()}
        for profile_id, password, code in cases:
            token = self.open()
            self.refused(code, self.manager.open, profile_id, password)
            self.assertIsNone(self.manager.state().profile_id)
            self.refused("session.stale", self.manager.activity, token)
        after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.lock.profiles_dir.iterdir()}
        self.assertEqual(before, after)

    def test_token_refusals_never_access_sql_or_refresh_activity(self):
        token = self.open(True)
        connection = self.manager._connection
        statements = []
        connection.set_trace_callback(statements.append)
        for invalid in (None, "", "0" * 64, b"x" * 64, 7, False, "\u00e9" * 64, "\ud800" * 64):
            before = self.manager._last_activity
            self.clock.value += 1
            self.refused("session.required" if invalid is None else "session.stale",
                         self.manager.execute, invalid, storage.read_revision)
            self.assertEqual(self.manager._last_activity, before)
        self.assertEqual(statements, [])
        self.assertEqual(self.manager.execute(token, storage.read_revision), 0)

    def test_real_lock_loss_revokes_closes_and_never_opens_again(self):
        self.open()
        c = self.manager._connection
        self.lock.release()
        with patch.object(profiles, "open_profile") as opening:
            self.refused("internal", self.manager.state)
            self.refused("session.unavailable", self.manager.open, self.plain.id, None)
            opening.assert_not_called()
        self.assertTrue(c.closed)
        self.assertIsNone(self.manager._token)

    def test_terminal_shutdown_retains_external_instance_lock(self):
        token = self.open()
        c = self.manager._connection
        self.manager.shutdown()
        self.manager.shutdown()
        self.assertTrue(c.closed and self.lock.held)
        for action in (lambda:self.manager.open(self.plain.id, None), lambda:self.manager.activity(token),
                       self.manager.expire, self.manager.state):
            self.refused("session.unavailable", action)
        with self.assertRaises(StorageError) as second:
            profiles.acquire_instance_lock(self.lock.data_dir)
        self.assertEqual(second.exception.code, "instance.locked")

    def test_post_open_token_and_clock_faults_close_owned_handle(self):
        native_factory = self.manager._take_connection
        for point in ("token", "clock"):
            handles = []
            def take(*args, **kwargs):
                c = native_factory(*args, **kwargs)
                handles.append(c)
                return c
            target = patch.object(session.secrets, "token_hex", side_effect=RuntimeError("synthetic secret")) \
                if point == "token" else patch.object(self.manager, "_clock", side_effect=RuntimeError("synthetic secret"))
            with patch.object(self.manager, "_take_connection", side_effect=take), target:
                self.refused("internal", self.open)
            self.assertTrue(handles[0].closed)
            self.assertIsNone(self.manager.state().profile_id)

    def test_open_validation_configuration_fault_already_has_an_owner(self):
        handles = []
        factory = self.manager._take_connection
        def take(*args, **kwargs):
            c = factory(*args, **kwargs)
            handles.append(c)
            return c
        with patch.object(self.manager, "_take_connection", side_effect=take), \
             patch.object(storage, "_configure_session", side_effect=RuntimeError("synthetic private path")):
            self.refused("internal", self.open)
        self.assertEqual(len(handles), 1)
        self.assertTrue(handles[0].closed)

    def test_native_connection_open_write_read_close_in_distinct_threads_both_kinds(self):
        for protected in (False, True):
            release = threading.Event()
            jobs, values, identifiers = [], [], []
            def held(action):
                ready = threading.Event()
                def work():
                    identifiers.append(threading.get_ident())
                    try:
                        values.append(action())
                    finally:
                        ready.set()
                    self.assertTrue(release.wait(WAIT))
                jobs.append(self.start(work))
                self.assertTrue(ready.wait(WAIT))
            try:
                held(lambda:self.open(protected))
                token = values[0]
                held(lambda:self.seed(token))
                self.assertEqual(values[1], 3)
                held(lambda:self.manager.execute(token, ledger.list_movements))
                self.assertEqual(len(values[2].movements), 3)
                held(lambda:self.manager.close(token))
                # Keep all four workers alive: OS thread-id reuse cannot turn
                # this into an accidental same-thread test.
                self.assertEqual(len(set(identifiers)), 4)
            finally:
                release.set()
                for job in jobs:
                    _, errors = self.join(job)
                    self.assertFalse(errors)
            observed = self.oracle(protected)
            self.assertEqual(len(observed["transactions"]), 3)

    def test_native_serialization_real_transaction_prevents_waiting_sql(self):
        token = self.open()
        entered, release = threading.Event(), threading.Event()
        self.manager._engine_lock = observed = ObservedLock()
        order = []
        def first(c):
            def writing(db):
                db.execute("UPDATE meta SET lock_minutes=30")
                order.append("first SQL")
                entered.set()
                self.assertTrue(release.wait(WAIT))
            result = storage.write(c, 0, writing)
            order.append("first committed")
            return result
        first_job = self.start(lambda:self.manager.execute(token, first))
        self.assertTrue(entered.wait(WAIT))
        observed.attempted.clear()
        def second(c):
            order.append("second SQL")
            observed.attempted.set()  # also observe an incorrect entry that bypassed the lock
            return storage.read_revision(c)
        second_job = self.start(lambda:self.manager.execute(token, second))
        try:
            self.assertTrue(observed.attempted.wait(WAIT))
            self.assertEqual(order, ["first SQL"])
        finally:
            release.set()
            first_result, first_errors = self.join(first_job)
            second_result, second_errors = self.join(second_job)
        self.assertFalse(first_errors or second_errors)
        self.assertEqual(first_result, [1])
        self.assertEqual(second_result, [1])
        self.assertEqual(order, ["first SQL", "first committed", "second SQL"])

    def test_concurrent_close_switch_expire_shutdown_wait_for_native_commit(self):
        for action in ("close", "switch", "expire", "shutdown"):
            with self.subTest(action=action):
                if action == "shutdown":
                    self.manager = session.SessionManager(self.lock, clock=self.clock)
                token = self.open(True)
                c = self.manager._connection
                revision = self.manager.execute(token, storage.read_revision)
                self.manager._engine_lock = observed = ObservedLock()
                entered, release = threading.Event(), threading.Event()
                def writing(db):
                    def update(connection):
                        connection.execute("UPDATE meta SET lock_minutes=15")
                        entered.set()
                        self.assertTrue(release.wait(WAIT))
                    return storage.write(db, revision, update)
                first = self.start(lambda:self.manager.execute(token, writing))
                self.assertTrue(entered.wait(WAIT))
                observed.attempted.clear()
                if action == "expire": self.clock.value += 900
                operations = {"close":lambda:self.manager.close(token), "switch":lambda:self.open(),
                              "expire":self.manager.expire, "shutdown":self.manager.shutdown}
                second = self.start(operations[action])
                try:
                    self.assertTrue(observed.attempted.wait(WAIT))
                    self.assertFalse(c.closed)
                finally:
                    release.set()
                    results, errors = self.join(first)
                    _, other_errors = self.join(second)
                self.assertFalse(errors or other_errors)
                self.assertEqual(results, [revision + 1])
                self.assertTrue(c.closed)
                self.oracle(True)

    def test_waiting_token_is_rechecked_after_switch(self):
        token = self.open()
        self.manager._engine_lock = observed = ObservedLock()
        with observed.lock:
            observed.attempted.clear()
            job = self.start(lambda:self.manager.execute(token, lambda c:self.fail("stale work ran")))
            self.assertTrue(observed.attempted.wait(WAIT))
            # Simulate the already-admitted switch while holding the SAME lock.
            self.manager._open(self.protected.id, PASSWORD)
        _, errors = self.join(job)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], StorageError)
        self.assertEqual(errors[0].code, "session.stale")

    def test_successful_switch_releases_the_only_previous_handle(self):
        token = self.open()
        old = self.manager._connection
        _, errors = self.join(self.start(lambda:self.open(True)))
        self.assertFalse(errors, "A valid switch must finish after closing the old handle")
        self.assertTrue(old.closed)
        self.refused("session.stale", self.manager.activity, token)

    def test_civil_clock_changes_do_not_affect_monotonic_inactivity(self):
        token = self.open(True)
        with patch.object(session.time, "time", return_value=-10**12):
            self.clock.value += 899
            self.assertFalse(self.manager.expire())
        with patch.object(session.time, "time", return_value=10**12):
            self.clock.value += 1
            self.refused("session.expired", self.manager.activity, token)

    def test_all_inclusive_timeout_thresholds_and_default(self):
        for minutes in (5, 15, 150, 240):
            with self.subTest(minutes=minutes):
                with closing(profiles.open_profile(self.lock, self.protected.id, PASSWORD)) as c:
                    c.execute("UPDATE meta SET lock_minutes=?", (minutes,))
                token = self.open(True)
                self.assertEqual(self.manager.state().lock_minutes, minutes)
                c = self.manager._connection
                admitted = self.clock.value
                self.clock.value = admitted + minutes * 60 - 0.01
                self.assertFalse(self.manager.expire())
                # Absolute endpoints avoid cumulative float drift across samples.
                self.clock.value = admitted + minutes * 60
                self.refused("session.expired", self.manager.activity, token)
                self.assertTrue(c.closed)
                self.clock.value += 1
                self.refused("session.expired", self.manager.execute, token, storage.read_revision)
                self.assertFalse(self.manager.expire())

    def test_plain_profile_never_expires_and_lifecycle_preserves_all_typed_rows(self):
        for protected in (False, True):
            token = self.open(protected)
            self.seed(token)
            before = self.manager.execute(token, snapshot)
            self.manager.activity(token)
            if protected:
                self.clock.value += 900
                self.assertTrue(self.manager.expire())
                self.refused("session.expired", self.manager.activity, token)
            else:
                self.clock.value += 10**9
                self.assertFalse(self.manager.expire())
                self.manager.close(token)
            self.assertEqual(self.oracle(protected), before)
            new = self.open(protected)
            self.refused("session.stale", self.manager.activity, token)
            self.manager.close(new)

    def test_real_activity_renews_polling_and_rejected_requests_do_not(self):
        token = self.open(True)
        self.clock.value += 400
        self.manager.activity(token)
        self.clock.value += 400
        self.manager.execute(token, storage.read_revision)
        admitted = self.manager._last_activity
        self.clock.value += 800
        self.manager.execute(token, storage.read_revision, user_activity=False)
        self.manager.state()
        self.manager.expire()
        self.refused("data.invalid", self.manager.execute, token, None)
        self.refused("data.invalid", self.manager.execute, token, storage.read_revision, user_activity=1)
        self.assertEqual(self.manager._last_activity, admitted)
        self.clock.value += 100
        self.refused("session.expired", self.manager.activity, token)

    def test_long_commit_and_healthy_rollback_finish_without_end_refresh(self):
        for rollback in (False, True):
            token = self.open(True)
            before = self.manager.execute(token, snapshot)
            revision = self.manager.execute(token, storage.read_revision)
            admitted = self.clock.value
            def work(c):
                def update(db):
                    db.execute("UPDATE meta SET lock_minutes=15")
                    self.clock.value += 900
                    if rollback: raise StorageError("data.invalid", "Synthetic refused operation")
                return storage.write(c, revision, update)
            if rollback:
                self.refused("data.invalid", self.manager.execute, token, work)
            else:
                self.assertEqual(self.manager.execute(token, work), revision + 1)
            self.assertEqual(self.manager._last_activity, admitted)
            ran = []
            self.refused("session.expired", self.manager.execute, token, lambda c:ran.append(True))
            self.assertEqual(ran, [])
            observed = self.oracle(True)
            if rollback: self.assertEqual(observed, before)

    def test_healthy_domain_rollback_preserves_primary_and_allows_next_thread(self):
        token = self.open()
        self.seed(token)
        before = self.manager.execute(token, snapshot)
        revision = self.manager.execute(token, storage.read_revision)
        primary = StorageError("data.invalid", "Synthetic domain refusal")
        def operation(c):
            def update(db):
                db.execute("UPDATE meta SET lock_minutes=60")
                raise primary
            return storage.write(c, revision, update)
        self.clock.value += 10
        error = self.refused("data.invalid", self.manager.execute, token, operation)
        self.assertIs(error, primary)
        self.assertEqual(self.manager._last_activity, self.clock.value)
        result, errors = self.join(self.start(lambda:self.manager.execute(token, snapshot)))
        self.assertFalse(errors)
        self.assertEqual(result, [before])

    def test_long_financial_transaction_queued_request_expires_after_commit_or_rollback(self):
        for rollback in (False, True):
            token = self.open(True)
            if not rollback: self.seed(token)
            before = self.manager.execute(token, snapshot)
            revision = self.manager.execute(token, storage.read_revision)
            product_id = self.manager.execute(token, lambda c:c.execute("SELECT id FROM products ORDER BY name").fetchone()[0])
            entered, release = threading.Event(), threading.Event()
            self.manager._engine_lock = observed = ObservedLock()
            native_write = storage.write
            def held_write(c, expected, operation):
                def inside(db):
                    operation(db)  # actual ledger INSERT, inside the SQLite transaction
                    self.clock.value += self.manager._lock_minutes * 60
                    entered.set()
                    self.assertTrue(release.wait(WAIT))
                    if rollback: raise StorageError("data.invalid", "Synthetic rollback")
                return native_write(c, expected, inside)
            with patch.object(storage, "write", side_effect=held_write):
                first = self.start(lambda:self.manager.execute(token, lambda c:ledger.save_movement(c, revision,
                    product_id=product_id, kind="expense", amount_minor=19, date="2026-11-27", description="Long expense")))
                self.assertTrue(entered.wait(WAIT))
                observed.attempted.clear()
                ran = []
                second = self.start(lambda:self.manager.execute(token, lambda c:ran.append(True)))
                try:
                    self.assertTrue(observed.attempted.wait(WAIT))
                finally:
                    release.set()
                    results, errors = self.join(first)
                    _, waiting_errors = self.join(second)
            self.assertEqual(ran, [])
            self.assertEqual([e.code for e in waiting_errors], ["session.expired"])
            after = self.oracle(True)
            if rollback:
                self.assertEqual([e.code for e in errors], ["data.invalid"])
                self.assertEqual(after, before)
            else:
                self.assertFalse(errors)
                self.assertEqual(results[0].revision, revision + 1)
                self.assertEqual(len(after["transactions"]), len(before["transactions"]) + 1)

    def test_prepublication_failure_with_unconfirmed_close_blocks_all_normal_entries(self):
        handles = []
        factory = self.manager._take_connection
        def take(*args, **kwargs):
            c = factory(*args, **kwargs)
            handles.append(c)
            return c
        def close_failure(c):
            c.close_attempted = True
            raise sqlcipher3.OperationalError("Synthetic close sentinel")
        with patch.object(self.manager, "_take_connection", side_effect=take), \
             patch.object(session.secrets, "token_hex", side_effect=RuntimeError("Synthetic token sentinel")), \
             patch.object(session._SessionConnection, "close", close_failure):
            self.refused("internal", self.open)
        self.assertTrue(self.manager._terminal)
        self.assertIsNone(self.manager._token)
        self.refused("session.unavailable", self.open)
        self.manager.shutdown()
        self.assertTrue(handles[0].closed)

    def test_pending_transaction_at_entry_and_exit_is_never_committed(self):
        for when in ("entry", "exit"):
            token = self.open()
            before = self.manager.execute(token, snapshot)
            c = self.manager._connection
            def leave_open(db):
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE meta SET lock_minutes=60")
            ran = []
            if when == "entry":
                leave_open(c)  # deliberately violate the trusted caller contract
                self.refused("session.unavailable", self.manager.execute, token, lambda db:ran.append(True))
            else:
                self.refused("session.unavailable", self.manager.execute, token, leave_open)
            self.assertEqual(ran, [])
            self.assertTrue(c.closed)
            self.assertEqual(self.oracle(), before)

    def test_closed_connection_is_revoked_before_work(self):
        token = self.open()
        self.manager._connection.close()
        self.refused("session.unavailable", self.manager.execute, token, lambda c:self.fail("closed work ran"))
        self.refused("session.stale", self.manager.activity, token)
        self.assertEqual(self.manager.execute(self.open(), storage.read_revision), 0)

    def test_failed_native_rollback_close_outcomes_and_swallowed_error_both_kinds(self):
        for protected in (False, True):
            for close_fails in (False, True):
                for swallowed in (False, True):
                    with self.subTest(protected=protected, close_fails=close_fails, swallowed=swallowed):
                        self.manager = session.SessionManager(self.lock, clock=self.clock)
                        token = self.open(protected)
                        c = self.manager._connection
                        before = self.manager.execute(token, snapshot)
                        primary = StorageError("data.invalid", "Synthetic primary private sentinel")
                        native_close = session._SessionConnection.close
                        def fail_close(connection):
                            connection.close_attempted = True
                            connection.unreliable = True
                            raise sqlcipher3.OperationalError("Synthetic secondary private sentinel")
                        # SQLite's real authorizer denies ONLY native ROLLBACK.
                        c.set_authorizer(lambda action, arg1, arg2, db, source:
                                         sqlcipher3.SQLITE_DENY if action == sqlcipher3.SQLITE_TRANSACTION
                                         and arg1 == "ROLLBACK" else sqlcipher3.SQLITE_OK)
                        def operation(db):
                            def update(handle):
                                handle.execute("UPDATE meta SET lock_minutes=60")
                                raise primary
                            try:
                                storage.write(db, storage.read_revision(db), update)
                            except StorageError:
                                if not swallowed: raise
                            return "non-exception outcome"
                        context = patch.object(session._SessionConnection, "close", fail_close) if close_fails \
                            else patch.object(session._SessionConnection, "close", native_close)
                        with context:
                            error = self.refused("session.unavailable" if swallowed else "data.invalid",
                                                 self.manager.execute, token, operation)
                            if not swallowed:
                                self.assertIs(error, primary)
                                expected = session._SAFE_NOTES[1 if close_fails else 0]
                                self.assertIn(expected, error.__notes__)
                            self.assertIsNone(self.manager._token)
                            if close_fails:
                                self.assertTrue(self.manager._terminal)
                                with patch.object(profiles, "open_profile") as opening:
                                    self.refused("session.unavailable", self.open)
                                    opening.assert_not_called()
                            else:
                                self.assertTrue(c.closed)
                        if close_fails:
                            # No SQL on the set-aside connection; only the fixture releases it
                            # is not evidence of successful product close.
                            sqlcipher3.Connection.close(c)
                            c.closed = True
                            self.manager._quarantined = None
                        self.assertEqual(self.oracle(protected), before)
                        self.manager.shutdown()

    def test_close_failure_switch_expiry_explicit_and_shutdown_are_terminal(self):
        for action in ("switch", "expiry", "close", "shutdown"):
            self.manager = session.SessionManager(self.lock, clock=self.clock)
            token = self.open(True)
            c = self.manager._connection
            def failure(connection):
                connection.close_attempted = True
                raise sqlcipher3.OperationalError("Synthetic close credential sentinel")
            if action == "expiry": self.clock.value += 900
            operation = {"switch":lambda:self.open(), "expiry":self.manager.expire,
                         "close":lambda:self.manager.close(token), "shutdown":self.manager.shutdown}[action]
            with patch.object(session._SessionConnection, "close", failure), \
                 patch.object(profiles, "open_profile") as opening:
                self.refused("session.unavailable", operation)
                self.assertTrue(self.manager._terminal)
                self.refused("session.unavailable", self.manager.activity, token)
                self.refused("session.unavailable", self.open)
                opening.assert_not_called()
            self.manager.shutdown()  # final native cleanup, no operation retry
            self.assertTrue(c.closed)

    def test_close_that_completed_before_raising_allows_explicit_new_open(self):
        token = self.open()
        c = self.manager._connection
        native_close = session._SessionConnection.close
        def close_then_fail(connection):
            native_close(connection)
            raise sqlcipher3.OperationalError("Synthetic secondary sentinel")
        with patch.object(session._SessionConnection, "close", close_then_fail):
            self.refused("session.unavailable", self.manager.close, token)
        self.assertTrue(c.closed)
        self.assertFalse(self.manager._terminal)
        self.assertEqual(self.manager.execute(self.open(), storage.read_revision), 0)

    def test_interrupted_close_retains_ownership_and_does_not_swallow_interruption(self):
        token = self.open()
        c = self.manager._connection
        with patch.object(session._SessionConnection, "close", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.manager.close(token)
        self.assertTrue(self.manager._terminal)
        self.assertIs(self.manager._quarantined, c)
        self.assertIsNone(self.manager._token)
        self.refused("session.unavailable", self.open)
        self.manager.shutdown()
        self.assertTrue(c.closed)

    def test_commit_refusal_and_uncertain_nonexception_result_never_reuse_handle(self):
        token = self.open()
        c = self.manager._connection
        before = self.manager.execute(token, snapshot)
        c.set_authorizer(lambda action, arg1, arg2, db, source: sqlcipher3.SQLITE_DENY
                         if action == sqlcipher3.SQLITE_TRANSACTION and arg1 == "COMMIT" else sqlcipher3.SQLITE_OK)
        def operation(db):
            try:
                storage.write(db, 0, lambda handle:handle.execute("UPDATE meta SET lock_minutes=30"))
            except sqlcipher3.Error:
                return "uncertain outcome consumed by trusted caller"
        self.refused("session.unavailable", self.manager.execute, token, operation)
        self.assertTrue(c.closed)
        self.assertEqual(self.oracle(), before)

    def test_consumed_native_rollback_error_without_transaction_cannot_hide_unreliable_state(self):
        token = self.open()
        c = self.manager._connection
        observed = []
        def operation(db):
            try:
                db.execute("ROLLBACK")  # native refusal: no transaction exists
            except sqlcipher3.Error:
                observed.append(True)
            return "failure consumed by trusted caller"
        self.refused("session.unavailable", self.manager.execute, token, operation)
        self.assertEqual(observed, [True])
        self.assertTrue(c.closed)

    def test_confirmed_commit_then_cleanup_failure_does_not_undo_financial_result(self):
        token = self.open()
        c = self.manager._connection
        def operation(db):
            self.seed_inside_connection(db)
            db.close()
            raise sqlcipher3.OperationalError("Synthetic cleanup private sentinel")
        error = self.refused("internal", self.manager.execute, token, operation)
        self.assertIn("completed work is not undone", str(error))
        self.assertTrue(c.closed)
        self.assertEqual(len(self.oracle()["transactions"]), 1)

    def seed_inside_connection(self, c):
        revision = settings.save_settings(c, 0, product_layout=settings.ProductLayout(groups=[],
            ungrouped_products=[settings.ProductInput(name="Only", type="cash")], ungrouped_position=0))
        product_id = c.execute("SELECT id FROM products").fetchone()[0]
        ledger.save_movement(c, revision, product_id=product_id, kind="income", amount_minor=99,
                             date="2026-11-27", description="Synthetic income")

    def test_exception_graph_and_standard_traceback_never_expose_private_sentinels(self):
        token = self.open(True)
        sentinel = "PRIVATE-SQL-PATH-PASSWORD-SENTINEL"
        def operation(c):
            try:
                raise OSError(sentinel)
            except OSError as cause:
                error = StorageError("data.invalid", sentinel)
                error.add_note(sentinel)
                raise error from cause
        error = self.refused("data.invalid", self.manager.execute, token, operation)
        representations = (str(error), repr(error), repr(error.args), repr(error.__notes__),
                           "".join(traceback.format_exception(error)))
        self.assertTrue(all(sentinel not in text and token not in text and PASSWORD not in text
                            for text in representations))
        self.assertIsNone(error.__context__)
        self.assertIsNone(error.__cause__)
        self.assertEqual(self.manager.execute(token, storage.read_revision), 0)

    def test_opt_in_preserves_default_thread_checks_transients_and_pragmas(self):
        with closing(profiles.open_profile(self.lock, self.plain.id, None)) as ordinary:
            _, errors = self.join(self.start(lambda:ordinary.execute("SELECT 1").fetchall()))
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], sqlcipher3.ProgrammingError)
            self.assertNotIsInstance(ordinary, session._SessionConnection)
        native = sqlcipher3.connect
        options = []
        def connect(*args, **kwargs):
            options.append((args[0], dict(kwargs)))
            return native(*args, **kwargs)
        with patch.object(storage.sqlcipher3, "connect", side_effect=connect):
            token = self.open(True)
        opted = [(uri, kw) for uri, kw in options if kw.get("check_same_thread") is False]
        self.assertEqual(len(opted), 1)
        self.assertTrue(opted[0][0].endswith("?mode=rw"))
        for uri, kw in options:
            if "mode=ro" in uri: self.assertNotIn("check_same_thread", kw)
        values = self.manager.execute(token, lambda c: tuple(c.execute("PRAGMA " + name).fetchone()[0]
            for name in ("foreign_keys", "recursive_triggers", "synchronous", "journal_mode", "user_version")))
        self.assertEqual(values, (1, 0, 2, "delete", 1))

    def test_wcag_ten_explicit_renewals_preserve_deadline_duration_and_all_rows(self):
        token = self.open(True)
        before = self.manager.execute(token, snapshot, user_activity=False)
        for cycle in range(10):
            with self.subTest(cycle=cycle):
                self.clock.value += 840
                admission = self.manager._last_activity
                self.manager.execute(token, storage.read_revision, user_activity=False)
                self.manager.state()
                self.assertEqual(self.manager._last_activity, admission, "passive observation does not extend")
                self.manager.activity(token)
                self.assertEqual(self.manager._last_activity, self.clock.value)
                self.assertEqual(self.manager.state().lock_minutes, 15)
                self.assertEqual(self.manager.execute(token, snapshot, user_activity=False), before)
        self.clock.value += 900
        self.refused("session.expired", self.manager.activity, token)
        self.assertIsNone(self.manager._token)
        self.refused("session.expired", self.manager.activity, token)

    def test_wcag_waiting_activity_rechecks_expiry_close_and_replacement(self):
        for loss in ("expiry", "close", "replacement"):
            with self.subTest(loss=loss):
                token = self.open(True)
                self.manager._engine_lock = observed = ObservedLock()
                with observed.lock:
                    observed.attempted.clear()
                    job = self.start(lambda: self.manager.activity(token))
                    self.assertTrue(observed.attempted.wait(WAIT))
                    # Observe the real, serialized admission after the session has changed.
                    if loss == "expiry":
                        self.clock.value += 900
                    elif loss == "close":
                        self.manager._close(token)
                    else:
                        self.manager._open(self.plain.id, None)
                    admission = self.manager._last_activity
                _, errors = self.join(job)
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], StorageError)
                self.assertEqual(errors[0].code, "session.expired" if loss == "expiry" else "session.stale")
                self.assertEqual(self.manager._last_activity, admission, "rejected old request cannot renew any session")


if __name__ == "__main__":
    unittest.main()
