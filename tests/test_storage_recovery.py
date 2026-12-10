"""Tests of hot-journal recovery through a private copy.

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -m unittest tests.test_storage_recovery -v

Every hot journal here is AUTHENTIC: a child process of this file starts a real transaction whose pages spill into
the database file, then dies with os._exit before COMMIT. Nothing writes journal bytes by hand. Children are
coordinated with explicit lines on stdin/stdout and stopped only by the test that started them. Refusals are
checked with a SHA-256 fingerprint of the profile files (database, journal, JSON) before and after.
Passwords are random and only travel on stdin; they are never printed.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import traceback
import unittest
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import profiles, storage
from pecunia.profiles import acquire_instance_lock
from pecunia.storage import StorageError

NEW_DIR = Path(__file__).resolve().parents[1]
JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")  # first 8 bytes of a SQLite rollback journal header


def new_password() -> str:
    return secrets.token_urlsafe(12) + "'\\ü"


def connect_raw(path: Path, password: str) -> sqlcipher3.Connection:
    connection = sqlcipher3.connect(str(path), isolation_level=None)
    connection.execute("PRAGMA key = '" + password.replace("'", "''") + "'")
    return connection


def add_uncommitted_rows(connection: sqlcipher3.Connection, rows: int = 4000) -> None:
    """Insert enough rows with a tiny page cache that SQLite must write (spill) pages into the database file."""
    connection.execute("PRAGMA cache_size = 8")
    for number in range(rows):
        name = f"uncommitted {number:05d} {secrets.token_hex(20)}"
        connection.execute("INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)", (secrets.token_hex(16), name, name))


# Child processes


def start_child(role: str, *arguments: str, password: str) -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, "-B", "-E", "-s", "-m", "tests.test_storage_recovery", "child", role, *map(str, arguments)],
        cwd=NEW_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    process.stdin.write(password + "\n")
    process.stdin.flush()
    return process


def finish(process: subprocess.Popen) -> None:
    """Let a waiting child go on, wait for it and close its pipes. Safe to call twice."""
    if process.stdin.closed:
        return
    try:
        process.stdin.write("GO\n")
        process.stdin.flush()
    except OSError:
        pass  # the child already ended (os._exit): there is nobody to signal
    process.wait(timeout=60)
    for stream in (process.stdin, process.stdout):
        try:
            stream.close()
        except OSError:
            pass  # broken pipe of a child that already ended; nothing is lost


def child_main(role: str, *arguments: str) -> None:
    say = lambda text: print(text, flush=True)
    password = sys.stdin.readline().rstrip("\n")
    if role == "pecunia-crash":  # a real Pecunia session: one committed write, then a crash in the middle of the next
        data_dir, profile_id = Path(arguments[0]), arguments[1]
        lock = acquire_instance_lock(data_dir)
        connection = profiles.open_profile(lock, profile_id, password)
        committed = "Committed " + secrets.token_hex(4)
        storage.write(connection, 0, lambda c: c.execute(
            "INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)", (secrets.token_hex(16), committed, committed.casefold())))

        def crash_before_commit(c: sqlcipher3.Connection) -> None:
            c.execute("UPDATE categories SET name = 'changed', name_key = 'changed'")
            add_uncommitted_rows(c)
            say(committed)
            os._exit(0)  # no COMMIT, no ROLLBACK, no close, lock not released by Python: like a crash

        storage.write(connection, 1, crash_before_commit)
    elif role == "cold-before-flush":
        with acquire_instance_lock(Path(arguments[0])) as lock:
            connection = profiles.open_profile(lock, arguments[1], password or None)
            connection.execute("PRAGMA cache_spill=OFF")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE meta SET data_revision=data_revision+1")
            say("COLD-READY")
            sys.stdin.readline()  # parent terminates this process before any commit/close
    elif role == "raw-crash":  # same crash on any encrypted database, without Pecunia (used for incompatible files)
        connection = connect_raw(Path(arguments[0]), password)
        connection.execute("BEGIN IMMEDIATE")
        add_uncommitted_rows(connection)
        say("CRASHING")
        os._exit(0)
    elif role == "live-writer":  # keeps a transaction open until told to roll it back
        connection = connect_raw(Path(arguments[0]), password)
        connection.execute("BEGIN IMMEDIATE")
        add_uncommitted_rows(connection, 4000 if arguments[1] == "spilled" else 5)
        say("READY")
        sys.stdin.readline()
        connection.execute("ROLLBACK")
        connection.close()
        say("DONE")
    elif role == "crash-during-copy-validation":  # Pecunia dies after recovering the private copy
        data_dir, profile_id = Path(arguments[0]), arguments[1]
        lock = acquire_instance_lock(data_dir)
        real_validate = storage._validate_read_only

        def die_on_copy(path, password, **options):
            if path.parent == lock.staging_dir:
                say("COPY RECOVERED")
                os._exit(0)
            return real_validate(path, password, **options)

        with mock.patch.object(storage, "_validate_read_only", die_on_copy):
            profiles.open_profile(lock, profile_id, password)
        say("NOT CRASHED")


# Tests


class RecoveryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-recovery-test-"))
        self.addCleanup(shutil.rmtree, self.root)  # fails on Windows if a handle is still open
        self.data_dir = self.root / "data"
        self.password = new_password()
        with acquire_instance_lock(self.data_dir) as lock:
            self.profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
        self.database = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.journal = Path(f"{self.database}-journal")
        self.json = self.data_dir / "profiles" / f"{self.profile.id}.json"

    def lock(self) -> profiles.InstanceLock:
        lock = acquire_instance_lock(self.data_dir)
        self.addCleanup(lock.release)
        return lock

    def crash_pecunia_session(self) -> str:
        """Leave an authentic hot journal through a real Pecunia session; return the committed category name."""
        child = start_child("pecunia-crash", self.data_dir, self.profile.id, password=self.password)
        committed = child.stdout.readline().strip()
        finish(child)
        self.assertTrue(committed.startswith("Committed "), "the child must crash inside the second write")
        self.assertHotJournal()
        return committed

    def assertHotJournal(self) -> None:
        self.assertTrue(self.journal.exists(), "a real crash must leave a journal")
        content = self.journal.read_bytes()
        self.assertGreater(len(content), 512)
        self.assertEqual(content[:8], JOURNAL_MAGIC)

    def profile_files(self) -> dict[str, str | None]:
        """SHA-256 of the database, its sidecars and the public JSON (None if the file does not exist)."""
        files = [self.database, self.journal, Path(f"{self.database}-wal"), Path(f"{self.database}-shm"), self.json]
        return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None for path in files}

    def assertRefusedUnchanged(self, code: str, action) -> StorageError:
        before = self.profile_files()
        with self.assertRaises(StorageError) as caught:
            action()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.profile_files(), before, "a refused recovery changed the original files")
        self.assertEqual(sorted(path.name for path in (self.data_dir / "staging").iterdir()), [], "private copy left")
        return caught.exception

    def categories(self, connection: sqlcipher3.Connection) -> list[str]:
        return [row[0] for row in connection.execute("SELECT name FROM categories ORDER BY name")]


class AuthenticCrashRecovery(RecoveryTestCase):
    def test_hot_journal_is_recovered_through_the_profile_api(self) -> None:
        committed = self.crash_pecunia_session()
        lock = self.lock()
        with mock.patch.object(storage, "_recover_through_private_copy", wraps=storage._recover_through_private_copy) as spy:
            connection = profiles.open_profile(lock, self.profile.id, self.password)
        self.assertEqual(spy.call_count, 1, "the hot journal went through the private copy")
        try:
            self.assertEqual(self.categories(connection), [committed], "committed row kept, uncommitted rows gone")
            self.assertEqual(storage.read_revision(connection), 1)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
            self.assertEqual(connection.execute("PRAGMA cipher_integrity_check").fetchall(), [])
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(storage.write(connection, 1, lambda c: c.execute(
                "INSERT INTO categories (id, name, name_key) VALUES (?, 'Dopo', 'dopo')", (secrets.token_hex(16),))), 2)
        finally:
            connection.close()
        self.assertFalse(self.journal.exists(), "SQLite removed the journal")
        self.assertEqual(list((self.data_dir / "staging").iterdir()), [], "the private copy was removed")
        connection = profiles.open_profile(lock, self.profile.id, self.password)  # ordinary reopening
        try:
            self.assertEqual(self.categories(connection), sorted([committed, "Dopo"]))
        finally:
            connection.close()

    def test_wrong_password_never_touches_the_original(self) -> None:
        self.crash_pecunia_session()
        lock = self.lock()
        with mock.patch.object(storage, "_recover_through_private_copy", wraps=storage._recover_through_private_copy) as spy:
            error = self.assertRefusedUnchanged("profile.credentials", lambda: profiles.open_profile(lock, self.profile.id, new_password()))
        self.assertEqual(spy.call_count, 1, "refused by the private copy, not before it")
        self.assertNotIn(self.password, "".join(traceback.format_exception(error)))
        connection = profiles.open_profile(lock, self.profile.id, self.password)  # still recoverable afterwards
        connection.close()

    def test_incompatible_database_with_a_hot_journal_is_refused_unchanged(self) -> None:
        variants = {
            "user_version 2": lambda sql: sql.replace("PRAGMA user_version = 1;", "PRAGMA user_version = 2;"),
            "different DDL": lambda sql: sql + "\nCREATE TABLE extra (x INTEGER) STRICT;",
        }
        lock = self.lock()
        meta = ("INSERT INTO meta (singleton, currency_code, data_revision, ungrouped_position, created_at)"
                " VALUES (1, 'EUR', 0, 0, '2026-01-01T00:00:00Z'); INSERT INTO backup_settings (singleton) VALUES (1);")
        for label, change in variants.items():
            with self.subTest(label):
                self.database.unlink(missing_ok=True)  # synthetic files of this test only
                self.journal.unlink(missing_ok=True)
                connection = connect_raw(self.database, self.password)
                try:
                    connection.executescript(change(storage.SCHEMA_FILE.read_text(encoding="utf-8")) + meta)
                finally:
                    connection.close()
                child = start_child("raw-crash", self.database, password=self.password)
                self.assertEqual(child.stdout.readline().strip(), "CRASHING")
                finish(child)
                self.assertHotJournal()
                with mock.patch.object(storage, "_recover_through_private_copy", wraps=storage._recover_through_private_copy) as spy:
                    self.assertRefusedUnchanged("profile.incompatible", lambda: profiles.open_profile(lock, self.profile.id, self.password))
                self.assertEqual(spy.call_count, 1, "refused by the private copy, not before it")


    def test_native_invalid_text_refuses_recovered_copy_without_touching_original_pair(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from tests.test_backup import checkpoint, stop_child
        from tests.test_storage import put_invalid_text, assert_private_error
        connection = storage._connect(self.database, "rw", self.password, owner=temporary_connections)
        try:
            put_invalid_text(connection, "products")
        finally:
            connection.close()
        process = subprocess.Popen(
            [sys.executable, "-B", "-E", "-s", "-m", "tests.test_storage_recovery", "child", "raw-crash",
             str(self.database)], cwd=NEW_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        try:
            process.stdin.write(self.password + "\n")
            process.stdin.flush()
            checkpoint(process, "CRASHING")
            process.wait(timeout=30)
            self.assertEqual(process.returncode, 0)
        finally:
            stop_child(process)
        self.assertHotJournal()
        before = self.profile_files()
        lock = self.lock()
        try:
            profiles.open_profile(lock, self.profile.id, self.password)
        except StorageError as error:
            assert_private_error(self, error, "profile.damaged")
        else:
            self.fail("Recovery accepted invalid persisted TEXT")
        self.assertEqual(self.profile_files(), before)
        self.assertEqual(list(lock.staging_dir.iterdir()), [])


class LockAndNormalPath(RecoveryTestCase):
    def test_exclusive_empty_transaction_keeps_authentic_nonhot_journal(self):
        from pecunia import backup
        from pecunia.session import SessionManager
        from tests.test_backup import checkpoint, stop_child

        for protected in (False, True):
            with self.subTest(protected=protected):
                password = self.password if protected else None
                with acquire_instance_lock(self.data_dir) as lock:
                    profile = profiles.create_profile(lock, "Exclusive " + str(protected), password, "EUR")
                    connection = profiles.open_profile(lock, profile.id, password)
                    try:
                        backup.save_backup_settings(connection, auto_enabled=True, frequency="daily",
                                                    copies=3, folder=None)
                    finally:
                        connection.close()
                path = self.data_dir / "profiles" / (profile.id + ".db")
                journal = Path(str(path) + "-journal")
                database_digest = hashlib.sha256(path.read_bytes()).digest()
                process = start_child("cold-before-flush", self.data_dir, profile.id, password=password or "")
                try:
                    checkpoint(process, "COLD-READY")
                    process.terminate()
                    process.wait(timeout=30)
                    self.assertNotEqual(process.returncode, 0)
                finally:
                    stop_child(process)
                journal_bytes = journal.read_bytes()
                public_bytes = path.with_suffix(".json").read_bytes()
                with acquire_instance_lock(self.data_dir) as lock:
                    manager = SessionManager(lock)
                    with mock.patch.object(storage, "_recover_through_private_copy",
                                           side_effect=AssertionError("unexpected hot recovery")):
                        opened = manager.open(profile.id, password)
                    try:
                        def native_attempt(connection):
                            self.assertTrue(manager._engine_lock.locked())
                            self.assertFalse(connection.in_transaction)
                            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
                            self.assertEqual(storage.read_revision(connection), 0)
                            # Exactly one attempt by SQLite itself. Never switch
                            # modes or write dummy data to force journal disposal.
                            self.assertEqual(connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
                            connection.execute("BEGIN EXCLUSIVE")
                            connection.execute("COMMIT")
                            self.assertFalse(connection.in_transaction)
                            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
                            self.assertEqual(storage.read_revision(connection), 0)
                            self.assertTrue(backup.is_auto_backup_due(backup.read_backup_settings(connection),
                                                                     now=backup._auto_now()))
                            for execute in (lambda: backup.create_profile_backup(lock, profile.id, connection).__enter__(),
                                            lambda: backup.run_auto_backup(lock, profile.id, connection)):
                                with self.assertRaises(StorageError) as caught:
                                    execute()
                                self.assertEqual(caught.exception.code, "storage.journal_present")
                        manager.execute(opened.session_id, native_attempt, user_activity=False)
                    finally:
                        manager.close(opened.session_id)
                self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), database_digest)
                self.assertEqual(journal.read_bytes(), journal_bytes)
                self.assertEqual(path.with_suffix(".json").read_bytes(), public_bytes)

    def test_authentic_nonhot_journal_blocks_backups_without_changing_files(self):
        from pecunia import backup
        from tests.test_backup import checkpoint, stop_child
        for protected in (False, True):
            with self.subTest(protected=protected):
                password = self.password if protected else None
                with acquire_instance_lock(self.data_dir) as lock:
                    profile = profiles.create_profile(lock, "Cold " + str(protected), password, "EUR")
                    connection = profiles.open_profile(lock, profile.id, password)
                    try:
                        backup.save_backup_settings(connection, auto_enabled=True, frequency="daily",
                                                    copies=3, folder=None)
                    finally:
                        connection.close()
                path = self.data_dir / "profiles" / (profile.id + ".db")
                journal = Path(str(path) + "-journal")
                before = hashlib.sha256(path.read_bytes()).hexdigest()
                process = start_child("cold-before-flush", self.data_dir, profile.id, password=password or "")
                try:
                    checkpoint(process, "COLD-READY")
                    process.terminate()
                    process.wait(timeout=30)
                    self.assertNotEqual(process.returncode, 0)
                finally:
                    stop_child(process)
                self.assertTrue(journal.exists())
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
                contents = journal.read_bytes()
                metadata = path.with_suffix(".json").read_bytes()
                with acquire_instance_lock(self.data_dir) as lock:
                    with mock.patch.object(storage, "_recover_through_private_copy",
                                           side_effect=AssertionError("unexpected hot recovery")):
                        connection = profiles.open_profile(lock, profile.id, password)
                    try:
                        self.assertEqual(storage.read_revision(connection), 0)
                        self.assertTrue(backup.is_auto_backup_due(backup.read_backup_settings(connection),
                                                                 now=backup._auto_now()))
                        # Native empty transactions do not make this cold sidecar
                        # disappear. No data write or sidecar deletion is attempted.
                        connection.execute("BEGIN IMMEDIATE")
                        connection.execute("ROLLBACK")
                        connection.execute("BEGIN IMMEDIATE")
                        connection.execute("COMMIT")
                        for execute in (lambda: backup.create_profile_backup(lock, profile.id, connection).__enter__(),
                                        lambda: backup.run_auto_backup(lock, profile.id, connection)):
                            with self.assertRaises(StorageError) as caught:
                                execute()
                            self.assertEqual(caught.exception.code, "storage.journal_present")
                    finally:
                        connection.close()
                self.assertEqual(journal.read_bytes(), contents)
                self.assertEqual(path.with_suffix(".json").read_bytes(), metadata)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_no_recovery_without_the_profile_lock(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.crash_pecunia_session()
        # direct call to storage: no recovery folder, so the journal is still refused
        self.assertRefusedUnchanged("storage.journal_present", lambda: storage.open_database(self.database, self.password, owner=temporary_connections))
        released = acquire_instance_lock(self.data_dir)
        released.release()
        self.assertRefusedUnchanged("internal", lambda: profiles.open_profile(released, self.profile.id, self.password))
        # a lock object that does not really hold this folder's lock file is not accepted either
        other = self.root / "other.lock"
        other.write_bytes(b"")
        descriptor = os.open(other, os.O_RDWR)
        self.addCleanup(os.close, descriptor)
        forged = profiles.InstanceLock(self.data_dir, descriptor)
        self.assertRefusedUnchanged("internal", lambda: profiles.open_profile(forged, self.profile.id, self.password))

    def test_ordinary_opening_makes_no_copy(self) -> None:
        lock = self.lock()
        with mock.patch.object(storage, "_recover_through_private_copy", side_effect=AssertionError("no copy expected")):
            profiles.open_profile(lock, self.profile.id, self.password).close()
            self.assertRefusedUnchanged("profile.credentials", lambda: profiles.open_profile(lock, self.profile.id, new_password()))

    def test_journals_that_are_not_hot_are_left_to_sqlite(self) -> None:
        lock = self.lock()
        for label, content in (("empty", b""), ("zeroed header", b"\x00" * 512)):
            with self.subTest(label):
                self.journal.write_bytes(content)  # synthetic sidecar: the pager decides it is not hot
                with mock.patch.object(storage, "_recover_through_private_copy", side_effect=AssertionError("not hot")):
                    connection = profiles.open_profile(lock, self.profile.id, self.password)
                try:
                    revision = storage.read_revision(connection)
                    storage.write(connection, revision, lambda c: c.execute(
                        "INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)",
                        (secrets.token_hex(16), label, label)))
                finally:
                    connection.close()
                self.assertFalse(self.journal.exists(), "SQLite replaced the stale journal during its own write")

    def test_wal_and_shm_are_still_refused(self) -> None:
        lock = self.lock()
        for suffix in ("-wal", "-shm"):
            with self.subTest(suffix):
                sidecar = Path(f"{self.database}{suffix}")
                sidecar.write_bytes(secrets.token_bytes(512))
                self.assertRefusedUnchanged("profile.damaged", lambda: profiles.open_profile(lock, self.profile.id, self.password))
                sidecar.unlink()

    def test_live_writer_is_not_treated_as_a_crash(self) -> None:
        lock = self.lock()
        with self.subTest("writer with spilled pages (exclusive lock)"):
            writer = start_child("live-writer", self.database, "spilled", password=self.password)
            self.addCleanup(finish, writer)
            self.assertEqual(writer.stdout.readline().strip(), "READY")
            self.assertRefusedUnchanged("storage.io", lambda: profiles.open_profile(lock, self.profile.id, self.password))
            writer.stdin.write("GO\n"); writer.stdin.flush()
            self.assertEqual(writer.stdout.readline().strip(), "DONE")
            finish(writer)
        with self.subTest("writer with a RESERVED lock only"):
            writer = start_child("live-writer", self.database, "reserved", password=self.password)
            self.addCleanup(finish, writer)
            self.assertEqual(writer.stdout.readline().strip(), "READY")
            self.assertTrue(self.journal.exists())
            with mock.patch.object(storage, "_recover_through_private_copy", side_effect=AssertionError("not hot")):
                connection = profiles.open_profile(lock, self.profile.id, self.password)  # readable, not a crash
            try:
                self.assertEqual(self.categories(connection), [])
                with self.assertRaises(sqlcipher3.OperationalError):  # SQLite itself refuses a second writer
                    storage.write(connection, 0, lambda c: None)
            finally:
                connection.close()
            writer.stdin.write("GO\n"); writer.stdin.flush()
            self.assertEqual(writer.stdout.readline().strip(), "DONE")
            finish(writer)


class StagingFailures(RecoveryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.committed = self.crash_pecunia_session()
        self.lock_object = self.lock()

    def open(self):
        return profiles.open_profile(self.lock_object, self.profile.id, self.password)

    def assertStillRecoverable(self) -> None:
        connection = self.open()
        try:
            self.assertEqual(self.categories(connection), [self.committed])
        finally:
            connection.close()

    def test_unusable_recovery_folders(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for label, folder in (("missing", self.root / "missing"), ("same folder as the database", self.database.parent)):
            with self.subTest(label):
                self.assertRefusedUnchanged("storage.io", lambda: storage.open_database(self.database, self.password, recovery_dir=folder, owner=temporary_connections))
        self.assertStillRecoverable()

    def test_copy_failure_and_name_collision(self) -> None:
        def fail_halfway(reader, writer):
            writer.write(reader.read(4096))
            raise OSError("synthetic copy failure")

        with mock.patch.object(storage.shutil, "copyfileobj", fail_halfway):
            self.assertRefusedUnchanged("storage.io", self.open)
        taken = self.data_dir / "staging" / f"pecunia-recover-copy-{'a' * 32}.db"
        taken.write_bytes(b"someone else's file")
        with mock.patch.object(storage.secrets, "token_hex", return_value="a" * 32):
            before = self.profile_files()
            with self.assertRaises(StorageError) as caught:
                self.open()
            self.assertEqual(caught.exception.code, "storage.io")
            self.assertEqual(self.profile_files(), before)
        self.assertEqual(taken.read_bytes(), b"someone else's file", "a file the call did not create is never touched")
        taken.unlink()
        self.assertStillRecoverable()

    def test_original_changing_during_the_copy_is_refused(self) -> None:
        real_copy = shutil.copyfileobj

        def copy_then_touch_original(reader, writer):
            real_copy(reader, writer)
            os.utime(self.journal, ns=(1, 1))  # an observable change of the original pair (test only)

        with mock.patch.object(storage.shutil, "copyfileobj", copy_then_touch_original):
            database_before = hashlib.sha256(self.database.read_bytes()).hexdigest()
            with self.assertRaises(StorageError) as caught:
                self.open()
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertEqual(hashlib.sha256(self.database.read_bytes()).hexdigest(), database_before, "no rollback started")
        self.assertHotJournal()
        self.assertStillRecoverable()

    def test_copy_that_cannot_be_removed_stops_before_the_original(self) -> None:
        real_unlink = Path.unlink

        def refuse_unlink(path, missing_ok=False):
            if "pecunia-recover-copy-" in path.name:
                raise PermissionError(13, "synthetic permission error")
            return real_unlink(path, missing_ok=missing_ok)

        before = self.profile_files()
        with mock.patch.object(Path, "unlink", refuse_unlink), self.assertRaises(StorageError) as caught:
            self.open()
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertEqual(self.profile_files(), before)
        residues = sorted(path.name for path in (self.data_dir / "staging").iterdir())
        self.assertEqual(len(residues), 1, residues)  # the recovered copy (its journal is already gone)
        self.assertEqual(profiles.remove_creation_residues(self.lock_object), (1, 0))
        self.assertStillRecoverable()

    def test_crash_during_the_private_recovery(self) -> None:
        self.lock_object.release()
        child = start_child("crash-during-copy-validation", self.data_dir, self.profile.id, password=self.password)
        before = self.profile_files()
        self.assertEqual(child.stdout.readline().strip(), "COPY RECOVERED")
        finish(child)
        self.assertEqual(self.profile_files(), before, "the original and its journal were not touched")
        self.assertHotJournal()
        with acquire_instance_lock(self.data_dir) as lock:  # the crash released the lock
            self.assertEqual([(entry.id, entry.status) for entry in profiles.list_profiles(lock)], [(self.profile.id, "available")])
            self.assertEqual(profiles.remove_creation_residues(lock), (1, 0))  # the private copy, never a profile
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                self.assertEqual(self.categories(connection), [self.committed])
            finally:
                connection.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
