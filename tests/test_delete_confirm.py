"""Tests of the deletion confirmation (`pecunia.ledger.confirm_delete_movements`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_delete_confirm -v

Fixtures come from `tests/test_delete_preview.py` and `tests/test_transfers.py` (real encrypted profiles under the
instance lock). Planned items, plan matches and import batches are inserted with test-only SQL through
`storage.write`, so these fixtures do not depend on the plan and import operations. Faults are injected with TEMP
triggers that live only on the test connection.
`today` is always given explicitly: 2026-11-24, or 2026-11-25 to simulate a confirmation on the next day.
"""

from __future__ import annotations

import secrets
import unittest
from datetime import date, datetime

import sqlcipher3

from pecunia import ledger, settings
from pecunia.settings import CategoryInput
from pecunia.storage import StorageError
from tests.test_delete_preview import TODAY, X, PreviewTestCase
from tests.test_storage import install_deferred_fk_failure

NEXT_DAY = date(2026, 11, 25)


class ConfirmTestCase(PreviewTestCase):
    def confirm(self, ids, *, preview: ledger.DeletePreview | None = None, today=TODAY, **changes) -> int:
        """Confirm `ids` with the revision and day of `preview` (made now if not given), as the interface does."""
        preview = preview or self.preview(ids, today=today)
        arguments = {"expected_revision": preview.revision, "ids": ids, "as_of_date": preview.as_of_date,
                     "today": today}
        arguments.update(changes)
        expected = arguments.pop("expected_revision")
        return ledger.confirm_delete_movements(self.db, expected, **arguments)

    def assertConfirmRefused(self, code: str, ids, field: str | None = None, **changes) -> StorageError:
        """The confirmation must fail with `code` (naming `field`), change nothing and leave no transaction open."""
        before = self.snapshot()
        arguments = {"expected_revision": self.revision, "ids": ids, "as_of_date": TODAY.isoformat(),
                     "today": TODAY}
        arguments.update(changes)
        expected = arguments.pop("expected_revision")
        with self.assertRaises(StorageError) as caught:
            ledger.confirm_delete_movements(self.db, expected, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused confirmation changed data")
        self.assertFalse(self.db.in_transaction, "a refused confirmation left a transaction open")
        return caught.exception

    def exists(self, movement_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM transactions WHERE id = ?", (movement_id,)).fetchone() is not None

    # Independent oracle of the balance and total rules, written for the tests only.

    def current_balances(self, today: str = "2026-11-24") -> dict[str, int]:
        """Movement part of each product's current balance; the opening amount never changes here."""
        balances = {}
        for product_id, opening in self.db.execute("SELECT id, opening_date FROM products").fetchall():
            rows = self.db.execute("SELECT date, amount_minor FROM transactions WHERE product_id = ?",
                                   (product_id,)).fetchall()
            balances[product_id] = sum(a for d, a in rows if d <= today and (opening is None or d >= opening))
        return balances

    def totals(self) -> tuple[int, int]:
        """Global totals: non-negative income and expense sums of ordinary movements, transfers excluded."""
        income = self.db.execute("SELECT ifnull(sum(amount_minor), 0) FROM transactions WHERE kind = 'income'")
        expense = self.db.execute("SELECT ifnull(sum(-amount_minor), 0) FROM transactions WHERE kind = 'expense'")
        return income.fetchone()[0], expense.fetchone()[0]

    def assertEffectsMatchPreview(self, ids) -> None:
        """Confirm `ids` and check the real changes against the preview made just before."""
        preview = self.preview(ids)
        balances, (income, expense) = self.current_balances(), self.totals()
        revision = self.revision
        self.assertEqual(self.confirm(ids, preview=preview), revision + 1)
        after, (income_after, expense_after) = self.current_balances(), self.totals()
        expected = dict(preview.balance_deltas_minor)  # products not listed must not change
        self.assertEqual({p: after[p] - balances[p] for p in after}, {p: expected.get(p, 0) for p in after})
        self.assertEqual((income_after - income, expense_after - expense),
                         (preview.income_total_delta_minor, preview.expense_total_delta_minor))
        for movement in preview.movements_to_delete:
            self.assertFalse(self.exists(movement.id))

    def batch(self, *, movements: int = 0, product_id: str | None = None) -> tuple[str, list[str]]:
        """Test-only SQL: an import batch and `movements` imported expenses of 100 on `product_id`."""
        batch_id = secrets.token_hex(16)
        ids = [secrets.token_hex(16) for _ in range(movements)]
        statements = [("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name, created_count)"
                       " VALUES (?, ?, 'statement.csv', ?, NULL, ?)",
                       (batch_id, self.OLD_TIME, secrets.token_hex(32), max(movements, 1)))]
        for row, movement_id in enumerate(ids, start=1):
            statements.append(("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                               " import_batch_id, source_row, import_key, created_at, updated_at)"
                               " VALUES (?, ?, '2026-11-21', 'expense', -100, 'Fee', ?, ?, ?, ?, ?)",
                               (movement_id, product_id or self.wallet, batch_id, row, secrets.token_hex(32),
                                self.OLD_TIME, self.OLD_TIME)))
        self.fixture(statements)
        return batch_id, ids

    def batch_exists(self, batch_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM import_batches WHERE id = ?", (batch_id,)).fetchone() is not None


class ConfirmFreshness(ConfirmTestCase):
    def test_input_is_checked_before_anything_is_read(self) -> None:
        for ids, field in (([], "ids"), (None, "ids"), (self.expense_id, "ids"), ([self.expense_id] * 2, "ids[1]"),
                           (["ABC"], "ids[0]"), ([secrets.token_hex(16)], "ids[0]")):
            with self.subTest(ids=field):
                self.assertConfirmRefused("data.invalid", ids, field)
        for value in (True, -1, 1.0, "3", None):
            with self.subTest(revision=value):
                self.assertConfirmRefused("data.invalid", [self.expense_id], "expected_revision",
                                          expected_revision=value)
        for value in ("2026-11-31", "24/11/2026", "2026-11-24T00:00:00", TODAY, datetime(2026, 11, 24), None):
            with self.subTest(as_of_date=value):
                self.assertConfirmRefused("data.invalid", [self.expense_id], "as_of_date", as_of_date=value)
        for value in ("2026-11-24", datetime(2026, 11, 24, 9, 0), 20261124):
            with self.subTest(today=value):
                self.assertConfirmRefused("data.invalid", [self.expense_id], "today", today=value)

    def test_a_stale_revision_is_refused_and_a_second_confirmation_too(self) -> None:
        preview = self.preview([self.expense_id])
        income_id = self.movement(self.wallet, "income", 500)  # another change after the preview
        self.assertConfirmRefused("data.conflict", [self.expense_id], expected_revision=preview.revision)
        fresh = self.preview([self.expense_id])
        self.confirm([self.expense_id], preview=fresh)
        self.assertConfirmRefused("data.conflict", [income_id], expected_revision=fresh.revision)

    def test_a_preview_of_another_day_is_refused_even_with_the_same_revision(self) -> None:
        preview = self.preview([self.expense_id])  # made on 2026-11-24
        self.assertEqual(preview.revision, self.revision)
        self.assertConfirmRefused("data.conflict", [self.expense_id], expected_revision=preview.revision,
                                  as_of_date=preview.as_of_date, today=NEXT_DAY)
        self.assertConfirmRefused("data.conflict", [self.expense_id], as_of_date="2026-11-23")  # older preview
        fresh = self.preview([self.expense_id], today=NEXT_DAY)
        self.assertEqual(self.confirm([self.expense_id], preview=fresh, today=NEXT_DAY), preview.revision + 1)
        self.assertFalse(self.exists(self.expense_id))


class ConfirmOrdinaryMovements(ConfirmTestCase):
    def test_expenses_and_incomes_are_deleted_and_nothing_else_changes(self) -> None:
        income_id = self.movement(self.wallet, "income", X, date="2026-11-21")
        other_ids = [self.movement(self.card, "expense", 100 + n, date=f"2026-11-1{n}") for n in range(4)]
        keep_id = self.movement(self.card, "income", 900)
        selection = [other_ids[3], income_id, self.expense_id, other_ids[0], other_ids[2]]  # not in canonical order
        untouched = {movement_id: self.row(movement_id) for movement_id in (other_ids[1], keep_id)}
        count = self.db.execute("SELECT count(*) FROM transactions").fetchone()[0]
        self.assertEffectsMatchPreview(selection)
        self.reopen()  # reads from the encrypted file; open_profile checks schema v1, foreign keys, I1-I4
        self.assertEqual(self.db.execute("SELECT count(*) FROM transactions").fetchone()[0], count - 5)
        for movement_id, row in untouched.items():
            self.assertEqual(self.row(movement_id), row)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)


class ConfirmTransfers(ConfirmTestCase):
    def assertBecameOrdinary(self, movement_id: str, old: dict, kind: str, category_id: str | None) -> None:
        new = self.row(movement_id)
        changed = ("kind", "category_id", "category_before_transfer_id", "transfer_id", "transfer_leg",
                   "transfer_peer_leg", "transfer_peer_amount_minor", "change_count", "updated_at")
        self.assertEqual({k: v for k, v in new.items() if k not in changed},
                         {k: v for k, v in old.items() if k not in changed})  # id, product, amount, texts, origin
        self.assertEqual((new["kind"], new["category_id"], new["category_before_transfer_id"], new["transfer_id"],
                          new["transfer_leg"], new["transfer_peer_leg"], new["transfer_peer_amount_minor"]),
                         (kind, category_id, None, None, None, None, None))
        self.assertEqual(new["change_count"], old["change_count"] + 1)  # one UPDATE, by the trigger
        self.assertRegex(new["updated_at"], r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")

    def test_only_one_side_the_other_becomes_ordinary(self) -> None:
        for selected_leg in ("out", "in"):
            with self.subTest(selected=selected_leg):
                saved = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card)
                selected, survivor = ((saved.out_id, saved.in_id) if selected_leg == "out"
                                      else (saved.in_id, saved.out_id))
                old = self.row(survivor)
                self.assertEffectsMatchPreview([selected])
                self.assertBecameOrdinary(survivor, old, "income" if selected_leg == "out" else "expense", None)
                self.assertEqual(self.db.execute("SELECT count(*) FROM transactions WHERE transfer_id = ?",
                                                 (saved.transfer_id,)).fetchone()[0], 0)

    def test_both_sides_are_deleted_without_any_update(self) -> None:
        saved = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card)
        others = {r[0]: r for r in self.db.execute("SELECT * FROM transactions WHERE transfer_id IS NOT ?",
                                                   (saved.transfer_id,)).fetchall()}
        self.assertEffectsMatchPreview([saved.in_id, saved.out_id])
        self.assertEqual({r[0]: r for r in self.db.execute("SELECT * FROM transactions").fetchall()}, others)

    def test_two_pairs_and_ordinary_movements_together(self) -> None:
        first = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card)
        second = self.transfer(amount_minor=1000, from_product_id=self.checking, to_product_id=self.wallet,
                               date="2026-11-21")
        income_id = self.movement(self.card, "income", 300)
        old = self.row(first.in_id)
        self.assertEffectsMatchPreview([second.out_id, income_id, first.out_id, self.expense_id, second.in_id])
        self.assertBecameOrdinary(first.in_id, old, "income", None)
        self.reopen()
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_the_survivor_gets_back_its_own_category(self) -> None:
        expense_id, income_id, _ = self.linked_pair()  # Food on the expense (Checking), Salary on the income
        old = self.row(income_id)
        self.confirm([expense_id])
        self.assertBecameOrdinary(income_id, old, "income", self.salary)
        expense_id, income_id, _ = self.linked_pair()
        old = self.row(expense_id)
        self.confirm([income_id])
        self.assertBecameOrdinary(expense_id, old, "expense", self.food)
        expense_id, income_id, _ = self.linked_pair()
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food")])
        old = self.row(income_id)  # Salary deleted: its memory is already NULL
        self.confirm([expense_id])
        self.assertBecameOrdinary(income_id, old, "income", None)

    def test_a_survivor_from_an_import_keeps_its_origin_and_gets_a_new_updated_at(self) -> None:
        transfer_id, out_id, in_id, batch_id = self.historical_pair()  # in side imported, old timestamps
        old = self.row(in_id)
        self.confirm([out_id])
        self.assertBecameOrdinary(in_id, old, "income", self.salary)
        new = self.row(in_id)
        self.assertEqual((new["import_batch_id"], new["source_row"], new["import_key"], new["bank_category"],
                          new["created_at"]), (batch_id, 7, "ab" * 32, "Transfers", self.OLD_TIME))
        self.assertNotEqual(new["updated_at"], self.OLD_TIME)
        self.assertTrue(self.batch_exists(batch_id))
        self.assertEqual(transfer_id, old["transfer_id"])


class ConfirmPlansAndBatches(ConfirmTestCase):
    def test_matches_of_deleted_movements_go_and_planned_items_stay(self) -> None:
        saved = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card)
        on_deleted = self.plan_match(saved.out_id, "2026-11-23")
        on_survivor = self.plan_match(saved.in_id, "2026-11-24")
        on_expense = self.plan_match(self.expense_id, "2026-11-30")
        preview = self.preview([saved.out_id, self.expense_id])
        self.assertEqual({p.id: p.status for p in preview.affected_plans},
                         {on_deleted: "expired", on_expense: "pending"})
        self.confirm([saved.out_id, self.expense_id], preview=preview)
        matches = self.db.execute("SELECT planned_id, transaction_id FROM plan_matches").fetchall()
        self.assertEqual(matches, [(on_survivor, saved.in_id)])  # the survivor keeps its match
        planned = {r[0] for r in self.db.execute("SELECT id FROM planned").fetchall()}
        self.assertEqual(planned, {on_deleted, on_survivor, on_expense})  # no planned item is deleted
        self.reopen()  # opening checks foreign keys and invariant I2

    def test_both_matched_sides_deleted_leave_both_plans_unmatched(self) -> None:
        saved = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card)
        plans = {self.plan_match(saved.out_id, "2026-11-20"), self.plan_match(saved.in_id, "2026-11-25")}
        self.confirm([saved.out_id, saved.in_id])
        self.assertEqual(self.db.execute("SELECT count(*) FROM plan_matches").fetchone()[0], 0)
        self.assertEqual({r[0] for r in self.db.execute("SELECT id FROM planned").fetchall()}, plans)

    def test_only_batches_left_empty_by_the_deletion_go(self) -> None:
        kept, kept_ids = self.batch(movements=2)
        emptied, emptied_ids = self.batch(movements=1)
        untouched_empty, _ = self.batch(movements=0)  # anomalous empty batch not involved: no maintenance
        self.confirm([kept_ids[0], emptied_ids[0]])
        self.assertEqual((self.batch_exists(kept), self.batch_exists(emptied), self.batch_exists(untouched_empty)),
                         (True, False, True))
        self.confirm([kept_ids[1]])  # the last movement of the batch
        self.assertFalse(self.batch_exists(kept))

    def test_a_pair_from_two_batches(self) -> None:
        # out side alone in batch A; in side in batch B, which also holds another movement.
        batch_a, _ = self.batch()
        batch_b, b_ids = self.batch(movements=1, product_id=self.card)
        transfer_id, out_id, in_id = secrets.token_hex(16), secrets.token_hex(16), secrets.token_hex(16)
        columns = ("INSERT INTO transactions (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
                   " transfer_peer_leg, transfer_peer_amount_minor, description, import_batch_id, source_row,"
                   " import_key, created_at, updated_at) VALUES (?, ?, '2026-11-21', 'transfer', ?, ?, ?, ?, ?,"
                   " 'Move', ?, ?, ?, ?, ?)")
        self.fixture([(columns, (out_id, self.wallet, -X, transfer_id, "out", "in", X, batch_a, 1,
                                 secrets.token_hex(32), self.OLD_TIME, self.OLD_TIME)),
                      (columns, (in_id, self.card, X, transfer_id, "in", "out", -X, batch_b, 2,
                                 secrets.token_hex(32), self.OLD_TIME, self.OLD_TIME))])
        other = self.row(b_ids[0])
        self.confirm([out_id])  # batch A is left empty; batch B keeps the survivor and its other movement
        self.assertEqual((self.batch_exists(batch_a), self.batch_exists(batch_b)), (False, True))
        self.assertEqual(self.row(in_id)["import_batch_id"], batch_b)
        self.assertEqual(self.row(b_ids[0]), other)  # no change, no extra change_count


class ConfirmBalanceRules(ConfirmTestCase):
    def test_real_effects_match_the_preview_across_balance_and_total_boundaries(self) -> None:
        before = self.movement(self.savings, "expense", X, date="2026-11-09")  # before Savings opens
        on_day = self.movement(self.savings, "income", X, date="2026-11-10")
        future = self.movement(self.wallet, "expense", X, date="2026-11-25")
        later = self.movement(self.later, "expense", X, date="2026-11-20")  # product opening in the future
        yesterday = self.movement(self.card, "income", 700, date="2026-11-23")
        saved = self.transfer(amount_minor=X, from_product_id=self.savings, to_product_id=self.wallet,
                              date="2026-11-05")  # its out side is before Savings opens
        self.assertEffectsMatchPreview([before, on_day, future, later, yesterday, saved.in_id])


class ConfirmRefusesDamageAndLimits(ConfirmTestCase):
    def test_damaged_pairs_are_refused_whichever_sides_are_selected(self) -> None:
        mismatch = self.transfer(amount_minor=25000)
        one_product = self.transfer(amount_minor=25000)
        half = self.transfer(amount_minor=25000)
        self.db.execute("PRAGMA foreign_keys = OFF")  # test connection only, one statement each, then back on
        self.db.execute("UPDATE transactions SET amount_minor = 24000, transfer_peer_amount_minor = -24000"
                        " WHERE id = ?", (mismatch.in_id,))
        self.db.execute("UPDATE transactions SET product_id = ? WHERE id = ?", (self.checking, one_product.in_id))
        self.db.execute("DELETE FROM transactions WHERE id = ?", (half.in_id,))
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        for case, ids in (("amounts, one side", [mismatch.out_id]), ("amounts, both", [mismatch.out_id, mismatch.in_id]),
                          ("one product, both", [one_product.in_id, one_product.out_id]),
                          ("half, the remaining side", [half.out_id, self.expense_id])):
            with self.subTest(case=case):
                self.assertConfirmRefused("profile.damaged", ids)

    def test_too_large_totals_refuse_the_deletion(self) -> None:
        ids = [secrets.token_hex(16) for _ in range(901)]
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, created_at,"
                       " updated_at) VALUES (?, ?, '2026-11-20', 'expense', ?, 'Big', ?, ?)",
                       (movement_id, self.wallet, -10**13, self.OLD_TIME, self.OLD_TIME)) for movement_id in ids])
        self.assertConfirmRefused("amount.aggregate_limit", ids)


class ConfirmIsAtomic(ConfirmTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card)
        self.matched = self.plan_match(self.saved.out_id, "2026-11-20")
        self.batch_id, self.batch_ids = self.batch(movements=1)
        self.selection = [self.saved.out_id, self.expense_id, self.batch_ids[0]]

    def assertFailsAndKeepsEverything(self, error_type: type[BaseException], message: str) -> BaseException:
        before = self.snapshot()
        with self.assertRaisesRegex(error_type, message) as caught:
            self.confirm(self.selection)
        self.assertEqual(self.snapshot(), before, "a failed confirmation left changes behind")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def assertWorksAfterReopening(self, trigger: str) -> None:
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        before = self.snapshot()
        self.reopen()
        self.assertEqual(self.snapshot(), before)  # the file holds the state before the failed confirmation
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        revision = self.revision
        self.assertEqual(self.confirm(self.selection), revision + 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM plan_matches").fetchone()[0], 0)
        self.assertFalse(self.batch_exists(self.batch_id))

    def test_failure_after_the_survivor_update_and_before_the_deletes(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_delete BEFORE DELETE ON main.transactions"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertNotIsInstance(self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure"),
                                 StorageError)
        self.assertWorksAfterReopening("fail_delete")

    def test_failure_in_the_middle_of_several_deletes(self) -> None:
        last = self.preview(self.selection).movements_to_delete[-1].id  # deleted last, after the others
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

    def test_failure_while_deleting_an_emptied_batch(self) -> None:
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


if __name__ == "__main__":
    unittest.main()
