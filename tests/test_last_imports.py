"""Tests of the latest import still present for each product (`pecunia.ledger.read_last_imports`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_last_imports -v

Every test uses real encrypted SQLCipher profiles under the instance lock (fixtures of `tests/test_balances.py`).
Imports go through the real preview and commit (`preview_import_duplicates`, `commit_import_movements`); edits,
moves, links, matches and deletions through the current engine operations. The batch timestamps are made
deterministic by patching `storage._utc_timestamp`, the clock the import commit already uses, for the duration of
one commit; no production code was changed for this. Test-only SQL is used only for one deliberately damaged file.
Every expected timestamp is written by hand.
"""

from __future__ import annotations

import hashlib
import secrets
import unittest
from datetime import date
from unittest import mock

import sqlcipher3

from pecunia import ledger, plans, profiles, storage
from pecunia.import_commit import commit_import_movements
from pecunia.import_preview import preview_import_duplicates
from pecunia.settings import ProductInput
from pecunia.storage import StorageError
from tests.test_balances import BalancesTestCase, state
from tests.test_import_commit import RecordingAllStatements, choice
from tests.test_import_preview import model, statement
from tests.test_movements_read import FailingConnection

L1, L2, L3, L4 = "2026-11-01T09:00:00Z", "2026-11-15T12:00:00Z", "2026-11-25T08:00:00Z", "2026-11-26T10:00:00Z"
TODAY = date(2026, 11, 26)


class LastImportsTestCase(BalancesTestCase):
    def last_imports(self, connection) -> dict[str, str | None]:
        """Read; nothing may change, no transaction may stay open; every product exactly once, by id."""
        before = state(connection)
        result = ledger.read_last_imports(connection)
        self.assertEqual(state(connection), before, "the reader changed data, the revision or a counter")
        self.assertFalse(connection.in_transaction, "the reader left a transaction open")
        self.assertIsInstance(result, ledger.LastImportsSnapshot)
        self.assertEqual(result.revision, before[1])
        product_ids = [row[0] for row in connection.execute("SELECT id FROM products ORDER BY id")]
        self.assertEqual([p.product_id for p in result.products], product_ids)
        for item in result.products:
            self.assertTrue(item.last_import_at is None or (type(item.last_import_at) is str
                                                            and len(item.last_import_at) == 20), item)
        return {item.product_id: item.last_import_at for item in result.products}

    def by_name(self, connection, ids: dict[str, str]) -> dict[str, str | None]:
        values = self.last_imports(connection)
        return {name: values[product_id] for name, product_id in ids.items()}

    @staticmethod
    def import_rows(connection, product_id: str, at: str, *rows: str, file_name: str = "estratto.csv") -> list[str]:
        """Import `rows` ('DD/MM/YYYY;description;amount') with the real preview and commit, the batch stamped `at`;
        return the new movement ids in source order."""
        data = statement(*rows)
        preview = preview_import_duplicates(connection, data, file_name=file_name, model=model(), product_id=product_id)
        with mock.patch.object(storage, "_utc_timestamp", return_value=at):
            result = commit_import_movements(connection, preview, data, file_name=file_name, model=model(),
                                             product_id=product_id, sheet_name=preview.application.sheet_name,
                                             rows=[choice(row) for row in range(2, 2 + len(rows))],
                                             confirm_missing_currency=True)
        return [row[0] for row in connection.execute(
            "SELECT id FROM transactions WHERE import_batch_id = ? ORDER BY source_row", (result.batch_id,))]

    @staticmethod
    def edit(connection, movement_id: str, **changes) -> None:
        """Save a movement again with `changes` (the other editable fields as stored); the import origin stays."""
        row = connection.execute("SELECT product_id, kind, amount_minor, date, description, note, category_id,"
                                 " deduction_minor FROM transactions WHERE id = ?", (movement_id,)).fetchone()
        fields = dict(zip(("product_id", "kind", "amount_minor", "date", "description", "note", "category_id",
                           "deduction_minor"), row))
        fields["amount_minor"] = abs(fields["amount_minor"])
        fields.update(changes)
        ledger.save_movement(connection, storage.read_revision(connection), movement_id=movement_id, **fields)

    @staticmethod
    def delete(connection, *movement_ids: str) -> None:
        ledger.confirm_delete_movements(connection, storage.read_revision(connection), ids=list(movement_ids),
                                        as_of_date=TODAY.isoformat(), today=TODAY)

    @staticmethod
    def profile_id_of(connection) -> str:
        (file_name,) = [row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"]
        return file_name.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".db")


class OwnerExample(LastImportsTestCase):
    """The reference oracle, step by step on one profile: A, B, C; C has no import at first."""

    def test_the_oracle_through_edits_moves_and_deletions(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="wallet"),
                                    ProductInput(name="C", type="cash")])
        a, b, c = ids["A"], ids["B"], ids["C"]
        l1 = self.import_rows(db, a, L1, "02/11/2026;Uno;-1,00", "03/11/2026;Due;-2,00")
        l2 = self.import_rows(db, a, L2, "16/11/2026;Tre;-3,00")
        l3 = self.import_rows(db, a, L3, "24/11/2026;Quattro;-4,00", "25/11/2026;Cinque;5,00")
        self.import_rows(db, b, L4, "26/11/2026;Sei;-6,00")
        self.assertEqual(self.by_name(db, ids), {"A": L3, "B": L4, "C": None})

        # The latest bank date and the latest edit now belong to L1's rows, L3's rows are dated earlier: no change.
        self.edit(db, l1[0], date="2027-01-10", description="Uno, modificato", note="nota")
        self.edit(db, l3[0], date="2026-10-01")
        self.edit(db, l3[1], date="2026-10-02", amount_minor=7)
        self.assertEqual(self.by_name(db, ids), {"A": L3, "B": L4, "C": None})

        self.delete(db, l3[0])  # one L3 row of A is left
        self.assertEqual(self.by_name(db, ids), {"A": L3, "B": L4, "C": None})
        self.edit(db, l3[1], product_id=c)  # the last L3 row of A moves to C, with its import origin
        self.assertEqual(self.by_name(db, ids), {"A": L2, "B": L4, "C": L3})
        self.delete(db, *l2)
        self.assertEqual(self.by_name(db, ids), {"A": L1, "B": L4, "C": L3})
        self.delete(db, l3[1])
        self.assertEqual(self.by_name(db, ids), {"A": L1, "B": L4, "C": None})
        ledger.save_movement(db, storage.read_revision(db), product_id=c, kind="income", amount_minor=900,
                             date="2027-12-31", description="Manuale")  # created now, after every batch
        self.assertEqual(self.by_name(db, ids), {"A": L1, "B": L4, "C": None})
        self.delete(db, *l1)
        self.assertEqual(self.by_name(db, ids), {"A": None, "B": L4, "C": None})


class Products(LastImportsTestCase):
    def test_a_profile_without_products(self) -> None:
        db, _ = self.new_profile([], currency="CHF")
        self.assertEqual(ledger.read_last_imports(db), ledger.LastImportsSnapshot(0, "CHF", ()))

    def test_every_product_once_also_without_or_with_only_manual_movements(self) -> None:
        db, ids = self.new_profile([ProductInput(name=name, type="checking") for name in ("P", "Q", "R", "S")],
                                   currency="USD")
        ledger.save_movement(db, storage.read_revision(db), product_id=ids["Q"], kind="expense", amount_minor=10,
                             date="2026-11-20", description="Manuale")
        plans.save_plan(db, storage.read_revision(db), product_id=ids["R"], date="2026-12-01", kind="expense",
                        amount_minor=-10, description="Previsto")
        self.import_rows(db, ids["S"], L2, "20/11/2026;Importata;-1,00")
        result = ledger.read_last_imports(db)
        self.assertEqual((result.revision, result.currency_code), (storage.read_revision(db), "USD"))
        self.assertEqual(self.by_name(db, ids), {"P": None, "Q": None, "R": None, "S": L2})

    def test_opening_days_and_movement_dates_never_limit_the_time(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking", opening_date="2026-12-01",
                                                 opening_balance_minor=1_000)])
        self.import_rows(db, ids["P"], L1, "01/01/1900;Antica;-1,00")  # a batch with one row, before the opening
        future = self.import_rows(db, ids["P"], L2, "31/12/2199;Futura;1,00")  # a later batch, far in the future
        self.assertEqual(self.by_name(db, ids), {"P": L2})
        self.delete(db, *future)
        self.assertEqual(self.by_name(db, ids), {"P": L1})


class Batches(LastImportsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, self.ids = self.new_profile([ProductInput(name="A", type="checking"),
                                             ProductInput(name="B", type="wallet")])
        self.a, self.b = self.ids["A"], self.ids["B"]

    def test_the_latest_time_not_the_latest_batch_id_or_the_order_of_imports(self) -> None:
        later = self.import_rows(self.p, self.a, L3, "01/11/2026;Prima importata;-1,00")  # imported first, later time
        self.import_rows(self.p, self.a, L1, "02/11/2026;Poi;-2,00")  # imported second, earlier time
        self.import_rows(self.p, self.b, L4, "03/11/2026;Altro prodotto;-3,00")  # the latest batch of the profile
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L3, "B": L4})  # B's batch does not reach A
        self.delete(self.p, *later)
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L1, "B": L4})

    def test_equal_times_and_the_same_file_in_separate_batches(self) -> None:
        first = self.import_rows(self.p, self.a, L2, "01/11/2026;Stesso file;-1,00")
        second = self.import_rows(self.p, self.b, L2, "01/11/2026;Stesso file;-1,00")  # same name and bytes
        batches = self.p.execute("SELECT count(*), count(DISTINCT file_sha256), count(DISTINCT file_name),"
                                 " count(DISTINCT created_at) FROM import_batches").fetchone()
        self.assertEqual(batches, (2, 1, 1, 1))  # two batches, told apart only by their ids
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L2, "B": L2})
        self.edit(self.p, second[0], product_id=self.a)  # A now holds two batches of the same time
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L2, "B": None})
        self.delete(self.p, *first)
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L2, "B": None})

    def test_a_batch_on_two_products_lost_by_one_then_deleted_as_a_whole(self) -> None:
        self.import_rows(self.p, self.a, L1, "01/11/2026;Vecchia;-1,00")
        rows = self.import_rows(self.p, self.a, L3, "05/11/2026;Riga uno;-1,00", "06/11/2026;Riga due;-2,00")
        self.edit(self.p, rows[1], product_id=self.b)  # L3 is now on A and on B
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L3, "B": L3})
        self.edit(self.p, rows[0], product_id=self.b)  # A has none of L3's rows left; the batch still exists
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L1, "B": L3})
        self.edit(self.p, rows[0], product_id=self.a)
        (batch_id,) = self.p.execute("SELECT import_batch_id FROM transactions WHERE id = ?", (rows[0],)).fetchone()
        preview = ledger.preview_delete_import_batch(self.p, batch_id=batch_id, today=TODAY)
        ledger.confirm_delete_import_batch(self.p, preview.effects.revision, batch_id=batch_id,
                                           as_of_date=preview.effects.as_of_date,
                                           confirm_modified=preview.needs_second_confirmation, today=TODAY)
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L1, "B": None})

    def test_a_refused_import_writes_no_batch_and_changes_nothing(self) -> None:
        data = statement("01/11/2026;Rifiutata;-1,00")
        preview = preview_import_duplicates(self.p, data, file_name="estratto.csv", model=model(), product_id=self.a)
        ledger.save_movement(self.p, storage.read_revision(self.p), product_id=self.a, kind="expense",
                             amount_minor=5, date="2026-11-02", description="Scrittura nel frattempo")
        with mock.patch.object(storage, "_utc_timestamp", return_value=L4), self.assertRaises(StorageError) as caught:
            commit_import_movements(self.p, preview, data, file_name="estratto.csv", model=model(),
                                    product_id=self.a, sheet_name=preview.application.sheet_name,
                                    rows=[choice(2)], confirm_missing_currency=True)
        self.assertEqual(caught.exception.code, "data.conflict")
        self.assertEqual(self.p.execute("SELECT count(*) FROM import_batches").fetchone(), (0,))
        self.assertEqual(self.by_name(self.p, self.ids), {"A": None, "B": None})


class TransfersAndPlans(LastImportsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, self.ids = self.new_profile([ProductInput(name=name, type="checking") for name in "ABC"])
        self.a, self.b, self.c = self.ids["A"], self.ids["B"], self.ids["C"]

    def test_a_linked_imported_side_keeps_its_origin_and_never_gives_it_to_the_other_side(self) -> None:
        (imported,) = self.import_rows(self.p, self.a, L2, "10/11/2026;Giroconto;-25,00")
        manual = ledger.save_movement(self.p, storage.read_revision(self.p), product_id=self.b, kind="income",
                                      amount_minor=2_500, date="2026-11-11", description="Arrivo").id
        linked = ledger.link_transfer(self.p, storage.read_revision(self.p), a_id=imported, b_id=manual)
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L2, "B": None, "C": None})  # a transfer side counts
        ledger.change_transfer_product(self.p, storage.read_revision(self.p), transfer_id=linked.transfer_id,
                                       leg="out", new_product_id=self.c)  # the imported side moves to C
        self.assertEqual(self.by_name(self.p, self.ids), {"A": None, "B": None, "C": L2})
        ledger.unlink_transfer(self.p, storage.read_revision(self.p), transfer_id=linked.transfer_id)
        self.assertEqual(self.by_name(self.p, self.ids), {"A": None, "B": None, "C": L2})

    def test_a_matched_imported_movement_still_counts(self) -> None:
        (imported,) = self.import_rows(self.p, self.a, L3, "20/11/2026;Affitto;-500,00")
        planned = plans.save_plan(self.p, storage.read_revision(self.p), product_id=self.a, date="2026-11-20",
                                  kind="expense", amount_minor=-50_000, description="Affitto").id
        plans.match_plan(self.p, storage.read_revision(self.p), planned_id=planned, transaction_id=imported,
                         accept_differences=False)
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L3, "B": None, "C": None})
        plans.unmatch_plan(self.p, storage.read_revision(self.p), planned_id=planned)
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L3, "B": None, "C": None})


class Snapshot(LastImportsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, self.ids = self.new_profile([ProductInput(name=name, type="checking") for name in "ABCD"])
        self.rows = self.import_rows(self.p, self.ids["A"], L1, "01/11/2026;Uno;-1,00", "02/11/2026;Due;-2,00")
        self.import_rows(self.p, self.ids["B"], L2, "03/11/2026;Tre;-3,00")

    def test_one_read_transaction_with_one_aggregate_select(self) -> None:
        statements: list[str] = []
        ledger.read_last_imports(RecordingAllStatements(self.p, statements))
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        self.assertEqual(len(statements), 5)  # revision, currency, the aggregate: never one read per product

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.p.execute("BEGIN")
        self.p.execute("UPDATE transactions SET note = 'uncommitted' WHERE id = ?", (self.rows[0],))
        with self.assertRaises(StorageError) as caught:
            ledger.read_last_imports(self.p)
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.p.in_transaction)
        self.assertEqual(self.p.execute("SELECT note FROM transactions WHERE id = ?", (self.rows[0],)).fetchone(),
                         ("uncommitted",))
        self.p.execute("ROLLBACK")
        self.assertEqual(self.by_name(self.p, self.ids)["A"], L1)

    def test_an_error_while_reading_returns_nothing_and_ends_only_the_own_transaction(self) -> None:
        failing = FailingConnection(self.p, "FROM products AS p", sqlcipher3.OperationalError("disk I/O error"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
            ledger.read_last_imports(failing)
        self.assertEqual(failing.statements[-1], "ROLLBACK")
        failing = FailingConnection(self.p, "BEGIN", sqlcipher3.OperationalError("database is locked"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "database is locked"):
            ledger.read_last_imports(failing)
        self.assertEqual(failing.statements, ["BEGIN"])
        self.assertFalse(self.p.in_transaction)
        self.assertEqual(self.by_name(self.p, self.ids)["B"], L2)  # the connection is still usable

    def test_a_concurrent_move_cannot_slip_into_the_snapshot(self) -> None:
        other = profiles.open_profile(self.lock, self.profile_id_of(self.p), self.password)
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        before, attempt, original = ledger.read_last_imports(self.p), [], storage.read_revision

        def read_revision_then_move(db):
            value = original(db)
            if db is self.p:
                try:  # move B's only imported row to C on the other connection
                    (row,) = other.execute("SELECT id FROM transactions WHERE product_id = ?", (self.ids["B"],))
                    self.edit(other, row[0], product_id=self.ids["C"])
                    attempt.append("committed")
                except Exception as error:  # the expected refusal of the concurrent commit
                    attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_move):
            result = ledger.read_last_imports(self.p)
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)  # rows and revision of ONE state
        (row,) = other.execute("SELECT id FROM transactions WHERE product_id = ?", (self.ids["B"],))
        self.edit(other, row[0], product_id=self.ids["C"])  # after the read the same write goes on
        self.assertEqual(self.by_name(self.p, self.ids), {"A": L1, "B": None, "C": L2, "D": None})
        self.assertEqual(ledger.read_last_imports(self.p).revision, before.revision + 1)

    def test_the_encrypted_file_is_unchanged_by_reads(self) -> None:
        profile_id = self.profile_id_of(self.p)
        path = self.data_dir / "profiles" / f"{profile_id}.db"
        self.p.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.p = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.p.close)
        self.last_imports(self.p)
        self.last_imports(self.p)
        self.p.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.p = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.p.close)

    def test_a_movement_naming_a_missing_batch_is_refused_open_and_on_opening(self) -> None:
        # Test-only damage, written with foreign keys off on this connection: an import origin without its batch.
        self.p.execute("PRAGMA foreign_keys = OFF")
        try:
            storage.write(self.p, storage.read_revision(self.p), lambda db: db.execute(
                "INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, import_batch_id,"
                " source_row, import_key, created_at, updated_at) VALUES (?, ?, '2026-11-05', 'expense', -1, 'Orfana',"
                " ?, 2, ?, ?, ?)", (secrets.token_hex(16), self.ids["C"], secrets.token_hex(16), "0" * 64, L1, L1)))
        finally:
            self.p.execute("PRAGMA foreign_keys = ON")
        before = state(self.p)
        with self.assertRaises(StorageError) as caught:
            ledger.read_last_imports(self.p)  # on the open profile: refused, never read as "no import" for C
        self.assertEqual(caught.exception.code, "profile.damaged")
        self.assertEqual(state(self.p), before)
        self.assertFalse(self.p.in_transaction)
        profile_id = self.profile_id_of(self.p)
        self.p.close()
        with self.assertRaises(StorageError) as caught:  # the opening validation refuses the file first
            profiles.open_profile(self.lock, profile_id, self.password)
        self.assertEqual(caught.exception.code, "profile.damaged")


if __name__ == "__main__":
    unittest.main()
