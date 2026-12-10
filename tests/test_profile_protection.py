"""Tests of the protection of an existing plain profile (`profiles.protect_profile`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_profile_protection -v

Every test works in its own new temporary folder with synthetic data; passwords are random and never printed
(they reach child processes on stdin only). Refusals are checked with a SHA-256 fingerprint of every file of the
data folder before and after. The content of a profile is compared with `dump`, an oracle of this file that reads
every table of the real file with its own raw connection: it is independent of the digest of production code.

Interruptions are REAL: a child process runs the real `protect_profile` and dies with os._exit at a checkpoint
reached inside the real call (wrappers installed only in the child), or is killed from outside with
TerminateProcess while SQLCipher's native `sqlcipher_export` is running (checkpoint 4: the child announces the call
right before it, the parent sees the encrypted copy growing, kills the child, then checks that the call never
returned). A kill of a process does not prove anything about a power loss.

Fault injection (patches in this process) is used only where a failure cannot be produced for real; each such test
says so. One failure IS real: an open read-only connection makes Windows refuse the final os.replace.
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
import time
import traceback
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import openpyxl
import sqlcipher3

from pecunia import exports, ledger, plans, private_folder, profiles, reports, settings, storage
from pecunia.import_commit import commit_import_movements
from pecunia.import_preview import preview_import_duplicates
from pecunia.profiles import acquire_instance_lock
from pecunia.settings import CategoryInput, GroupInput, ProductInput, ProductLayout, RuleInput
from pecunia.storage import StorageError
from tests.test_import_commit import choice
from tests.test_import_preview import model, statement
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish

ROOT = Path(__file__).resolve().parents[1]
AS_OF, HORIZON = "2026-11-30", "2199-12-31"
MARKER = "MARCATORE-SINTETICO-PROTEZIONE"  # a text that must never appear outside the plain source
STAMP = "2026-01-01T00:00:00Z"
INVALID_PASSWORDS = [None, "", " ", "        ", "short", True, 0, b"bytes-password", "spazio interno x", "emoji😀abc"]


def new_password() -> str:
    # Quote, backslash and a non-ASCII letter: all allowed by the password rules
    return secrets.token_urlsafe(9) + "'\\ü"


def fingerprint(*folders: Path) -> dict[str, str]:
    """SHA-256 of every file below `folders`; folders and links are named, never followed."""
    result = {}
    for folder in folders:
        for item in sorted(folder.rglob("*")) if folder.exists() else []:
            key = str(item.relative_to(folder.parent))
            result[key] = (hashlib.sha256(item.read_bytes()).hexdigest() if item.is_file() and not item.is_symlink()
                           else "<not a regular file>")
    return result


def dump(path: Path, password: str | None) -> dict[str, tuple]:
    """Independent oracle: every table of the file (found in sqlite_schema), every column and row with its Python
    type, ordered by all columns of the primary key. A raw read-only connection, closed at the end."""
    connection = sqlcipher3.connect(f"{path.as_uri()}?mode=ro", uri=True, isolation_level=None)
    try:
        if password is not None:
            connection.execute("PRAGMA key = '" + password.replace("'", "''") + "'")
        result = {}
        for (table,) in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name"):
            info = connection.execute(f"PRAGMA table_info({table})").fetchall()
            key = [row[1] for row in sorted(info, key=lambda row: row[5]) if row[5]]
            rows = connection.execute(f"SELECT * FROM {table} ORDER BY {', '.join(key)}").fetchall()
            result[table] = (tuple(row[1] for row in info), tuple(tuple((type(v).__name__, v) for v in r) for r in rows))
        result["(pragmas)"] = tuple(connection.execute(f"PRAGMA {name}").fetchone()[0]
                                    for name in ("user_version", "application_id", "journal_mode"))
        result["(schema)"] = tuple(connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema"
                                                      " ORDER BY type, name").fetchall())
        return result
    finally:
        connection.close()


# Child processes (password on stdin)


def start_child(role: str, *arguments: object, password: str) -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, "-B", "-E", "-s", "-m", "tests.test_profile_protection", "child", role, *map(str, arguments)],
        cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
    )  # explicit UTF-8 both ways: the password reaches the child unchanged whatever the console code page
    process.stdin.write(password + "\n")
    process.stdin.flush()
    return process


class ConversionConnection:
    """Child-side wrapper of the conversion connection: announces the native export and stops at checkpoints."""

    def __init__(self, connection, checkpoint: int, say) -> None:
        self._connection, self._checkpoint, self._say = connection, checkpoint, say

    def execute(self, sql: str, *parameters):
        if sql.startswith("SELECT sqlcipher_export"):
            if self._checkpoint == 3:
                self._say("CHECKPOINT 3")
                os._exit(0)
            if self._checkpoint == 4:
                self._say("EXPORT ENTERED")  # the native call starts right after this line
            result = self._connection.execute(sql, *parameters)
            if self._checkpoint == 4:
                self._say("EXPORT RETURNED")  # must never be read: the parent kills the child during the call
                sys.stdin.readline()
            if self._checkpoint == 5:
                self._say("CHECKPOINT 5")
                os._exit(0)
            return result
        return self._connection.execute(sql, *parameters)

    def __getattr__(self, name: str):
        return getattr(self._connection, name)


def child_main(role: str, *arguments: str) -> None:
    say = lambda text: print(text, flush=True)
    password = sys.stdin.buffer.readline().decode("utf-8").rstrip("\r\n")  # UTF-8, as the parent writes it
    if role == "protect-crash":
        data_dir, profile_id, checkpoint = Path(arguments[0]), arguments[1], int(arguments[2])
        lock = acquire_instance_lock(data_dir)
        calls = {"validated": 0, "content": 0}
        real = {"validated": storage._validated_digest, "content": storage._content_digest,
                "reserve": storage._reserve_new_file, "fsync": storage._fsync_file, "replace": os.replace,
                "connect": sqlcipher3.connect}

        def stop(number: int) -> None:
            say(f"CHECKPOINT {number}")
            os._exit(0)  # no finally, no cleanup, no lock release by Python: like a crash

        def validated(path, password_, expected_currency, *, owner):
            calls["validated"] += 1
            if checkpoint == 6 and calls["validated"] == 2:
                stop(6)  # the copy is closed; its independent validation has not started
            result = real["validated"](path, password_, expected_currency, owner=owner)
            if checkpoint == 1 and calls["validated"] == 1:
                stop(1)  # the source is validated; no staging file exists yet
            return result

        def content(connection, database):
            calls["content"] += 1  # 1 source validation, 2 export snapshot, 3 copy validation, 4 final check
            if checkpoint == 7 and calls["content"] == 3:
                stop(7)
            if checkpoint == 11 and calls["content"] == 4:
                stop(11)
            return real["content"](connection, database)

        def reserve(path, own_files):
            real["reserve"](path, own_files)
            if checkpoint == 2:
                stop(2)

        def fsync(path):
            if checkpoint == 8:
                stop(8)
            real["fsync"](path)

        def replace(source, target):
            if checkpoint == 9:
                stop(9)
            real["replace"](source, target)
            if checkpoint == 10:
                stop(10)

        def connect(database, *args, **kwargs):
            connection = real["connect"](database, *args, **kwargs)
            if "pecunia-rekey-" in str(database) and "mode=rw" in str(database):
                return ConversionConnection(connection, checkpoint, say)
            return connection

        with mock.patch.object(storage, "_validated_digest", validated), \
                mock.patch.object(storage, "_content_digest", content), \
                mock.patch.object(storage, "_reserve_new_file", reserve), \
                mock.patch.object(storage, "_fsync_file", fsync), mock.patch.object(os, "replace", replace), \
                mock.patch.object(sqlcipher3, "connect", connect):
            profiles.protect_profile(lock, profile_id, password)
        say("NOT CRASHED")
    elif role == "plain-crash":  # a plain session: one committed write, then a crash inside the next one
        lock = acquire_instance_lock(Path(arguments[0]))
        connection = profiles.open_profile(lock, arguments[1], None)
        revision = storage.read_revision(connection)
        committed = "Committed " + secrets.token_hex(4)
        storage.write(connection, revision, lambda c: c.execute(
            "INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)", (secrets.token_hex(16), committed,
                                                                             committed.casefold())))

        def crash_before_commit(c) -> None:
            add_uncommitted_rows(c)
            say(committed)
            os._exit(0)

        storage.write(connection, revision + 1, crash_before_commit)
    elif role == "hold-lock":
        lock = acquire_instance_lock(Path(arguments[0]))
        say("LOCKED")
        sys.stdin.readline()
        lock.release()


# Fixtures


def alter_the_copy_after_its_flush(alter) -> tuple[mock._patch, list[str]]:
    """Fault injection for an intermittent I/O error during the re-encryption (shared with the password change
    tests): a patch of
    storage._fsync_file that runs the REAL flush of the validated private copy, then `alter(path)` on that copy
    only, never on the original. Returns the patch and the names of the altered copies."""
    real_fsync, altered = storage._fsync_file, []

    def flush_then_alter(path):
        real_fsync(path)
        if "pecunia-rekey-" in path.name:
            alter(path)
            altered.append(path.name)

    return mock.patch.object(storage, "_fsync_file", flush_then_alter), altered


def cut_last_byte(path: Path) -> None:
    """What a text-mode open did to a copy ending with 0x1A: one byte less (binary here, on purpose)."""
    with open(path, "r+b") as file:
        file.truncate(path.stat().st_size - 1)


class ProtectionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-protection-test-"))
        self.addCleanup(shutil.rmtree, self.root)  # fails on Windows if a handle is still open
        self.data_dir = self.root / "data"
        self.password = new_password()
        self.lock_object = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock_object.release)

    def paths(self, profile_id: str) -> tuple[Path, Path, Path]:
        database = self.data_dir / "profiles" / f"{profile_id}.db"
        return database, Path(f"{database}-journal"), self.data_dir / "profiles" / f"{profile_id}.json"

    def files(self) -> dict[str, str]:
        return fingerprint(self.data_dir / "profiles", self.data_dir / "staging")

    def plain_profile(self, name: str = "Chiaro") -> profiles.ProfileEntry:
        profile = profiles.create_profile(self.lock_object, name, None, "EUR")
        connection = profiles.open_profile(self.lock_object, profile.id, None)
        try:
            settings.save_settings(connection, 0, categories=[CategoryInput(name="Casa")],
                                   product_layout=ProductLayout(groups=[], ungrouped_position=0, ungrouped_products=[
                                       ProductInput(name="A", type="checking")]))
            (product,) = connection.execute("SELECT id FROM products").fetchone()
            ledger.save_movement(connection, 1, product_id=product, kind="income", amount_minor=700, date="2026-11-01",
                                 description=MARKER)
        finally:
            connection.close()
        return profile

    def assertRefusedUnchanged(self, code: str, action) -> StorageError:
        before = self.files()
        with self.assertRaises(StorageError) as caught:
            action()
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        self.assertEqual(self.files(), before, "a refused protection changed files")
        self.assertNotIn(self.password, "".join(traceback.format_exception(caught.exception)))
        self.assertTrue(self.lock_object.held, "the caller's lock is never released")
        return caught.exception

    def assertOnlyMode(self, profile_id: str, password: str | None) -> None:
        """The profile opens with exactly this choice and is refused (unchanged) with the other ones."""
        connection = profiles.open_profile(self.lock_object, profile_id, password)
        connection.close()
        wrong = [None, new_password()] if password is not None else [new_password()]
        for other in wrong:
            self.assertRefusedUnchanged("profile.credentials", lambda: profiles.open_profile(
                self.lock_object, profile_id, other))

    def assertNoExtraPlainData(self) -> None:
        """Apart from the published `profiles/<id>.db` files (checked by each test for its own profile), no file
        of the data folder is a plain SQLite file or contains the synthetic marker: no plain copy, dump or log."""
        for path in sorted(self.data_dir.rglob("*")):
            authoritative = path.parent.name == "profiles" and profiles.PROFILE_ID.fullmatch(path.stem) and \
                path.suffix == ".db"
            if not path.is_file() or authoritative or path.name == "instance.lock":
                continue
            data = path.read_bytes()
            self.assertNotEqual(data[:16], storage.PLAIN_SQLITE_HEADER, path.name)
            self.assertNotIn(MARKER.encode(), data, path.name)


def oracle_profile(case: ProtectionTestCase) -> tuple[profiles.ProfileEntry, dict[str, str]]:
    """A plain profile with EVERY table filled. Products A (opening 100000) and B (opening 20000)
    in group "Conti" carry the reference example: A income 80000, expense 15000 (deduction 3000), transfer A->B
    20000 (out 2026-03-01, in 2026-03-02); B expense 5000. Balances A=145000, B=35000. C (wallet, no group, no
    opening) holds the rest: income 1 on 1900-01-01, two imported expenses (120 and 300), an expense of 1000
    matched to a plan, and a future plan of -10^13 on 2199-12-31. Rules, an import model, backup settings and two
    backup references with the same folder (composite key) are test fixtures; no real backup is touched."""
    lock = case.lock_object
    profile = profiles.create_profile(lock, "Completo", None, "EUR")
    db = profiles.open_profile(lock, profile.id, None)
    try:
        settings.save_settings(db, 0, categories=[CategoryInput(name="Casa"), CategoryInput(name="Caffè ☕ a;b|c")],
                               product_layout=ProductLayout(
                                   groups=[GroupInput(name="Conti", products=[
                                       ProductInput(name="A", type="checking", opening_date="2026-01-01",
                                                    opening_balance_minor=100_000, savings_mode="percentage",
                                                    savings_bps=1000),
                                       ProductInput(name="B", type="prepaid_card", opening_date="2026-01-01",
                                                    opening_balance_minor=20_000)])],
                                   ungrouped_products=[ProductInput(name="C", type="wallet")], ungrouped_position=1))
        ids = dict(db.execute("SELECT name, id FROM products UNION ALL SELECT name, id FROM categories").fetchall())
        settings.save_settings(db, storage.read_revision(db), rules=[RuleInput(pattern="caff", category_id=ids[
            "Caffè ☕ a;b|c"])], import_models=[model(name="Banca sintetica")])

        def save(product, kind, amount, day, text, **extra):
            return ledger.save_movement(db, storage.read_revision(db), product_id=ids[product], kind=kind,
                                        amount_minor=amount, date=day, description=text, **extra).id

        save("A", "income", 80_000, "2026-02-01", MARKER, note="x\x00y e\u0301 😀 a;b|c\nd", category_id=ids["Casa"])
        save("A", "expense", 15_000, "2026-02-02", "Spesa A", deduction_minor=3_000)
        transfer = ledger.save_transfer(db, storage.read_revision(db), from_product_id=ids["A"],
                                        to_product_id=ids["B"], amount_minor=20_000, date="2026-03-01",
                                        description="Giro")
        ledger.update_transfer(db, storage.read_revision(db), transfer_id=transfer.transfer_id, in_date="2026-03-02")
        save("B", "expense", 5_000, "2026-04-01", "Spesa B", note="")
        save("C", "income", 1, "1900-01-01", "Inizio")
        data = statement("10/11/2026;Importata uno;-1,20", "10/11/2026;Importata due;-3,00")
        preview = preview_import_duplicates(db, data, file_name="estratto.csv", model=model(), product_id=ids["C"])
        commit_import_movements(db, preview, data, file_name="estratto.csv", model=model(), product_id=ids["C"],
                                sheet_name=preview.application.sheet_name, rows=[choice(2), choice(3)],
                                confirm_missing_currency=True)
        matched = save("C", "expense", 1_000, "2026-11-05", "Abbinata")
        planned = plans.save_plan(db, storage.read_revision(db), product_id=ids["C"], date="2026-11-05", kind="expense",
                                  amount_minor=-1_000, description="Prevista").id
        plans.match_plan(db, storage.read_revision(db), planned_id=planned, transaction_id=matched,
                         accept_differences=False)
        plans.save_plan(db, storage.read_revision(db), product_id=ids["C"], date=HORIZON, kind="expense",
                        amount_minor=-10**13, description="Futura")

        def backup_fixture(connection) -> None:  # test-only SQL fills these tables directly
            connection.execute("UPDATE backup_settings SET auto_enabled = 1, frequency = 'monthly', copies = 7,"
                               " folder = 'C:\\Sintetico\\Backup', last_attempt_at = ?, last_success_at = ?,"
                               " last_error_code = 'backup.io'", (STAMP, STAMP))
            for name in ("backup_z_20260101_000000.pecunia", "backup_a_20260102_000000.pecunia"):
                connection.execute("INSERT INTO auto_backup_copies VALUES ('C:\\Sintetico\\Backup', ?, 123, ?, ?)",
                                   (name, "0" * 64, STAMP))

        storage.write(db, storage.read_revision(db), backup_fixture)
        empty = [table for table in storage.DIGEST_TABLES
                 if db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0]
        assert empty == [], empty  # every table of schema v1 has rows
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        db.close()
    return profile, ids


def readers(connection, ids: dict[str, str]) -> dict:
    """Results of the balance, report, movement and last-import readers and of the plans list: compared before and after
    the protection."""
    return {
        "balances": ledger.read_balances(connection, as_of_date=AS_OF),
        "movements": ledger.list_movements(connection),
        "settings": settings.read_settings(connection),
        "projected": ledger.read_projected_balances(connection, as_of_date=AS_OF, horizon_date=HORIZON),
        "annual": reports.read_annual_report(connection, year=2026, as_of_date=AS_OF, include_planned=True),
        "savings": reports.read_savings_report(connection, product_id=ids["A"], year=2026, as_of_date=AS_OF),
        "categories": reports.read_category_report(connection, year=2026, as_of_date=AS_OF, product_type="checking"),
        "last_imports": ledger.read_last_imports(connection),
        "plans": plans.list_plans(connection, as_of_date=AS_OF),
    }


def export_cells(connection) -> tuple[int, list[tuple]]:
    """An XLSX export of every movement: the revision and the cell values (never the bytes or the timed name)."""
    revision = storage.read_revision(connection)
    ids = [movement.id for movement in ledger.list_movements(connection).movements]
    result = exports.export_movements_xlsx(connection, ids=ids, expected_revision=revision, language="it-IT")
    workbook = openpyxl.load_workbook(io.BytesIO(result.file_bytes))
    try:
        return revision, [tuple(cell.value for cell in row) for row in workbook.worksheets[0].iter_rows()]
    finally:
        workbook.close()


# Contract


class ProtectionContract(ProtectionTestCase):
    def test_a_complete_profile_keeps_every_row_reader_and_public_file(self) -> None:
        profile, ids = oracle_profile(self)
        database, _, public = self.paths(profile.id)
        avatar = database.with_suffix(".png")
        avatar.write_bytes(b"\x89PNG synthetic")  # a PNG next to the profile must stay as it is
        json_before, dump_before = public.read_bytes(), dump(database, None)
        connection = profiles.open_profile(self.lock_object, profile.id, None)
        try:
            before, cells_before = readers(connection, ids), export_cells(connection)
            balances = {p.product_id: p.balance_minor for p in before["balances"].product_balances}
            self.assertEqual((balances[ids["A"]], balances[ids["B"]], balances[ids["C"]]), (145_000, 35_000, -1_419))
            self.assertEqual((before["balances"].global_balance_minor, before["balances"].income_total_minor,
                              before["balances"].expense_total_minor), (178_581, 80_001, 21_420))
        finally:
            connection.close()

        entry = profiles.protect_profile(self.lock_object, profile.id, self.password)
        self.assertEqual(entry, profiles.ProfileEntry(profile.id, "available", "Completo", "EUR", profile.created_at,
                                                      protected=True))
        self.assertEqual(profiles.list_profiles(self.lock_object), [entry])
        self.assertEqual((public.read_bytes(), avatar.read_bytes()), (json_before, b"\x89PNG synthetic"))
        self.assertEqual(list((self.data_dir / "staging").iterdir()), [])
        self.assertNotEqual(database.read_bytes()[:16], storage.PLAIN_SQLITE_HEADER)
        self.assertEqual(dump(database, self.password), dump_before)  # every row, type, schema object and pragma
        self.assertOnlyMode(profile.id, self.password)
        connection = profiles.open_profile(self.lock_object, profile.id, self.password)
        try:
            self.assertEqual(readers(connection, ids), before)  # revisions included: nothing was "written"
            self.assertEqual(export_cells(connection), cells_before)
            ledger.save_movement(connection, storage.read_revision(connection), product_id=ids["B"], kind="income",
                                 amount_minor=5, date="2026-11-20", description="Dopo")
        finally:
            connection.close()
        connection = profiles.open_profile(self.lock_object, profile.id, self.password)
        try:
            self.assertEqual(storage.read_revision(connection), before["balances"].revision + 1)
        finally:
            connection.close()
        if sys.platform == "win32":  # the replaced file keeps a private access list
            sid = private_folder._current_user_sid()
            self.assertTrue(private_folder.sddl_is_private(private_folder._windows_owner_and_dacl_sddl(database), sid))
        self.assertNoExtraPlainData()
        observer = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)  # independent reader: not readable
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                observer.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        finally:
            observer.close()

    def test_an_empty_profile_and_a_second_attempt(self) -> None:
        profile = profiles.create_profile(self.lock_object, "Vuoto", None, "CHF")
        self.assertEqual(profiles.protect_profile(self.lock_object, profile.id, self.password).protected, True)
        for password in (self.password, new_password()):  # already protected, with the same or another password
            self.assertRefusedUnchanged("profile.already_protected", lambda: profiles.protect_profile(
                self.lock_object, profile.id, password))

    def test_the_new_password_follows_the_password_rules_and_nothing_is_touched_otherwise(self) -> None:
        profile = self.plain_profile()
        with mock.patch.object(storage, "encrypt_plain_database", side_effect=AssertionError("checked before")):
            for value in INVALID_PASSWORDS:
                with self.subTest(value=repr(value)[:16]):
                    self.assertRefusedUnchanged("password.policy", lambda: profiles.protect_profile(
                        self.lock_object, profile.id, value))
        nfd = "Cafe\u0301-" + secrets.token_hex(4)  # NFD text: the key is derived from its NFC form, as at opening
        profiles.protect_profile(self.lock_object, profile.id, nfd)
        for spelling in (nfd, "Café-" + nfd[6:]):
            connection = profiles.open_profile(self.lock_object, profile.id, spelling)
            connection.close()


class RefusalsBeforeAnyWrite(ProtectionTestCase):
    def test_missing_malformed_damaged_and_incompatible_profiles(self) -> None:
        profile = self.plain_profile()
        database, _, public = self.paths(profile.id)
        for profile_id in (secrets.token_hex(16), "../" + profile.id, profile.id.upper(), 7):
            self.assertRefusedUnchanged("profile.unavailable", lambda: profiles.protect_profile(
                self.lock_object, profile_id, self.password))
        original_json = public.read_bytes()
        public.write_text("{damaged", encoding="utf-8")
        self.assertRefusedUnchanged("profile.damaged", lambda: profiles.protect_profile(self.lock_object, profile.id,
                                                                                         self.password))
        content = json.loads(original_json)
        content["currency_code"] = "USD"  # formally valid, different from the database
        public.write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
        with mock.patch.object(storage, "_reserve_new_file", side_effect=AssertionError("refused before staging")):
            self.assertRefusedUnchanged("profile.damaged", lambda: profiles.protect_profile(
                self.lock_object, profile.id, self.password))  # by the source validation, before any staging file
        public.write_bytes(original_json)
        variants = {
            "foreign plain SQLite": ("foreign", "profile.incompatible"),
            "damaged page": ("damaged", "profile.damaged"),
            "folder instead of the database": ("folder", "profile.damaged"),
            "missing database": ("missing", "profile.unavailable"),
        }
        original = database.read_bytes()
        for label, (kind, code) in variants.items():
            with self.subTest(label):
                database.unlink()
                if kind == "foreign":
                    observer = sqlite3.connect(database)
                    try:
                        observer.executescript("CREATE TABLE notes (x TEXT);")
                    finally:
                        observer.close()
                elif kind == "damaged":
                    database.write_bytes(original[:-4096] + secrets.token_bytes(4096))
                elif kind == "folder":
                    database.mkdir()
                self.assertRefusedUnchanged(code, lambda: profiles.protect_profile(self.lock_object, profile.id,
                                                                                    self.password))
                if database.is_dir():
                    database.rmdir()
                else:
                    database.unlink(missing_ok=True)
                database.write_bytes(original)
        self.assertOnlyMode(profile.id, None)

    def test_sidecars_are_refused_and_never_recovered(self) -> None:
        profile = self.plain_profile()
        database, journal, _ = self.paths(profile.id)
        for suffix, code in (("-journal", "storage.journal_present"), ("-wal", "profile.damaged"),
                             ("-shm", "profile.damaged")):
            with self.subTest(suffix):
                sidecar = Path(f"{database}{suffix}")
                sidecar.write_bytes(b"")  # a cold, empty sidecar is refused too
                self.assertRefusedUnchanged(code, lambda: profiles.protect_profile(self.lock_object, profile.id,
                                                                                    self.password))
                sidecar.unlink()
        self.lock_object.release()
        child = start_child("plain-crash", self.data_dir, profile.id, password="unused-password")  # REAL hot journal
        committed = child.stdout.readline().strip()
        finish(child)
        self.lock_object = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock_object.release)
        self.assertEqual(journal.read_bytes()[:8], JOURNAL_MAGIC)
        with mock.patch.object(storage, "_recover_through_private_copy", side_effect=AssertionError("no recovery")):
            self.assertRefusedUnchanged("storage.journal_present", lambda: profiles.protect_profile(
                self.lock_object, profile.id, self.password))
        # Journal recovery of a plain profile, separately
        connection = profiles.open_profile(self.lock_object, profile.id, None)
        try:
            self.assertIn(committed, [row[0] for row in connection.execute("SELECT name FROM categories")])
        finally:
            connection.close()

    def test_locks_private_folders_and_staging_collisions(self) -> None:
        profile = self.plain_profile()
        released = acquire_instance_lock(self.root / "other")
        released.release()
        self.assertRefusedUnchanged("internal", lambda: profiles.protect_profile(released, profile.id, self.password))
        self.lock_object.release()
        holder = start_child("hold-lock", self.data_dir, password="unused-password")  # a real second instance
        self.assertEqual(holder.stdout.readline().strip(), "LOCKED")
        with self.assertRaises(StorageError) as caught:
            acquire_instance_lock(self.data_dir)
        self.assertEqual(caught.exception.code, "instance.locked")
        finish(holder)
        self.lock_object = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock_object.release)
        # Fault injection: a folder that stopped being private (its ACL is never loosened for a test).
        with mock.patch.object(profiles, "require_private_folder", side_effect=StorageError("storage.io", "x")):
            self.assertRefusedUnchanged("storage.io", lambda: profiles.protect_profile(self.lock_object, profile.id,
                                                                                        self.password))
        taken = self.data_dir / "staging" / f"pecunia-rekey-{'a' * 32}.db"
        taken.write_bytes(b"someone else's file")
        with mock.patch.object(storage.secrets, "token_hex", return_value="a" * 32):
            self.assertRefusedUnchanged("storage.io", lambda: profiles.protect_profile(self.lock_object, profile.id,
                                                                                        self.password))
        self.assertEqual(taken.read_bytes(), b"someone else's file")
        taken.unlink()
        self.assertOnlyMode(profile.id, None)

    def test_a_lock_lost_before_the_replace_stops_everything(self) -> None:
        profile = self.plain_profile()
        real_encrypt = storage.encrypt_plain_database

        def encrypt_then_lose_the_lock(*args, **kwargs):  # fault injection: the lock ends between the two steps
            copy = real_encrypt(*args, **kwargs)
            self.lock_object.release()
            return copy

        before = self.files()
        with mock.patch.object(storage, "encrypt_plain_database", encrypt_then_lose_the_lock), \
                mock.patch.object(storage, "replace_with_encrypted_copy", side_effect=AssertionError("no replace")):
            with self.assertRaises(StorageError) as caught:
                profiles.protect_profile(self.lock_object, profile.id, self.password)
        self.assertEqual(caught.exception.code, "internal")
        self.assertEqual(self.files(), before, "the copy was removed, the original untouched")
        self.lock_object = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock_object.release)
        self.assertOnlyMode(profile.id, None)

    def test_the_complete_integrity_check_is_used_not_only_quick_check(self) -> None:
        profile = self.plain_profile()
        database, _, _ = self.paths(profile.id)
        def rewrite_index(old: str, new: str) -> None:  # test-only damage through SQLite's writable_schema
            observer = sqlite3.connect(database, isolation_level=None)
            try:
                observer.execute("PRAGMA writable_schema = ON")
                observer.execute("UPDATE sqlite_schema SET sql = replace(sql, ?, ?) WHERE name = 'transactions_category'",
                                 (old, new))
            finally:
                observer.close()

        observer = sqlite3.connect(database)
        try:
            (sql,) = observer.execute("SELECT sql FROM sqlite_schema WHERE name = 'transactions_category'").fetchone()
        finally:
            observer.close()
        self.assertTrue(sql.endswith("ON transactions (category_id)"), sql)
        rewrite_index("(category_id)", "(product_id)")
        observer = sqlite3.connect(database, isolation_level=None)  # the index now follows another column
        try:
            observer.execute("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                             " created_at, updated_at) SELECT ?, id, '2026-11-02', 'income', 5, 'Seconda', ?, ?"
                             " FROM products LIMIT 1", (secrets.token_hex(16), STAMP, STAMP))
        finally:
            observer.close()
        rewrite_index("(product_id)", "(category_id)")  # same schema text again, index content now wrong
        connection = profiles.open_profile(self.lock_object, profile.id, None)  # quick_check: not detected
        connection.close()
        self.assertRefusedUnchanged("profile.damaged", lambda: profiles.protect_profile(self.lock_object, profile.id,
                                                                                         self.password))

    def test_a_staging_folder_on_another_drive_is_refused(self) -> None:
        profile = self.plain_profile()
        real_stat, staging = os.stat, self.data_dir / "staging"

        def other_drive(path, *args, **kwargs):  # fault injection: no second drive is used by the tests
            result = real_stat(path, *args, **kwargs)
            if Path(path) == staging:
                values = list(result)
                values[2] += 1  # st_dev
                return os.stat_result(values)
            return result

        with mock.patch.object(storage.os, "stat", other_drive):
            error = self.assertRefusedUnchanged("storage.io", lambda: profiles.protect_profile(
                self.lock_object, profile.id, self.password))
        self.assertIn("same drive", str(error))

    def test_an_open_read_only_connection_makes_windows_refuse_the_replace(self) -> None:
        profile = self.plain_profile()
        database, _, _ = self.paths(profile.id)
        idle = sqlcipher3.connect(f"{database.as_uri()}?mode=ro", uri=True)  # REAL: an inactive reader of the file
        idle.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        replaces = []
        real_replace = os.replace

        def count_replace(source, target):
            replaces.append(Path(source).name)
            return real_replace(source, target)

        try:
            with mock.patch.object(os, "replace", count_replace):
                error = self.assertRefusedUnchanged("storage.io", lambda: profiles.protect_profile(
                    self.lock_object, profile.id, self.password))
        finally:
            idle.close()
        self.assertEqual(len(replaces), 1, "one attempt, no retry")
        self.assertIn("unchanged", str(error))
        self.assertIsInstance(error.__cause__, PermissionError)
        self.assertOnlyMode(profile.id, None)
        profiles.protect_profile(self.lock_object, profile.id, self.password)  # explicit new attempt, now free
        self.assertOnlyMode(profile.id, self.password)


# Content digest


class ContentDigest(ProtectionTestCase):
    def memory_database(self) -> sqlcipher3.Connection:
        connection = sqlcipher3.connect(":memory:", isolation_level=None)
        connection.executescript(storage._schema_sql())
        connection.execute("PRAGMA ignore_check_constraints = ON")  # test-only rows: one per table, any values
        for (trigger,) in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'trigger'").fetchall():
            connection.execute(f"DROP TRIGGER {trigger}")  # the digest reads tables only; triggers would add changes
        self.addCleanup(connection.close)
        return connection

    def test_the_table_list_is_exactly_schema_v1_with_its_primary_keys(self) -> None:
        connection = self.memory_database()
        expected = {}
        for (table,) in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name"):
            info = connection.execute(f"PRAGMA table_info({table})").fetchall()
            expected[table] = tuple(row[1] for row in sorted(info, key=lambda row: row[5]) if row[5])
        self.assertEqual(dict(sorted(storage.DIGEST_TABLES.items())), expected)

    def test_every_column_of_every_table_counts_and_physical_order_does_not(self) -> None:
        connection = self.memory_database()
        for table in storage.DIGEST_TABLES:
            columns = connection.execute(f"PRAGMA table_info({table})").fetchall()
            values = [1 if row[2] == "INTEGER" else "x" for row in columns]
            connection.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(values))})", values)
        base = storage._content_digest(connection, "main")
        for table in storage.DIGEST_TABLES:
            for _, column, kind, *_ in connection.execute(f"PRAGMA table_info({table})").fetchall():
                with self.subTest(table=table, column=column):
                    changed = "2" if kind == "INTEGER" else "'y'"
                    restore = "1" if kind == "INTEGER" else "'x'"
                    connection.execute(f"UPDATE {table} SET {column} = {changed}")
                    self.assertNotEqual(storage._content_digest(connection, "main"), base)
                    connection.execute(f"UPDATE {table} SET {column} = {restore}")
        self.assertEqual(storage._content_digest(connection, "main"), base)
        rows = [("backup_z.pecunia", 1), ("backup_a.pecunia", 2), ("backup_m.pecunia", 3)]
        first, second = self.memory_database(), self.memory_database()
        for connection_, order in ((first, rows), (second, list(reversed(rows)))):
            for name, size in order:
                connection_.execute("INSERT INTO auto_backup_copies VALUES ('F', ?, ?, ?, ?)", (name, size, "0" * 64,
                                                                                                STAMP))
        self.assertEqual(storage._content_digest(first, "main"), storage._content_digest(second, "main"))

    def test_the_encoding_is_unambiguous(self) -> None:
        def digest_of(name, name_key, rule_pattern="-"):
            connection = self.memory_database()
            connection.execute("INSERT INTO categories VALUES ('c', ?, ?)", (name, name_key))
            if rule_pattern != "-":
                connection.execute("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name,"
                                   " created_count) VALUES ('b', 'x', 'f', 'h', ?, 1)", (rule_pattern,))
            return storage._content_digest(connection, "main")

        self.assertNotEqual(digest_of("ab", "c"), digest_of("a", "bc"))  # boundaries between values
        self.assertNotEqual(digest_of("xSy", "z"), digest_of("x", "ySz"))  # values that contain a tag letter
        self.assertNotEqual(digest_of("a\x00b", "c"), digest_of("a", "\x00bc"))
        self.assertNotEqual(digest_of("é", "x"), digest_of("e\u0301", "x"))  # no normalization
        self.assertNotEqual(digest_of("x", "y", None), digest_of("x", "y", ""))  # NULL is not ""
        self.assertNotEqual(digest_of("😀", "x"), digest_of("??", "x"))
        self.assertNotEqual(digest_of("x", "y", None), digest_of("x", "y", "NULL"))
        self.assertNotEqual(digest_of("x", "y"), digest_of("x", "y", None))  # an empty table is not a NULL row
        with self.assertRaises(StorageError):
            storage._content_digest(self.memory_database(), "temp")  # only the two constant schema names


# Failures before and after the replace (fault injection in this process, each named)


class ProbedConnection:
    """Fault injection on the conversion connection only: `changes` maps a statement prefix to a replacement
    (None = skip it), `after_export` runs extra statements on the copy after sqlcipher_export."""

    def __init__(self, connection, changes, after_export) -> None:
        self._connection, self._changes, self._after_export = connection, changes, after_export

    def execute(self, sql: str, *parameters):
        for prefix, replacement in self._changes.items():
            if sql.startswith(prefix):
                if replacement is None:
                    return self._connection.execute("SELECT 1")
                sql, parameters = replacement, ()
        result = self._connection.execute(sql, *parameters)
        if sql.startswith("SELECT sqlcipher_export"):
            for statement_ in self._after_export:
                self._connection.execute(statement_)
        return result

    def __getattr__(self, name: str):
        return getattr(self._connection, name)


class FailuresAroundTheReplace(ProtectionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.profile = self.plain_profile()
        self.database, self.journal, self.public = self.paths(self.profile.id)

    def probe(self, changes=None, after_export=()):
        real = sqlcipher3.connect

        def connect(database, *args, **kwargs):
            connection = real(database, *args, **kwargs)
            if "pecunia-rekey-" in str(database) and "mode=rw" in str(database):
                return ProbedConnection(connection, changes or {}, after_export)
            return connection

        return mock.patch.object(sqlcipher3, "connect", connect)

    def protect(self):
        return profiles.protect_profile(self.lock_object, self.profile.id, self.password)

    def test_a_copy_that_differs_or_is_not_what_was_asked_is_never_published(self) -> None:
        other_key = "PRAGMA key = '" + new_password().replace("'", "''") + "'"
        cases = {
            "content changed after the export": ({}, ["UPDATE transactions SET note = 'altra'"], "internal"),
            "user_version not set": ({"PRAGMA main.user_version": None}, [], "profile.incompatible"),
            "application_id not set": ({"PRAGMA main.application_id": None}, [], "profile.incompatible"),
            "an index dropped": ({}, ["DROP INDEX transactions_category"], "profile.incompatible"),
            "copy not encrypted": ({"PRAGMA key": None}, [], "internal"),
            "copy encrypted with another key": ({"PRAGMA key": other_key}, [], "profile.credentials"),
        }
        for label, (changes, after, code) in cases.items():
            with self.subTest(label), self.probe(changes, after):
                self.assertRefusedUnchanged(code, self.protect)
        real_validated = storage._validated_digest

        def damage_copy_first(path, password, expected_currency, *, owner):
            if "pecunia-rekey-" in path.name:  # fault injection: a damaged page of the closed copy
                data = path.read_bytes()
                path.write_bytes(data[:-100] + bytes([data[-100] ^ 1]) + data[-99:])
            return real_validated(path, password, expected_currency, owner=owner)

        with mock.patch.object(storage, "_validated_digest", damage_copy_first):
            self.assertRefusedUnchanged("profile.damaged", self.protect)
        self.assertOnlyMode(self.profile.id, None)

    def test_injected_io_failures_before_the_replace(self) -> None:
        cases = {
            "exclusive creation": (storage.os, "open", OSError(5, "synthetic")),  # only while reserving the copy
            "flush": (storage.os, "fsync", OSError(5, "synthetic fsync failure")),
            "replace": (storage.os, "replace", PermissionError(5, "synthetic replace failure")),
        }
        for label, (target, name, error) in cases.items():
            with self.subTest(label):
                real = getattr(target, name)

                def failing(*args, **kwargs):
                    if label == "exclusive creation" and not (args[1] & os.O_EXCL):
                        return real(*args, **kwargs)
                    raise error

                with mock.patch.object(target, name, failing):
                    raised = self.assertRefusedUnchanged("storage.io", self.protect)
                if label == "flush":  # fsync now has an explicitly private, sanitized error boundary.
                    self.assertIsNone(raised.__cause__)
                    self.assertIsNone(raised.__context__)
                else:
                    self.assertIs(raised.__cause__, error)
        self.assertOnlyMode(self.profile.id, None)

    def test_a_copy_unreadable_right_before_the_replace_is_an_io_error(self) -> None:
        # Fault injection: a real read error at the last check (for example another program holding the new file)
        # stays `storage.io`. A separate case from the CTRL+Z cut of the copy found later by the diagnosis of
        # STORAGE-REKEY-INTERMITTENT-IO (see test_a_copy_changed_by_its_flush_is_refused_before_any_replace).
        real_header, replaces = storage._read_header, []

        def busy_at_the_last_check(path):
            if "pecunia-rekey-" in path.name and replaces == [] and busy_at_the_last_check.after_fsync:
                raise PermissionError(32, "synthetic sharing violation")
            return real_header(path)

        busy_at_the_last_check.after_fsync = False
        real_fsync = storage._fsync_file

        def fsync_then_mark(path):
            real_fsync(path)
            busy_at_the_last_check.after_fsync = True

        with (mock.patch.object(storage, "_read_header", busy_at_the_last_check),
              mock.patch.object(storage, "_fsync_file", fsync_then_mark),
              mock.patch.object(os, "replace", side_effect=lambda *a: replaces.append(a))):
            raised = self.assertRefusedUnchanged("storage.io", self.protect)
        self.assertEqual(replaces, [], "no replace after the failed check")
        self.assertIsInstance(raised.__cause__, PermissionError)
        self.assertOnlyMode(self.profile.id, None)

    def test_a_copy_changed_by_its_flush_is_refused_before_any_replace(self) -> None:
        # STORAGE-REKEY-INTERMITTENT-IO: the flush cut the final CTRL+Z byte of a copy that was already validated.
        # The copy writer compares the signature from before the flush with the one after it and refuses; the kind
        # check right before os.replace is a later, separate barrier, never reached here.
        alterations = {"last byte cut": cut_last_byte,
                       "time changed, size kept": lambda path: os.utime(path, ns=(1, 1))}
        for label, alter in alterations.items():
            with self.subTest(label):
                flush, altered = alter_the_copy_after_its_flush(alter)
                with flush, mock.patch.object(storage, "replace_with_encrypted_copy",
                                              wraps=storage.replace_with_encrypted_copy) as replace_step, \
                        mock.patch.object(os, "replace", wraps=os.replace) as replace:
                    raised = self.assertRefusedUnchanged("storage.io", self.protect)  # staging emptied too
                self.assertIn("changed while being flushed", str(raised))
                self.assertEqual(len(altered), 1)
                self.assertEqual((replace_step.call_count, replace.call_count), (0, 0), "no copy reached the replace")
        self.assertOnlyMode(self.profile.id, None)
        self.protect()  # nothing was left behind: a new explicit call succeeds
        self.assertOnlyMode(self.profile.id, self.password)

    def test_a_source_changed_before_the_replace_is_never_overwritten(self) -> None:
        real_fsync = storage._fsync_file

        def touch_source_then_flush(path):
            os.utime(self.database, ns=(1, 1))  # an observable change of the original (test only)
            real_fsync(path)

        before = hashlib.sha256(self.database.read_bytes()).hexdigest()
        with mock.patch.object(storage, "_fsync_file", touch_source_then_flush):
            with self.assertRaises(StorageError) as caught:
                self.protect()
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertEqual(hashlib.sha256(self.database.read_bytes()).hexdigest(), before)
        self.assertEqual(list((self.data_dir / "staging").iterdir()), [])
        self.assertOnlyMode(self.profile.id, None)

    def test_after_a_successful_replace_a_failed_check_is_never_called_unchanged(self) -> None:
        real_validated, calls = storage._validated_digest, []

        def fail_the_final_check(path, password, expected_currency, *, owner):
            calls.append(path.name)
            if path == self.database and password is not None:
                raise StorageError("profile.damaged", "synthetic failure of the final check")
            return real_validated(path, password, expected_currency, owner=owner)

        json_before = self.public.read_bytes()
        with mock.patch.object(storage, "_validated_digest", fail_the_final_check):
            with self.assertRaises(StorageError) as caught:
                self.protect()
        self.assertEqual(caught.exception.code, storage.PROTECTION_UNVERIFIED)
        self.assertIn("was replaced", str(caught.exception))
        self.assertNotIn("unchanged", str(caught.exception))
        self.assertEqual(len(calls), 3)  # source, copy, final: no retry
        self.assertTrue(self.lock_object.held)
        self.assertEqual(self.public.read_bytes(), json_before)
        self.assertEqual(list((self.data_dir / "staging").iterdir()), [])  # the copy IS the database now
        self.assertOnlyMode(self.profile.id, self.password)  # never back to plain

    def test_a_cleanup_failure_keeps_the_first_error_and_leaves_only_a_residue(self) -> None:
        real_unlink = Path.unlink

        def refuse_unlink(path, missing_ok=False):
            if "pecunia-rekey-" in path.name:
                raise PermissionError(13, "synthetic permission error")
            return real_unlink(path, missing_ok=missing_ok)

        with self.probe({}, ["UPDATE transactions SET note = 'altra'"]), mock.patch.object(Path, "unlink", refuse_unlink):
            with self.assertRaises(StorageError) as caught:
                self.protect()
        self.assertEqual(caught.exception.code, "internal")  # the digest mismatch, not the cleanup
        self.assertTrue(any("Could not remove" in note for note in getattr(caught.exception, "__notes__", [])))
        (residue,) = list((self.data_dir / "staging").iterdir())
        self.assertRegex(residue.name, r"^pecunia-rekey-[0-9a-f]{32}\.db$")
        self.assertNotEqual(residue.read_bytes()[:16], storage.PLAIN_SQLITE_HEADER)
        self.assertEqual(profiles.remove_creation_residues(self.lock_object), (1, 0))
        self.assertOnlyMode(self.profile.id, None)


class ResidueRules(ProtectionTestCase):
    def test_only_unpublished_rekey_copies_and_their_own_journals_are_removed(self) -> None:
        profile = self.plain_profile()
        database, journal, _ = self.paths(profile.id)
        staging, hexes = self.data_dir / "staging", [secrets.token_hex(16) for _ in range(5)]
        removed = [staging / f"pecunia-rekey-{hexes[0]}.db", staging / f"pecunia-rekey-{hexes[0]}.db-journal",
                   staging / f"pecunia-rekey-{hexes[1]}.db", staging / f"pecunia-create-{hexes[4]}.db"]
        kept = [staging / f"pecunia-rekey-{hexes[2]}.db-journal",  # a journal without its database
                staging / f"pecunia-rekey-{hexes[3].upper()}.db", staging / "pecunia-rekey-123.db",
                staging / f"pecunia-rekey-{hexes[1]}.db.bak", staging / f"xpecunia-rekey-{hexes[1]}.db",
                staging / "estraneo.txt", journal]
        for path in removed + kept:
            path.write_bytes(b"synthetic")
        doubtful = staging / f"pecunia-rekey-{secrets.token_hex(16)}.db"
        doubtful.write_bytes(b"synthetic")
        Path(f"{doubtful}-journal").mkdir()  # its "journal" is a folder: ownership not provable, both stay
        folder = staging / f"pecunia-rekey-{secrets.token_hex(16)}.db"
        folder.mkdir()
        (staging / "sottocartella").mkdir()
        (staging / "sottocartella" / f"pecunia-rekey-{hexes[1]}.db").write_bytes(b"synthetic")
        linked = staging / f"pecunia-rekey-{secrets.token_hex(16)}.db"
        try:
            os.symlink(database, linked)  # needs a privilege on Windows: otherwise this case is not run
        except OSError:
            linked = None
        authoritative = database.read_bytes()
        result = profiles.remove_creation_residues(self.lock_object)
        self.assertEqual(result[0], 4)
        self.assertFalse(any(path.exists() for path in removed))
        self.assertTrue(all(path.exists() for path in kept) and doubtful.exists() and folder.is_dir())
        self.assertTrue(Path(f"{doubtful}-journal").is_dir())
        self.assertTrue((staging / "sottocartella" / f"pecunia-rekey-{hexes[1]}.db").exists())
        self.assertEqual(database.read_bytes(), authoritative)
        if linked is not None:
            self.assertTrue(os.path.lexists(linked))


# Real interruptions of the real implementation


class RealInterruptions(ProtectionTestCase):
    def big_plain_profile(self) -> profiles.ProfileEntry:
        """A plain profile large enough (~100 MB) that the native export takes about a second."""
        profile = self.plain_profile("Grande")
        connection = profiles.open_profile(self.lock_object, profile.id, None)
        try:
            (product,) = connection.execute("SELECT id FROM products").fetchone()

            def fill(db) -> None:  # test-only SQL, one transaction
                db.executemany("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, note,"
                               " created_at, updated_at) VALUES (?, ?, '2026-01-01', 'income', ?, ?, ?, ?, ?)",
                               ((secrets.token_hex(16), product, n + 1, f"{MARKER} {n} " + "x" * 30, "nota " * 10,
                                 STAMP, STAMP) for n in range(200_000)))

            storage.write(connection, storage.read_revision(connection), fill)
        finally:
            connection.close()
        return profile

    def run_checkpoint(self, checkpoint: int, profile: profiles.ProfileEntry) -> list:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        database, journal, public = self.paths(profile.id)
        original = {"db": database.read_bytes(), "json": public.read_bytes()}
        content = dump(database, None)
        self.lock_object.release()
        child = start_child("protect-crash", self.data_dir, profile.id, checkpoint, password=self.password)
        observed = []
        if checkpoint == 4:
            self.assertEqual(child.stdout.readline().strip(), "EXPORT ENTERED")
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:  # the copy grows while SQLCipher exports natively
                copies = [p for p in (self.data_dir / "staging").iterdir() if p.name.endswith(".db")]
                size = copies[0].stat().st_size if copies else 0
                observed.append(size)
                if len([s for s in observed if s > 0]) >= 2 and observed[-1] > observed[-2] > 0:
                    break
                time.sleep(0.01)
            child.kill()  # TerminateProcess: no Python code of the child runs any more
            child.wait(timeout=60)
            remaining = child.stdout.read()
            child.stdout.close()
            child.stdin.close()
            self.assertNotIn("EXPORT RETURNED", remaining, "the kill must happen during the native call")
            self.assertGreater(observed[-1], observed[-2], "the copy was growing when the child was killed")
        else:
            line = child.stdout.readline().strip()
            finish(child)
            self.assertEqual(line, f"CHECKPOINT {checkpoint}", "the child reached the declared checkpoint")
        self.assertIsNotNone(child.returncode)
        # Evidence before any cleanup.
        staging = sorted(p.name for p in (self.data_dir / "staging").iterdir())
        self.assertEqual(public.read_bytes(), original["json"])
        self.assertFalse(journal.exists(), "never a journal next to the authoritative database")
        self.lock_object = acquire_instance_lock(self.data_dir)  # the dead child's lock is free again
        self.addCleanup(self.lock_object.release)
        if checkpoint == 9:  # the complete encrypted copy left in staging opens only with the new password
            (copy,) = [self.data_dir / "staging" / name for name in staging if name.endswith(".db")]
            before = fingerprint(self.data_dir / "staging")
            for other in (None, new_password()):
                with self.assertRaises(StorageError) as caught:
                    storage.open_database(copy, other, owner=temporary_connections)
                self.assertEqual(caught.exception.code, "profile.credentials")
            self.assertEqual(fingerprint(self.data_dir / "staging"), before)
            storage.open_database(copy, self.password, owner=temporary_connections).close()
            self.assertEqual(dump(copy, self.password), content)
        if checkpoint <= 9:
            self.assertEqual(database.read_bytes(), original["db"], "before the replace: byte for byte the same")
            self.assertNoExtraPlainData()
            self.assertOnlyMode(profile.id, None)
        else:
            self.assertEqual(dump(database, self.password), content, "after the replace: the complete copy")
            self.assertNoExtraPlainData()
            self.assertOnlyMode(profile.id, self.password)
            self.assertEqual({e.id: e.protected for e in profiles.list_profiles(self.lock_object)}[profile.id], True)
        foreign = self.data_dir / "staging" / "estraneo.txt"
        foreign.write_bytes(b"not Pecunia's")
        removed, untouched = profiles.remove_creation_residues(self.lock_object)
        self.assertEqual((removed, untouched), (len(staging), 1), staging)  # only own rekey residues
        self.assertEqual(sorted(p.name for p in (self.data_dir / "staging").iterdir()), ["estraneo.txt"])
        foreign.unlink()
        password = self.password if checkpoint >= 10 else None
        connection = profiles.open_profile(self.lock_object, profile.id, password)
        try:
            revision = storage.read_revision(connection)
            ledger.save_movement(connection, revision, product_id=connection.execute(
                "SELECT id FROM products").fetchone()[0], kind="income", amount_minor=1, date="2026-11-20",
                description="Dopo il crash")
        finally:
            connection.close()
        return [checkpoint, staging, observed[-3:]]

    def test_every_checkpoint_leaves_exactly_one_complete_state(self) -> None:
        results = []
        for checkpoint in (1, 2, 3, 5, 6, 7, 8, 9, 10, 11):
            with self.subTest(checkpoint=checkpoint):
                results.append(self.run_checkpoint(checkpoint, self.plain_profile(f"Crash {checkpoint}")))
        self.assertTrue(all(result[1] == [] for result in results if result[0] in (1, 10, 11)), results)
        for checkpoint, staging, _ in results:  # an own copy, and its own journal while its transaction was open
            if checkpoint in (2, 3, 5, 6, 7, 8, 9):
                self.assertRegex(staging[0], r"^pecunia-rekey-[0-9a-f]{32}\.db$")
                self.assertTrue(staging[1:] in ([], [staging[0] + "-journal"]), staging)

    def test_a_kill_during_the_native_sqlcipher_export(self) -> None:
        checkpoint, staging, sizes = self.run_checkpoint(4, self.big_plain_profile())
        self.assertTrue(staging and all(name.startswith("pecunia-rekey-") for name in staging), staging)
        print(f"\n[info] checkpoint 4: copy sizes seen during the export {sizes}, residues {len(staging)}",
              flush=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
