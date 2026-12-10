"""Opening a profile together with its automatic backup, using synthetic profiles only."""
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
import hashlib
import errno
import json
import os
import subprocess
import sys
import tempfile
import threading
import traceback
import unittest
import zipfile
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sqlcipher3
from pecunia import backup, ledger, plans, profiles, session, settings, storage
from tests.test_avatar import png
from tests.test_session import Clock, ObservedLock, snapshot

PASSWORD = "SyntheticAccess-76!"
NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)
WAIT = 30


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = profiles.acquire_instance_lock(self.root / "private")
        self.addCleanup(self.lock.release)
        self.clock = Clock()
        self.clock.value = 100.0
        self.manager = session.SessionManager(self.lock, clock=self.clock)
        self.addCleanup(self.cleanup_manager)
        self.entries = {}
        self.utc = patch.object(backup, "_auto_now", return_value=NOW)
        self.utc.start()
        self.addCleanup(self.utc.stop)

    def cleanup_manager(self):
        if self.lock.held:
            self.manager.shutdown()
        for connection in (self.manager._connection, self.manager._quarantined):
            if connection is not None and not connection.closed:
                # Only the fixture releases the connection after an injected close failure; this proves nothing about
                # the product.
                sqlcipher3.Connection.close(connection)
                connection.closed = True

    def entry(self, protected=False):
        if protected not in self.entries:
            self.entries[protected] = profiles.create_profile(
                self.lock, "Protected" if protected else "Plain", PASSWORD if protected else None,
                "CHF" if protected else "USD")
        return self.entries[protected]

    def opened(self, protected=False):
        entry = self.entry(protected)
        return self.manager.open_with_backup_status(entry.id, PASSWORD if protected else None)

    def configure(self, token, *, enabled=True, copies=3, folder=None):
        return self.manager.execute(token, lambda c: backup.save_backup_settings(
            c, auto_enabled=enabled, frequency="daily", copies=copies, folder=folder), user_activity=False)

    def seed(self, token):
        def populate(connection):
            revision = settings.save_settings(connection, storage.read_revision(connection),
                product_layout=settings.ProductLayout(groups=[], ungrouped_products=[
                    settings.ProductInput(name="Account", type="checking"),
                    settings.ProductInput(name="Cash", type="cash")], ungrouped_position=0))
            first, second = [r[0] for r in connection.execute("SELECT id FROM products ORDER BY name")]
            saved = ledger.save_movement(connection, revision, product_id=first, kind="expense", amount_minor=3000,
                                        date="2026-11-26", description="Synthetic expense")
            pair = ledger.save_transfer(connection, saved.revision, from_product_id=first, to_product_id=second,
                                        amount_minor=500, date="2026-11-26", description="Synthetic transfer")
            plans.save_plan(connection, pair.revision, product_id=first, kind="income", amount_minor=2000,
                            date="2026-12-01", description="Synthetic plan")
            return snapshot(connection)
        return self.manager.execute(token, populate, user_activity=False)

    def refused(self, code, operation, *args, **kwargs):
        with self.assertRaises(storage.StorageError) as caught:
            operation(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def start(self, action):
        values, errors = [], []
        def run():
            try: values.append(action())
            except BaseException as error: errors.append(error)
        thread = threading.Thread(target=run)
        thread.start()
        return thread, values, errors

    def join(self, job):
        job[0].join(WAIT)
        self.assertFalse(job[0].is_alive(), "Owned thread did not finish")
        return job[1], job[2]

    def run_backup(self, token):
        try:
            return self.manager.run_auto_backup(token)
        except Exception:
            self.fail("An admitted automatic backup unexpectedly raised instead of returning its native outcome")

    def oracle(self, entry, password):
        with closing(profiles.open_profile(self.lock, entry.id, password)) as connection:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(connection.execute("PRAGMA cipher_integrity_check").fetchall(), [])
            return snapshot(connection)

    def test_invalid_create_arguments_preserve_the_existing_native_session(self):
        opened = self.opened()
        token, connection = opened.session.session_id, self.manager._connection
        before = snapshot(connection)
        original_files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.lock.profiles_dir.iterdir()}
        cases = [dict(name=" "), dict(password=False), dict(password=""), dict(currency_code="JPY"),
                 dict(avatar_png=b"invalid PNG"), dict(name=None)]
        for changes in cases:
            arguments = dict(name="New", password=None, currency_code="EUR", avatar_png=None)
            arguments.update(changes)
            with self.subTest(fields=list(changes)):
                with self.assertRaises(storage.StorageError):self.manager.create_and_open(**arguments)
                self.assertIs(self.manager._connection, connection)
                self.assertFalse(connection.closed)
                self.assertEqual(self.manager.execute(token, snapshot, user_activity=False), before)
                self.assertEqual({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.lock.profiles_dir.iterdir()}, original_files)

    def test_duplicate_name_is_a_started_switch_without_compensation(self):
        opened = self.opened()
        old = self.manager._connection
        before = self.oracle(self.entry(), None)
        self.refused("profile.name_conflict", self.manager.create_and_open, "Plain", None, "USD")
        self.assertTrue(old.closed)
        self.assertIsNone(self.manager.state().profile_id)
        self.refused("session.stale", self.manager.run_auto_backup, opened.session.session_id)
        self.assertEqual([e.id for e in profiles.list_profiles(self.lock)], [opened.profile_id])
        self.assertEqual(self.oracle(self.entry(), None), before)

    def test_old_native_handle_closes_before_creation_and_same_profile_reopens_fresh(self):
        opened = self.opened()
        old, token = self.manager._connection, opened.session.session_id
        create = profiles.create_profile;observed = []
        def after_close(*args, **kwargs):
            observed.append((old.closed, self.manager._token is None))
            return create(*args, **kwargs)
        with patch.object(profiles, "create_profile", after_close):
            created = self.manager.create_and_open("New owner", None, "GBP")
        self.assertEqual(observed, [(True, True)])
        self.assertTrue(created.created and created.opened)
        self.refused("session.stale", self.manager.run_auto_backup, token)
        current = self.manager._connection
        reopened = self.manager.open_with_backup_status(created.profile_id, None)
        self.assertTrue(current.closed)
        self.assertNotEqual(reopened.session.session_id, created.session.session_id)
        self.assertTrue(self.lock.held)

    def test_confirmed_creation_survives_real_final_open_failure(self):
        native_create = profiles.create_profile
        native_configure = storage._configure_session
        committed, handles = [], []
        take = self.manager._take_connection
        def created(*args, **kwargs):
            entry = native_create(*args, **kwargs)
            committed.append(entry)
            return entry
        def configure(*args, **kwargs):
            if committed:raise storage.StorageError("storage.io", "PRIVATE opening failure")
            return native_configure(*args, **kwargs)
        def owned(*args, **kwargs):
            connection = take(*args, **kwargs);handles.append(connection);return connection
        with patch.object(profiles, "create_profile", created), patch.object(storage, "_configure_session", configure), \
             patch.object(self.manager, "_take_connection", owned):
            result = self.manager.create_and_open("Created despite failed access", PASSWORD, "CHF")
        self.assertTrue(result.created)
        self.assertFalse(result.opened)
        self.assertIsNone(result.session)
        self.assertIsNone(result.backup_due)
        self.assertEqual(result.error_code, "storage.io")
        self.assertEqual(result.profile_id, committed[0].id)
        self.assertTrue(PASSWORD not in repr(result) and "PRIVATE" not in repr(result))
        self.assertEqual(len(handles), 1)
        self.assertTrue(handles[0].closed)
        self.assertEqual([p.id for p in profiles.list_profiles(self.lock)], [committed[0].id])
        opened = self.manager.open_with_backup_status(result.profile_id, PASSWORD)
        self.assertTrue(opened.opened)
        self.assertEqual(self.manager.execute(opened.session.session_id, storage.read_revision, user_activity=False), 0)

    def test_uncertain_creation_is_never_reported_confirmed_or_retried(self):
        create = profiles.create_profile
        committed = []
        def uncertain(*args, **kwargs):
            committed.append(create(*args, **kwargs))
            raise storage.StorageError("storage.io", "PRIVATE uncertain publication")
        with patch.object(profiles, "create_profile", uncertain):
            self.refused("storage.io", self.manager.create_and_open, "Uncertain", None, "EUR")
        self.assertEqual(len(committed), 1)
        self.assertIsNone(self.manager.state().profile_id)
        self.assertEqual([p.id for p in profiles.list_profiles(self.lock)], [committed[0].id])
        with closing(profiles.open_profile(self.lock, committed[0].id, None)) as connection:
            self.assertEqual(storage.read_revision(connection), 0)

    def test_unconfirmed_old_close_blocks_create_and_open_without_new_files(self):
        opened = self.opened()
        connection = self.manager._connection
        before = {p.name:p.read_bytes() for p in self.lock.profiles_dir.iterdir()}
        def fail_close(handle):
            handle.close_attempted = True;handle.unreliable = True
            raise sqlcipher3.OperationalError("PRIVATE close")
        with patch.object(session._SessionConnection, "close", fail_close), \
             patch.object(profiles, "create_profile", side_effect=AssertionError("create after uncertain close")), \
             patch.object(profiles, "open_profile", side_effect=AssertionError("open after uncertain close")):
            self.refused("session.unavailable", self.manager.create_and_open, "Must not create", None, "EUR")
            self.refused("session.unavailable", self.manager.open_with_backup_status, opened.profile_id, None)
        self.assertIs(self.manager._quarantined, connection)
        self.assertIsNone(self.manager._token)
        self.assertTrue(self.lock.held)
        self.assertEqual({p.name:p.read_bytes() for p in self.lock.profiles_dir.iterdir()}, before)

    def test_due_consultation_failure_is_not_false_or_a_failed_open(self):
        entry = self.entry()
        with patch.object(backup, "read_backup_settings", side_effect=OSError("PRIVATE consultation")), \
             patch.object(backup, "run_auto_backup", side_effect=AssertionError("consultation ran backup")):
            result = self.manager.open_with_backup_status(entry.id, None)
        self.assertTrue(result.opened)
        self.assertIsNone(result.backup_due)
        self.assertEqual(result.error_code, "internal")
        self.assertIsNotNone(result.session)
        self.assertEqual(self.manager.execute(result.session.session_id, storage.read_revision, user_activity=False), 0)
        self.assertTrue("PRIVATE" not in repr(result))

    def test_due_consultation_closing_handle_returns_no_revoked_token(self):
        entry = self.entry()
        def closed(connection):
            connection.close()
            raise storage.StorageError("storage.io", "PRIVATE closed consultation")
        with patch.object(backup, "read_backup_settings", closed):
            result = self.manager.open_with_backup_status(entry.id, None)
        self.assertTrue(result.opened)
        self.assertIsNone(result.backup_due)
        self.assertIsNone(result.session)
        self.assertEqual(result.error_code, "storage.io")
        self.assertIsNone(self.manager.state().profile_id)
        self.assertFalse((self.lock.data_dir / "backups").exists())

    def test_actual_settings_and_deadline_are_reread_after_informational_access(self):
        entry = self.entry()
        with closing(profiles.open_profile(self.lock, entry.id, None)) as connection:
            backup.save_backup_settings(connection, auto_enabled=True, frequency="daily", copies=3, folder=None)
        access = self.opened()
        token = access.session.session_id
        self.assertTrue(access.backup_due)
        self.configure(token, enabled=False)
        self.assertEqual(self.run_backup(token).backup_result.status, "disabled")
        self.configure(token)
        for last in ("2026-11-26T12:00:00Z", "2026-11-28T12:00:00Z", "2020-01-01T00:00:00Z"):
            self.manager.execute(token, lambda c:c.execute("UPDATE backup_settings SET last_success_at=?", (last,)).rowcount,
                                 user_activity=False)
            result = self.run_backup(token)
            self.assertEqual(result.backup_result.status, "completed")
            self.assertEqual(self.run_backup(token).backup_result.status, "not_due")

    def test_disabled_not_due_have_no_io_writes_retention_or_activity_refresh(self):
        opened = self.opened(True)
        token, connection = opened.session.session_id, self.manager._connection
        for enabled in (False, True):
            self.configure(token, enabled=enabled)
            connection.execute("UPDATE backup_settings SET last_success_at='2026-11-27T11:59:59Z'")
            before = snapshot(connection);activity = self.manager._last_activity
            self.clock.value += 10
            queries = [];connection.set_trace_callback(queries.append)
            with patch.object(backup, "_auto_destination", side_effect=AssertionError("no-op destination")), \
                 patch.object(backup, "create_profile_backup", side_effect=AssertionError("no-op archive")), \
                 patch.object(backup, "_rotate_auto_backups", side_effect=AssertionError("no-op retention")):
                result = self.run_backup(token)
            connection.set_trace_callback(None)
            self.assertEqual(result.backup_result.status, "not_due" if enabled else "disabled")
            self.assertTrue(result.session_available)
            self.assertEqual(snapshot(connection), before)
            self.assertEqual(self.manager._last_activity, activity)
            self.assertFalse(any(q.upper().startswith(("BEGIN", "INSERT", "UPDATE", "DELETE", "COMMIT")) for q in queries))
        self.assertFalse((self.lock.data_dir / "backups").exists())

    def test_retention_is_reached_only_through_native_confirmed_automatic_backup(self):
        opened = self.opened();token = opened.session.session_id
        self.configure(token, copies=1)
        self.assertEqual(self.run_backup(token).backup_result.status, "completed")
        connection = self.manager._connection
        folder, name = connection.execute("SELECT folder,file_name FROM auto_backup_copies").fetchone()
        old = Path(folder) / name
        sentinel = Path(folder) / "manual.pecunia";sentinel.write_bytes(b"Synthetic manual sentinel")
        before = snapshot(connection)
        with patch.object(backup, "_auto_now", return_value=NOW+timedelta(days=1)):
            result = self.run_backup(token)
        self.assertEqual(result.backup_result.status, "completed")
        self.assertTrue(result.session_available)
        self.assertFalse(old.exists())
        registered = connection.execute("SELECT file_name FROM auto_backup_copies").fetchall()
        self.assertEqual(len(registered), 1);self.assertNotEqual(registered[0][0], name)
        self.assertTrue((Path(folder)/registered[0][0]).is_file())
        self.assertEqual(sentinel.read_bytes(), b"Synthetic manual sentinel")
        after = snapshot(connection)
        for table, rows in before.items():
            if table not in ("backup_settings", "auto_backup_copies"):self.assertEqual(after[table], rows, table)

    def test_backup_errors_keep_a_healthy_session_and_financial_rows(self):
        opened = self.opened();token = opened.session.session_id;connection = self.manager._connection
        before = self.seed(token)
        self.configure(token, folder=str(self.root / "missing"))
        result = self.run_backup(token)
        self.assertEqual(result.backup_result.status, "failed")
        self.assertTrue(result.session_available)
        self.configure(token)
        native_open = Path.open;folder = self.lock.data_dir / "backups" / opened.profile_id
        def full(path, *args, **kwargs):
            if path.parent == folder and ".tmp-" in path.name:raise OSError(errno.ENOSPC, "PRIVATE disk full")
            return native_open(path, *args, **kwargs)
        with patch.object(Path, "open", full):result = self.run_backup(token)
        self.assertEqual(result.backup_result.status, "failed")
        self.assertTrue(result.session_available)
        self.assertFalse(list(folder.glob("*.pecunia")))
        self.assertEqual(self.manager.execute(token, storage.read_revision, user_activity=False), 4)
        after = snapshot(connection)
        for table, rows in before.items():
            if table not in ("backup_settings", "auto_backup_copies"):self.assertEqual(after[table], rows, table)
        self.assertTrue("PRIVATE" not in repr(result))

    def test_filesystem_retention_warning_does_not_revoke_a_healthy_connection(self):
        opened = self.opened();token = opened.session.session_id;self.configure(token, copies=1)
        self.run_backup(token)
        connection = self.manager._connection
        folder, name = connection.execute("SELECT folder,file_name FROM auto_backup_copies").fetchone()
        old = Path(folder)/name;unlink = Path.unlink
        def denied(path, *args, **kwargs):
            if path == old:raise PermissionError("PRIVATE retention unlink")
            return unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", denied), patch.object(backup, "_auto_now", return_value=NOW+timedelta(days=1)):
            result = self.run_backup(token)
        self.assertEqual(result.backup_result.status, "completed")
        self.assertIn("backup.retention_incomplete", result.backup_result.warnings)
        self.assertTrue(result.session_available)
        self.assertTrue(old.exists())
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM auto_backup_copies").fetchone()[0], 2)
        self.assertEqual(backup.read_backup_settings(connection).last_success_at, "2026-11-28T12:00:00Z")

    def test_each_composed_entry_acquires_one_real_nonreentrant_lock(self):
        class Counted(ObservedLock):
            count = 0
            def __enter__(self):
                self.count += 1
                return super().__enter__()
        self.manager._engine_lock = observed = Counted()
        result = self.manager.create_and_open("One admission", None, "EUR")
        self.assertEqual(observed.count, 1)
        result = self.manager.open_with_backup_status(result.profile_id, None)
        self.assertEqual(observed.count, 2)
        self.assertEqual(self.run_backup(result.session.session_id).backup_result.status, "disabled")
        self.assertEqual(observed.count, 3)
        self.assertIs(self.manager._engine_lock, observed)

    def test_composed_creation_and_due_cannot_interleave_with_a_native_switch(self):
        for protected in (False, True):
            with self.subTest(protected=protected):
                other = self.entry(not protected)
                self.manager._engine_lock = observed = ObservedLock()
                entered, release = threading.Event(), threading.Event()
                native = backup.read_backup_settings;seen = []
                def consultation(connection):
                    if not seen:
                        seen.append((self.manager._profile_id, connection))
                        entered.set();self.assertTrue(release.wait(WAIT))
                    return native(connection)
                with patch.object(backup, "read_backup_settings", consultation):
                    first = self.start(lambda:self.manager.create_and_open("Composed " + str(protected),
                                       PASSWORD if protected else None, "CHF" if protected else "EUR"))
                    self.assertTrue(entered.wait(WAIT))
                    observed.attempted.clear()
                    second = self.start(lambda:self.manager.open_with_backup_status(other.id, PASSWORD if not protected else None))
                    try:
                        self.assertTrue(observed.attempted.wait(WAIT))
                        self.assertFalse(second[1] or second[2])
                        self.assertFalse(seen[0][1].closed)
                    finally:
                        release.set();one, first_errors = self.join(first);two, second_errors = self.join(second)
                self.assertFalse(first_errors or second_errors)
                self.assertEqual(one[0].profile_id, seen[0][0]);self.assertTrue(one[0].created)
                self.assertIs(one[0].backup_due, False)
                self.assertEqual(two[0].profile_id, other.id)
                self.assertTrue(seen[0][1].closed)
                self.assertEqual(self.manager.state().profile_id, other.id)

    def test_two_native_backup_requests_serialize_and_second_rechecks_due(self):
        for protected in (False, True):
            with self.subTest(protected=protected):
                access = self.opened(protected);token = access.session.session_id
                self.seed(token);self.configure(token)
                connection = self.manager._connection;before = snapshot(connection)
                self.manager._engine_lock = observed = ObservedLock()
                entered, release = threading.Event(), threading.Event()
                native = backup._auto_record
                def committed(*args, **kwargs):
                    result = native(*args, **kwargs)
                    self.assertIsNone(result)
                    entered.set();self.assertTrue(release.wait(WAIT));return result
                with patch.object(backup, "_auto_record", committed):
                    first = self.start(lambda:self.manager.run_auto_backup(token))
                    self.assertTrue(entered.wait(WAIT));observed.attempted.clear()
                    second = self.start(lambda:self.manager.run_auto_backup(token))
                    try:
                        self.assertTrue(observed.attempted.wait(WAIT))
                        self.assertFalse(second[1] or second[2])
                    finally:
                        release.set();one, e1 = self.join(first);two, e2 = self.join(second)
                self.assertFalse(e1 or e2)
                self.assertEqual([one[0].backup_result.status,two[0].backup_result.status], ["completed","not_due"])
                self.assertIs(connection, self.manager._connection)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM auto_backup_copies").fetchone()[0], 1)
                folder = self.lock.data_dir/"backups"/access.profile_id
                self.assertEqual(len(list(folder.glob("*.pecunia"))), 1)
                after = snapshot(connection)
                for table, values in before.items():
                    if table not in ("backup_settings","auto_backup_copies"):self.assertEqual(after[table], values, table)

    def test_native_financial_write_waits_for_backup_without_overlapping_transaction(self):
        access = self.opened(True);token = access.session.session_id;self.seed(token);self.configure(token)
        connection = self.manager._connection
        product = connection.execute("SELECT id FROM products ORDER BY name").fetchone()[0]
        self.manager._engine_lock = observed = ObservedLock()
        entered, release = threading.Event(), threading.Event();native = backup._auto_record
        def hold(*args, **kwargs):
            result = native(*args, **kwargs);entered.set();self.assertTrue(release.wait(WAIT));return result
        def spending(handle):
            self.assertIs(handle, connection);self.assertFalse(handle.in_transaction)
            return ledger.save_movement(handle, 4, product_id=product, kind="expense", amount_minor=123,
                                        date="2026-11-27", description="Synthetic concurrent expense")
        with patch.object(backup, "_auto_record", hold):
            first = self.start(lambda:self.manager.run_auto_backup(token))
            self.assertTrue(entered.wait(WAIT));observed.attempted.clear()
            second = self.start(lambda:self.manager.execute(token, spending))
            try:
                self.assertTrue(observed.attempted.wait(WAIT));self.assertFalse(second[1] or second[2])
            finally:
                release.set();one, e1 = self.join(first);two, e2 = self.join(second)
        self.assertFalse(e1 or e2)
        self.assertEqual(one[0].backup_result.status,"completed");self.assertEqual(two[0].revision,5)
        self.assertEqual(storage.read_revision(connection),5)
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],4)
        self.assertEqual(self.oracle(self.entry(True),PASSWORD),snapshot(connection))

    def test_queued_old_token_cannot_backup_the_profile_switched_under_lock(self):
        old = self.opened();other = self.entry(True)
        old_before = self.oracle(self.entry(),None);other_before = self.oracle(other,PASSWORD)
        self.manager._engine_lock = observed = ObservedLock()
        entered, release = threading.Event(), threading.Event();native = backup.read_backup_settings
        def hold(connection):
            entered.set();self.assertTrue(release.wait(WAIT));return native(connection)
        with patch.object(backup,"read_backup_settings",hold), \
             patch.object(backup,"run_auto_backup",side_effect=AssertionError("stale backup executed")):
            first = self.start(lambda:self.manager.open_with_backup_status(other.id,PASSWORD))
            self.assertTrue(entered.wait(WAIT));observed.attempted.clear()
            second = self.start(lambda:self.manager.run_auto_backup(old.session.session_id))
            try:self.assertTrue(observed.attempted.wait(WAIT))
            finally:
                release.set();_, e1 = self.join(first);_, e2 = self.join(second)
        self.assertFalse(e1);self.assertEqual(len(e2),1)
        self.assertIsInstance(e2[0],storage.StorageError);self.assertEqual(e2[0].code,"session.stale")
        self.assertEqual(self.oracle(self.entry(),None),old_before)
        self.assertEqual(self.oracle(other,PASSWORD),other_before)
        self.assertFalse((self.lock.data_dir/"backups").exists())

    def test_queued_request_rechecks_expiry_after_wait_without_activity_refresh(self):
        access = self.opened(True);token = access.session.session_id;connection = self.manager._connection
        self.manager._engine_lock = observed = ObservedLock()
        entered, release = threading.Event(), threading.Event()
        def hold(handle):
            entered.set();self.assertTrue(release.wait(WAIT));return storage.read_revision(handle)
        with patch.object(backup,"run_auto_backup",side_effect=AssertionError("expired backup executed")):
            first = self.start(lambda:self.manager.execute(token,hold,user_activity=False))
            self.assertTrue(entered.wait(WAIT));observed.attempted.clear()
            second = self.start(lambda:self.manager.run_auto_backup(token))
            try:
                self.assertTrue(observed.attempted.wait(WAIT));self.clock.value=100+900
            finally:
                release.set();_, e1=self.join(first);_, e2=self.join(second)
        self.assertFalse(e1);self.assertEqual(len(e2),1);self.assertEqual(e2[0].code,"session.expired")
        self.assertEqual(self.manager._last_activity,100)
        self.assertTrue(connection.closed)

    def test_long_automatic_backup_finishes_without_extending_protected_session(self):
        access = self.opened(True);token=access.session.session_id;self.configure(token)
        before=self.seed(token);native=backup._auto_copy
        def long_copy(*args,**kwargs):
            result=native(*args,**kwargs);self.clock.value=100+900;return result
        with patch.object(backup,"_auto_copy",long_copy):result=self.run_backup(token)
        self.assertEqual(result.backup_result.status,"completed")
        self.assertTrue(result.session_available)
        self.assertEqual(self.manager._last_activity,100)
        connection=self.manager._connection
        self.assertIsNone(self.manager.state().profile_id)
        self.assertTrue(connection.closed)
        self.refused("session.expired",self.manager.run_auto_backup,token)
        after=self.oracle(self.entry(True),PASSWORD)
        for table,values in before.items():
            if table not in ("backup_settings","auto_backup_copies"):self.assertEqual(after[table],values,table)

    def test_plain_profile_keeps_nonexpiring_behavior_without_backup_activity(self):
        access=self.opened();token=access.session.session_id;self.clock.value=10**7
        result=self.run_backup(token)
        self.assertEqual(result.backup_result.status,"disabled")
        self.assertTrue(result.session_available)
        self.assertEqual(self.manager._last_activity,100)
        self.assertFalse(self.manager.expire())

    def test_bad_tokens_and_closed_connection_refuse_before_any_backup(self):
        access=self.opened();token=access.session.session_id
        bad=token[:-1]+("0" if token[-1]!="0" else "1")
        with patch.object(backup,"run_auto_backup",side_effect=AssertionError("unauthorized backup")):
            self.refused("session.required",self.manager.run_auto_backup,None)
            for value in (False,"bad",bad):self.refused("session.stale",self.manager.run_auto_backup,value)
            connection=self.manager._connection;connection.close()
            self.refused("session.unavailable",self.manager.run_auto_backup,token)
        self.assertIsNone(self.manager._token)
        self.assertEqual(self.manager._last_activity,100)

    def test_lost_instance_authority_after_confirmed_backup_preserves_outcome(self):
        access=self.opened();token=access.session.session_id;self.configure(token)
        connection=self.manager._connection;create=backup.create_profile_backup
        @contextmanager
        def lost(*args):
            with create(*args) as archive:yield archive
            self.lock.release()
            raise storage.StorageError("storage.io","PRIVATE lost authority cleanup")
        with patch.object(backup,"create_profile_backup",lost):result=self.run_backup(token)
        self.assertEqual(result.backup_result.status,"completed")
        self.assertIn("backup.cleanup",result.backup_result.warnings)
        self.assertFalse(result.session_available)
        self.assertTrue(connection.closed)
        self.assertIsNone(self.manager._token)
        self.assertEqual(result.session_error_code,"internal")
        self.assertTrue("PRIVATE" not in repr(result))
        folder=self.lock.data_dir/"backups"/access.profile_id
        self.assertEqual(len(list(folder.glob("*.pecunia"))),1)
        with profiles.acquire_instance_lock(self.lock.data_dir) as lock:
            with closing(profiles.open_profile(lock,access.profile_id,None)) as reopened:
                self.assertEqual(reopened.execute("SELECT COUNT(*) FROM auto_backup_copies").fetchone()[0],1)
                self.assertIsNotNone(backup.read_backup_settings(reopened).last_success_at)

    def test_access_interruption_retires_the_unreturned_token_without_swallowing_it(self):
        entry=self.entry(True);handles=[];take=self.manager._take_connection
        def owned(*args,**kwargs):
            connection=take(*args,**kwargs);handles.append(connection);return connection
        with patch.object(self.manager,"_take_connection",owned), \
             patch.object(backup,"read_backup_settings",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):self.manager.open_with_backup_status(entry.id,PASSWORD)
        self.assertTrue(self.manager._token is None,"An interrupted access must not retain its unreturned token")
        self.assertEqual(len(handles),1);self.assertTrue(handles[0].closed)
        self.assertIsNone(self.manager.state().profile_id)

    def test_native_open_refusals_keep_files_and_do_not_restore_previous_session(self):
        plain=self.entry();protected=self.entry(True)
        damaged=profiles.create_profile(self.lock,"Damaged",None,"EUR")
        incompatible=profiles.create_profile(self.lock,"Incompatible",None,"EUR")
        (self.lock.profiles_dir/(damaged.id+".db")).write_bytes(b"Synthetic damage")
        with closing(profiles.open_profile(self.lock,incompatible.id,None)) as connection:
            connection.execute("CREATE TABLE unexpected_schema(value INTEGER)")
        before={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.lock.profiles_dir.iterdir()}
        cases=[(protected.id,"WrongSynthetic-76!","profile.credentials"),(protected.id,None,"profile.credentials"),
               (plain.id,PASSWORD,"profile.credentials"),("0"*32,None,"profile.unavailable"),
               (damaged.id,None,"profile.damaged"),(incompatible.id,None,"profile.incompatible")]
        for identifier,password,code in cases:
            with self.subTest(code=code):
                old=self.opened().session.session_id;connection=self.manager._connection
                self.refused(code,self.manager.open_with_backup_status,identifier,password)
                self.assertTrue(connection.closed)
                self.assertIsNone(self.manager.state().profile_id)
                self.refused("session.stale",self.manager.run_auto_backup,old)
        self.assertEqual({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.lock.profiles_dir.iterdir()},before)

    def test_terminal_and_lost_lock_admission_create_no_profile(self):
        access=self.opened();self.manager.shutdown()
        before={p.name:p.read_bytes() for p in self.lock.profiles_dir.iterdir()}
        with patch.object(profiles,"create_profile",side_effect=AssertionError("terminal creation")):
            self.refused("session.unavailable",self.manager.create_and_open,"Terminal",None,"EUR")
            self.refused("session.unavailable",self.manager.open_with_backup_status,access.profile_id,None)
            self.refused("session.unavailable",self.manager.run_auto_backup,access.session.session_id)
        self.assertEqual({p.name:p.read_bytes() for p in self.lock.profiles_dir.iterdir()},before)
        self.manager=session.SessionManager(self.lock,clock=self.clock)
        access=self.opened();connection=self.manager._connection;self.lock.release()
        with patch.object(profiles,"create_profile",side_effect=AssertionError("creation after lock loss")):
            self.refused("internal",self.manager.create_and_open,"Lost",None,"EUR")
        self.assertTrue(connection.closed);self.assertTrue(self.manager._terminal)
        self.assertTrue(self.manager._token is None)

    def test_pending_transactions_are_not_consumed_to_allow_backup(self):
        access=self.opened();token=access.session.session_id;connection=self.manager._connection
        before=snapshot(connection)
        connection.execute("BEGIN IMMEDIATE");connection.execute("UPDATE meta SET lock_minutes=60")
        with patch.object(backup,"run_auto_backup",side_effect=AssertionError("backup with caller transaction")):
            self.refused("session.unavailable",self.manager.run_auto_backup,token)
        self.assertTrue(connection.closed);self.assertEqual(self.oracle(self.entry(),None),before)
        access=self.opened();token=access.session.session_id
        def bad_return(lock,identifier,handle):
            handle.execute("BEGIN IMMEDIATE");handle.execute("UPDATE meta SET lock_minutes=60")
            return backup.AutoBackupResult("disabled")
        with patch.object(backup,"run_auto_backup",bad_return):result=self.run_backup(token)
        self.assertEqual(result.backup_result.status,"disabled")
        self.assertFalse(result.session_available)
        self.assertEqual(self.oracle(self.entry(),None),before)

    def test_healthy_unconfirmed_publication_is_not_misclassified_as_a_bad_connection(self):
        access=self.opened();token=access.session.session_id;self.configure(token)
        before=self.seed(token);folder=self.lock.data_dir/"backups"/access.profile_id
        rename=os.rename
        def published(source,target):
            result=rename(source,target)
            if Path(source).parent==folder and ".tmp-" in Path(source).name:
                raise OSError("PRIVATE rename result unknown")
            return result
        with patch.object(backup.os,"rename",published):result=self.run_backup(token)
        self.assertEqual(result.backup_result.status,"unconfirmed")
        self.assertTrue(result.session_available)
        self.assertIsNone(result.session_error_code)
        self.assertEqual(len(list(folder.glob("*.pecunia"))),1)
        self.assertEqual(self.manager._connection.execute("SELECT COUNT(*) FROM auto_backup_copies").fetchone()[0],0)
        self.assertEqual(self.manager.execute(token,storage.read_revision,user_activity=False),4)
        after=snapshot(self.manager._connection)
        for table,values in before.items():
            if table not in ("backup_settings","auto_backup_copies"):self.assertEqual(after[table],values,table)
        self.assertTrue("PRIVATE" not in repr(result))

    def test_native_commit_refusal_preserves_unconfirmed_result_and_revokes_handle(self):
        for protected in (False,True):
            with self.subTest(protected=protected):
                access=self.opened(protected);token=access.session.session_id;self.configure(token)
                connection=self.manager._connection;before=snapshot(connection);active=False
                native=backup._auto_record
                def recording(*args,**kwargs):
                    nonlocal active
                    active=True;return native(*args,**kwargs)
                connection.set_authorizer(lambda action,a,b,db,source:sqlcipher3.SQLITE_DENY
                    if active and action==sqlcipher3.SQLITE_TRANSACTION and a=="COMMIT" else sqlcipher3.SQLITE_OK)
                with patch.object(backup,"_auto_record",recording):result=self.run_backup(token)
                self.assertEqual(result.backup_result.status,"unconfirmed")
                self.assertFalse(result.session_available)
                self.assertEqual(result.session_error_code,"session.unavailable")
                self.assertTrue(connection.unreliable and connection.closed)
                self.assertTrue(self.manager._token is None)
                folder=self.lock.data_dir/"backups"/access.profile_id
                self.assertEqual(len(list(folder.glob("*.pecunia"))),1)
                self.assertEqual(self.oracle(self.entry(protected),PASSWORD if protected else None),before)

    def test_native_rollback_signals_survive_absorbed_backup_and_retention_errors(self):
        for protected in (False,True):
            for phase in ("success-record","failure-record","retention"):
                for close_fails in (False,True):
                    with self.subTest(protected=protected,phase=phase,close_fails=close_fails):
                        self.manager.shutdown()
                        self.manager=session.SessionManager(self.lock,clock=self.clock)
                        entry=profiles.create_profile(self.lock,f"Fault {protected} {phase} {close_fails}",
                                                      PASSWORD if protected else None,"CHF" if protected else "EUR")
                        access=self.manager.open_with_backup_status(entry.id,PASSWORD if protected else None)
                        token=access.session.session_id;self.seed(token);self.configure(token,copies=1)
                        if phase=="retention":self.assertEqual(self.run_backup(token).backup_result.status,"completed")
                        connection=self.manager._connection;before=snapshot(connection)
                        active,returned=False,False;later_sql=[]
                        record=backup._auto_record;action=backup._retention_action;native_execute=session._SessionConnection.execute
                        native_run=backup.run_auto_backup;native_open=Path.open
                        folder=self.lock.data_dir/"backups"/entry.id;folder.mkdir(parents=True,exist_ok=True)
                        sentinel=folder/"manual.pecunia";sentinel.write_bytes(b"Synthetic foreign archive")
                        def authorize(code,a,b,db,source):
                            if not active:return sqlcipher3.SQLITE_OK
                            if code==sqlcipher3.SQLITE_TRANSACTION and a=="ROLLBACK":return sqlcipher3.SQLITE_DENY
                            if phase=="retention" and code==sqlcipher3.SQLITE_DELETE and a=="auto_backup_copies":return sqlcipher3.SQLITE_DENY
                            if phase!="retention" and code==sqlcipher3.SQLITE_UPDATE and a=="backup_settings":return sqlcipher3.SQLITE_DENY
                            return sqlcipher3.SQLITE_OK
                        connection.set_authorizer(authorize)
                        def recording(*args,**kwargs):
                            nonlocal active
                            if phase!="retention":active=True
                            return record(*args,**kwargs)
                        def retaining(*args,**kwargs):
                            nonlocal active
                            active=True;return action(*args,**kwargs)
                        def tracked(handle,sql,*args):
                            if returned and handle is connection:later_sql.append(sql)
                            return native_execute(handle,sql,*args)
                        def completed(*args):
                            nonlocal returned
                            result=native_run(*args);returned=True;return result
                        def close_denied(handle):
                            handle.close_attempted=True;handle.unreliable=True
                            raise sqlcipher3.OperationalError("PRIVATE close not confirmed")
                        def io_failure(path,*args,**kwargs):
                            if phase=="failure-record" and path.parent==folder and ".tmp-" in path.name:
                                raise OSError(errno.ENOSPC,"PRIVATE write failure")
                            return native_open(path,*args,**kwargs)
                        context=patch.object(session._SessionConnection,"close",close_denied) if close_fails \
                            else patch.object(session._SessionConnection,"close",session._SessionConnection.close)
                        try:
                            with patch.object(backup,"_auto_record",recording),patch.object(backup,"_retention_action",retaining), \
                                 patch.object(session._SessionConnection,"execute",tracked),patch.object(backup,"run_auto_backup",completed), \
                                 patch.object(Path,"open",io_failure),patch.object(backup,"_auto_now",return_value=NOW+timedelta(days=1)),context:
                                result=self.run_backup(token)
                            expected="completed" if phase=="retention" else "failed_unrecorded" if phase=="failure-record" else "published_unrecorded"
                            self.assertEqual(result.backup_result.status,expected)
                            self.assertFalse(result.session_available)
                            self.assertEqual(result.session_error_code,"session.unavailable")
                            self.assertIn("ROLLBACK failed; closing the connection also failed." if close_fails else
                                          "ROLLBACK failed; the connection was closed.",result.backup_result.warnings)
                            self.assertTrue(self.manager._token is None)
                            self.assertEqual(later_sql,[],"No SQL may probe a known unreliable returned handle")
                            self.assertEqual(connection.closed,not close_fails)
                            if close_fails:
                                self.assertIs(self.manager._quarantined,connection)
                                self.assertTrue(self.manager._terminal)
                                with patch.object(profiles,"open_profile",side_effect=AssertionError("replacement opening")):
                                    self.refused("session.unavailable",self.manager.open_with_backup_status,entry.id,PASSWORD if protected else None)
                            self.assertTrue("PRIVATE" not in repr(result) and PASSWORD not in repr(result))
                            self.assertEqual(sentinel.read_bytes(),b"Synthetic foreign archive")
                            archives=[p for p in folder.glob("*.pecunia") if p!=sentinel]
                            self.assertEqual(len(archives),0 if phase=="failure-record" else 1)
                        finally:
                            if not connection.closed:
                                # The fixture releases the set-aside connection only after the assertions; this is not a
                                # product recovery.
                                sqlcipher3.Connection.close(connection);connection.closed=True
                                self.manager._quarantined=None
                        after=self.oracle(entry,PASSWORD if protected else None)
                        for table,values in before.items():
                            if table not in ("backup_settings","auto_backup_copies"):self.assertEqual(after[table],values,table)
                        with closing(profiles.open_profile(self.lock,entry.id,PASSWORD if protected else None)) as reopened:
                            current=backup.read_backup_settings(reopened)
                            if phase=="retention":
                                self.assertEqual(current.last_success_at,"2026-11-28T12:00:00Z")
                                self.assertIsNone(current.last_error_code)
                                self.assertEqual(reopened.execute("SELECT COUNT(*) FROM auto_backup_copies").fetchone()[0],2)
                            else:self.assertIsNone(current.last_success_at)

    def test_exception_and_access_result_graphs_do_not_expose_private_sentinels(self):
        entry=self.entry(True);secret="PRIVATE-DRIVER-PATH-SQL-CREDENTIAL"
        def private(*args,**kwargs):
            try:raise OSError(secret)
            except OSError as cause:
                error=storage.StorageError("data.invalid",secret);error.add_note(secret);raise error from cause
        with patch.object(profiles,"open_profile",private):
            error=self.refused("data.invalid",self.manager.open_with_backup_status,entry.id,PASSWORD)
        representations=(str(error),repr(error),repr(error.args),repr(getattr(error,"__notes__",())),"".join(traceback.format_exception(error)))
        self.assertTrue(all(secret not in text and PASSWORD not in text for text in representations))
        self.assertIsNone(error.__cause__);self.assertIsNone(error.__context__)
        with patch.object(backup,"read_backup_settings",private):access=self.manager.open_with_backup_status(entry.id,PASSWORD)
        self.assertTrue(access.opened);self.assertIsNotNone(access.session)
        self.assertIsNone(access.backup_due)
        self.assertEqual(access.error_code,"data.invalid")
        self.assertTrue(secret not in repr(access) and access.session.session_id not in repr(access) and PASSWORD not in repr(access))

    def test_real_process_exit_after_creation_before_open_preserves_the_confirmed_profile(self):
        private=self.root/"crash-private"
        with profiles.acquire_instance_lock(private):pass
        child=subprocess.run([sys.executable,"-B",__file__,"created-crash",str(private)],capture_output=True,text=True,timeout=40)
        self.assertEqual(child.returncode,76,child.stderr)
        self.assertIn("checkpoint created-before-open",child.stdout)
        with profiles.acquire_instance_lock(private) as lock:
            entries=profiles.list_profiles(lock);self.assertEqual(len(entries),1)
            entry=entries[0];self.assertEqual((entry.name,entry.currency_code),("Created crash","CHF"))
            with closing(profiles.open_profile(lock,entry.id,PASSWORD)) as connection:
                self.assertEqual(storage.read_revision(connection),0)
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(),[("ok",)])
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(),[])
                self.assertEqual(connection.execute("PRAGMA cipher_integrity_check").fetchall(),[])
            manager=session.SessionManager(lock)
            try:
                access=manager.open_with_backup_status(entry.id,PASSWORD)
                self.assertTrue(access.opened);self.assertFalse(access.created)
                self.assertIs(access.backup_due,False)
            finally:manager.shutdown()
            self.assertFalse((private/"backups").exists())


    def test_native_creation_opens_only_published_profile_and_returns_safe_facts(self):
        for protected in (False, True):
            with self.subTest(protected=protected):
                image = png()
                result = self.manager.create_and_open("Created " + str(protected), PASSWORD if protected else None,
                                                      "CHF" if protected else "USD", avatar_png=image)
                self.assertTrue(result.created and result.opened)
                self.assertIsNotNone(result.session)
                self.assertEqual(result.session.profile_id, result.profile_id)
                self.assertIs(result.backup_due, False)
                self.assertIsNone(result.error_code)
                self.assertTrue(PASSWORD not in repr(result) and result.session.session_id not in repr(result))
                self.assertEqual(profiles.read_profile_avatar(self.lock, result.profile_id), image)
                def inspect(connection):
                    self.assertEqual(storage.read_revision(connection), 0)
                    self.assertFalse(backup.read_backup_settings(connection).auto_enabled)
                    self.assertEqual(connection.execute("PRAGMA cipher_status").fetchone(), ("1" if protected else "0",))
                    self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                    self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                    self.assertEqual(connection.execute("PRAGMA cipher_integrity_check").fetchall(), [])
                self.manager.execute(result.session.session_id, inspect, user_activity=False)
                self.assertFalse((self.lock.data_dir / "backups").exists())

    def test_access_due_is_informational_and_matches_the_same_session(self):
        entry = self.entry()
        for enabled, last, due in ((False, None, False), (True, None, True),
                                   (True, "2026-11-27T11:59:59Z", False)):
            with self.subTest(enabled=enabled, last=last):
                if self.manager._token is not None:
                    self.manager.close(self.manager._token)
                with closing(profiles.open_profile(self.lock, entry.id, None)) as connection:
                    backup.save_backup_settings(connection, auto_enabled=enabled, frequency="daily", copies=3, folder=None)
                    connection.execute("UPDATE backup_settings SET last_success_at=?", (last,))
                    before = snapshot(connection)
                with patch.object(backup, "run_auto_backup", side_effect=AssertionError("backup during access")), \
                     patch.object(backup, "_auto_destination", side_effect=AssertionError("destination during consultation")):
                    result = self.opened()
                self.assertIs(result.backup_due, due)
                self.assertFalse(result.created)
                self.assertTrue(result.opened)
                self.assertEqual(result.profile_id, entry.id)
                self.assertEqual(self.manager.execute(result.session.session_id, snapshot, user_activity=False), before)
                self.assertFalse((self.lock.data_dir / "backups").exists())

    def test_explicit_automatic_backup_preserves_financial_data_and_current_handle(self):
        for protected in (False, True):
            with self.subTest(protected=protected):
                opened = self.opened(protected)
                token = opened.session.session_id
                before = self.seed(token)
                self.configure(token, copies=1)
                connection = self.manager._connection
                native = backup.run_auto_backup
                def same_handle(lock, identifier, handle):
                    self.assertIs(handle, connection)
                    self.assertEqual(identifier, opened.profile_id)
                    self.assertIs(lock, self.lock)
                    return native(lock, identifier, handle)
                with patch.object(backup, "run_auto_backup", same_handle), \
                     patch.object(profiles, "open_profile", side_effect=AssertionError("second session opening")):
                    result = self.run_backup(token)
                self.assertEqual(result.backup_result.status, "completed")
                self.assertTrue(result.session_available)
                self.assertIsNone(result.session_error_code)
                after = self.manager.execute(token, snapshot, user_activity=False)
                for table, contents in before.items():
                    if table not in ("backup_settings", "auto_backup_copies"):
                        self.assertEqual(after[table], contents, table)
                folder, name, size, digest, created = connection.execute("SELECT * FROM auto_backup_copies").fetchone()
                path = Path(folder) / name
                data = path.read_bytes()
                self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), (size, digest))
                with zipfile.ZipFile(path) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                self.assertEqual((manifest["created_at"], manifest["currency_code"]),
                                 (created, "CHF" if protected else "USD"))
                self.assertEqual(backup.inspect_backup(self.lock, path).protected, protected)
                restored = backup.restore_profile(self.lock, path, name="Recovered " + str(protected),
                                                  password=PASSWORD if protected else None)
                with closing(profiles.open_profile(self.lock, restored.id, PASSWORD if protected else None)) as recovered:
                    restored_rows = snapshot(recovered)
                    for table, contents in before.items():
                        if table not in ("backup_settings", "auto_backup_copies"):
                            self.assertEqual(restored_rows[table], contents, table)



def crash_worker():
    """One owned native publication checkpoint, not an emulation of a power failure."""
    with profiles.acquire_instance_lock(Path(sys.argv[2])) as lock:
        manager=session.SessionManager(lock)
        def published(identifier,password):
            # _create_and_open has received the real creator's confirmed return.
            assert (lock.profiles_dir/(identifier+".db")).is_file()
            assert manager._connection is None and manager._token is None
            print("checkpoint created-before-open",flush=True)
            os._exit(76)
        manager._open=published
        manager.create_and_open("Created crash",PASSWORD,"CHF")
    raise AssertionError("checkpoint not reached")


if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]=="created-crash":crash_worker()
    else:unittest.main()
