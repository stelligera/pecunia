"""Automatic opening of a profile at startup, only while no session exists; synthetic profiles only."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from pecunia import backup, profiles, session, storage
from tests.test_session import Clock, ObservedLock


PASSWORD = "Synthetic-AutoOpen84!"
WAIT = 30


class AutoOpenTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.lock = profiles.acquire_instance_lock(Path(temporary.name) / "private")
        self.addCleanup(self.lock.release)
        self.clock = Clock()
        self.stop = threading.Event()
        self.manager = session.SessionManager(self.lock, clock=self.clock, stop_requested=self.stop)
        self.addCleanup(self.manager.shutdown)

    def entry(self, name="Synthetic plain", password=None):
        return profiles.create_profile(self.lock, name, password, "USD")

    def automatic(self, entry):
        return self.manager.open_with_backup_status(entry.id, None, only_if_idle=True)

    def start(self, operation):
        values, failures = [], []

        def run():
            try:
                values.append(operation())
            except BaseException as error:
                failures.append(error)

        worker = threading.Thread(target=run)
        worker.start()
        return worker, values, failures

    def join(self, job):
        job[0].join(WAIT)
        self.assertFalse(job[0].is_alive(), "Synthetic worker did not finish")
        return job[1], job[2]

    def test_idle_plain_uses_one_lock_native_validation_and_one_due_consultation(self):
        entry = self.entry()

        class CountedLock(ObservedLock):
            count = 0

            def __enter__(self):
                self.count += 1
                return super().__enter__()

        self.manager._engine_lock = observed = CountedLock()
        with patch.object(profiles, "open_profile", wraps=profiles.open_profile) as opening, \
                patch.object(backup, "is_auto_backup_due", return_value=True) as due, \
                patch.object(backup, "run_auto_backup", side_effect=AssertionError("No implicit backup")):
            access = self.automatic(entry)
        self.assertEqual(observed.count, 1)
        self.assertEqual(opening.call_count, 1)
        self.assertEqual(due.call_count, 1)
        self.assertIsInstance(access, session.ProfileAccess)
        self.assertEqual(access.profile_id, entry.id)
        self.assertFalse(access.created)
        self.assertTrue(access.opened)
        self.assertTrue(access.backup_due)
        self.assertIsNone(access.error_code)
        connection = self.manager._connection
        self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(connection.execute("SELECT currency_code FROM meta").fetchone(), ("USD",))
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM transactions").fetchone(), (0,))

    def test_default_explicit_open_keeps_two_argument_composition_and_token_rotation(self):
        entry = self.entry()
        with patch.object(self.manager, "_open_with_backup_status",
                          wraps=self.manager._open_with_backup_status) as composed:
            first = self.manager.open_with_backup_status(entry.id, None)
            first_connection = self.manager._connection
            second = self.manager.open_with_backup_status(entry.id, None, only_if_idle=False)
        self.assertEqual(composed.call_args_list[0].args, (entry.id, None))
        self.assertEqual(composed.call_args_list[1].args, (entry.id, None))
        self.assertIsInstance(first, session.ProfileAccess)
        self.assertIsInstance(second, session.ProfileAccess)
        self.assertNotEqual(first.session.session_id, second.session.session_id)
        self.assertTrue(first_connection.closed)

    def test_existing_plain_session_is_preserved_without_token_disclosure(self):
        entry = self.entry()
        access = self.manager.open_with_backup_status(entry.id, None)
        connection = self.manager._connection
        admitted = self.manager._last_activity
        self.clock.value += 600
        with patch.object(profiles, "list_profiles", side_effect=AssertionError("No eligibility read")), \
                patch.object(self.manager._import_workspace, "clear") as clear, \
                patch.object(profiles, "open_profile", side_effect=AssertionError("No replacement")):
            self.assertIsNone(self.automatic(entry))
        clear.assert_not_called()
        self.assertIs(self.manager._connection, connection)
        self.assertFalse(connection.closed)
        self.assertEqual(self.manager._token, access.session.session_id)
        self.assertEqual(self.manager._last_activity, admitted)
        self.assertEqual(self.manager.execute(access.session.session_id, storage.read_revision,
                                              user_activity=False), 0)

    def test_expired_protected_peer_is_not_expired_or_renewed_by_automatic_open(self):
        entry = self.entry(password=PASSWORD)
        access = self.manager.open_with_backup_status(entry.id, PASSWORD)
        connection = self.manager._connection
        admitted = self.manager._last_activity
        self.clock.value += 3601
        with patch.object(self.manager, "_expire", side_effect=AssertionError("No automatic expiration")), \
                patch.object(profiles, "open_profile", side_effect=AssertionError("No replacement")):
            self.assertIsNone(self.automatic(entry))
        self.assertIs(self.manager._connection, connection)
        self.assertEqual(self.manager._token, access.session.session_id)
        self.assertEqual(self.manager._last_activity, admitted)
        self.assertFalse(connection.closed)

    def test_automatic_password_or_other_identifier_never_opens(self):
        entry = self.entry()
        with patch.object(profiles, "open_profile", side_effect=AssertionError("Ineligible access")):
            for password in ("", PASSWORD, False, 0):
                with self.subTest(password_type=type(password).__name__):
                    self.assertIsNone(self.manager.open_with_backup_status(
                        entry.id, password, only_if_idle=True))
            for identifier in ("0" * 32, "invalid", None):
                with self.subTest(identifier=identifier):
                    self.assertIsNone(self.manager.open_with_backup_status(
                        identifier, None, only_if_idle=True))
        self.assertIsNone(self.manager._connection)

    def test_flag_accepts_only_actual_booleans_without_mutating_a_session(self):
        entry = self.entry()
        access = self.manager.open_with_backup_status(entry.id, None)
        connection = self.manager._connection
        for flag in (None, 0, 1, "true", [], {}):
            with self.subTest(flag_type=type(flag).__name__), self.assertRaises(storage.StorageError) as caught:
                self.manager.open_with_backup_status(entry.id, None, only_if_idle=flag)
            self.assertEqual(caught.exception.code, "data.invalid")
        self.assertIs(self.manager._connection, connection)
        self.assertEqual(self.manager._token, access.session.session_id)

    def test_zero_profiles_or_two_total_profiles_cannot_open(self):
        with patch.object(profiles, "open_profile", side_effect=AssertionError("No eligible singleton")):
            self.assertIsNone(self.manager.open_with_backup_status("0" * 32, None, only_if_idle=True))
            plain = self.entry()
            self.entry("Synthetic protected", PASSWORD)
            self.assertIsNone(self.automatic(plain))
        self.assertIsNone(self.manager._token)

    def test_only_protected_or_unknown_header_profile_does_not_open_or_change_files(self):
        entry = self.entry(password=PASSWORD)
        database = self.lock.profiles_dir / (entry.id + ".db")
        protected_bytes = database.read_bytes()
        with patch.object(profiles, "open_profile", side_effect=AssertionError("No eligible plain profile")):
            self.assertIsNone(self.automatic(entry))
            self.assertEqual(database.read_bytes(), protected_bytes)
            # This fixture belongs only to this test; an unknown header is not plaintext consent.
            database.write_bytes(b"synthetic invalid header")
            self.assertIsNone(self.automatic(entry))
            self.assertEqual(database.read_bytes(), b"synthetic invalid header")
        self.assertIsNone(self.manager._connection)

    def test_unavailable_or_damaged_single_entry_is_not_opened(self):
        entry = self.entry()
        database = self.lock.profiles_dir / (entry.id + ".db")
        metadata = self.lock.profiles_dir / (entry.id + ".json")
        database.unlink()  # Synthetic fixture only; retain its reference for the unavailable case.
        with patch.object(profiles, "open_profile", side_effect=AssertionError("No available profile")):
            self.assertIsNone(self.automatic(entry))
            metadata.write_bytes(b"{invalid synthetic metadata")
            self.assertIsNone(self.automatic(entry))
            self.assertEqual(metadata.read_bytes(), b"{invalid synthetic metadata")

    def test_backup_consultation_failure_preserves_confirmed_native_open(self):
        entry = self.entry()
        with patch.object(backup, "read_backup_settings", side_effect=storage.StorageError(
                "data.invalid", "Synthetic consultation failure")):
            access = self.automatic(entry)
        self.assertTrue(access.opened)
        self.assertIsNotNone(access.session)
        self.assertIsNone(access.backup_due)
        self.assertEqual(access.error_code, "data.invalid")
        self.assertEqual(self.manager.execute(access.session.session_id, storage.read_revision,
                                              user_activity=False), 0)

    def test_native_plain_header_still_requires_schema_validation_without_file_changes(self):
        entry = self.entry()
        database = self.lock.profiles_dir / (entry.id + ".db")
        connection = profiles.open_profile(self.lock, entry.id, None)
        try:
            connection.execute("PRAGMA user_version=2")
        finally:
            connection.close()
        before = database.read_bytes()
        self.assertIs(profiles.list_profiles(self.lock)[0].protected, False)
        with self.assertRaises(storage.StorageError) as caught:
            self.automatic(entry)
        self.assertEqual(caught.exception.code, "profile.incompatible")
        self.assertEqual(database.read_bytes(), before)
        self.assertIsNone(self.manager._token)
        self.assertIsNone(self.manager._connection)

    def race_with_due_consultation(self, first, second):
        """Hold the first native access while proving the second attempted the same lock."""
        observed = ObservedLock()
        self.manager._engine_lock = observed
        entered, release = threading.Event(), threading.Event()
        native_reader = backup.read_backup_settings

        def blocked_reader(connection):
            if not entered.is_set():
                entered.set()
                self.assertTrue(release.wait(WAIT), "First consultation was not released")
            return native_reader(connection)

        with patch.object(backup, "read_backup_settings", side_effect=blocked_reader) as reading:
            first_job = self.start(first)
            second_job = None
            try:
                self.assertTrue(entered.wait(WAIT), "First native access did not reach consultation")
                observed.attempted.clear()
                second_job = self.start(second)
                self.assertTrue(observed.attempted.wait(WAIT), "Second access never attempted admission")
                self.assertFalse(second_job[1] or second_job[2])
                first_connection = self.manager._connection
            finally:
                release.set()
                first_values, first_errors = self.join(first_job)
                if second_job is not None:
                    second_values, second_errors = self.join(second_job)
            self.assertEqual(first_errors, [])
            self.assertEqual(second_errors, [])
        return first_values[0], second_values[0], first_connection, reading.call_count

    def test_two_queued_automatic_requests_open_once_and_second_preserves_first(self):
        entry = self.entry()
        first, second, connection, consultations = self.race_with_due_consultation(
            lambda: self.automatic(entry), lambda: self.automatic(entry))
        self.assertIsNone(second)
        self.assertEqual(consultations, 1)
        self.assertIs(self.manager._connection, connection)
        self.assertEqual(self.manager._token, first.session.session_id)
        self.assertFalse(connection.closed)

    def test_explicit_open_winning_admission_is_preserved_by_queued_automatic(self):
        entry = self.entry()
        first, second, connection, consultations = self.race_with_due_consultation(
            lambda: self.manager.open_with_backup_status(entry.id, None), lambda: self.automatic(entry))
        self.assertIsNone(second)
        self.assertEqual(consultations, 1)
        self.assertIs(self.manager._connection, connection)
        self.assertEqual(self.manager._token, first.session.session_id)
        self.assertFalse(connection.closed)

    def test_automatic_then_queued_explicit_preserves_ordinary_switch_contract(self):
        entry = self.entry()
        first, second, connection, consultations = self.race_with_due_consultation(
            lambda: self.automatic(entry), lambda: self.manager.open_with_backup_status(entry.id, None))
        self.assertEqual(consultations, 2)
        self.assertTrue(connection.closed)
        self.assertNotEqual(first.session.session_id, second.session.session_id)
        self.assertEqual(self.manager._token, second.session.session_id)

    def test_profile_count_is_reread_after_waiting_for_admission(self):
        entry = self.entry()
        self.manager._engine_lock = observed = ObservedLock()
        with observed.lock:
            job = self.start(lambda: self.automatic(entry))
            self.assertTrue(observed.attempted.wait(WAIT))
            self.entry("Synthetic profile created before admission")
        values, errors = self.join(job)
        self.assertEqual(errors, [])
        self.assertEqual(values, [None])
        self.assertIsNone(self.manager._connection)

    def test_stop_is_rechecked_after_waiting_before_any_native_open(self):
        entry = self.entry()
        self.manager._engine_lock = observed = ObservedLock()
        with patch.object(profiles, "open_profile", side_effect=AssertionError("Stopped admission")):
            with observed.lock:
                job = self.start(lambda: self.automatic(entry))
                self.assertTrue(observed.attempted.wait(WAIT))
                self.stop.set()
            values, errors = self.join(job)
        self.assertEqual(values, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], storage.StorageError)
        self.assertEqual(errors[0].code, "instance.stopping")
        self.assertIsNone(self.manager._connection)

    def test_quarantined_close_stays_terminal_and_no_automatic_open_is_attempted(self):
        entry = self.entry()
        access = self.manager.open_with_backup_status(entry.id, None)
        connection = self.manager._connection

        def uncertain_close(owned):
            owned.close_attempted = True
            raise storage.StorageError("storage.io", "Synthetic uncertain close")

        with patch.object(session._SessionConnection, "close", uncertain_close):
            with self.assertRaises(storage.StorageError):
                self.manager.close(access.session.session_id)
        self.assertIs(self.manager._quarantined, connection)
        with patch.object(profiles, "open_profile", side_effect=AssertionError("Quarantined admission")):
            with self.assertRaises(storage.StorageError) as caught:
                self.automatic(entry)
        self.assertEqual(caught.exception.code, "session.unavailable")
        self.assertIs(self.manager._quarantined, connection)
        self.assertIsNone(self.manager._token)


if __name__ == "__main__":
    unittest.main()
