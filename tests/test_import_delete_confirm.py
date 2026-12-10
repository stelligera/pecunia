"""Tests of the import batch deletion (`pecunia.ledger.confirm_delete_import_batch`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_import_delete_confirm -v

Fixtures come from `tests/test_import_delete_preview.py` and the earlier test modules (real encrypted profiles under
the instance lock; import batches, imported rows, planned items and matches by test-only SQL through
`storage.write`). Faults are injected with TEMP triggers on the test connection only. `today` is fixed: 2026-11-24,
or 2026-11-25 for a confirmation on the next day.
"""

from __future__ import annotations

import secrets
import unittest
from datetime import date, datetime

import sqlcipher3

from pecunia import ledger, settings
from pecunia.settings import CategoryInput
from pecunia.storage import StorageError
from tests.test_delete_preview import TODAY, X
from tests.test_import_delete_preview import SHA, ImportPreviewTestCase
from tests.test_storage import install_deferred_fk_failure

NEXT_DAY = date(2026, 11, 25)


class ImportConfirmTestCase(ImportPreviewTestCase):
    def confirm_batch(self, batch_id: str, *, preview: ledger.ImportDeletePreview | None = None, today=TODAY,
                      **changes) -> int:
        """Confirm with the revision and day of `preview` (made now if not given), as the interface does."""
        preview = preview or self.import_preview(batch_id, today=today)
        arguments = {"expected_revision": preview.effects.revision, "batch_id": batch_id,
                     "as_of_date": preview.effects.as_of_date, "today": today}
        arguments.update(changes)
        expected = arguments.pop("expected_revision")
        return ledger.confirm_delete_import_batch(self.db, expected, **arguments)

    def assertBatchConfirmRefused(self, code: str, batch_id, field: str | None = None, **changes) -> StorageError:
        """The confirmation must fail with `code` (naming `field`), change nothing and leave no transaction open."""
        before = self.snapshot()
        arguments = {"expected_revision": self.revision, "batch_id": batch_id, "as_of_date": TODAY.isoformat(),
                     "today": TODAY}
        arguments.update(changes)
        expected = arguments.pop("expected_revision")
        with self.assertRaises(StorageError) as caught:
            ledger.confirm_delete_import_batch(self.db, expected, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused confirmation changed data")
        self.assertFalse(self.db.in_transaction, "a refused confirmation left a transaction open")
        return caught.exception

    def batch_rows(self, batch_id: str) -> int:
        return self.db.execute("SELECT count(*) FROM transactions WHERE import_batch_id = ?", (batch_id,)).fetchone()[0]

    def assertBatchEffectsMatchPreview(self, batch_id: str, **changes) -> None:
        """Confirm the batch and check the real changes against its preview with the test-only oracle of the balance and
        total rules."""
        preview = self.import_preview(batch_id)
        balances, (income, expense) = self.current_balances(), self.totals()
        revision = self.revision
        self.assertEqual(self.confirm_batch(batch_id, preview=preview, **changes), revision + 1)
        after, (income_after, expense_after) = self.current_balances(), self.totals()
        expected = dict(preview.effects.balance_deltas_minor)
        self.assertEqual({p: after[p] - balances[p] for p in after}, {p: expected.get(p, 0) for p in after})
        self.assertEqual((income_after - income, expense_after - expense),
                         (preview.effects.income_total_delta_minor, preview.effects.expense_total_delta_minor))
        self.assertEqual(self.batch_rows(batch_id), 0)
        self.assertFalse(self.batch_exists(batch_id))


class ConfirmBatch(ImportConfirmTestCase):
    def test_a_batch_without_changed_rows_is_deleted_alone(self) -> None:
        batch = self.new_batch()
        twin = self.new_batch()  # same file name, hash and sheet: another import of the same file
        for row in (1, 2):
            self.imported(batch, self.wallet, "expense", 100 * row, row=row)
            self.imported(twin, self.wallet, "expense", 100 * row, row=row)
        twin_rows = self.db.execute("SELECT * FROM transactions WHERE import_batch_id = ? ORDER BY id",
                                    (twin,)).fetchall()
        self.assertBatchEffectsMatchPreview(batch, confirm_modified=False)
        self.reopen()  # reads from the encrypted file; open_profile checks schema v1, foreign keys, I1-I4
        self.assertTrue(self.batch_exists(twin))
        self.assertEqual(self.db.execute("SELECT * FROM transactions WHERE import_batch_id = ? ORDER BY id",
                                         (twin,)).fetchall(), twin_rows)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_changed_rows_need_the_second_confirmation(self) -> None:
        batch = self.new_batch()
        changed = self.imported(batch, self.wallet, "expense", 100, row=1)
        self.imported(batch, self.wallet, "income", 200, row=2)
        for _ in range(2):  # two edits within the same second, one with the same values
            ledger.save_movement(self.db, self.revision, movement_id=changed, product_id=self.wallet,
                                 kind="expense", amount_minor=100, date="2026-11-21", description="Imported")
        error = self.assertBatchConfirmRefused("import.confirmation_required", batch)  # confirm_modified omitted
        self.assertIn("1 movement(s)", str(error))
        self.assertBatchConfirmRefused("import.confirmation_required", batch, confirm_modified=False)
        for value in (1, 0, "true", "yes", None, [True]):
            with self.subTest(confirm_modified=value):
                self.assertBatchConfirmRefused("data.invalid", batch, "confirm_modified", confirm_modified=value)
        self.assertBatchEffectsMatchPreview(batch, confirm_modified=True)

    def test_the_flag_does_not_bypass_the_other_checks(self) -> None:
        batch = self.new_batch()
        self.imported(batch, self.wallet, "expense", 100, row=1, change_count=1)
        preview = self.import_preview(batch)
        self.movement(self.card, "income", 50)  # another change: the preview is stale
        self.assertBatchConfirmRefused("data.conflict", batch, expected_revision=preview.effects.revision,
                                       confirm_modified=True)
        self.assertBatchConfirmRefused("data.conflict", batch, as_of_date=TODAY.isoformat(), today=NEXT_DAY,
                                       confirm_modified=True)
        self.assertBatchConfirmRefused("import.batch_not_found", secrets.token_hex(16), confirm_modified=True)

    def test_a_changed_counterpart_outside_the_batch_needs_no_second_confirmation(self) -> None:
        batch = self.new_batch()
        transfer_id, out_id, _ = self.imported_pair(None, batch, out_product=self.checking, in_product=self.wallet)
        self.update(transfer_id, out_note="edited outside the batch")
        self.assertBatchEffectsMatchPreview(batch)  # confirm_modified=False by default
        self.assertEqual(self.row(out_id)["kind"], "expense")

    def test_only_the_counter_decides_not_the_timestamps(self) -> None:
        batch = self.new_batch(created_at="2026-11-21T09:00:00Z")
        self.imported(batch, self.wallet, "expense", 100, row=1, updated_at="2026-11-01T08:00:00Z", change_count=1)
        self.assertBatchConfirmRefused("import.confirmation_required", batch)  # clock set back: still changed
        other = self.new_batch()
        self.imported(other, self.wallet, "expense", 100, row=1, updated_at="2026-11-23T08:00:00Z")
        self.assertBatchEffectsMatchPreview(other)  # later updated_at but counter 0: not changed


class Freshness(ImportConfirmTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.batch_id = self.new_batch()
        self.imported(self.batch_id, self.wallet, "expense", 100, row=1)

    def test_input_is_checked_before_anything_is_read(self) -> None:
        for value in ("", "ABC", SHA, None, 7):
            with self.subTest(batch_id=value):
                self.assertBatchConfirmRefused("data.invalid", value, "batch_id")
        for value in (True, -1, 1.0, "3", None):
            with self.subTest(revision=value):
                self.assertBatchConfirmRefused("data.invalid", self.batch_id, "expected_revision",
                                               expected_revision=value)
        for value in ("2026-11-31", "24/11/2026", TODAY, datetime(2026, 11, 24), None):
            with self.subTest(as_of_date=value):
                self.assertBatchConfirmRefused("data.invalid", self.batch_id, "as_of_date", as_of_date=value)
        for value in ("2026-11-24", datetime(2026, 11, 24, 9, 0), 20261124):
            with self.subTest(today=value):
                self.assertBatchConfirmRefused("data.invalid", self.batch_id, "today", today=value)

    def test_stale_or_consumed_revision_and_another_day_are_refused(self) -> None:
        preview = self.import_preview(self.batch_id)
        self.assertBatchConfirmRefused("data.conflict", self.batch_id, expected_revision=preview.effects.revision,
                                       as_of_date=preview.effects.as_of_date, today=NEXT_DAY)  # same revision
        self.assertBatchConfirmRefused("data.conflict", self.batch_id, as_of_date="2026-11-23")
        other = self.new_batch()
        self.imported(other, self.card, "income", 300, row=1)
        self.assertBatchConfirmRefused("data.conflict", self.batch_id, expected_revision=preview.effects.revision)
        fresh = self.import_preview(self.batch_id, today=NEXT_DAY)
        self.assertEqual(self.confirm_batch(self.batch_id, preview=fresh, today=NEXT_DAY), fresh.effects.revision + 1)
        self.assertBatchConfirmRefused("import.batch_not_found", self.batch_id,
                                       expected_revision=fresh.effects.revision + 1)  # already deleted
        self.assertBatchConfirmRefused("data.conflict", other, expected_revision=fresh.effects.revision)

    def test_unknown_and_empty_batches_follow_the_preview_codes(self) -> None:
        self.assertBatchConfirmRefused("import.batch_not_found", secrets.token_hex(16))
        empty = self.new_batch()  # not involved in anything, already empty: refused, and kept
        self.assertBatchConfirmRefused("import.unsafe", empty)
        self.assertTrue(self.batch_exists(empty))


class TransfersPlansAndBatches(ImportConfirmTestCase):
    def assertOrdinary(self, movement_id: str, old: dict, kind: str, category_id: str | None) -> None:
        new = self.row(movement_id)
        changed = ("kind", "category_id", "category_before_transfer_id", "transfer_id", "transfer_leg",
                   "transfer_peer_leg", "transfer_peer_amount_minor", "change_count", "updated_at")
        self.assertEqual({k: v for k, v in new.items() if k not in changed},
                         {k: v for k, v in old.items() if k not in changed})
        self.assertEqual((new["kind"], new["category_id"], new["category_before_transfer_id"], new["transfer_id"]),
                         (kind, category_id, None, None))
        self.assertEqual(new["change_count"], old["change_count"] + 1)
        self.assertNotEqual(new["updated_at"], old["updated_at"])  # fixtures use an old timestamp

    def test_a_pair_inside_the_batch_is_deleted_without_updates(self) -> None:
        batch = self.new_batch()
        self.imported_pair(batch, batch, out_product=self.wallet, in_product=self.card)
        others = self.db.execute("SELECT * FROM transactions ORDER BY id").fetchall()
        others = [row for row in others if row[0] not in
                  {r[0] for r in self.db.execute("SELECT id FROM transactions WHERE import_batch_id = ?", (batch,))}]
        self.assertBatchEffectsMatchPreview(batch)
        self.assertEqual(self.db.execute("SELECT * FROM transactions ORDER BY id").fetchall(), others)

    def test_a_manual_counterpart_survives_with_its_category(self) -> None:
        batch = self.new_batch()
        _, out_id, _ = self.imported_pair(None, batch, out_product=self.checking, in_product=self.wallet)
        old = self.row(out_id)
        self.assertBatchEffectsMatchPreview(batch)
        self.assertOrdinary(out_id, old, "expense", self.food)

    def test_a_counterpart_whose_category_was_deleted_goes_to_classify(self) -> None:
        batch = self.new_batch()
        _, out_id, _ = self.imported_pair(None, batch, out_product=self.checking, in_product=self.wallet)
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.salary, name="Salary")])
        old = self.row(out_id)
        self.assertBatchEffectsMatchPreview(batch)
        self.assertOrdinary(out_id, old, "expense", None)

    def test_sides_in_two_batches_keep_the_other_batch(self) -> None:
        batch_a, batch_b = self.new_batch(), self.new_batch(file_name="other.xlsx")
        _, out_id, in_id = self.imported_pair(batch_a, batch_b, out_product=self.wallet, in_product=self.card)
        old = self.row(in_id)
        self.assertBatchEffectsMatchPreview(batch_a)
        self.assertOrdinary(in_id, old, "income", self.salary)
        self.assertEqual((self.batch_exists(batch_b), self.row(in_id)["import_batch_id"]), (True, batch_b))
        self.assertFalse(self.exists(out_id))

    def test_plan_matches_of_deleted_rows_go_and_planned_items_stay(self) -> None:
        batch = self.new_batch()
        _, keep_out, keep_in = self.imported_pair(None, batch, out_product=self.checking, in_product=self.wallet)
        expense_id = self.imported(batch, self.wallet, "expense", 100, row=3)
        on_deleted = self.plan_match(expense_id, "2026-11-23")
        on_side = self.plan_match(keep_in, "2026-11-24")
        on_survivor = self.plan_match(keep_out, "2026-11-20")
        preview = self.import_preview(batch)
        self.assertEqual({p.id: p.status for p in preview.effects.affected_plans},
                         {on_deleted: "expired", on_side: "pending"})
        self.confirm_batch(batch, preview=preview)
        self.assertEqual(self.db.execute("SELECT planned_id, transaction_id FROM plan_matches").fetchall(),
                         [(on_survivor, keep_out)])
        self.assertEqual({r[0] for r in self.db.execute("SELECT id FROM planned")}, {on_deleted, on_side, on_survivor})
        self.reopen()  # opening checks foreign keys and invariant I2

    def test_a_row_moved_to_another_product_is_deleted_with_its_batch(self) -> None:
        batch = self.new_batch()
        moved = self.imported(batch, self.wallet, "expense", 100, row=1)
        ledger.save_movement(self.db, self.revision, movement_id=moved, product_id=self.card, kind="expense",
                             amount_minor=100, date="2026-11-21", description="Imported")
        self.assertBatchEffectsMatchPreview(batch, confirm_modified=True)
        self.assertFalse(self.exists(moved))

    def test_unrelated_empty_batches_are_not_touched(self) -> None:
        batch, empty = self.new_batch(), self.new_batch()
        self.imported(batch, self.wallet, "expense", 100, row=1)
        self.assertBatchEffectsMatchPreview(batch)
        self.assertTrue(self.batch_exists(empty))

    def test_real_effects_match_the_preview_across_balance_and_total_boundaries(self) -> None:
        batch = self.new_batch()
        self.imported(batch, self.savings, "expense", X, row=1, date="2026-11-09")  # before Savings opens
        self.imported(batch, self.savings, "income", X, row=2, date="2026-11-10")
        self.imported(batch, self.wallet, "expense", X, row=3, date="2026-11-25")  # future
        self.imported(batch, self.later, "expense", X, row=4, date="2026-11-20")  # product opening later
        self.imported(batch, self.card, "income", 700, row=5, date="2026-11-24")
        self.imported_pair(None, batch, out_product=self.savings, in_product=self.wallet, rows=(60, 61))
        self.assertBatchEffectsMatchPreview(batch)

    def test_a_large_batch_is_deleted_entirely(self) -> None:
        batch = self.new_batch(created_count=1001)
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                       " import_batch_id, source_row, import_key, created_at, updated_at)"
                       " VALUES (?, ?, '2026-11-20', 'expense', -1, 'Row', ?, ?, ?, ?, ?)",
                       (secrets.token_hex(16), self.wallet, batch, row, secrets.token_hex(32), self.OLD_TIME,
                        self.OLD_TIME)) for row in range(1, 1002)])
        self.assertBatchEffectsMatchPreview(batch)


class RefusalsAndDamage(ImportConfirmTestCase):
    def test_damaged_pairs_are_refused_without_repair(self) -> None:
        batch = self.new_batch()
        _, out_id, in_id = self.imported_pair(None, batch, out_product=self.checking, in_product=self.wallet)
        half = self.new_batch()
        _, half_out, _ = self.imported_pair(half, None, out_product=self.wallet, in_product=self.card, rows=(70, 71))
        self.db.execute("PRAGMA foreign_keys = OFF")  # test connection only, one statement each, then back on
        self.db.execute("UPDATE transactions SET amount_minor = -24000, transfer_peer_amount_minor = 24000"
                        " WHERE id = ?", (out_id,))
        self.db.execute("DELETE FROM transactions WHERE transfer_id = (SELECT transfer_id FROM transactions"
                        " WHERE id = ?) AND id <> ?", (half_out, half_out))
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertBatchConfirmRefused("profile.damaged", batch, confirm_modified=True)
        self.assertBatchConfirmRefused("profile.damaged", half)
        self.assertEqual(self.row(in_id)["kind"], "transfer")

    def test_too_large_totals_refuse_the_deletion(self) -> None:
        batch = self.new_batch(created_count=901)
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                       " import_batch_id, source_row, import_key, created_at, updated_at)"
                       " VALUES (?, ?, '2026-11-20', 'expense', ?, 'Big', ?, ?, ?, ?, ?)",
                       (secrets.token_hex(16), self.wallet, -10**13, batch, row, secrets.token_hex(32), self.OLD_TIME,
                        self.OLD_TIME)) for row in range(1, 902)])
        self.assertBatchConfirmRefused("amount.aggregate_limit", batch)


class Atomicity(ImportConfirmTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.batch_id = self.new_batch()
        _, self.survivor, self.batch_side = self.imported_pair(None, self.batch_id, out_product=self.checking,
                                                               in_product=self.wallet)
        self.plain = self.imported(self.batch_id, self.wallet, "expense", 100, row=3)
        self.matched = self.plan_match(self.plain, "2026-11-20")

    def assertFailsAndKeepsEverything(self, error_type: type[BaseException], message: str) -> BaseException:
        before = self.snapshot()
        with self.assertRaisesRegex(error_type, message) as caught:
            self.confirm_batch(self.batch_id)
        self.assertEqual(self.snapshot(), before, "a failed confirmation left changes behind")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def assertWorksAfterReopening(self, trigger: str) -> None:
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        before = self.snapshot()
        self.reopen()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        revision = self.revision
        self.assertEqual(self.confirm_batch(self.batch_id), revision + 1)
        self.assertFalse(self.batch_exists(self.batch_id))
        self.assertEqual(self.row(self.survivor)["kind"], "expense")

    def test_failure_after_the_counterpart_update_and_before_the_deletes(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_delete BEFORE DELETE ON main.transactions"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertNotIsInstance(self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure"),
                                 StorageError)
        self.assertWorksAfterReopening("fail_delete")

    def test_failure_in_the_middle_of_the_deletes(self) -> None:
        last = self.import_preview(self.batch_id).effects.movements_to_delete[-1].id
        self.db.execute(f"CREATE TEMP TRIGGER fail_last BEFORE DELETE ON main.transactions WHEN OLD.id = '{last}'"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure")
        self.assertWorksAfterReopening("fail_last")

    def test_failure_after_the_cascade_on_plan_matches(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_cascade AFTER DELETE ON main.plan_matches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure")
        self.assertEqual(self.db.execute("SELECT planned_id FROM plan_matches").fetchall(), [(self.matched,)])
        self.assertWorksAfterReopening("fail_cascade")

    def test_failure_while_deleting_the_batch_row(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_batch BEFORE DELETE ON main.import_batches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure")
        self.assertWorksAfterReopening("fail_batch")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure")
        self.assertWorksAfterReopening("fail_revision")

    def test_deferred_foreign_key_failing_at_commit(self) -> None:
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'orphan')
        error = self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed")
        self.assertNotIsInstance(error, StorageError)
        self.assertWorksAfterReopening("orphan")

    def test_a_batch_row_left_after_the_deletes_is_unsafe(self) -> None:
        # Probe of the final safety check: the trigger adds a new row to the batch while its rows are deleted, so the
        # batch cannot go. The confirmation must refuse with import.unsafe and roll everything back.
        self.db.execute("CREATE TEMP TRIGGER late_row AFTER DELETE ON main.transactions"
                        f" WHEN OLD.id = '{self.plain}' BEGIN"
                        " INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                        " import_batch_id, source_row, import_key, created_at, updated_at)"
                        " VALUES (lower(hex(randomblob(16))), OLD.product_id, OLD.date, 'expense', -1, 'late',"
                        " OLD.import_batch_id, 9999, lower(hex(randomblob(32))), OLD.created_at, OLD.updated_at); END")
        error = self.assertFailsAndKeepsEverything(StorageError, "still has movements")
        self.assertEqual(error.code, "import.unsafe")
        self.assertWorksAfterReopening("late_row")


if __name__ == "__main__":
    unittest.main()
