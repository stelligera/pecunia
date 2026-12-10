"""Tests of the encrypted storage core (`pecunia.storage`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -m unittest tests.test_storage -v

Every test works in its own new temporary folder with synthetic data and random passwords that are never
printed. A refused file is fingerprinted (SHA-256 of every file in the folder) before and after the attempt.
The folder is removed at the end: on Windows the removal fails if a connection or file handle is still open,
so a leaked connection makes the test fail.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import tempfile
import traceback
import unicodedata
import unittest
from pathlib import Path

import sqlcipher3

from pecunia import ledger, plans, settings, storage
from pecunia.storage import StorageError


def new_password() -> str:
    """Random synthetic password that also exercises the literal escaping (quote, backslash, non-ASCII)."""
    return secrets.token_urlsafe(12) + "'\\ü"


def fingerprint(folder: Path) -> dict[str, str]:
    """SHA-256 of every file in `folder`: detects any created, removed or modified byte, sidecars included."""
    return {
        item.name: hashlib.sha256(item.read_bytes()).hexdigest() if item.is_file() else "<folder>"
        for item in sorted(folder.iterdir())
    }


def make_encrypted_database(path: Path, password: str, script: str) -> None:
    """Build an arbitrary encrypted database directly with the driver (used to create incompatible files)."""
    connection = sqlcipher3.connect(str(path), isolation_level=None)
    try:
        connection.execute("PRAGMA key = '" + password.replace("'", "''") + "'")
        connection.executescript(script)
    finally:
        connection.close()


def schema_sql() -> str:
    return storage.SCHEMA_FILE.read_text(encoding="utf-8")


def random_id() -> str:
    return secrets.token_hex(16)


def install_deferred_fk_failure(connection, trigger_name: str, table: str = "transactions") -> None:
    """Inject a missing peer after I1, so the real deferred FK fails at COMMIT.

    Previously these fixtures broke a pair during the operation. Stronger I1
    now rejects that state before COMMIT. A TEMP trigger at the revision step
    keeps the tests focused on their original, later rollback boundary, without
    replacing either I1 or storage.write. Only synthetic test connections use it.
    """
    if table not in ("transactions", "planned") or not trigger_name.isidentifier():
        raise ValueError("Fixed test table and trigger identifiers required")
    connection.execute(f'CREATE TEMP TRIGGER "{trigger_name}" AFTER UPDATE OF data_revision ON main.meta BEGIN'
        f" INSERT INTO {table} (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
        " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
        " VALUES (lower(hex(randomblob(16))), (SELECT id FROM products ORDER BY id LIMIT 1),"
        " '2026-11-28', 'transfer', -1, lower(hex(randomblob(16))), 'out', 'in', 1, 'orphan',"
        " '2026-11-28T12:00:00Z', '2026-11-28T12:00:00Z'); END")


# Shared with the GUI test: every value is written with JSON escapes, so each character is explicit.
PASSWORD_CASES = json.loads(Path(__file__).with_name("password_rule_cases.json").read_text(encoding="ascii"))
# Refused cases also tried against real files: at least one per rule (emoji, Cf, surrogate, keycap, symbol...).
REFUSED_FILE_CASES = [case for case in PASSWORD_CASES if case["id"] in (
    "emoji_u1f600", "zwj_family_sequence", "zwsp", "lone_high_surrogate_inside", "keycap_digit_without_vs16",
    "copyright_u00a9", "nbsp", "nul", "len65")]
# First broken rule behind each engine message. The public error stays `password.policy`; the message is only
# read here to check that the engine and the GUI report the same first reason (field `reason` of the cases).
ENGINE_MESSAGE_REASONS = {
    "The password must have 8 to 64 characters.": {"length"},
    "The password must be valid Unicode text.": {"surrogate"},
    "The password must not contain spaces or control characters.": {"space", "control"},
    "The password must not contain invisible format characters.": {"format"},
    "The password must not contain emoji.": {"emoji"},
}


class StorageTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="pecunia-storage-test-"))
        self.addCleanup(shutil.rmtree, self.folder)  # fails on Windows if a handle is still open
        self.password = new_password()
        self.path = self.folder / "profile.db"

    def create(self, currency: str = "EUR") -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        storage.create_database(self.path, self.password, currency, owner=temporary_connections)

    def open(self) -> sqlcipher3.Connection:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        connection = storage.open_database(self.path, self.password, owner=temporary_connections)
        self.addCleanup(connection.close)
        return connection

    def assertRefused(self, code: str, action) -> StorageError:
        """`action` must fail with `code` and leave every byte of the folder unchanged."""
        before = fingerprint(self.folder)
        with self.assertRaises(StorageError) as caught:
            action()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(fingerprint(self.folder), before, "a refused operation changed files")
        return caught.exception


class CreateAndOpen(StorageTestCase):
    def test_driver_is_sqlcipher_4(self) -> None:
        connection = sqlcipher3.connect(":memory:")
        try:
            version = connection.execute("PRAGMA cipher_version").fetchone()[0]
        finally:
            connection.close()
        self.assertTrue(version.startswith("4."), version)

    def test_create_makes_an_encrypted_schema_v1_database(self) -> None:
        self.create("CHF")
        data = self.path.read_bytes()
        self.assertNotEqual(data[:16], storage.PLAIN_SQLITE_HEADER)
        self.assertEqual(len(data) % storage.PAGE_SIZE, 0)
        self.assertEqual([item.name for item in self.folder.iterdir()], ["profile.db"], "no journal left")
        plain = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                plain.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        finally:
            plain.close()
        connection = self.open()
        self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertEqual(storage.SCHEMA_VERSION, 1)
        self.assertEqual(connection.execute("PRAGMA application_id").fetchone()[0], storage.APPLICATION_ID)
        self.assertEqual(
            connection.execute("SELECT currency_code, data_revision, lock_minutes FROM meta").fetchall(),
            [("CHF", 0, 15)],
        )
        self.assertEqual(connection.execute("SELECT count(*) FROM backup_settings").fetchone()[0], 1)
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
        self.assertEqual(len(tables), 12)
        self.assertIn("transactions", tables)

    def test_session_settings(self) -> None:
        self.create()
        connection = self.open()
        self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(connection.execute("PRAGMA recursive_triggers").fetchone()[0], 0)
        self.assertEqual(connection.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        self.assertFalse(connection.in_transaction)

    def test_open_and_close_change_nothing(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.create()
        before = fingerprint(self.folder)
        storage.open_database(self.path, self.password, owner=temporary_connections).close()
        self.assertEqual(fingerprint(self.folder), before)

    def test_password_is_normalized_to_nfc(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        decomposed = "Café-" + secrets.token_hex(4)
        composed = "Café-" + decomposed[6:]
        storage.create_database(self.path, decomposed, "EUR", owner=temporary_connections)
        storage.open_database(self.path, composed, owner=temporary_connections).close()

    def test_every_currency(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for currency in storage.CURRENCIES:
            path = self.folder / f"{currency}.db"
            storage.create_database(path, self.password, currency, owner=temporary_connections)
            connection = storage.open_database(path, self.password, owner=temporary_connections)
            try:
                self.assertEqual(connection.execute("SELECT currency_code FROM meta").fetchone()[0], currency)
            finally:
                connection.close()


class Transactions(StorageTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.create()

    @staticmethod
    def add_category(name: str, name_key: str | None = None):
        def operation(connection: sqlcipher3.Connection) -> None:
            connection.execute(
                "INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)",
                (random_id(), name, storage.name_key_for(name) if name_key is None else name_key),
            )
        return operation

    def categories_after_reopen(self) -> tuple[list[str], int]:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        connection = storage.open_database(self.path, self.password, owner=temporary_connections)
        try:
            names = [row[0] for row in connection.execute("SELECT name FROM categories ORDER BY name")]
            return names, storage.read_revision(connection)
        finally:
            connection.close()

    def test_commit_persists_after_reopen(self) -> None:
        connection = self.open()
        self.assertEqual(storage.write(connection, 0, self.add_category("Spesa")), 1)
        self.assertEqual(storage.write(connection, 1, self.add_category("Casa")), 2)
        connection.close()
        self.assertEqual(self.categories_after_reopen(), (["Casa", "Spesa"], 2))

    def test_exception_rolls_back_everything(self) -> None:
        connection = self.open()

        def fails_halfway(connection: sqlcipher3.Connection) -> None:
            self.add_category("Prima")(connection)
            raise RuntimeError("synthetic failure")

        with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
            storage.write(connection, 0, fails_halfway)
        self.assertFalse(connection.in_transaction)
        self.assertEqual(storage.read_revision(connection), 0, "the connection stays usable")
        connection.close()
        self.assertEqual(self.categories_after_reopen(), ([], 0))

    def test_constraint_error_rolls_back(self) -> None:
        connection = self.open()

        def duplicate(connection: sqlcipher3.Connection) -> None:
            self.add_category("Uno")(connection)
            self.add_category("Uno")(connection)  # UNIQUE name_key

        with self.assertRaises(sqlcipher3.IntegrityError):
            storage.write(connection, 0, duplicate)
        connection.close()
        self.assertEqual(self.categories_after_reopen(), ([], 0))

    def test_deferred_foreign_key_failing_at_commit_rolls_back(self) -> None:
        connection = self.open()
        product = random_id()

        def add_product(connection: sqlcipher3.Connection) -> None:
            connection.execute(
                "INSERT INTO products (id, name, name_key, type, position) VALUES (?, 'Conto', 'conto', 'checking', 0)",
                (product,),
            )

        storage.write(connection, 0, add_product)

        install_deferred_fk_failure(connection, "orphan_after_revision")
        with self.assertRaises(sqlcipher3.IntegrityError):
            storage.write(connection, 1, self.add_category("Transient"))
        self.assertFalse(connection.in_transaction)
        self.assertEqual(connection.execute("SELECT count(*) FROM transactions").fetchone()[0], 0)
        self.assertEqual(connection.execute("SELECT count(*) FROM categories").fetchone()[0], 0)
        self.assertEqual(storage.read_revision(connection), 1)

    def test_invariant_violation_rolls_back(self) -> None:
        connection = self.open()
        with self.assertRaises(StorageError) as caught:
            storage.write(connection, 0, self.add_category("Svago", name_key="SVAGO"))  # I4: not casefold(NFC)
        self.assertEqual(caught.exception.code, "data.invalid")
        connection.close()
        self.assertEqual(self.categories_after_reopen(), ([], 0))

    def test_stale_revision_writes_nothing(self) -> None:
        connection = self.open()
        with self.assertRaises(StorageError) as caught:
            storage.write(connection, 7, self.add_category("Mai"))
        self.assertEqual(caught.exception.code, "data.conflict")
        connection.close()
        self.assertEqual(self.categories_after_reopen(), ([], 0))

    def test_operation_must_not_end_the_transaction(self) -> None:
        connection = self.open()
        with self.assertRaises(StorageError) as caught:
            storage.write(connection, 0, lambda c: c.execute("ROLLBACK"))
        self.assertEqual(caught.exception.code, "internal")
        self.assertFalse(connection.in_transaction)


class TransferPeerValidation(StorageTestCase):
    """Test the SQL constraints and I1 separately, on both transfer tables.

    Invalid fixtures alone may disable constraints on their own connection. The
    production validator and transaction boundary are never replaced or patched.
    """

    def pair(self, table: str, *, encrypted: bool = False):
        self.assertIn(table, ("transactions", "planned"))
        self.path = self.folder / (random_id() + ".db")
        password = self.password if encrypted else None
        owner = storage.TemporaryConnections()
        self.addCleanup(owner.finish)
        storage.create_database(self.path, password, "EUR", owner=owner)
        connection = storage.open_database(self.path, password, owner=owner)
        self.addCleanup(connection.close)
        settings.save_settings(connection, 0, product_layout=settings.ProductLayout(
            groups=[], ungrouped_position=0, ungrouped_products=[
                settings.ProductInput(name="Synthetic A", type="checking"),
                settings.ProductInput(name="Synthetic B", type="cash"),
            ]))
        a, b = settings.read_settings(connection).product_layout.ungrouped_products
        revision = storage.read_revision(connection)
        if table == "transactions":
            ledger.save_transfer(connection, revision, from_product_id=a.id, to_product_id=b.id,
                                 amount_minor=500, date="2026-11-28", description="Synthetic pair")
        else:
            plans.save_planned_transfer(connection, revision, from_product_id=a.id, to_product_id=b.id,
                amount_minor=500, out_date="2026-12-01", in_date="2026-12-02",
                out_description="Synthetic out", in_description="Synthetic in")
        self.assertIsNone(storage._find_invariant_violation(connection))
        return connection, owner, password

    def snapshot(self, connection) -> dict:
        tables = connection.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name").fetchall()
        return {name: connection.execute(f'SELECT * FROM "{name}" ORDER BY 1').fetchall() for (name,) in tables}

    def ordinary(self, connection, table: str) -> str:
        (product_id,) = connection.execute("SELECT id FROM products ORDER BY name LIMIT 1").fetchone()
        arguments = dict(product_id=product_id, kind="income", amount_minor=100,
                         date="2026-11-28", description="Synthetic ordinary")
        save = ledger.save_movement if table == "transactions" else plans.save_plan
        return save(connection, storage.read_revision(connection), **arguments).id

    def corruption_cases(self, table: str) -> dict[str, str]:
        # Table names are fixed by the caller, never user input. Each statement
        # is deliberately corrupt test SQL, not an operation offered by Pecunia.
        return {
            "original NULL peers and unequal amounts":
                f"UPDATE {table} SET transfer_peer_amount_minor=NULL,"
                " amount_minor=CASE transfer_leg WHEN 'in' THEN 501 ELSE amount_minor END",
            "opposite amounts but NULL peer":
                f"UPDATE {table} SET transfer_peer_amount_minor=NULL WHERE transfer_leg='out'",
            "unequal actual peers, locally consistent duplicate amounts":
                f"UPDATE {table} SET amount_minor=501, transfer_peer_amount_minor=-501 WHERE transfer_leg='in'",
            "missing side": f"DELETE FROM {table} WHERE transfer_leg='in'",
            "missing transfer id": f"UPDATE {table} SET transfer_id=NULL WHERE transfer_leg='out'",
            "missing leg": f"UPDATE {table} SET transfer_leg=NULL WHERE transfer_leg='out'",
            "missing peer leg": f"UPDATE {table} SET transfer_peer_leg=NULL WHERE transfer_leg='out'",
            "nonreciprocal peer leg": f"UPDATE {table} SET transfer_peer_leg='in' WHERE transfer_leg='in'",
            "different pair id": f"UPDATE {table} SET transfer_id='{random_id()}' WHERE transfer_leg='in'",
            "wrong duplicate peer amount":
                f"UPDATE {table} SET transfer_peer_amount_minor=999 WHERE transfer_leg='in'",
            "same product": f"UPDATE {table} SET product_id=(SELECT product_id FROM {table} WHERE transfer_leg='out')",
            "reversed signs for stored legs":
                f"UPDATE {table} SET amount_minor=-amount_minor, transfer_peer_amount_minor=-transfer_peer_amount_minor",
            "ordinary kind with transfer columns": f"UPDATE {table} SET kind='expense' WHERE transfer_leg='out'",
        }

    def test_native_pairs_and_ordinary_nulls_pass_both_levels(self) -> None:
        for table in ("transactions", "planned"):
            for encrypted in (False, True):
                with self.subTest(table=table, encrypted=encrypted):
                    connection, owner, password = self.pair(table, encrypted=encrypted)
                    ordinary_id = self.ordinary(connection, table)
                    self.assertEqual(connection.execute(
                        f"SELECT transfer_id, transfer_leg, transfer_peer_leg, transfer_peer_amount_minor"
                        f" FROM {table} WHERE id=?", (ordinary_id,)).fetchone(), (None,) * 4)
                    self.assertIsNone(storage._find_invariant_violation(connection))
                    self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone(), (1,))
                    self.assertEqual(storage.SCHEMA_VERSION, 1)
                    connection.close()
                    before = fingerprint(self.folder)
                    storage.open_database(self.path, password, owner=owner).close()
                    storage.verify_database(self.path, password, expected_currency="EUR", owner=owner)
                    self.assertEqual(fingerprint(self.folder), before)

    def test_check_rejects_every_incomplete_transfer_tuple(self) -> None:
        columns = ("transfer_id", "transfer_leg", "transfer_peer_leg", "transfer_peer_amount_minor")
        for table in ("transactions", "planned"):
            connection, _, _ = self.pair(table)
            before = self.snapshot(connection)
            for mask in range(1, 16):
                with self.subTest(table=table, null_mask=mask):
                    assignments = ", ".join(name + "=NULL" for index, name in enumerate(columns) if mask & (1 << index))
                    connection.execute("BEGIN")
                    try:
                        with self.assertRaisesRegex(sqlcipher3.IntegrityError, "CHECK constraint failed"):
                            connection.execute(f"UPDATE {table} SET {assignments} WHERE transfer_leg='out'")
                    finally:
                        connection.execute("ROLLBACK")
                    self.assertEqual(self.snapshot(connection), before)

    def test_check_rejects_original_null_peer_and_unequal_amounts(self) -> None:
        for table in ("transactions", "planned"):
            with self.subTest(table=table):
                connection, _, _ = self.pair(table)
                before = self.snapshot(connection)
                with self.assertRaisesRegex(sqlcipher3.IntegrityError, "CHECK constraint failed"):
                    connection.execute(f"UPDATE {table} SET transfer_peer_amount_minor=NULL,"
                        " amount_minor=CASE transfer_leg WHEN 'in' THEN 501 ELSE amount_minor END")
                self.assertFalse(connection.in_transaction)
                self.assertEqual(self.snapshot(connection), before)

    def test_check_rejects_link_columns_on_an_ordinary_row(self) -> None:
        columns = ("transfer_id", "transfer_leg", "transfer_peer_leg", "transfer_peer_amount_minor")
        for table in ("transactions", "planned"):
            connection, _, _ = self.pair(table)
            ordinary_id = self.ordinary(connection, table)
            values = connection.execute(f"SELECT {', '.join(columns)} FROM {table} WHERE transfer_leg='in'").fetchone()
            before = self.snapshot(connection)
            for mask in range(1, 16):
                with self.subTest(table=table, nonnull_mask=mask):
                    selected = [(name, values[index]) for index, name in enumerate(columns) if mask & (1 << index)]
                    connection.execute("BEGIN")
                    try:
                        with self.assertRaisesRegex(sqlcipher3.IntegrityError, "CHECK constraint failed"):
                            connection.execute(f"UPDATE {table} SET " + ", ".join(name + "=?" for name, _ in selected)
                                               + " WHERE id=?", (*[value for _, value in selected], ordinary_id))
                    finally:
                        connection.execute("ROLLBACK")
                    self.assertEqual(self.snapshot(connection), before)

    def test_reciprocal_fk_remains_deferred_until_native_commit(self) -> None:
        # This checks SQLite separately from storage.write, whose I1 check now
        # rejects a missing side before reaching COMMIT. A transient single side
        # remains legal inside the transaction, as native pair operations need.
        for table in ("transactions", "planned"):
            connection, _, _ = self.pair(table)
            before = self.snapshot(connection)
            variants = {
                "missing peer": f"DELETE FROM {table} WHERE transfer_leg='in'",
                "unequal actual peers with complete, locally consistent columns":
                    f"UPDATE {table} SET amount_minor=501, transfer_peer_amount_minor=-501 WHERE transfer_leg='in'",
            }
            for case, statement in variants.items():
                with self.subTest(table=table, case=case):
                    connection.execute("BEGIN")
                    try:
                        connection.execute(statement)
                        self.assertEqual(connection.execute(f"SELECT count(*) FROM {table}").fetchone(),
                                         (1 if case == "missing peer" else 2,))
                        with self.assertRaisesRegex(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed"):
                            connection.execute("COMMIT")
                    finally:
                        connection.execute("ROLLBACK")
                    self.assertEqual(self.snapshot(connection), before)

    def test_i1_directly_detects_partial_nonreciprocal_and_incompatible_pairs(self) -> None:
        for table in ("transactions", "planned"):
            connection, _, _ = self.pair(table)
            before = self.snapshot(connection)
            for label, statement in self.corruption_cases(table).items():
                with self.subTest(table=table, case=label):
                    connection.execute("PRAGMA foreign_keys=OFF")
                    connection.execute("PRAGMA ignore_check_constraints=ON")
                    connection.execute("BEGIN")
                    try:
                        connection.execute(statement)
                        connection.execute("PRAGMA ignore_check_constraints=OFF")
                        self.assertIsNotNone(connection.execute(storage.INVARIANT_QUERIES["I1 " + table]).fetchone())
                        self.assertEqual(storage._find_invariant_violation(connection), "I1 " + table)
                    finally:
                        connection.execute("ROLLBACK")
                        connection.execute("PRAGMA ignore_check_constraints=OFF")
                        connection.execute("PRAGMA foreign_keys=ON")
                    self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone(), (1,))
                    self.assertEqual(self.snapshot(connection), before)

    def test_i1_refusal_rolls_back_all_tables_and_revision(self) -> None:
        for table in ("transactions", "planned"):
            connection, owner, password = self.pair(table)
            before, revision = self.snapshot(connection), storage.read_revision(connection)
            for label, statement in self.corruption_cases(table).items():
                with self.subTest(table=table, case=label):
                    # Test-only bypass allows corruption to reach the real I1
                    # boundary. Neither storage.write nor I1 is mocked.
                    connection.execute("PRAGMA foreign_keys=OFF")
                    connection.execute("PRAGMA ignore_check_constraints=ON")
                    try:
                        with self.assertRaisesRegex(StorageError, "Invariant I1 " + table) as caught:
                            storage.write(connection, revision, lambda db: db.execute(statement))
                        self.assertEqual(caught.exception.code, "data.invalid")
                    finally:
                        connection.execute("PRAGMA ignore_check_constraints=OFF")
                        connection.execute("PRAGMA foreign_keys=ON")
                    self.assertFalse(connection.in_transaction)
                    self.assertEqual(self.snapshot(connection), before)
                    self.assertEqual(storage.read_revision(connection), revision)
            connection.close()
            storage.open_database(self.path, password, owner=owner).close()

    def test_corrupt_current_schema_is_refused_plain_and_encrypted_without_writes(self) -> None:
        for table in ("transactions", "planned"):
            for encrypted in (False, True):
                for case in ("original NULL peers and unequal amounts", "same product"):
                    with self.subTest(table=table, encrypted=encrypted, case=case):
                        connection, owner, password = self.pair(table, encrypted=encrypted)
                        connection.execute("PRAGMA foreign_keys=OFF")
                        connection.execute("PRAGMA ignore_check_constraints=ON")
                        connection.execute(self.corruption_cases(table)[case])
                        connection.execute("PRAGMA ignore_check_constraints=OFF")
                        connection.execute("PRAGMA foreign_keys=ON")
                        self.assertEqual(storage._schema_of(connection), storage._expected_schema())
                        self.assertEqual(storage._find_invariant_violation(connection), "I1 " + table)
                        if case == "same product":
                            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                        connection.close()
                        opened = self.assertRefused("profile.damaged", lambda: storage.open_database(
                            self.path, password, owner=owner))
                        verified = self.assertRefused("profile.damaged", lambda: storage.verify_database(
                            self.path, password, expected_currency="EUR", owner=owner))
                        if case == "same product":
                            self.assertIn("I1 " + table, str(opened))
                            self.assertIn("I1 " + table, str(verified))

    def test_earlier_development_schema_is_incompatible_without_migration_plain_and_encrypted(self) -> None:
        # Schema version 1 changed during development without a version bump. A database created by an earlier
        # development schema must therefore be refused, never migrated or read with relaxed checks.
        # The earlier schema is rebuilt from the current one by undoing two later changes: the transfer-peer
        # NOT NULL clause (two occurrences) and the wider range of meta.lock_minutes. Each change must still be
        # found exactly as expected, and the recorded digest proves that the result is that earlier schema and
        # nothing else.
        current_schema = schema_sql()
        peer_clause = " AND transfer_peer_amount_minor IS NOT NULL"
        current_lock_check = "CHECK (lock_minutes BETWEEN 5 AND 240)"
        earlier_lock_check = "CHECK (lock_minutes IN (5, 15, 30, 60))"
        self.assertEqual(current_schema.count(peer_clause), 2)
        self.assertEqual(current_schema.count(current_lock_check), 1)
        old_schema = current_schema.replace(peer_clause, "").replace(current_lock_check, earlier_lock_check)
        self.assertEqual(hashlib.sha256(old_schema.encode("utf-8")).hexdigest(),
                         "a07ac09b844321b62dd66d63f07450047fd9863b08a6606665b5829f8b069e52")
        script = old_schema + "\n" + (
            "INSERT INTO meta (singleton,currency_code,data_revision,ungrouped_position,created_at)"
            " VALUES (1,'EUR',0,0,'2026-11-28T12:00:00Z');"
            "INSERT INTO backup_settings (singleton) VALUES (1);"
            f"INSERT INTO categories (id,name,name_key) VALUES ('{random_id()}','Synthetic','synthetic');")
        for encrypted in (False, True):
            with self.subTest(encrypted=encrypted):
                self.path = self.folder / (random_id() + ".db")
                password = self.password if encrypted else None
                connection = sqlcipher3.connect(str(self.path), isolation_level=None)
                try:
                    if password is not None:
                        connection.execute("PRAGMA key='" + password.replace("'", "''") + "'")
                    connection.executescript(script)
                    self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                    self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                    self.assertIsNone(storage._find_invariant_violation(connection))
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone(), (1,))
                finally:
                    connection.close()
                owner = storage.TemporaryConnections()
                self.addCleanup(owner.finish)
                self.assertEqual(set(fingerprint(self.folder)), {p.name for p in self.folder.glob('*.db')})
                self.assertRefused("profile.incompatible", lambda: storage.open_database(self.path, password, owner=owner))
                self.assertRefused("profile.incompatible", lambda: storage.verify_database(
                    self.path, password, expected_currency="EUR", owner=owner))


class RefusedFiles(StorageTestCase):
    """Every refusal must leave all bytes unchanged and create nothing."""

    def test_wrong_password(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.create()
        self.assertRefused("profile.credentials", lambda: storage.open_database(self.path, new_password(), owner=temporary_connections))
        os.remove(self.path)  # proves no handle is left open (Windows)

    def test_missing_file_is_not_created(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.assertRefused("profile.unavailable", lambda: storage.open_database(self.path, self.password, owner=temporary_connections))
        self.assertFalse(self.path.exists())

    def test_plain_sqlite_database(self) -> None:
        # A plain file is a valid profile, so it is not refused as such. A password never opens it
        # (profile.credentials); without a password it must still be a complete Pecunia database.
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        plain = sqlite3.connect(self.path)
        try:
            plain.executescript(schema_sql())  # schema v1 without the singleton rows
        finally:
            plain.close()
        self.assertRefused("profile.credentials", lambda: storage.open_database(self.path, self.password, owner=temporary_connections))
        self.assertRefused("profile.damaged", lambda: storage.open_database(self.path, None, owner=temporary_connections))  # invariant I3
        foreign = self.folder / "foreign.db"
        plain = sqlite3.connect(foreign)
        try:
            plain.executescript("CREATE TABLE notes (x TEXT); INSERT INTO notes VALUES ('estraneo');")
        finally:
            plain.close()
        self.assertRefused("profile.incompatible", lambda: storage.open_database(foreign, None, owner=temporary_connections))
        self.assertRefused("profile.credentials", lambda: storage.open_database(foreign, self.password, owner=temporary_connections))

    def test_random_bytes(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.path.write_bytes(secrets.token_bytes(2 * storage.PAGE_SIZE))
        self.assertRefused("profile.credentials", lambda: storage.open_database(self.path, self.password, owner=temporary_connections))

    def test_size_that_is_not_whole_pages_or_empty(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for content in (b"", secrets.token_bytes(1000)):
            self.path.write_bytes(content)
            self.assertRefused("profile.damaged", lambda: storage.open_database(self.path, self.password, owner=temporary_connections))

    def test_folder_instead_of_file(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.path.mkdir()
        self.assertRefused("profile.damaged", lambda: storage.open_database(self.path, self.password, owner=temporary_connections))

    def test_incompatible_header_or_schema(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        variants = {
            "user_version 2": schema_sql().replace("PRAGMA user_version = 1;", "PRAGMA user_version = 2;"),
            "application_id 0": schema_sql().replace("PRAGMA application_id = 1346588225;", ""),
            "extra table": schema_sql() + "\nCREATE TABLE extra (x INTEGER) STRICT;",
            "missing table": schema_sql().split("CREATE TABLE auto_backup_copies")[0],
            # SQLite stores each CREATE statement as written, so even a comment changes the exact schema.
            "comment in a definition": schema_sql().replace("CREATE TABLE categories (",
                                                            "CREATE TABLE categories ( -- synthetic\n", 1),
            "changed constraint": schema_sql().replace("BETWEEN 1 AND 30", "BETWEEN 1 AND 31"),
            "empty database": "PRAGMA application_id = 1346588225; PRAGMA user_version = 1; CREATE TABLE meta (x);",
        }
        for label, script in variants.items():
            with self.subTest(label):
                self.path = self.folder / f"{label.replace(' ', '-')}.db"
                make_encrypted_database(self.path, self.password, script)
                self.assertRefused("profile.incompatible", lambda: storage.open_database(self.path, self.password, owner=temporary_connections))

    def test_valid_schema_with_inconsistent_content(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        meta = ("INSERT INTO meta (singleton, currency_code, data_revision, ungrouped_position, created_at)"
                " VALUES (1, 'EUR', 0, 0, '2026-01-01T00:00:00Z');")
        variants = {
            "I3 no singleton rows": schema_sql(),
            "I4 wrong name_key": schema_sql() + meta + "INSERT INTO backup_settings (singleton) VALUES (1);"
            f"INSERT INTO categories VALUES ('{random_id()}', 'Casa', 'CASA');",
            "broken reference": schema_sql() + meta + "INSERT INTO backup_settings (singleton) VALUES (1);"
            f"INSERT INTO rules VALUES ('{random_id()}', 0, 'x', '{random_id()}');",
        }
        for label, script in variants.items():
            with self.subTest(label):
                self.path = self.folder / f"{label.replace(' ', '-')}.db"
                make_encrypted_database(self.path, self.password, script)
                self.assertRefused("profile.damaged", lambda: storage.open_database(self.path, self.password, owner=temporary_connections))

    def test_journal_or_wal_next_to_the_database(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.create()
        for suffix, code in (("-journal", "storage.journal_present"), ("-wal", "profile.damaged"), ("-shm", "profile.damaged")):
            with self.subTest(suffix):
                sidecar = Path(f"{self.path}{suffix}")
                sidecar.write_bytes(secrets.token_bytes(512))
                self.assertRefused(code, lambda: storage.open_database(self.path, self.password, owner=temporary_connections))
                sidecar.unlink()  # synthetic file created by this test

    def test_password_policy_is_checked_before_touching_files(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.create()
        too_long = "a" * 65
        for label, password in {
            "too short": "a" * 7, "too long": too_long, "space": "abcd efgh", "no-break space": "abcd efgh",
            "ideographic space": "abcd　efgh", "control": "abcd\x07efgh", "NUL": "abcd\x00efgh",
            "not text": b"abcdefgh",
        }.items():
            with self.subTest(label):
                self.assertRefused("password.policy", lambda: storage.open_database(self.path, password, owner=temporary_connections))
        self.assertEqual(storage.check_password("a" * 64), "a" * 64)
        self.assertEqual(storage.check_password("é" * 8), "é" * 8)


class FileKindAndFlush(StorageTestCase):
    """The preliminary kind check (`_database_kind`, a hint, never an authentication) and the flush of an existing
    file (STORAGE-REKEY-INTERMITTENT-IO)."""

    def test_the_flush_never_changes_a_byte_also_with_a_final_ctrl_z(self) -> None:
        # Real file, real os.open and os.fsync: before the fix the read-write TEXT-mode open of the C runtime
        # removed a final 0x1A byte on Windows (8192 -> 8191 bytes); 0x00 and 0x41 are ordinary controls.
        for last_byte in (0x1A, 0x00, 0x41):
            with self.subTest(f"last byte 0x{last_byte:02X}"):
                path = self.folder / f"copy-{last_byte:02x}.db"
                path.write_bytes(os.urandom(8191) + bytes([last_byte]))
                before = path.read_bytes()
                storage._fsync_file(path)
                self.assertEqual(path.read_bytes(), before, "every byte, the last one included")
                self.assertEqual(path.stat().st_size, 8192)

    def test_a_kind_needs_a_non_empty_file_and_a_complete_header(self) -> None:
        plain_4096 = storage.PLAIN_SQLITE_HEADER + (4096).to_bytes(2, "big")
        not_sqlite = bytes(range(1, 19))  # 18 bytes without the SQLite magic text
        for length in (0, 1, 16, 17, 19, 32):
            for header in (not_sqlite * 2, plain_4096 + b"\x00" * 14):
                for size in (4096, 8192):
                    with self.subTest(header_length=length, plain=header.startswith(b"SQLite"), size=size):
                        self.assertIsNone(storage._database_kind(size, header[:length]))
        for size in (0, -4096):
            for header in (plain_4096, not_sqlite):
                with self.subTest(size=size, plain=header == plain_4096):
                    self.assertIsNone(storage._database_kind(size, header))

    def test_the_other_rules_of_the_kind_are_kept(self) -> None:
        def plain(stored_page_size: int) -> bytes:
            return storage.PLAIN_SQLITE_HEADER + stored_page_size.to_bytes(2, "big")

        not_sqlite = bytes(range(1, 19))
        for stored, page_size in ((512, 512), (1024, 1024), (4096, 4096), (32768, 32768), (1, 65536)):
            with self.subTest(legal_page_size=page_size):
                self.assertEqual(storage._database_kind(3 * page_size, plain(stored)), "plain")
                self.assertIsNone(storage._database_kind(3 * page_size + 1, plain(stored)))
        for stored in (0, 2, 256, 511, 3000, 0x8001, 0xFFFF):  # an illegal page size never becomes "encrypted"
            with self.subTest(illegal_page_size=stored):
                self.assertIsNone(storage._database_kind(131072, plain(stored)))
        self.assertEqual(storage._database_kind(8192, not_sqlite), "encrypted")
        for size in (4095, 4097, 8191):
            with self.subTest(encrypted_size=size):
                self.assertIsNone(storage._database_kind(size, not_sqlite))

    def test_the_hint_and_the_opening_refuse_an_empty_or_cut_file(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        password = new_password()
        storage.create_database(self.path, password, "EUR", owner=temporary_connections)
        self.assertIs(storage.read_protection(self.path), True)
        data = self.path.read_bytes()
        for label, content in {"empty": b"", "one byte short": data[:-1], "only a header": data[:18]}.items():
            with self.subTest(label):
                self.path.write_bytes(content)
                self.assertIsNone(storage.read_protection(self.path))
                self.assertRefused("profile.damaged", lambda: storage.open_database(self.path, password, owner=temporary_connections))
        self.path.write_bytes(data)
        storage.open_database(self.path, password, owner=temporary_connections).close()


class PasswordRule(StorageTestCase):
    """The password rule (emoji included), the same at creation and opening.

    The cases are shared with the GUI: tests/password_rule_cases.json (with the first broken rule of each refused
    case: length after NFC first, then each character in text order) is also run in Chromium against
    `passwordProblem` by tests/test_gui_visual_accessibility.cjs, which also checks that the emoji lists of
    pecunia/storage.py and web/gui-preview.js both equal the Unicode 17.0 Emoji property.
    """

    def test_shared_cases(self) -> None:
        for case in PASSWORD_CASES:
            with self.subTest(case["id"]):
                if case["accept"]:
                    normalized = storage.check_password(case["value"])
                    self.assertEqual(normalized, case["nfc"])  # NFC is the only change, never a removal
                    self.assertTrue(8 <= len(normalized) <= 64)
                else:
                    with self.assertRaises(StorageError) as caught:
                        storage.check_password(case["value"])
                    self.assertEqual(caught.exception.code, "password.policy")
                    self.assertNotIn(case["value"], str(caught.exception))
                    self.assertIn(case["reason"], ENGINE_MESSAGE_REASONS[str(caught.exception)])

    def test_non_text_is_refused(self) -> None:
        for value in (b"abcdefgh", None, 12345678, ["abcdefgh"]):
            with self.subTest(type(value).__name__):
                self.assertRefused("password.policy", lambda: storage.check_password(value))

    def test_emoji_list_is_well_formed(self) -> None:
        ranges = storage.PASSWORD_EMOJI_RANGES
        for (first, last), (next_first, _) in zip(ranges, ranges[1:]):
            self.assertLessEqual(first, last)
            self.assertLess(last + 1, next_first, "ranges must be sorted, disjoint and not adjacent")
        self.assertTrue(all(not 0xD800 <= first <= 0xDFFF and last <= 0x10FFFF for first, last in ranges))
        for character in "0123456789#*" + chr(0x200C) + chr(0x200D):
            self.assertFalse(storage._is_password_emoji(character), f"U+{ord(character):04X} must stay allowed")
        for code_point in (0xFE0F, 0x20E3, 0xA9, 0xAE, 0x2122, 0x2764, 0x1F600, 0x1F3FD, 0x1F1EE):
            self.assertTrue(storage._is_password_emoji(chr(code_point)), f"U+{code_point:04X}")
        # NFC never changes an emoji code point, so checking the NFC text cannot miss or add an emoji.
        for first, last in ranges:
            for code_point in range(first, last + 1):
                self.assertTrue(unicodedata.is_normalized("NFC", chr(code_point)), f"U+{code_point:04X}")

    def test_refused_password_creates_nothing(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for case in REFUSED_FILE_CASES:
            with self.subTest(case["id"]):
                self.assertRefused("password.policy",
                                   lambda: storage.create_database(self.path, case["value"], "EUR", owner=temporary_connections))
                self.assertFalse(self.path.exists())

    def test_refused_password_opens_nothing_and_changes_nothing(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.create()
        for case in REFUSED_FILE_CASES:
            with self.subTest(case["id"]):
                self.assertRefused("password.policy", lambda: storage.open_database(self.path, case["value"], owner=temporary_connections))
        storage.open_database(self.path, self.password, owner=temporary_connections).close()  # the real password still opens it

    def test_allowed_unicode_password_creates_reopens_and_needs_the_same_text(self) -> None:
        # Decomposed ö, ZWJ, a supplementary letter, quote and backslash, Greek: allowed, never an emoji.
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        decomposed = "Pa" + "o" + chr(0x308) + "ss" + chr(0x200D) + "w" + chr(0x10400) + "'" + chr(92) + "αβ12"
        composed = unicodedata.normalize("NFC", decomposed)
        self.assertNotEqual(composed, decomposed)
        storage.create_database(self.path, decomposed, "EUR", owner=temporary_connections)
        for label, password in (("NFC form", composed), ("decomposed form", decomposed)):
            with self.subTest(label):
                connection = storage.open_database(self.path, password, owner=temporary_connections)
                try:
                    self.assertEqual(storage.read_revision(connection), 0)
                finally:
                    connection.close()
        # Conforming but wrong (one letter changed): the ordinary credentials error, nothing written.
        self.assertRefused("profile.credentials", lambda: storage.open_database(self.path, composed[:-1] + "3", owner=temporary_connections))


class CreationSafety(StorageTestCase):
    def test_existing_file_is_never_overwritten(self) -> None:
        self.path.write_bytes(b"precious synthetic content")
        self.assertRefused("storage.io", self.create)

    def test_existing_database_is_never_overwritten(self) -> None:
        self.create()
        self.assertRefused("storage.io", self.create)

    def test_stale_journal_blocks_creation(self) -> None:
        Path(f"{self.path}-journal").write_bytes(secrets.token_bytes(512))
        self.assertRefused("storage.journal_present", self.create)
        self.assertFalse(self.path.exists())

    def test_missing_folder(self) -> None:
        self.path = self.folder / "missing" / "profile.db"
        self.assertRefused("storage.io", self.create)
        self.assertFalse(self.path.parent.exists())

    def test_unsupported_currency(self) -> None:
        self.assertRefused("data.invalid", lambda: self.create("JPY"))
        self.assertFalse(self.path.exists())


class SecretHygiene(StorageTestCase):
    def test_errors_never_contain_the_password(self) -> None:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        self.create()
        wrong = new_password()
        failures = []
        for action in (
            lambda: storage.open_database(self.path, wrong, owner=temporary_connections),
            lambda: storage.open_database(self.folder / "missing.db", self.password, owner=temporary_connections),
            lambda: storage.create_database(self.path, self.password, "EUR", owner=temporary_connections),
            lambda: storage.open_database(self.path, self.password + " ", owner=temporary_connections),
        ):
            with self.assertRaises(StorageError) as caught:
                action()
            failures.append("".join(traceback.format_exception(caught.exception)))
        for text in failures:
            for secret in (self.password, wrong):
                self.assertNotIn(secret, text)
                self.assertNotIn(secret.replace("'", "''"), text)



# Synthetic sentinels exercise privacy boundaries; never use real profile data here.
INVALID_TEXT_MARKER = "SYNTHETIC_PRIVATE_TEXT_BOUNDARY"
BOUNDARY_PASSWORD = "SyntheticBoundaryPassword42!"
INVALID_TEXT_BYTES = (INVALID_TEXT_MARKER + BOUNDARY_PASSWORD).encode("ascii") + b"\x80"
VALID_TEXT = "Caf\u00e9 \u65e5\u672c \U0001f600 e\u0301"


def put_invalid_text(connection, table="transactions"):
    """Create native SQLite TEXT with invalid UTF-8, respecting the actual schema."""
    if table in {"transactions", "products"}:
        connection.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?, 'Synthetic','synthetic','cash',0)", ("a"*32,))
    if table == "transactions":
        connection.execute(
            "INSERT INTO transactions(id,product_id,date,kind,amount_minor,description,note,created_at,updated_at) "
            "VALUES (?,?,'2026-11-27','expense',-1,? ,CAST(? AS TEXT),'2026-11-27T00:00:00Z','2026-11-27T00:00:00Z')",
            ("b"*32, "a"*32, VALID_TEXT, INVALID_TEXT_BYTES))
        query = "SELECT typeof(note), hex(note) FROM transactions"
    elif table == "products":
        connection.execute("UPDATE products SET name=CAST(? AS TEXT)", (INVALID_TEXT_BYTES,))
        query = "SELECT typeof(name), hex(name) FROM products"
    elif table == "backup_settings":
        connection.execute("UPDATE backup_settings SET folder=CAST(? AS TEXT)", (INVALID_TEXT_BYTES,))
        query = "SELECT typeof(folder), hex(folder) FROM backup_settings"
    elif table == "auto_backup_copies":
        connection.execute("INSERT INTO auto_backup_copies VALUES (CAST(? AS TEXT),'backup_synthetic.pecunia',1,?,'2026-11-27T00:00:00Z')",
                           (INVALID_TEXT_BYTES, "0"*64))
        query = "SELECT typeof(folder), hex(folder) FROM auto_backup_copies"
    else:
        raise AssertionError("Unsupported synthetic table")
    actual = connection.execute(query).fetchone()
    if actual != ("text", INVALID_TEXT_BYTES.hex().upper()):
        raise AssertionError("The fixture did not reach SQLite's TEXT decoding boundary")


def assert_private_error(test, error, code):
    """Inspect normal rendering and the public exception graph, not capture_locals/debugger memory."""
    test.assertIsInstance(error, StorageError)
    test.assertEqual(error.code, code)
    rendered = (str(error), repr(error), repr(error.args), repr(getattr(error, "__notes__", ())),
                "".join(traceback.format_exception(error, chain=True)))
    for text in rendered:
        test.assertNotIn(INVALID_TEXT_MARKER, text)
        test.assertNotIn(BOUNDARY_PASSWORD, text)
    visited = set()
    pending = [error]
    while pending:
        current = pending.pop()
        if id(current) in visited:
            continue
        visited.add(id(current))
        test.assertNotIsInstance(current, (sqlcipher3.Error, UnicodeDecodeError))
        for child in (current.__cause__, current.__context__):
            if child is not None:
                pending.append(child)


class ValidationTextBoundary(StorageTestCase):
    def fixture(self, protected=False, table="transactions"):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        password = BOUNDARY_PASSWORD if protected else None
        storage.create_database(self.path, password, "CHF", owner=temporary_connections)
        connection = storage._connect(self.path, "rw", password, owner=temporary_connections)
        try:
            put_invalid_text(connection, table)
        finally:
            connection.close()
        return password

    def refused(self, action, code="profile.damaged"):
        before = fingerprint(self.folder)
        try:
            action()
        except StorageError as error:
            assert_private_error(self, error, code)
            self.assertEqual(fingerprint(self.folder), before)
            return error
        self.fail("Invalid data was accepted")

    def test_native_invalid_text_full_validation_plain_and_encrypted(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for protected in (False, True):
            with self.subTest(protected=protected):
                self.path = self.folder / ("encrypted.db" if protected else "plain.db")
                password = self.fixture(protected)
                self.refused(lambda: storage.verify_database(self.path, password, expected_currency="CHF", owner=temporary_connections))

    def test_both_adapted_tables_are_still_validated_by_full_digest(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for table in ("backup_settings", "auto_backup_copies"):
            for protected in (False, True):
                with self.subTest(table=table, protected=protected):
                    self.path = self.folder / (table + str(protected) + ".db")
                    password = self.fixture(protected, table)
                    self.refused(lambda: storage.verify_database(self.path, password, expected_currency="CHF", owner=temporary_connections))

    def test_ordinary_open_refuses_invalid_text_at_its_actual_named_row_read(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for protected in (False, True):
            self.path = self.folder / ("named" + str(protected) + ".db")
            password = self.fixture(protected, "products")
            self.refused(lambda: storage.open_database(self.path, password, owner=temporary_connections))

    def test_protection_and_password_change_refuse_before_staging(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        staging = self.folder / "staging"
        staging.mkdir()
        for protected in (False, True):
            self.path = self.folder / ("rekey" + str(protected) + ".db")
            password = self.fixture(protected)
            action = (lambda: storage.reencrypt_database(self.path, password, "DifferentSyntheticPassword42!",
                                                        staging, expected_currency="CHF", owner=temporary_connections)) if protected else (
                      lambda: storage.encrypt_plain_database(self.path, BOUNDARY_PASSWORD, staging,
                                                             expected_currency="CHF", owner=temporary_connections))
            self.refused(action)
            self.assertEqual(list(staging.iterdir()), [])

    def test_profile_deletion_refuses_before_any_unlink(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from pecunia import profiles
        from unittest import mock
        for protected in (False, True):
            with profiles.acquire_instance_lock(self.folder / ("private" + str(protected))) as lock:
                password = BOUNDARY_PASSWORD if protected else None
                entry = profiles.create_profile(lock, "Synthetic", password, "CHF")
                path = lock.profiles_dir / (entry.id + ".db")
                connection = storage._connect(path, "rw", password, owner=temporary_connections)
                try:
                    put_invalid_text(connection)
                finally:
                    connection.close()
                before = {p.name: p.read_bytes() for p in lock.profiles_dir.iterdir()}
                with mock.patch.object(Path, "unlink", side_effect=AssertionError("No unlink before refusal")):
                    try:
                        profiles.delete_profile(lock, entry.id, password=password,
                                                confirmation_name=entry.name, consent=True)
                    except StorageError as error:
                        assert_private_error(self, error, "profile.damaged")
                    else:
                        self.fail("Deletion accepted invalid TEXT")
                self.assertEqual({p.name: p.read_bytes() for p in lock.profiles_dir.iterdir()}, before)

    def test_valid_unicode_is_exact_and_connection_factory_is_restored(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        storage.create_database(self.path, None, "GBP", owner=temporary_connections)
        connection = storage._connect(self.path, "rw", None, owner=temporary_connections)
        self.addCleanup(connection.close)
        put_invalid_text(connection)
        for value in (VALID_TEXT, ""):
            connection.execute("UPDATE transactions SET note=?", (value,))
            connection.text_factory = bytes
            before = connection.execute("SELECT CAST(note AS BLOB) FROM transactions").fetchone()
            storage._validate(connection, encrypted=False, expected_currency="GBP", full_integrity=True)
            storage._content_digest(connection, "main")
            self.assertIs(connection.text_factory, bytes)
            self.assertEqual(connection.execute("SELECT CAST(note AS BLOB) FROM transactions").fetchone(), before)
            self.assertFalse(connection.in_transaction)
        connection.execute("UPDATE backup_settings SET folder=NULL")
        storage._content_digest(connection, "main")
        self.assertEqual(connection.execute("SELECT folder FROM backup_settings").fetchone(), (None,))
        connection.execute("UPDATE transactions SET note=CAST(? AS TEXT)", (INVALID_TEXT_BYTES,))
        try:
            storage._content_digest(connection, "main")
        except StorageError as error:
            assert_private_error(self, error, "profile.damaged")
        else:
            self.fail("Invalid TEXT was accepted")
        self.assertIs(connection.text_factory, bytes)
        self.assertFalse(connection.in_transaction)
        self.assertEqual(connection.execute("SELECT CAST(note AS BLOB) FROM transactions").fetchone(),
                         (INVALID_TEXT_BYTES,))

    def test_coded_and_uncoded_errors_at_execute_and_iteration_are_distinct(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from unittest import mock
        native = storage._connect
        storage.create_database(self.path, None, "CHF", owner=temporary_connections)
        missing = object()
        cases = [(missing, "internal"), (None, "internal"), ("11", "internal"), (True, "internal"),
                 (sqlcipher3.SQLITE_CORRUPT, "profile.damaged"),
                 (sqlcipher3.SQLITE_CORRUPT | (3 << 8), "profile.damaged"),
                 (sqlcipher3.SQLITE_IOERR, "storage.io"), (sqlcipher3.SQLITE_BUSY, "storage.io")]
        for code, expected in cases:
            for point in ("execute", "iterate"):
                reached = []
                class CursorFailure:
                    def __init__(self, cursor):
                        self.cursor = cursor
                        self.description = cursor.description
                    def __iter__(self):
                        reached.append("iterate")
                        raise driver_error
                class ConnectionFailure:
                    def __init__(self, connection): self.connection = connection
                    def __getattr__(self, key): return getattr(self.connection, key)
                    @property
                    def text_factory(self): return self.connection.text_factory
                    @text_factory.setter
                    def text_factory(self, value): self.connection.text_factory = value
                    def execute(self, query, *arguments):
                        if query.startswith("SELECT * FROM main.meta"):
                            if point == "execute":
                                reached.append("execute")
                                raise driver_error
                            return CursorFailure(self.connection.execute(query, *arguments))
                        return self.connection.execute(query, *arguments)
                driver_error = sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
                if code is not missing:
                    driver_error.sqlite_errorcode = code
                with self.subTest(code_type=type(code).__name__, point=point), mock.patch.object(
                        storage, "_connect", side_effect=lambda *args, **kwargs: ConnectionFailure(native(*args, **kwargs))):
                    self.refused(lambda: storage.verify_database(self.path, None, expected_currency="CHF", owner=temporary_connections), expected)
                self.assertEqual(reached, [point])

    def test_connect_and_authentication_failures_without_codes_are_safe(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from unittest import mock
        storage.create_database(self.path, None, "CHF", owner=temporary_connections)
        for code in (None, "unexpected", False):
            error = sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
            error.sqlite_errorcode = code
            with mock.patch.object(sqlcipher3, "connect", side_effect=error):
                self.refused(lambda: storage.verify_database(self.path, None, expected_currency="CHF", owner=temporary_connections), "internal")

    def test_authentication_notadb_keeps_credential_and_damage_distinction(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from unittest import mock
        native = sqlcipher3.connect
        for protected in (False, True):
            self.path = self.folder / ("auth" + str(protected) + ".db")
            password = BOUNDARY_PASSWORD if protected else None
            storage.create_database(self.path, password, "CHF", owner=temporary_connections)
            for code, expected in ((None, "internal"), (sqlcipher3.SQLITE_NOTADB,
                         "profile.credentials" if protected else "profile.damaged")):
                class Failure:
                    def __init__(self, connection): self.connection = connection
                    def __getattr__(self, key): return getattr(self.connection, key)
                    def execute(self, sql, *args):
                        if sql == "SELECT count(*) FROM sqlite_schema":
                            raise driver_error
                        return self.connection.execute(sql, *args)
                driver_error = sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
                if code is not None:
                    driver_error.sqlite_errorcode = code
                with mock.patch.object(sqlcipher3, "connect", side_effect=lambda *args, **kwargs: Failure(native(*args, **kwargs))):
                    self.refused(lambda: storage.verify_database(self.path, password, expected_currency="CHF", owner=temporary_connections), expected)

    def test_primary_validation_error_survives_secondary_close_failure(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from unittest import mock
        password = self.fixture()
        native = storage._connect
        class CloseFailure:
            def __init__(self, connection): self.connection = connection
            def __getattr__(self, key): return getattr(self.connection, key)
            @property
            def text_factory(self): return self.connection.text_factory
            @text_factory.setter
            def text_factory(self, value): self.connection.text_factory = value
            def close(self):
                self.connection.close()
                raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
        with mock.patch.object(storage, "_connect", side_effect=lambda *args, **kwargs: CloseFailure(native(*args, **kwargs))):
            error = self.refused(lambda: storage.verify_database(self.path, password, expected_currency="CHF", owner=temporary_connections))
        self.assertTrue(error.__notes__)

    def test_unknown_connection_close_failure_has_safe_domain_error(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from unittest import mock
        storage.create_database(self.path, None, "CHF", owner=temporary_connections)
        native = storage._connect
        class CloseFailure:
            def __init__(self, connection): self.connection = connection
            def __getattr__(self, key): return getattr(self.connection, key)
            def close(self):
                self.connection.close()
                raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
        with mock.patch.object(storage, "_connect", side_effect=lambda *args, **kwargs: CloseFailure(native(*args, **kwargs))):
            self.refused(lambda: storage.verify_database(self.path, None, expected_currency="CHF", owner=temporary_connections), "storage.io")

    def test_native_driver_privacy_in_captured_child_output(self):
        import subprocess
        import sys
        code = ("from tests.test_storage import ValidationTextBoundary; import unittest; "
                "suite=unittest.TestSuite([ValidationTextBoundary('test_native_invalid_text_full_validation_plain_and_encrypted')]); "
                "result=unittest.TextTestRunner(verbosity=0).run(suite); raise SystemExit(not result.wasSuccessful())")
        child = subprocess.run([sys.executable, "-B", "-E", "-s", "-W", "error::ResourceWarning", "-c", code],
                               capture_output=True, timeout=45)
        self.assertEqual(child.returncode, 0, "Native child validation failed; inspect focused evidence")
        self.assertNotIn(INVALID_TEXT_MARKER.encode(), child.stdout + child.stderr)
        self.assertNotIn(BOUNDARY_PASSWORD.encode(), child.stdout + child.stderr)


    def test_rekey_export_driver_failure_is_sanitized_before_cleanup(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from unittest import mock
        storage.create_database(self.path, None, "CHF", owner=temporary_connections)
        staging = self.folder / "staging"
        staging.mkdir()
        native = sqlcipher3.connect
        reached = []
        class Failure:
            def __init__(self, connection): self.connection = connection
            def __getattr__(self, key): return getattr(self.connection, key)
            @property
            def text_factory(self): return self.connection.text_factory
            @text_factory.setter
            def text_factory(self, value): self.connection.text_factory = value
            def execute(self, sql, *args):
                if sql == "SELECT sqlcipher_export('main', 'source')":
                    reached.append("export")
                    raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
                return self.connection.execute(sql, *args)
        def connect(path, *args, **kwargs):
            connection = native(path, *args, **kwargs)
            return Failure(connection) if "pecunia-rekey-" in str(path) else connection
        with mock.patch.object(sqlcipher3, "connect", connect):
            self.refused(lambda: storage.encrypt_plain_database(self.path, BOUNDARY_PASSWORD, staging,
                                                                expected_currency="CHF", owner=temporary_connections), "storage.io")
        self.assertEqual(reached, ["export"])
        self.assertEqual(list(staging.iterdir()), [])

    def test_rekey_cleanup_notes_do_not_include_filesystem_error_text(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from unittest import mock
        storage.create_database(self.path, None, "CHF", owner=temporary_connections)
        staging = self.folder / "staging"
        staging.mkdir()
        native_unlink = Path.unlink
        def unlink(path, *args, **kwargs):
            if path.parent == staging:
                raise PermissionError(13, INVALID_TEXT_MARKER + BOUNDARY_PASSWORD, "synthetic-private-path")
            return native_unlink(path, *args, **kwargs)
        def fail_export(*args, **options):
            raise StorageError("internal", "Synthetic failed export.")
        with mock.patch.object(storage, "_export_encrypted", fail_export), mock.patch.object(Path, "unlink", unlink):
            error = self.refused(lambda: storage.encrypt_plain_database(self.path, BOUNDARY_PASSWORD, staging,
                                                                        expected_currency="CHF", owner=temporary_connections), "internal")
        self.assertTrue(error.__notes__)
        # The failed cleanup is reported; only this test removes its known synthetic residue on teardown.


    def test_file_admission_error_does_not_expose_private_path_or_driver_context(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from unittest import mock
        storage.create_database(self.path, None, "CHF", owner=temporary_connections)
        failure = PermissionError(13, INVALID_TEXT_MARKER + BOUNDARY_PASSWORD, "synthetic-private-path")
        with mock.patch.object(storage, "_read_header", side_effect=failure):
            self.refused(lambda: storage.verify_database(self.path, None, expected_currency="CHF", owner=temporary_connections), "storage.io")

    def test_binary_sync_open_and_flush_errors_do_not_expose_private_paths(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from unittest import mock
        storage.create_database(self.path, None, "CHF", owner=temporary_connections)
        for point in ("open", "flush"):
            failure = PermissionError(13, INVALID_TEXT_MARKER + BOUNDARY_PASSWORD, "synthetic-private-path")
            target = "open" if point == "open" else "fsync"
            with self.subTest(point=point), mock.patch.object(os, target, side_effect=failure):
                self.refused(lambda: storage._fsync_file(self.path), "storage.io")



class RollbackContract(StorageTestCase):
    """G: real SQLCipher state, with faults only on native rollback/close boundaries."""

    SUCCESS_NOTE = "ROLLBACK failed; the connection was closed."
    FAILURE_NOTE = "ROLLBACK failed; closing the connection also failed."
    ROLLBACK_SECRET = "SYNTHETIC_ROLLBACK_SECONDARY_SECRET"
    CLOSE_SECRET = "SYNTHETIC_CLOSE_SECONDARY_SECRET"

    def fixture(self, label, protected=True):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        path = self.folder / (label + ".db")
        password = self.password if protected else None
        storage.create_database(path, password, "CHF", owner=temporary_connections)
        connection = storage.open_database(path, password, owner=temporary_connections)
        self.addCleanup(connection.close)
        connection.execute("INSERT INTO categories(id,name,name_key) VALUES (?, 'Existing','existing')", ("a"*32,))
        return path, password, connection

    @staticmethod
    def snapshot(connection):
        # Independent row oracle, not the product digest. All tables originate from our freshly created schema.
        tables = connection.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        return {name: connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                for (name,) in tables}

    def assert_secondary_errors_private(self, error):
        pending, visited = [error], set()
        while pending:
            current = pending.pop()
            if id(current) in visited:
                continue
            visited.add(id(current))
            rendered = (str(current), repr(current), repr(current.args),
                        repr(getattr(current, "__notes__", ())),
                        "".join(traceback.format_exception(current, chain=True)))
            for text in rendered:
                self.assertNotIn(self.ROLLBACK_SECRET, text)
                self.assertNotIn(self.CLOSE_SECRET, text)
            for child in (current.__cause__, current.__context__):
                if child is not None:
                    pending.append(child)

    def failed_operation(self, primary):
        def operation(db):
            db.execute("INSERT INTO categories(id,name,name_key) VALUES (?, 'Uncommitted','uncommitted')", ("b"*32,))
            raise primary
        return operation

    def test_failed_rollback_successful_close_keeps_exact_note_and_native_state(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for protected in (False, True):
            with self.subTest(protected=protected):
                path, password, connection = self.fixture("close-success-" + str(protected), protected)
                before = self.snapshot(connection)
                events = []
                primary = StorageError("data.invalid", "Synthetic primary refusal.")
                primary.add_note("Existing safe primary note.")
                owner = self
                class BrokenRollback:
                    def __getattr__(self, name):
                        return getattr(connection, name)
                    def execute(self, sql, *args):
                        if sql == "ROLLBACK":
                            events.append("rollback")
                            raise sqlcipher3.OperationalError(owner.ROLLBACK_SECRET)
                        return connection.execute(sql, *args)
                    def close(self):
                        events.append("close")
                        connection.close()
                try:
                    storage.write(BrokenRollback(), 0, self.failed_operation(primary))
                except Exception as actual:
                    caught = actual
                else:
                    self.fail("The primary error was lost")
                self.assertIs(caught, primary)
                self.assertEqual(primary.code, "data.invalid")
                self.assertEqual(primary.__notes__, ["Existing safe primary note.", self.SUCCESS_NOTE])
                self.assertNotIn(self.FAILURE_NOTE, primary.__notes__)
                self.assertEqual(events, ["rollback", "close"])
                self.assert_secondary_errors_private(primary)
                with self.assertRaises(sqlcipher3.ProgrammingError):
                    connection.execute("SELECT 1")
                reopened = storage.open_database(path, password, owner=temporary_connections)
                try:
                    self.assertEqual(self.snapshot(reopened), before)
                    self.assertEqual(storage.read_revision(reopened), 0)
                    self.assertEqual(reopened.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                    self.assertEqual(reopened.execute("PRAGMA foreign_key_check").fetchall(), [])
                finally:
                    reopened.close()

    def test_failed_rollback_and_failed_close_keep_primary_and_distinct_private_note(self):
        # close deliberately raises without closing the real handle. The fixture, not the product, closes it later.
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for protected in (False, True):
            for primary in (StorageError("data.invalid", "Synthetic primary refusal."),
                            sqlcipher3.OperationalError("Synthetic primary driver failure.")):
                with self.subTest(protected=protected, primary_type=type(primary).__name__):
                    path, password, connection = self.fixture(
                        "close-failure-" + str(protected) + type(primary).__name__, protected)
                    before = self.snapshot(connection)
                    events = []
                    primary.add_note("Existing safe primary note.")
                    owner = self
                    class BothFail:
                        def __getattr__(self, name):
                            return getattr(connection, name)
                        def execute(self, sql, *args):
                            if sql == "ROLLBACK":
                                events.append("rollback")
                                raise sqlcipher3.OperationalError(owner.ROLLBACK_SECRET)
                            return connection.execute(sql, *args)
                        def close(self):
                            events.append("close")
                            raise sqlcipher3.OperationalError(owner.CLOSE_SECRET)
                    try:
                        try:
                            storage.write(BothFail(), 0, self.failed_operation(primary))
                        except Exception as actual:
                            caught = actual
                        else:
                            self.fail("The primary error was lost")
                        self.assertIs(caught, primary)
                        if isinstance(primary, StorageError):
                            self.assertEqual(primary.code, "data.invalid")
                        self.assert_secondary_errors_private(primary)
                        self.assertEqual(primary.__notes__, ["Existing safe primary note.", self.FAILURE_NOTE])
                        self.assertNotIn(self.SUCCESS_NOTE, primary.__notes__)
                        self.assertEqual(events, ["rollback", "close"])
                        # No SQL or reuse of the uncertain connection here. Its state is not declared healthy.
                    finally:
                        connection.close()  # explicit test-fixture resource release, not a product retry
                    reopened = storage.open_database(path, password, owner=temporary_connections)
                    try:
                        # This proves fixture cleanup, not that the failed product close had succeeded.
                        self.assertEqual(self.snapshot(reopened), before)
                        self.assertEqual(storage.read_revision(reopened), 0)
                        self.assertEqual(reopened.execute("PRAGMA foreign_key_check").fetchall(), [])
                    finally:
                        reopened.close()

    def test_successful_rollback_preserves_primary_without_closing_or_new_notes(self):
        path, password, connection = self.fixture("rollback-success")
        before = self.snapshot(connection)
        events = []
        primary = StorageError("data.invalid", "Synthetic primary refusal.")
        primary.add_note("Existing safe primary note.")
        class Observed:
            def __getattr__(self, name):
                return getattr(connection, name)
            def execute(self, sql, *args):
                if sql == "ROLLBACK":
                    events.append("rollback")
                return connection.execute(sql, *args)
            def close(self):
                events.append("close")
                connection.close()
        with self.assertRaises(StorageError) as caught:
            storage.write(Observed(), 0, self.failed_operation(primary))
        self.assertIs(caught.exception, primary)
        self.assertEqual(primary.__notes__, ["Existing safe primary note."])
        self.assertEqual(events, ["rollback"])
        self.assertFalse(connection.in_transaction)
        self.assertEqual(storage.read_revision(connection), 0)
        self.assertEqual(self.snapshot(connection), before)
        self.assertEqual(connection.execute("SELECT 1").fetchone(), (1,))

    def test_no_transaction_does_not_rollback_close_or_add_notes(self):
        path, password, connection = self.fixture("no-transaction")
        before = self.snapshot(connection)
        events = []
        primary = StorageError("data.invalid", "Synthetic refusal outside a transaction.")
        class Observed:
            def __getattr__(self, name):
                return getattr(connection, name)
            def execute(self, sql, *args):
                events.append(sql)
                return connection.execute(sql, *args)
            def close(self):
                events.append("close")
                connection.close()
        storage._rollback_after_error(Observed(), primary)
        self.assertEqual(events, [])
        self.assertFalse(getattr(primary, "__notes__", ()))
        self.assertEqual(connection.execute("SELECT 1").fetchone(), (1,))
        self.assertEqual(storage.read_revision(connection), 0)
        self.assertEqual(self.snapshot(connection), before)

    def test_sqlite_automatic_rollback_does_not_trigger_close_or_false_notes(self):
        path, password, connection = self.fixture("automatic-rollback")
        before = self.snapshot(connection)
        events, primary_seen = [], []
        class Observed:
            def __getattr__(self, name):
                return getattr(connection, name)
            def execute(self, sql, *args):
                if sql == "ROLLBACK":
                    events.append("extra rollback")
                return connection.execute(sql, *args)
            def close(self):
                events.append("close")
                connection.close()
        def operation(db):
            db.execute("INSERT INTO categories(id,name,name_key) VALUES (?, 'Uncommitted','uncommitted')", ("b"*32,))
            try:
                db.execute("INSERT OR ROLLBACK INTO categories(id,name,name_key) VALUES (?, 'Duplicate','duplicate')", ("a"*32,))
            except sqlcipher3.IntegrityError as error:
                primary_seen.append(error)
                raise
        with self.assertRaises(sqlcipher3.IntegrityError) as caught:
            storage.write(Observed(), 0, operation)
        self.assertEqual(len(primary_seen), 1)
        self.assertIs(caught.exception, primary_seen[0])
        self.assertEqual(events, [])
        self.assertFalse(getattr(caught.exception, "__notes__", ()))
        self.assertFalse(connection.in_transaction)
        self.assertEqual(connection.execute("SELECT 1").fetchone(), (1,))
        self.assertEqual(storage.read_revision(connection), 0)
        self.assertEqual(self.snapshot(connection), before)


if __name__ == "__main__":
    unittest.main()
