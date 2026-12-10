"""Tests of profiles without a password: plain SQLite files through the same SQLCipher driver.

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plain_profiles -v

Every test works in its own new temporary folder with synthetic data and random passwords that are never printed
(they travel to child processes on stdin only). The plain branch is always compared with the encrypted one.
Refusals are checked with a SHA-256 fingerprint of the files (database, sidecars, JSON, staging) before and after.
The standard library `sqlite3` is used only as an independent observer and to build deliberately foreign or damaged
plain files; the runtime under test always uses `sqlcipher3`.

Hot journals are AUTHENTIC: a child process of this file (or of the same roles for plain and encrypted files)
starts a real transaction whose pages spill into the database file and dies with os._exit before COMMIT. Nothing
writes journal bytes by hand. A journal is called hot only after SQLite itself refuses the read-only first read
(`storage._journal_is_hot`), besides its header magic.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import traceback
import unittest
from pathlib import Path
from unittest import mock

import openpyxl
import sqlcipher3

from pecunia import exports, ledger, plans, private_folder, profiles, reports, settings, storage
from pecunia.import_commit import commit_import_movements
from pecunia.import_preview import preview_import_duplicates
from pecunia.profiles import acquire_instance_lock
from pecunia.settings import CategoryInput, ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_import_commit import choice
from tests.test_import_preview import model, statement
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish

ROOT = Path(__file__).resolve().parents[1]
NO_PASSWORD_LINE = "<no password>"  # never a valid password (it contains spaces): stands for None on stdin
INVALID_CHOICES = ["", " ", "        ", "short", True, False, 0, 1, 3.5, b"bytes-password", bytearray(b"12345678"),
                   ["password1"], object()]


def new_password() -> str:
    return secrets.token_urlsafe(12) + "'\\ü"


def connect_raw(path: Path, password: str | None) -> sqlcipher3.Connection:
    """A connection without Pecunia (children and fixtures): the key only for an encrypted file."""
    connection = sqlcipher3.connect(str(path), isolation_level=None)
    if password is not None:
        connection.execute("PRAGMA key = '" + password.replace("'", "''") + "'")
    return connection


def fingerprint(*folders: Path) -> dict[str, str]:
    """SHA-256 of every file in `folders` (recursively); folders and links are named, never followed."""
    result = {}
    for folder in folders:
        for item in sorted(folder.rglob("*")) if folder.exists() else []:
            key = str(item.relative_to(folder.parent))
            result[key] = hashlib.sha256(item.read_bytes()).hexdigest() if item.is_file() else "<not a file>"
    return result


# Child processes (password on stdin: a password, or NO_PASSWORD_LINE for a plain profile)


def start_child(role: str, *arguments: object, password: str | None) -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, "-B", "-E", "-s", "-m", "tests.test_plain_profiles", "child", role, *map(str, arguments)],
        cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    process.stdin.write((NO_PASSWORD_LINE if password is None else password) + "\n")
    process.stdin.flush()
    return process


def child_main(role: str, *arguments: str) -> None:
    say = lambda text: print(text, flush=True)
    line = sys.stdin.readline().rstrip("\n")
    password = None if line == NO_PASSWORD_LINE else line
    if role == "pecunia-crash":  # a real Pecunia session: one committed write, then a crash inside the next
        lock = acquire_instance_lock(Path(arguments[0]))
        connection = profiles.open_profile(lock, arguments[1], password)
        committed = "Committed " + secrets.token_hex(4)
        storage.write(connection, 0, lambda c: c.execute(
            "INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)", (secrets.token_hex(16), committed,
                                                                             committed.casefold())))

        def crash_before_commit(c: sqlcipher3.Connection) -> None:
            c.execute("UPDATE categories SET name = 'changed', name_key = 'changed'")
            add_uncommitted_rows(c)
            say(committed)
            os._exit(0)  # no COMMIT, no ROLLBACK, no close: like a crash

        storage.write(connection, 1, crash_before_commit)
    elif role == "raw-crash":  # the same crash on any database, without Pecunia (for incompatible files)
        connection = connect_raw(Path(arguments[0]), password)
        connection.execute("BEGIN IMMEDIATE")
        add_uncommitted_rows(connection)
        say("CRASHING")
        os._exit(0)
    elif role == "live-writer":  # keeps a small transaction (RESERVED lock) open until told to roll it back
        connection = connect_raw(Path(arguments[0]), password)
        connection.execute("BEGIN IMMEDIATE")
        add_uncommitted_rows(connection, 5)
        say("READY")
        sys.stdin.readline()
        connection.execute("ROLLBACK")
        connection.close()
        say("DONE")
    elif role == "crash-before-database-publication":  # dies after the JSON, before the database rename
        lock = acquire_instance_lock(Path(arguments[0]))

        def die(staging_path, database_path):
            say("JSON PUBLISHED")
            os._exit(0)

        with mock.patch.object(profiles, "_publish_database", die):
            profiles.create_profile(lock, "Interrotto", password, "EUR")
        say("NOT CRASHED")


# Fixtures


class PlainTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-plain-test-"))
        self.addCleanup(shutil.rmtree, self.root)  # fails on Windows if a handle is still open
        self.data_dir = self.root / "data"
        self.password = new_password()

    def lock(self) -> profiles.InstanceLock:
        lock = acquire_instance_lock(self.data_dir)
        self.addCleanup(lock.release)
        return lock

    def files(self) -> dict[str, str]:
        return fingerprint(self.data_dir / "profiles", self.data_dir / "staging")

    def assertRefusedUnchanged(self, code: str, action, *folders: Path) -> StorageError:
        """`action` fails with `code` and changes no byte of the profile folders (or of `folders`)."""
        watched = folders or (self.data_dir / "profiles", self.data_dir / "staging")
        before = fingerprint(*watched)
        with self.assertRaises(StorageError) as caught:
            action()
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        self.assertEqual(fingerprint(*watched), before, "a refused operation changed files")
        self.assertNotIn(self.password, "".join(traceback.format_exception(caught.exception)))
        return caught.exception

    def paths(self, profile_id: str) -> tuple[Path, Path, Path]:
        database = self.data_dir / "profiles" / f"{profile_id}.db"
        return database, Path(f"{database}-journal"), self.data_dir / "profiles" / f"{profile_id}.json"


class ConnectionRecorder:
    """Test double around a real connection: records every SQL text after the key was applied (no secret)."""

    def __init__(self, connection, statements: list[str]) -> None:
        self._connection, self._statements = connection, statements

    def execute(self, sql: str, *parameters):
        self._statements.append(sql.strip())
        return self._connection.execute(sql, *parameters)

    def __getattr__(self, name: str):
        return getattr(self._connection, name)


def recording_connect(statements: list[str], kinds: list[tuple[str, bool]]):
    real = storage._connect

    def connect(path, mode, password, *, owner):
        kinds.append((mode, password is not None))
        return ConnectionRecorder(real(path, mode, password, owner=owner), statements)

    return connect


# storage: creation and opening


class DatabaseCreation(PlainTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.folder = self.root / "db"
        self.folder.mkdir()
        self.plain, self.encrypted = self.folder / "plain.db", self.folder / "encrypted.db"

    def test_none_makes_a_real_plain_schema_v1_database(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        with mock.patch.object(storage, "_apply_key", wraps=storage._apply_key) as key:
            storage.create_database(self.plain, None, "GBP", owner=temporary_connections)
        self.assertEqual(key.call_count, 0, "no PRAGMA key at all for a plain database")
        data = self.plain.read_bytes()
        self.assertEqual(data[:16], storage.PLAIN_SQLITE_HEADER)
        self.assertEqual((int.from_bytes(data[16:18], "big"), len(data) % 4096), (4096, 0))
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["plain.db"], "no journal left")
        observer = sqlite3.connect(f"{self.plain.as_uri()}?mode=ro", uri=True)  # independent reader
        try:
            self.assertEqual(observer.execute("PRAGMA application_id").fetchone()[0], storage.APPLICATION_ID)
            self.assertEqual(observer.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(observer.execute("SELECT currency_code, data_revision FROM meta").fetchall(),
                             [("GBP", 0)])
            self.assertEqual(observer.execute("SELECT count(*) FROM backup_settings").fetchone()[0], 1)
            self.assertEqual(observer.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema"
                                              " ORDER BY type, name").fetchall(), storage._expected_schema())
            self.assertEqual(observer.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        finally:
            observer.close()
        with mock.patch.object(storage, "_apply_key", wraps=storage._apply_key) as key:
            storage.create_database(self.encrypted, self.password, "GBP", owner=temporary_connections)
        self.assertEqual(key.call_count, 2, "the encrypted branch keys its writer and its validator")
        self.assertNotEqual(self.encrypted.read_bytes()[:16], storage.PLAIN_SQLITE_HEADER)
        observer = sqlite3.connect(f"{self.encrypted.as_uri()}?mode=ro", uri=True)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                observer.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        finally:
            observer.close()

    def test_both_kinds_have_the_same_session_settings(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        storage.create_database(self.plain, None, "EUR", owner=temporary_connections)
        storage.create_database(self.encrypted, self.password, "EUR", owner=temporary_connections)
        for path, password in ((self.plain, None), (self.encrypted, self.password)):
            connection = storage.open_database(path, password, owner=temporary_connections)
            try:
                self.assertEqual([connection.execute(f"PRAGMA {name}").fetchone()[0] for name in (
                    "foreign_keys", "recursive_triggers", "synchronous", "journal_mode")], [1, 0, 2, "delete"])
                self.assertEqual(storage.read_revision(connection), 0)
            finally:
                connection.close()

    def test_only_none_means_no_password(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for value in INVALID_CHOICES:
            with self.subTest(value=repr(value)[:20]):
                self.assertRefusedUnchanged("password.policy", lambda: storage.create_database(
                    self.plain, value, "EUR", owner=temporary_connections), self.folder)
                self.assertFalse(self.plain.exists(), "nothing was created")
        self.assertEqual(storage.check_password_choice(None), None)
        self.assertEqual(storage.check_password_choice("Café-12345"), "Café-12345")  # password rules and NFC unchanged

    def test_an_existing_file_or_sidecar_is_never_overwritten(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        storage.create_database(self.plain, None, "EUR", owner=temporary_connections)
        self.assertRefusedUnchanged("storage.io", lambda: storage.create_database(self.plain, None, "EUR", owner=temporary_connections), self.folder)
        other = self.folder / "other.db"
        Path(f"{other}-journal").write_bytes(b"someone else's journal")
        self.assertRefusedUnchanged("storage.journal_present", lambda: storage.create_database(other, None, "EUR", owner=temporary_connections),
                                    self.folder)
        self.assertRefusedUnchanged("data.invalid", lambda: storage.create_database(self.folder / "x.db", None, "JPY", owner=temporary_connections),
                                    self.folder)

    def test_a_created_file_of_the_wrong_kind_is_an_internal_error(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        real_header = storage._read_header
        with mock.patch.object(storage, "_read_header", lambda path: b"\x00" * 18 if path == self.plain else
                               real_header(path)):
            with self.assertRaises(StorageError) as caught:
                storage.create_database(self.plain, None, "EUR", owner=temporary_connections)
        self.assertEqual(caught.exception.code, "internal")
        with mock.patch.object(storage, "_read_header", lambda path: storage.PLAIN_SQLITE_HEADER + b"\x10\x00"):
            with self.assertRaises(StorageError) as caught:
                storage.create_database(self.encrypted, self.password, "EUR", owner=temporary_connections)
        self.assertEqual(caught.exception.code, "internal")


class DatabaseOpening(PlainTestCase):
    def setUp(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        super().setUp()
        self.folder = self.root / "db"
        self.folder.mkdir()
        self.plain, self.encrypted = self.folder / "plain.db", self.folder / "encrypted.db"
        storage.create_database(self.plain, None, "EUR", owner=temporary_connections)
        storage.create_database(self.encrypted, self.password, "EUR", owner=temporary_connections)

    def test_the_matrix_of_files_and_choices(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        connection = storage.open_database(self.plain, None, owner=temporary_connections)
        connection.close()
        connection = storage.open_database(self.encrypted, self.password, owner=temporary_connections)
        connection.close()
        no_sqlite = mock.patch.object(storage, "_connect", side_effect=AssertionError("SQLite must not be opened"))
        with no_sqlite:  # both mismatches are refused from the header, before any connection (RO or RW)
            error = self.assertRefusedUnchanged("profile.credentials", lambda: storage.open_database(
                self.plain, self.password, owner=temporary_connections), self.folder)
            self.assertIn("no password", str(error))
            error = self.assertRefusedUnchanged("profile.credentials", lambda: storage.open_database(
                self.encrypted, None, owner=temporary_connections), self.folder)
            self.assertIn("password is required", str(error))
            for value in INVALID_CHOICES:
                for path in (self.plain, self.encrypted):
                    self.assertRefusedUnchanged("password.policy", lambda: storage.open_database(path, value, owner=temporary_connections),
                                                self.folder)
        self.assertRefusedUnchanged("profile.credentials", lambda: storage.open_database(self.encrypted, new_password(), owner=temporary_connections),
                                    self.folder)
        missing = self.folder / "missing.db"
        self.assertRefusedUnchanged("profile.unavailable", lambda: storage.open_database(missing, None, owner=temporary_connections), self.folder)
        self.assertFalse(missing.exists())

    def test_damaged_or_foreign_plain_files_are_refused_unchanged(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        data = self.plain.read_bytes()
        pages = len(data) // 4096
        variants = {
            "page 1 body random": (data[:100] + secrets.token_bytes(4096 - 100) + data[4096:], "profile.damaged"),
            "middle page random": (data[:4096 * (pages // 2)] + secrets.token_bytes(4096)
                                   + data[4096 * (pages // 2 + 1):], "profile.damaged"),
            "last page random": (data[:-4096] + secrets.token_bytes(4096), "profile.damaged"),
            "one page missing": (data[:-4096], "profile.damaged"),
            "size not whole pages": (data + b"x" * 100, "profile.damaged"),
            "illegal page size": (data[:16] + b"\x01\x23" + data[18:], "profile.damaged"),
            "header only": (data[:18], "profile.damaged"),
            # SQLITE_NOTADB without a key: damaged, never "wrong password" (no password is involved)
            "payload fraction byte 21": (data[:21] + b"\x00" + data[22:], "profile.damaged"),
            "read version byte 19": (data[:19] + b"\x09" + data[20:], "profile.damaged"),
        }
        for label, (content, code) in variants.items():
            with self.subTest(label):
                path = self.folder / "variant.db"
                path.write_bytes(content)
                self.assertRefusedUnchanged(code, lambda: storage.open_database(path, None, owner=temporary_connections), self.folder)
                path.unlink()

    def test_validation_is_the_same_for_plain_files(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        hex_id = secrets.token_hex(16)
        variants = {
            "user_version 2": ("PRAGMA user_version = 2", "profile.incompatible"),
            "application_id 0": ("PRAGMA application_id = 0", "profile.incompatible"),
            "extra table": ("CREATE TABLE extra (x INTEGER) STRICT", "profile.incompatible"),
            "broken reference": (f"INSERT INTO rules VALUES ('{hex_id}', 0, 'x', '{'0' * 32}')", "profile.damaged"),
            "I4 wrong name_key": (f"INSERT INTO categories VALUES ('{hex_id}', 'Casa', 'wrong')", "profile.damaged"),
            "I3 no backup_settings row": ("DELETE FROM backup_settings", "profile.damaged"),
        }
        for label, (sql, code) in variants.items():
            with self.subTest(label):
                path = self.folder / "variant.db"
                storage.create_database(path, None, "EUR", owner=temporary_connections)
                observer = sqlite3.connect(path, isolation_level=None)  # test-only change, foreign keys off
                try:
                    observer.execute(sql)
                finally:
                    observer.close()
                self.assertRefusedUnchanged(code, lambda: storage.open_database(path, None, owner=temporary_connections), self.folder)
                path.unlink()
        for path, password in ((self.plain, None), (self.encrypted, self.password)):
            self.assertRefusedUnchanged("profile.damaged", lambda: storage.open_database(
                path, password, expected_currency="USD", owner=temporary_connections), self.folder)
            storage.open_database(path, password, expected_currency="EUR", owner=temporary_connections).close()

    def test_cipher_integrity_check_runs_only_on_encrypted_files(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for path, password, expected in ((self.encrypted, self.password, True), (self.plain, None, False)):
            statements, kinds = [], []
            with mock.patch.object(storage, "_connect", recording_connect(statements, kinds)):
                storage.open_database(path, password, owner=temporary_connections).close()
            self.assertEqual("PRAGMA cipher_integrity_check" in statements, expected, path.name)
            self.assertEqual(kinds, [("ro", expected), ("rw", expected)])  # validated read-only before read-write
            self.assertTrue(all(not sql.lower().startswith("pragma key") for sql in statements))
            for check in ("PRAGMA quick_check", "PRAGMA foreign_key_check", "PRAGMA application_id"):
                self.assertIn(check, statements)
        data = self.encrypted.read_bytes()
        self.encrypted.write_bytes(data[:-100] + bytes([data[-100] ^ 1]) + data[-99:])  # one bit of the last page
        self.assertRefusedUnchanged("profile.damaged", lambda: storage.open_database(self.encrypted, self.password, owner=temporary_connections),
                                    self.folder)


# profiles: creation, list, opening, permissions, publication


class ProfileLifecycle(PlainTestCase):
    def test_create_list_and_open_both_kinds(self) -> None:
        lock = self.lock()
        plain = profiles.create_profile(lock, "  Café Senza ", None, "CHF")
        protected = profiles.create_profile(lock, "Protetto", self.password, "CHF")
        self.assertEqual((plain.protected, protected.protected), (False, True))
        self.assertEqual(profiles.list_profiles(lock), [plain, protected])
        database, _, public = self.paths(plain.id)
        self.assertEqual(set(json.loads(public.read_text(encoding="utf-8"))), profiles.PROFILE_JSON_KEYS)
        self.assertEqual(json.loads(public.read_text(encoding="utf-8"))["name"], "Café Senza")
        self.assertEqual(sorted(p.name for p in (self.data_dir / "profiles").iterdir()), sorted(
            [f"{plain.id}.db", f"{plain.id}.json", f"{protected.id}.db", f"{protected.id}.json"]))
        self.assertEqual(list((self.data_dir / "staging").iterdir()), [])
        self.assertEqual(database.read_bytes()[:16], storage.PLAIN_SQLITE_HEADER)
        connection = profiles.open_profile(lock, plain.id, None)
        connection.close()
        connection = profiles.open_profile(lock, protected.id, self.password)
        connection.close()
        self.assertRefusedUnchanged("profile.credentials", lambda: profiles.open_profile(lock, plain.id, self.password))
        self.assertRefusedUnchanged("profile.credentials", lambda: profiles.open_profile(lock, protected.id, None))
        self.assertRefusedUnchanged("profile.name_conflict", lambda: profiles.create_profile(lock, "café senza", None,
                                                                                               "EUR"))
        for value in INVALID_CHOICES:
            self.assertRefusedUnchanged("password.policy", lambda: profiles.create_profile(lock, "Nuovo", value, "EUR"))
            self.assertRefusedUnchanged("password.policy", lambda: profiles.open_profile(lock, plain.id, value))

    def test_the_list_never_claims_a_protection_it_cannot_see(self) -> None:
        lock = self.lock()
        entries = {name: profiles.create_profile(lock, name, None if name == "Plain" else self.password, "EUR")
                   for name in ("Plain", "Protected", "Missing", "Truncated", "Folder", "Odd size", "Link")}
        self.paths(entries["Missing"].id)[0].unlink()
        truncated = self.paths(entries["Truncated"].id)[0]
        truncated.write_bytes(truncated.read_bytes()[:10])
        folder = self.paths(entries["Folder"].id)[0]
        folder.unlink()
        folder.mkdir()
        odd = self.paths(entries["Odd size"].id)[0]
        odd.write_bytes(odd.read_bytes() + b"x" * 100)
        link = self.paths(entries["Link"].id)[0]
        target = self.root / "elsewhere.db"
        link.replace(target)
        try:
            os.symlink(target, link)
        except OSError:  # creating symbolic links needs a privilege on Windows: a folder stands in for the link
            link.mkdir()
        damaged_id = profiles.new_profile_id()
        (self.data_dir / "profiles" / f"{damaged_id}.json").write_text("{not json", encoding="utf-8")
        before = self.files()
        with mock.patch.object(storage, "_connect", side_effect=AssertionError("the list never opens SQLite")):
            listed = {entry.id: (entry.status, entry.protected) for entry in profiles.list_profiles(lock)}
        self.assertEqual(self.files(), before, "the list changed files")
        self.assertEqual(listed, {
            entries["Plain"].id: ("available", False), entries["Protected"].id: ("available", True),
            entries["Missing"].id: ("unavailable", None), entries["Truncated"].id: ("available", None),
            entries["Folder"].id: ("available", None), entries["Odd size"].id: ("available", None),
            entries["Link"].id: ("available", None), damaged_id: ("damaged", None)})

    def test_files_of_plain_profiles_stay_private(self) -> None:
        lock = self.lock()
        plain = profiles.create_profile(lock, "Privato", None, "EUR")
        for folder in (self.data_dir, lock.profiles_dir, lock.staging_dir):
            # Unchanged private folder rule, also with a plain profile inside
            private_folder.require_private_folder(folder)
        if sys.platform == "win32":
            sid = private_folder._current_user_sid()
            for path in self.paths(plain.id)[0], self.paths(plain.id)[2]:
                self.assertTrue(private_folder.sddl_is_private(private_folder._windows_owner_and_dacl_sddl(path), sid),
                                path.name)
        with self.assertRaises(StorageError) as caught:
            acquire_instance_lock(self.data_dir)
        self.assertEqual(caught.exception.code, "instance.locked")
        released = acquire_instance_lock(self.root / "other")
        released.release()
        self.assertRefusedUnchanged("internal", lambda: profiles.open_profile(released, plain.id, None))

    def test_publication_failures_leave_no_usable_half_profile(self) -> None:
        lock = self.lock()
        with mock.patch.object(profiles, "_publish_database", side_effect=OSError("synthetic rename failure")):
            with self.assertRaises(OSError):
                profiles.create_profile(lock, "Fallito", None, "EUR")
        self.assertEqual(self.files(), {}, "only the files of the failed call were removed, all of them")
        with mock.patch.object(storage, "_validate_read_only", side_effect=StorageError("profile.damaged", "x")):
            with self.assertRaises(StorageError):
                profiles.create_profile(lock, "Non valido", None, "EUR")
        self.assertEqual(self.files(), {}, "a database that failed validation is never published")
        lock.release()
        child = start_child("crash-before-database-publication", self.data_dir, password=None)
        self.assertEqual(child.stdout.readline().strip(), "JSON PUBLISHED")
        finish(child)
        with acquire_instance_lock(self.data_dir) as lock:
            (entry,) = profiles.list_profiles(lock)
            self.assertEqual((entry.name, entry.status, entry.protected), ("Interrotto", "unavailable", None))
            with self.assertRaises(StorageError) as caught:
                profiles.open_profile(lock, entry.id, None)
            self.assertEqual(caught.exception.code, "profile.unavailable")
            self.assertEqual(profiles.remove_creation_residues(lock), (1, 0))  # the plain staging database only
            self.assertFalse((self.data_dir / "profiles" / f"{entry.id}.db").exists())


# Recovery of authentic hot journals, for both kinds


class PlainRecovery(PlainTestCase):
    def make(self, password: str | None) -> tuple[str, str]:
        with acquire_instance_lock(self.data_dir) as lock:
            profile = profiles.create_profile(lock, "Recupero " + secrets.token_hex(3), password, "EUR")
        child = start_child("pecunia-crash", self.data_dir, profile.id, password=password)
        committed = child.stdout.readline().strip()
        finish(child)
        self.assertTrue(committed.startswith("Committed "), "the child must crash inside the second write")
        self.assertHotJournal(profile.id, password)
        return profile.id, committed

    def assertHotJournal(self, profile_id: str, password: str | None) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        database, journal, _ = self.paths(profile_id)
        self.assertGreater(len(journal.read_bytes()), 512)
        self.assertEqual(journal.read_bytes()[:8], JOURNAL_MAGIC)
        before = fingerprint(database.parent)
        self.assertTrue(storage._journal_is_hot(database, password, owner=temporary_connections), "SQLite itself refuses the read-only read")
        self.assertEqual(fingerprint(database.parent), before)

    def test_a_hot_journal_is_recovered_through_a_private_copy_for_both_kinds(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for password in (None, self.password):
            with self.subTest(protected=password is not None):
                profile_id, committed = self.make(password)
                database, journal, _ = self.paths(profile_id)
                self.assertRefusedUnchanged("storage.journal_present", lambda: storage.open_database(database, password, owner=temporary_connections))
                copies, real_copy = [], storage._copy_to_new_file

                def copy(source, target, own_files):
                    real_copy(source, target, own_files)
                    if target.suffix == ".db":
                        copies.append(target.read_bytes()[:16] == storage.PLAIN_SQLITE_HEADER)

                lock = self.lock()
                with mock.patch.object(storage, "_copy_to_new_file", copy):
                    connection = profiles.open_profile(lock, profile_id, password)
                try:
                    self.assertEqual(copies, [password is None], "a protected copy stays encrypted")
                    self.assertEqual([r[0] for r in connection.execute("SELECT name FROM categories")], [committed])
                    self.assertEqual(storage.read_revision(connection), 1)
                    self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                    self.assertEqual(storage.write(connection, 1, lambda c: c.execute(
                        "INSERT INTO categories (id, name, name_key) VALUES (?, 'Dopo', 'dopo')",
                        (secrets.token_hex(16),))), 2)
                finally:
                    connection.close()
                lock.release()
                self.assertFalse(journal.exists())
                self.assertEqual(list((self.data_dir / "staging").iterdir()), [])
                self.assertEqual(storage.read_protection(database), password is not None)

    def test_refusals_with_a_hot_journal_leave_the_pair_byte_for_byte(self) -> None:
        for password in (None, self.password):
            with self.subTest(protected=password is not None):
                profile_id, committed = self.make(password)
                _, _, public = self.paths(profile_id)
                lock = self.lock()
                wrong_choice = self.password if password is None else None
                with mock.patch.object(storage, "_recover_through_private_copy",
                                       side_effect=AssertionError("refused before any copy")):
                    self.assertRefusedUnchanged("profile.credentials", lambda: profiles.open_profile(
                        lock, profile_id, wrong_choice))
                original = public.read_bytes()
                content = json.loads(original)
                content["currency_code"] = "USD"  # formally valid, different from the database (test-only edit)
                public.write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
                with mock.patch.object(storage, "_recover_through_private_copy",
                                       wraps=storage._recover_through_private_copy) as spy:
                    self.assertRefusedUnchanged("profile.damaged", lambda: profiles.open_profile(lock, profile_id,
                                                                                                 password))
                self.assertEqual(spy.call_count, 1, "refused by the private copy, before the original")
                self.assertHotJournal(profile_id, password)
                public.write_bytes(original)
                connection = profiles.open_profile(lock, profile_id, password)  # still recoverable afterwards
                try:
                    self.assertEqual([r[0] for r in connection.execute("SELECT name FROM categories")], [committed])
                finally:
                    connection.close()
                lock.release()

    def test_an_incompatible_plain_database_with_a_hot_journal_is_refused_unchanged(self) -> None:
        with acquire_instance_lock(self.data_dir) as lock:
            profile = profiles.create_profile(lock, "Estraneo", None, "EUR")
        database, journal, _ = self.paths(profile.id)
        observer = sqlite3.connect(database, isolation_level=None)  # test-only: user_version 2
        try:
            observer.execute("PRAGMA user_version = 2")
        finally:
            observer.close()
        child = start_child("raw-crash", database, password=None)
        self.assertEqual(child.stdout.readline().strip(), "CRASHING")
        finish(child)
        self.assertHotJournal(profile.id, None)
        lock = self.lock()
        with mock.patch.object(storage, "_recover_through_private_copy",
                               wraps=storage._recover_through_private_copy) as spy:
            self.assertRefusedUnchanged("profile.incompatible", lambda: profiles.open_profile(lock, profile.id, None))
        self.assertEqual(spy.call_count, 1)

    def test_a_live_writer_on_a_plain_profile_is_not_a_crash(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        with acquire_instance_lock(self.data_dir) as lock:
            profile = profiles.create_profile(lock, "Vivo", None, "EUR")
        database, journal, _ = self.paths(profile.id)
        writer = start_child("live-writer", database, password=None)
        self.addCleanup(finish, writer)
        self.assertEqual(writer.stdout.readline().strip(), "READY")
        self.assertTrue(journal.exists())
        self.assertFalse(storage._journal_is_hot(database, None, owner=temporary_connections))
        lock = self.lock()
        with mock.patch.object(storage, "_recover_through_private_copy", side_effect=AssertionError("not hot")):
            connection = profiles.open_profile(lock, profile.id, None)
        try:
            with self.assertRaises(sqlcipher3.OperationalError):  # SQLite itself refuses a second writer
                storage.write(connection, 0, lambda c: None)
        finally:
            connection.close()
        writer.stdin.write("GO\n")
        writer.stdin.flush()
        self.assertEqual(writer.stdout.readline().strip(), "DONE")
        finish(writer)


class CurrencyBeforeAnyWrite(PlainTestCase):
    def test_a_different_public_currency_is_refused_without_a_journal_too(self) -> None:
        lock = self.lock()
        for password in (None, self.password):
            profile = profiles.create_profile(lock, "Valuta " + str(password is None), password, "EUR")
            _, _, public = self.paths(profile.id)
            content = json.loads(public.read_text(encoding="utf-8"))
            content["currency_code"] = "CHF"
            public.write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
            statements, kinds = [], []
            with mock.patch.object(storage, "_connect", recording_connect(statements, kinds)):
                self.assertRefusedUnchanged("profile.damaged", lambda: profiles.open_profile(lock, profile.id,
                                                                                             password))
            self.assertEqual(kinds, [("ro", password is not None)], "refused in the read-only validation")


# Accounting and export on both kinds


class SameAccountingOnBothKinds(PlainTestCase):
    """Reference example: A and B with opening 0 on 2026-11-01; income 100000 and expense 12000 on A,
    transfer A->B 30000, expense 5000 on B. Balances A=58000, B=25000, global 83000; income 100000, expense
    17000 (the transfer is not an ordinary flow). Then one import row (-1,20 on A) and a plan matched to B's
    expense."""

    def run_example(self, lock, password: str | None) -> dict:
        profile = profiles.create_profile(lock, "Conti " + ("chiari" if password is None else "protetti"), password,
                                          "EUR")
        db = profiles.open_profile(lock, profile.id, password)
        try:
            revision = settings.save_settings(db, 0, categories=[CategoryInput(name="Casa")], product_layout=ProductLayout(
                groups=[], ungrouped_position=0, ungrouped_products=[
                    ProductInput(name="A", type="checking", opening_date="2026-11-01", opening_balance_minor=0),
                    ProductInput(name="B", type="prepaid_card", opening_date="2026-11-01", opening_balance_minor=0)]))
            ids = dict(db.execute("SELECT name, id FROM products").fetchall())
            a, b = ids["A"], ids["B"]
            save = lambda product, kind, amount, day, text: ledger.save_movement(
                db, storage.read_revision(db), product_id=product, kind=kind, amount_minor=amount, date=day,
                description=text)
            save(a, "income", 100_000, "2026-11-02", "Stipendio")
            save(a, "expense", 12_000, "2026-11-03", "Spesa A")
            ledger.save_transfer(db, storage.read_revision(db), from_product_id=a, to_product_id=b,
                                 amount_minor=30_000, date="2026-11-04", description="Giro")
            expense_b = save(b, "expense", 5_000, "2026-11-05", "Spesa B").id
            committed = storage.read_revision(db)
            with self.assertRaises(StorageError):  # stale revision: refused, nothing written
                ledger.save_movement(db, committed - 1, product_id=a, kind="income", amount_minor=1,
                                     date="2026-11-06", description="Rifiutato")

            def interrupted(connection):
                connection.execute("UPDATE meta SET ungrouped_position = 0")
                raise RuntimeError("synthetic failure inside the transaction")

            with self.assertRaises(RuntimeError):
                storage.write(db, committed, interrupted)
            self.assertEqual(storage.read_revision(db), committed, "neither attempt moved the revision")
            balances = ledger.read_balances(db, as_of_date="2026-11-30")
            first = ({p.product_id: p.balance_minor for p in balances.product_balances} == {a: 58_000, b: 25_000},
                     balances.global_balance_minor, balances.income_total_minor, balances.expense_total_minor)
            data = statement("10/11/2026;Importata;-1,20")
            preview = preview_import_duplicates(db, data, file_name="estratto.csv", model=model(), product_id=a)
            commit_import_movements(db, preview, data, file_name="estratto.csv", model=model(), product_id=a,
                                    sheet_name=preview.application.sheet_name, rows=[choice(2)],
                                    confirm_missing_currency=True)
            planned = plans.save_plan(db, storage.read_revision(db), product_id=b, date="2026-11-05", kind="expense",
                                      amount_minor=-5_000, description="Prevista").id
            plans.match_plan(db, storage.read_revision(db), planned_id=planned, transaction_id=expense_b,
                             accept_differences=False)
            revision = storage.read_revision(db)
        finally:
            db.close()
        db = profiles.open_profile(lock, profile.id, password)  # everything survives a reopening
        try:
            names = {product_id: name for name, product_id in ids.items()}
            movements = sorted((m.date, names[m.product_id], m.kind, m.amount_minor, m.description,
                                m.import_batch_id is not None, m.matched_planned_id is not None)
                               for m in ledger.list_movements(db).movements)
            after = ledger.read_balances(db, as_of_date="2026-11-30")
            annual = reports.read_annual_report(db, year=2026, as_of_date="2026-11-30").year_actual
            movement_ids = [m.id for m in ledger.list_movements(db).movements]
            export = exports.export_movements_xlsx(db, ids=movement_ids, expected_revision=revision, language="it-IT")
            with self.assertRaises(StorageError) as caught:
                exports.export_movements_xlsx(db, ids=movement_ids, expected_revision=revision - 1, language="it-IT")
            self.assertEqual(caught.exception.code, "data.conflict")
            return {"first": first, "movements": movements, "revision": revision,
                    "after": (sorted((names[p.product_id], p.balance_minor) for p in after.product_balances),
                              after.global_balance_minor, after.income_total_minor, after.expense_total_minor),
                    "annual": annual, "export": self.sheet(export.file_bytes)[:1] + sorted(
                        self.sheet(export.file_bytes)[1:], key=repr)}  # same-day rows are ordered by random ids
        finally:
            db.close()

    @staticmethod
    def sheet(file_bytes: bytes) -> list[tuple]:
        workbook = openpyxl.load_workbook(io.BytesIO(file_bytes))
        try:
            return [tuple(cell.value for cell in row) for row in workbook.worksheets[0].iter_rows()]
        finally:
            workbook.close()

    def test_the_same_example_gives_the_same_results(self) -> None:
        lock = self.lock()
        plain, protected = self.run_example(lock, None), self.run_example(lock, self.password)
        self.assertEqual(plain["first"], (True, 83_000, 100_000, 17_000))
        self.assertEqual(plain["after"], ([("A", 57_880), ("B", 25_000)], 82_880, 100_000, 17_120))
        self.assertEqual(plain["export"][0], ("Data", "Gruppo", "Tipologia", "Prodotto", "Tipo", "Categoria",
                                              "Descrizione", "Importo", "Detrazione", "Note"))
        self.assertEqual(sorted(round(row[7] * 100) for row in plain["export"][1:]),
                         sorted(m[3] for m in plain["movements"]))
        self.assertEqual(plain, protected)  # logical values, not bytes
        self.assertEqual(len(plain["movements"]), 6)
        self.assertEqual([m[5:] for m in plain["movements"] if m[4] in ("Importata", "Spesa B")],
                         [(False, True), (True, False)])  # Spesa B (matched), then the imported row


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
