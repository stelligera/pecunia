"""Tests of the import batch deletion preview (`pecunia.ledger.preview_delete_import_batch`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_import_delete_preview -v

The preview only reads. Fixtures come from `tests/test_delete_confirm.py`, `tests/test_delete_preview.py` and
`tests/test_transfers.py` (real encrypted profiles under the instance lock). Import batches, imported movements,
planned items and plan matches are written with test-only SQL through `storage.write`, so these fixtures do not
depend on the import and plan operations. Edits, transfers and links use the real ledger operations, so `change_count`
comes from the schema
trigger. `today` is fixed at 2026-11-24.
"""

from __future__ import annotations

import hashlib
import secrets
import unittest
from datetime import datetime

from pecunia import ledger, settings
from pecunia.settings import CategoryInput
from pecunia.storage import StorageError
from tests.test_delete_confirm import ConfirmTestCase
from tests.test_delete_preview import TODAY, X, RecordingConnection

SHA = "ab" * 32


class ImportPreviewTestCase(ConfirmTestCase):
    def new_batch(self, *, file_name: str = "statement.csv", sha: str = SHA, sheet: str | None = "Nov",
                  created_count: int = 1, created_at: str = "2026-11-21T09:00:00Z") -> str:
        batch_id = secrets.token_hex(16)
        self.fixture([("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name, created_count)"
                       " VALUES (?, ?, ?, ?, ?, ?)", (batch_id, created_at, file_name, sha, sheet, created_count))])
        return batch_id

    def imported(self, batch_id: str, product_id: str, kind: str, amount: int, *, date: str = "2026-11-21",
                 row: int, description: str = "Imported", updated_at: str | None = None,
                 change_count: int = 0) -> str:
        """Test-only SQL: an Income/Expense created by the import batch (positive `amount`)."""
        movement_id = secrets.token_hex(16)
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, import_batch_id,"
                       " source_row, import_key, change_count, created_at, updated_at)"
                       " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (movement_id, product_id, date, kind, amount if kind == "income" else -amount, description,
                        batch_id, row, secrets.token_hex(32), change_count, self.OLD_TIME, updated_at or self.OLD_TIME))])
        return movement_id

    def imported_pair(self, out_batch: str | None, in_batch: str | None, *, out_product: str, in_product: str,
                      amount: int = X, rows: tuple[int, int] = (50, 51)) -> tuple[str, str, str]:
        """Test-only SQL: a transfer whose sides come from the given batches (None = a manual side)."""
        transfer_id, out_id, in_id = (secrets.token_hex(16) for _ in range(3))
        columns = ("INSERT INTO transactions (id, product_id, date, kind, amount_minor, category_before_transfer_id,"
                   " transfer_id, transfer_leg, transfer_peer_leg, transfer_peer_amount_minor, description,"
                   " import_batch_id, source_row, import_key, created_at, updated_at)"
                   " VALUES (?, ?, '2026-11-21', 'transfer', ?, ?, ?, ?, ?, ?, 'Move', ?, ?, ?, ?, ?)")
        sides = []
        for side_id, product, amount_signed, memory, leg, peer, batch, row in (
            (out_id, out_product, -amount, self.food, "out", "in", out_batch, rows[0]),
            (in_id, in_product, amount, self.salary, "in", "out", in_batch, rows[1]),
        ):
            sides.append((columns, (side_id, product, amount_signed, memory, transfer_id, leg, peer, -amount_signed,
                                    batch, row if batch else None, secrets.token_hex(32) if batch else None,
                                    self.OLD_TIME, self.OLD_TIME)))
        self.fixture(sides)
        return transfer_id, out_id, in_id

    def import_preview(self, batch_id, today=TODAY) -> ledger.ImportDeletePreview:
        """Run the preview; it must change nothing, leave no transaction open and agree with
        preview_delete_movements."""
        before = self.snapshot()
        result = ledger.preview_delete_import_batch(self.db, batch_id=batch_id, today=today)
        self.assertEqual(self.snapshot(), before, "the preview changed data")
        self.assertFalse(self.db.in_transaction, "the preview left a transaction open")
        ids = [m.id for m in result.effects.movements_to_delete]
        # Preview_delete_movements as the oracle
        self.assertEqual(result.effects, ledger.preview_delete_movements(self.db, ids, today=today))
        self.assertEqual(result.needs_second_confirmation, bool(result.modified_movements))
        return result

    def assertImportPreviewRefused(self, code: str, batch_id, field: str | None = None, today=TODAY) -> StorageError:
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            ledger.preview_delete_import_batch(self.db, batch_id=batch_id, today=today)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused preview changed data")
        self.assertFalse(self.db.in_transaction, "a refused preview left a transaction open")
        return caught.exception


class BatchSelection(ImportPreviewTestCase):
    def test_bad_unknown_and_empty_batches_are_refused(self) -> None:
        for value in ("", "ABC", SHA, None, 7):
            with self.subTest(batch_id=value):
                self.assertImportPreviewRefused("data.invalid", value, "batch_id")
        self.assertImportPreviewRefused("import.batch_not_found", secrets.token_hex(16))
        empty = self.new_batch()  # cannot appear in the imports list: refused as an unforeseen state
        self.assertImportPreviewRefused("import.unsafe", empty)
        batch = self.new_batch()
        self.imported(batch, self.wallet, "expense", 100, row=1)
        for value in ("2026-11-24", datetime(2026, 11, 24, 8, 0), 20261124):
            with self.subTest(today=value):
                self.assertImportPreviewRefused("data.invalid", batch, "today", today=value)

    def test_only_the_rows_of_the_batch_with_its_metadata_and_current_count(self) -> None:
        first = self.new_batch(created_count=5)
        twin = self.new_batch(created_count=2)  # same file name, hash and sheet: another import of the same file
        ours = [self.imported(first, self.wallet, "expense", 100, row=1, date="2026-11-22"),
                self.imported(first, self.card, "income", 300, row=2, date="2026-11-20")]
        twins = [self.imported(twin, self.wallet, "expense", 100, row=1, date="2026-11-22"),
                 self.imported(twin, self.card, "income", 300, row=2, date="2026-11-20")]
        result = self.import_preview(first)
        self.assertEqual((result.batch_id, result.file_name, result.sheet_name, result.imported_at),
                         (first, "statement.csv", "Nov", "2026-11-21T09:00:00Z"))
        self.assertEqual([m.id for m in result.effects.movements_to_delete], [ours[1], ours[0]])  # date, then id
        self.assertEqual(len(result.effects.movements_to_delete), 2)  # the current count, not created_count 5
        self.assertEqual(result.effects.revision, self.revision)
        self.assertEqual(result.effects.as_of_date, "2026-11-24")
        self.assertFalse(set(twins) & {m.id for m in result.effects.movements_to_delete})
        self.assertEqual(self.import_preview(first), result)  # stable

    def test_a_row_moved_to_another_product_stays_in_its_batch(self) -> None:
        batch = self.new_batch()
        movement_id = self.imported(batch, self.wallet, "expense", 100, row=1)
        ledger.save_movement(self.db, self.revision, movement_id=movement_id, product_id=self.card, kind="expense",
                             amount_minor=100, date="2026-11-21", description="Imported")
        result = self.import_preview(batch)
        self.assertEqual([(m.id, m.product_id) for m in result.effects.movements_to_delete], [(movement_id, self.card)])
        self.assertEqual([m.id for m in result.modified_movements], [movement_id])

    def test_a_large_batch_is_complete(self) -> None:
        # More rows than SQLite's historical limit of 999 bound variables: nothing may be dropped.
        batch = self.new_batch(created_count=1001)
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                       " import_batch_id, source_row, import_key, created_at, updated_at)"
                       " VALUES (?, ?, '2026-11-20', 'expense', -1, 'Row', ?, ?, ?, ?, ?)",
                       (secrets.token_hex(16), self.wallet, batch, row, secrets.token_hex(32), self.OLD_TIME,
                        self.OLD_TIME)) for row in range(1, 1002)])
        result = self.import_preview(batch)
        self.assertEqual(len(result.effects.movements_to_delete), 1001)
        self.assertEqual((dict(result.effects.balance_deltas_minor), result.effects.expense_total_delta_minor),
                         ({self.wallet: 1001}, -1001))


class ModifiedMovements(ImportPreviewTestCase):
    def test_none_one_or_several_modified_rows(self) -> None:
        batch = self.new_batch()
        first = self.imported(batch, self.wallet, "expense", 100, row=1, description="Shop")
        second = self.imported(batch, self.wallet, "income", 200, row=2, date="2026-11-22")
        result = self.import_preview(batch)
        self.assertEqual((result.modified_movements, result.needs_second_confirmation), ((), False))
        ledger.save_movement(self.db, self.revision, movement_id=first, product_id=self.wallet, kind="expense",
                             amount_minor=100, date="2026-11-21", description="Shop")  # same values: still an edit
        result = self.import_preview(batch)
        self.assertEqual(result.modified_movements, (ledger.ModifiedMovement(
            id=first, date="2026-11-21", description="Shop", source_row=1, change_count=1),))
        self.assertTrue(result.needs_second_confirmation)
        for _ in range(2):  # two more edits within the same second: the counter still tells
            ledger.save_movement(self.db, self.revision, movement_id=second, product_id=self.wallet, kind="income",
                                 amount_minor=250, date="2026-11-22", description="Imported")
        result = self.import_preview(batch)
        self.assertEqual([(m.id, m.change_count) for m in result.modified_movements], [(first, 1), (second, 2)])

    def test_only_the_counter_decides_not_the_timestamps(self) -> None:
        # Batch created at 2026-11-21; a row changed with a clock set back (updated_at before the batch) is modified,
        # an untouched row with a later updated_at is not.
        batch = self.new_batch(created_at="2026-11-21T09:00:00Z")
        changed = self.imported(batch, self.wallet, "expense", 100, row=1, updated_at="2026-11-01T08:00:00Z",
                                change_count=1)
        untouched = self.imported(batch, self.wallet, "expense", 100, row=2, updated_at="2026-11-23T08:00:00Z")
        result = self.import_preview(batch)
        self.assertEqual([m.id for m in result.modified_movements], [changed])
        self.assertIn(untouched, [m.id for m in result.effects.movements_to_delete])

    def test_a_modified_counterpart_outside_the_batch_does_not_count(self) -> None:
        batch = self.new_batch()
        transfer_id, out_id, in_id = self.imported_pair(None, batch, out_product=self.checking, in_product=self.wallet)
        self.update(transfer_id, out_note="edited outside the batch")  # only the manual out side changes
        self.assertEqual((self.row(out_id)["change_count"], self.row(in_id)["change_count"]), (1, 0))
        result = self.import_preview(batch)
        self.assertEqual((result.modified_movements, result.needs_second_confirmation), ((), False))
        self.assertEqual([c.id for c in result.effects.surviving_counterparts], [out_id])


class TransfersAndPlans(ImportPreviewTestCase):
    def test_a_pair_entirely_in_the_batch_is_deleted_together(self) -> None:
        batch = self.new_batch()
        _, out_id, in_id = self.imported_pair(batch, batch, out_product=self.wallet, in_product=self.card)
        result = self.import_preview(batch)
        self.assertEqual({m.id for m in result.effects.movements_to_delete}, {out_id, in_id})
        self.assertEqual(result.effects.surviving_counterparts, ())
        self.assertEqual((result.effects.income_total_delta_minor, result.effects.expense_total_delta_minor), (0, 0))

    def test_a_counterpart_outside_the_batch_survives_with_its_category(self) -> None:
        batch = self.new_batch()
        _, out_id, in_id = self.imported_pair(None, batch, out_product=self.checking, in_product=self.wallet)
        result = self.import_preview(batch)
        self.assertEqual(result.effects.surviving_counterparts, (ledger.SurvivingCounterpart(
            id=out_id, product_id=self.checking, amount_minor=-X, date="2026-11-21", becomes="expense",
            category_id=self.food),))
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.salary, name="Salary")])
        result = self.import_preview(batch)  # Food deleted: the memory is NULL, the survivor goes "To classify"
        self.assertEqual([c.category_id for c in result.effects.surviving_counterparts], [None])
        self.assertEqual([m.id for m in result.effects.movements_to_delete], [in_id])

    def test_sides_in_two_batches(self) -> None:
        batch_a, batch_b = self.new_batch(), self.new_batch(file_name="other.xlsx")
        _, out_id, in_id = self.imported_pair(batch_a, batch_b, out_product=self.wallet, in_product=self.card)
        result = self.import_preview(batch_a)
        self.assertEqual(([m.id for m in result.effects.movements_to_delete],
                          [c.id for c in result.effects.surviving_counterparts]), ([out_id], [in_id]))
        result = self.import_preview(batch_b)
        self.assertEqual([c.id for c in result.effects.surviving_counterparts], [out_id])

    def test_an_imported_movement_linked_to_a_manual_one(self) -> None:
        batch = self.new_batch()
        imported_id = self.imported(batch, self.wallet, "income", X, row=1)
        manual_id = self.movement(self.checking, "expense", X, category_id=self.food)
        self.link(manual_id, imported_id)  # the link is an edit: both counters become 1
        result = self.import_preview(batch)
        self.assertEqual([m.id for m in result.modified_movements], [imported_id])
        self.assertEqual([(c.id, c.becomes, c.category_id) for c in result.effects.surviving_counterparts],
                         [(manual_id, "expense", self.food)])

    def test_plans_matched_to_rows_of_the_batch(self) -> None:
        batch = self.new_batch()
        _, out_id, in_id = self.imported_pair(batch, batch, out_product=self.wallet, in_product=self.card)
        expense_id = self.imported(batch, self.wallet, "expense", 100, row=3)
        _, keep_out, keep_in = self.imported_pair(None, batch, out_product=self.checking, in_product=self.card,
                                                  rows=(60, 61))
        expired = self.plan_match(out_id, "2026-11-23")
        pending = self.plan_match(in_id, "2026-11-24")
        on_survivor = self.plan_match(keep_out, "2026-11-20")
        on_expense = self.plan_match(expense_id, "2026-12-01")
        result = self.import_preview(batch)
        self.assertEqual({p.id: p.status for p in result.effects.affected_plans},
                         {expired: "expired", pending: "pending", on_expense: "pending"})
        self.assertNotIn(on_survivor, [p.id for p in result.effects.affected_plans])
        self.assertEqual([c.id for c in result.effects.surviving_counterparts], [keep_out])
        self.assertIn(keep_in, [m.id for m in result.effects.movements_to_delete])


class BalancesLimitsAndDamage(ImportPreviewTestCase):
    def test_balance_and_total_effects_follow_the_movement_deletion_rules(self) -> None:
        batch = self.new_batch()
        before = self.imported(batch, self.savings, "expense", X, row=1, date="2026-11-09")  # before opening
        on_day = self.imported(batch, self.savings, "income", X, row=2, date="2026-11-10")
        future = self.imported(batch, self.wallet, "expense", X, row=3, date="2026-11-25")
        later = self.imported(batch, self.later, "expense", X, row=4, date="2026-11-20")  # future opening
        today_row = self.imported(batch, self.card, "income", 700, row=5, date="2026-11-24")
        result = self.import_preview(batch)
        self.assertEqual(dict(result.effects.balance_deltas_minor),
                         {self.savings: -X, self.wallet: 0, self.later: 0, self.card: -700})
        self.assertEqual((result.effects.income_total_delta_minor, result.effects.expense_total_delta_minor),
                         (-X - 700, -3 * X))
        self.assertEqual(len({before, on_day, future, later, today_row}), 5)

    def test_too_large_totals_refuse_the_preview(self) -> None:
        batch = self.new_batch(created_count=901)
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                       " import_batch_id, source_row, import_key, created_at, updated_at)"
                       " VALUES (?, ?, '2026-11-20', 'expense', ?, 'Big', ?, ?, ?, ?, ?)",
                       (secrets.token_hex(16), self.wallet, -10**13, batch, row, secrets.token_hex(32), self.OLD_TIME,
                        self.OLD_TIME)) for row in range(1, 902)])
        self.assertImportPreviewRefused("amount.aggregate_limit", batch)

    def test_damaged_pairs_are_reported(self) -> None:
        batch = self.new_batch()
        _, out_id, in_id = self.imported_pair(None, batch, out_product=self.checking, in_product=self.wallet)
        other = self.new_batch()
        _, other_out, _ = self.imported_pair(other, None, out_product=self.wallet, in_product=self.card)
        self.db.execute("PRAGMA foreign_keys = OFF")  # test connection only, one statement each, then back on
        self.db.execute("UPDATE transactions SET amount_minor = -24000, transfer_peer_amount_minor = 24000"
                        " WHERE id = ?", (out_id,))
        self.db.execute("DELETE FROM transactions WHERE transfer_id = (SELECT transfer_id FROM transactions"
                        " WHERE id = ?) AND id <> ?", (other_out, other_out))
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertImportPreviewRefused("profile.damaged", batch)
        self.assertImportPreviewRefused("profile.damaged", other)
        self.assertEqual(self.row(in_id)["kind"], "transfer")


class ReadOnly(ImportPreviewTestCase):
    def test_only_select_statements_inside_one_read_transaction(self) -> None:
        batch = self.new_batch()
        self.imported_pair(None, batch, out_product=self.checking, in_product=self.wallet)
        self.imported(batch, self.wallet, "expense", 100, row=1)
        statements: list[str] = []
        ledger.preview_delete_import_batch(RecordingConnection(self.db, statements), batch_id=batch, today=TODAY)
        verbs = [sql.split()[0].upper() for sql in statements]
        self.assertEqual((verbs[0], verbs[-1]), ("BEGIN", "ROLLBACK"))
        self.assertEqual(set(verbs[1:-1]), {"SELECT"})
        statements.clear()  # an error ends the read transaction too
        with self.assertRaises(StorageError):
            ledger.preview_delete_import_batch(RecordingConnection(self.db, statements), batch_id=secrets.token_hex(16),
                                               today=TODAY)
        self.assertEqual([sql.split()[0].upper() for sql in statements][-1], "ROLLBACK")
        self.assertFalse(self.db.in_transaction)

    def test_the_encrypted_file_is_unchanged(self) -> None:
        batch = self.new_batch()
        moved = self.imported(batch, self.wallet, "expense", 100, row=1)
        self.plan_match(moved, "2026-11-20")
        path = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.db.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.db = self.open()
        self.import_preview(batch)
        self.db.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.db = self.open()


if __name__ == "__main__":
    unittest.main()
