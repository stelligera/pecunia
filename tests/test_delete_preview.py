"""Tests of the deletion preview (`pecunia.ledger.preview_delete_movements`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_delete_preview -v

The preview only reads: every test checks that no table, revision or counter changes. The fixtures come from
`tests/test_transfers.py` (real encrypted profiles under the instance lock; products and categories through
`settings.save_settings`, movements and transfers through the ledger). Planned items, plan matches and import batches
 are inserted with test-only SQL through `storage.write`, so these fixtures do not depend on the plan and import
 operations. `today` is always given
explicitly (2026-11-24), except in the one test that checks the default.
"""

from __future__ import annotations

import hashlib
import secrets
import unittest
from datetime import date, datetime

from pecunia import ledger, settings
from pecunia.settings import CategoryInput, ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_transfers import TIMESTAMP_PATTERN, UpdateTestCase  # noqa: F401 (shared fixtures only)

TODAY = date(2026, 11, 24)
X = 25000  # the amount of the reference examples, in minor units


class PreviewTestCase(UpdateTestCase):
    """Adds Savings (opening balance on 2026-11-10) and Later (opening balance on 2026-12-01) to the products."""

    def setUp(self) -> None:
        super().setUp()
        settings.save_settings(self.db, self.revision, product_layout=ProductLayout(
            groups=[], ungrouped_position=0, ungrouped_products=[
                ProductInput(id=self.checking, name="Checking", type="checking", opening_date="2026-01-01",
                             opening_balance_minor=100_000),
                ProductInput(id=self.wallet, name="Wallet", type="wallet"),
                ProductInput(id=self.card, name="Card", type="prepaid_card"),
                ProductInput(name="Savings", type="checking", opening_date="2026-11-10", opening_balance_minor=0),
                ProductInput(name="Later", type="cash", opening_date="2026-12-01", opening_balance_minor=5000),
            ]))
        self.savings, self.later = self.id_of("products", "Savings"), self.id_of("products", "Later")

    def preview(self, ids, today=TODAY) -> ledger.DeletePreview:
        """Run the preview and check that it changed nothing and left no transaction open."""
        before = self.snapshot()
        result = ledger.preview_delete_movements(self.db, ids, today=today)
        self.assertEqual(self.snapshot(), before, "the preview changed data")
        self.assertFalse(self.db.in_transaction, "the preview left a transaction open")
        return result

    def assertPreviewRefused(self, code: str, ids, field: str | None = None, today=TODAY) -> StorageError:
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            ledger.preview_delete_movements(self.db, ids, today=today)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused preview changed data")
        self.assertFalse(self.db.in_transaction, "a refused preview left a transaction open")
        return caught.exception

    def plan_match(self, movement_id: str, plan_date: str) -> str:
        """Test-only SQL: a planned item with the movement's product and sign, dated `plan_date`, matched to it."""
        product_id, amount = self.db.execute("SELECT product_id, amount_minor FROM transactions WHERE id = ?",
                                             (movement_id,)).fetchone()
        planned_id = secrets.token_hex(16)
        self.fixture([
            ("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at, updated_at)"
             " VALUES (?, ?, ?, ?, ?, 'Plan', '2026-11-01T10:00:00Z', '2026-11-01T10:00:00Z')",
             (planned_id, product_id, plan_date, "expense" if amount < 0 else "income", amount)),
            ("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
             " VALUES (?, ?, ?, '2026-11-21T10:00:00Z')", (planned_id, movement_id, product_id)),
        ])
        return planned_id

    @staticmethod
    def deltas(result: ledger.DeletePreview) -> dict[str, int]:
        return dict(result.balance_deltas_minor)


class PreviewIsReadOnly(PreviewTestCase):
    def test_only_select_statements_inside_one_read_transaction(self) -> None:
        saved = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card)
        statements: list[str] = []
        recorder = RecordingConnection(self.db, statements)
        result = ledger.preview_delete_movements(recorder, [saved.out_id, self.expense_id], today=TODAY)
        verbs = [sql.split()[0].upper() for sql in statements]
        self.assertEqual((verbs[0], verbs[-1]), ("BEGIN", "ROLLBACK"))  # one snapshot for every read
        self.assertEqual(set(verbs[1:-1]), {"SELECT"}, "the preview ran a statement that is not a SELECT")
        self.assertEqual(result.revision, self.revision)
        self.assertFalse(self.db.in_transaction)

    def test_the_encrypted_file_is_unchanged(self) -> None:
        saved = self.transfer(amount_minor=X)
        self.match_to_a_plan(saved.in_id)
        path = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.db.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.db = self.open()
        self.preview([saved.out_id, saved.in_id, self.expense_id])
        self.preview([saved.out_id])
        self.db.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.db = self.open()

    def test_result_is_deterministic_and_states_its_date(self) -> None:
        income_id = self.movement(self.wallet, "income", 700, date="2026-11-21", description="Gift")
        saved = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card,
                              date="2026-11-19")
        first = self.preview([income_id, saved.in_id, self.expense_id])
        second = self.preview([self.expense_id, income_id, saved.in_id])
        self.assertEqual(first, second)  # selection order does not matter
        self.assertEqual(first.as_of_date, "2026-11-24")
        self.assertEqual([m.id for m in first.movements_to_delete],
                         [saved.in_id, self.expense_id, income_id])  # by date, then id
        self.assertEqual([m.date for m in first.movements_to_delete], ["2026-11-19", "2026-11-20", "2026-11-21"])
        self.assertEqual(self.preview([income_id], today=None).as_of_date, date.today().isoformat())

    def test_today_must_be_a_calendar_date(self) -> None:
        for value in ("2026-11-24", datetime(2026, 11, 24, 10, 0), 20261124, True):
            with self.subTest(value=value):
                self.assertPreviewRefused("data.invalid", [self.expense_id], "today", today=value)


class PreviewOrdinaryMovements(PreviewTestCase):
    def test_deleting_an_expense_and_an_income(self) -> None:
        expense_id = self.movement(self.wallet, "expense", X, date="2026-11-20", description="Shop")
        income_id = self.movement(self.wallet, "income", X, date="2026-11-21", description="Pay")
        result = self.preview([expense_id])
        self.assertEqual(result.movements_to_delete, (ledger.MovementToDelete(
            id=expense_id, product_id=self.wallet, kind="expense", amount_minor=-X, date="2026-11-20",
            description="Shop", transfer_id=None),))
        self.assertEqual((self.deltas(result), result.income_total_delta_minor, result.expense_total_delta_minor),
                         ({self.wallet: X}, 0, -X))
        self.assertEqual((result.surviving_counterparts, result.affected_plans), ((), ()))
        result = self.preview([income_id])
        self.assertEqual((self.deltas(result), result.income_total_delta_minor, result.expense_total_delta_minor),
                         ({self.wallet: -X}, -X, 0))
        result = self.preview([expense_id, income_id])
        self.assertEqual((self.deltas(result), result.income_total_delta_minor, result.expense_total_delta_minor),
                         ({self.wallet: 0}, -X, -X))
        self.assertEqual(result.revision, self.revision)


class PreviewTransfers(PreviewTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card,
                                   date="2026-11-20", description="To the card")

    def test_only_the_out_side(self) -> None:
        result = self.preview([self.saved.out_id])
        self.assertEqual((self.deltas(result), result.income_total_delta_minor, result.expense_total_delta_minor),
                         ({self.wallet: X}, X, 0))  # the "in" side stays and becomes an income
        self.assertEqual(result.surviving_counterparts, (ledger.SurvivingCounterpart(
            id=self.saved.in_id, product_id=self.card, amount_minor=X, date="2026-11-20", becomes="income",
            category_id=None),))  # a created transfer remembers no category
        self.assertEqual(result.movements_to_delete[0].transfer_id, self.saved.transfer_id)

    def test_only_the_in_side(self) -> None:
        result = self.preview([self.saved.in_id])
        self.assertEqual((self.deltas(result), result.income_total_delta_minor, result.expense_total_delta_minor),
                         ({self.card: -X}, 0, X))  # the "out" side stays and becomes an expense
        self.assertEqual([(c.id, c.becomes, c.amount_minor) for c in result.surviving_counterparts],
                         [(self.saved.out_id, "expense", -X)])

    def test_both_sides(self) -> None:
        result = self.preview([self.saved.in_id, self.saved.out_id])
        self.assertEqual((self.deltas(result), result.income_total_delta_minor, result.expense_total_delta_minor),
                         ({self.wallet: X, self.card: -X}, 0, 0))
        self.assertEqual(result.surviving_counterparts, ())
        self.assertEqual({m.kind for m in result.movements_to_delete}, {"transfer"})

    def test_a_linked_pair_restores_the_category_of_the_surviving_row(self) -> None:
        expense_id, income_id, linked = self.linked_pair()  # Food on the expense (Checking), Salary on the income
        result = self.preview([expense_id])
        self.assertEqual([(c.id, c.category_id, c.becomes, c.date) for c in result.surviving_counterparts],
                         [(income_id, self.salary, "income", "2026-11-22")])
        result = self.preview([income_id])
        self.assertEqual([(c.id, c.category_id, c.becomes) for c in result.surviving_counterparts],
                         [(expense_id, self.food, "expense")])
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food")])
        result = self.preview([expense_id])  # Salary deleted: the memory is NULL, the income goes "To classify"
        self.assertEqual([(c.id, c.category_id) for c in result.surviving_counterparts], [(income_id, None)])
        self.assertEqual(linked.transfer_id, result.movements_to_delete[0].transfer_id)

    def test_several_transfers_and_ordinary_movements_together(self) -> None:
        second = self.transfer(amount_minor=1000, from_product_id=self.checking, to_product_id=self.wallet,
                               date="2026-11-21")
        result = self.preview([second.in_id, self.saved.out_id, self.expense_id, second.out_id])
        # saved: only "out" (Wallet +X, its "in" on Card survives as income +X); second: both sides (Checking +1000,
        # Wallet -1000, no total change); the ordinary expense of 1250 on Checking: +1250, expenses -1250.
        self.assertEqual(self.deltas(result), {self.wallet: X - 1000, self.checking: 1000 + 1250})
        self.assertEqual((result.income_total_delta_minor, result.expense_total_delta_minor), (X, -1250))
        self.assertEqual([c.id for c in result.surviving_counterparts], [self.saved.in_id])
        self.assertEqual(len(result.movements_to_delete), 4)

    def test_a_damaged_pair_refuses_the_whole_preview(self) -> None:
        other = self.transfer(amount_minor=500)  # prepare before corrupting the database
        # Built on the test connection alone, with foreign keys off for one statement (as in tests/test_transfers.py).
        self.db.execute("PRAGMA foreign_keys = OFF")
        self.db.execute("UPDATE transactions SET amount_minor = 24000, transfer_peer_amount_minor = -24000"
                        " WHERE id = ?", (self.saved.in_id,))
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertPreviewRefused("profile.damaged", [self.expense_id, self.saved.out_id])
        self.db.execute("PRAGMA foreign_keys = OFF")
        self.db.execute("DELETE FROM transactions WHERE id = ?", (other.in_id,))
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assertPreviewRefused("profile.damaged", [other.out_id])


class PreviewPlansAndImports(PreviewTestCase):
    def test_matched_movements_free_their_plans_as_pending_or_expired(self) -> None:
        saved = self.transfer(amount_minor=X, from_product_id=self.wallet, to_product_id=self.card)
        expired = self.plan_match(saved.out_id, "2026-11-23")
        pending = self.plan_match(saved.in_id, "2026-11-24")
        result = self.preview([saved.in_id, saved.out_id])
        self.assertEqual({p.id: (p.movement_id, p.date, p.status) for p in result.affected_plans},
                         {expired: (saved.out_id, "2026-11-23", "expired"),
                          pending: (saved.in_id, "2026-11-24", "pending")})
        self.assertEqual([p.id for p in result.affected_plans], [expired, pending])  # by date, then id
        # A match on the surviving side is not affected: that side stays on its product with its sign.
        result = self.preview([saved.out_id])
        self.assertEqual([p.id for p in result.affected_plans], [expired])
        self.assertEqual(self.preview([saved.out_id], today=date(2026, 11, 23)).affected_plans[0].status, "pending")

    def test_imported_movements_are_previewed_without_touching_their_origin(self) -> None:
        transfer_id, out_id, in_id, batch_id = self.historical_pair()  # "in" side from an import batch
        imported_id = secrets.token_hex(16)
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                       " bank_category, import_batch_id, source_row, import_key, created_at, updated_at)"
                       " VALUES (?, ?, '2026-11-21', 'expense', -300, 'Card fee', 'Fees', ?, 8, ?, ?, ?)",
                       (imported_id, self.wallet, batch_id, "ef" * 32, self.OLD_TIME, self.OLD_TIME))])
        result = self.preview([in_id, imported_id])  # snapshot check in preview(): batches and rows unchanged
        self.assertEqual([c.id for c in result.surviving_counterparts], [out_id])
        self.assertEqual((result.income_total_delta_minor, result.expense_total_delta_minor), (0, 4500 - 300))
        self.assertEqual(self.deltas(result), {self.wallet: -4500 + 300})
        self.assertEqual(transfer_id, [m.transfer_id for m in result.movements_to_delete if m.id == in_id][0])


class PreviewBalanceRules(PreviewTestCase):
    """The balance and total rules with today = 2026-11-24."""

    def test_opening_date_is_the_first_counted_day_and_future_days_do_not_count(self) -> None:
        before = self.movement(self.savings, "expense", X, date="2026-11-09")
        on_day = self.movement(self.savings, "expense", X, date="2026-11-10")
        future = self.movement(self.savings, "expense", X, date="2026-11-25")
        for movement_id, balance_delta in ((before, 0), (on_day, X), (future, 0)):
            with self.subTest(movement=movement_id):
                result = self.preview([movement_id])
                self.assertEqual(self.deltas(result), {self.savings: balance_delta})  # balances
                self.assertEqual(result.expense_total_delta_minor, -X)  # totals: no date filter
        result = self.preview([before, on_day, future])
        self.assertEqual((self.deltas(result), result.expense_total_delta_minor), ({self.savings: X}, -3 * X))

    def test_a_product_without_opening_balance_counts_every_past_day(self) -> None:
        past = self.movement(self.wallet, "income", X, date="2026-11-09")
        today_ = self.movement(self.wallet, "income", X, date="2026-11-24")
        future = self.movement(self.wallet, "income", X, date="2026-11-25")
        self.assertEqual(self.deltas(self.preview([past])), {self.wallet: -X})
        self.assertEqual(self.deltas(self.preview([today_])), {self.wallet: -X})  # today counts
        result = self.preview([future])
        self.assertEqual((self.deltas(result), result.income_total_delta_minor), ({self.wallet: 0}, -X))

    def test_a_future_opening_means_no_change_today(self) -> None:
        early = self.movement(self.later, "expense", X, date="2026-11-20")
        late = self.movement(self.later, "expense", X, date="2026-12-05")
        result = self.preview([early, late])
        self.assertEqual((self.deltas(result), result.expense_total_delta_minor), ({self.later: 0}, -2 * X))

    def test_each_side_of_a_transfer_follows_its_own_product(self) -> None:
        # Savings opens on 2026-11-10: its "out" side of 2026-11-05 is outside its interval; Wallet counts it.
        saved = self.transfer(amount_minor=X, from_product_id=self.savings, to_product_id=self.wallet,
                              date="2026-11-05")
        result = self.preview([saved.out_id, saved.in_id])
        self.assertEqual(self.deltas(result), {self.savings: 0, self.wallet: -X})  # the visible sum is not zero
        self.assertEqual((result.income_total_delta_minor, result.expense_total_delta_minor), (0, 0))
        result = self.preview([saved.in_id])  # the Savings side survives as an expense: the totals count it anyway
        self.assertEqual((self.deltas(result), result.expense_total_delta_minor), ({self.wallet: -X}, X))


class PreviewRefusals(PreviewTestCase):
    def test_the_selection_must_be_a_list_of_known_distinct_ids(self) -> None:
        cases = [(None, "ids"), (self.expense_id, "ids"), (7, "ids"), ({self.expense_id}, "ids"), ([], "ids"),
                 ([None], "ids[0]"), (["ABC"], "ids[0]"), ([self.expense_id, self.expense_id.upper()], "ids[1]"),
                 ([self.expense_id, self.expense_id], "ids[1]"), ([self.expense_id, secrets.token_hex(16)], "ids[1]")]
        for ids, field in cases:
            with self.subTest(ids=ids if not isinstance(ids, list) else len(ids), field=field):
                self.assertPreviewRefused("data.invalid", ids, field)
        self.assertEqual(len(self.preview((self.expense_id,)).movements_to_delete), 1)  # a tuple is a list too

    def test_aggregates_beyond_the_safe_integer_are_refused_not_truncated(self) -> None:
        # 900 expenses of 10^13 = 9.0 * 10^15, below 2^53 - 1; one more crosses it. Inserted by test-only SQL in one
        # transaction: 901 separate saves would only make the test slow.
        ids = [secrets.token_hex(16) for _ in range(901)]
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, created_at,"
                       " updated_at) VALUES (?, ?, '2026-11-20', 'expense', ?, 'Big', ?, ?)",
                       (movement_id, self.wallet, -10**13, self.OLD_TIME, self.OLD_TIME)) for movement_id in ids])
        result = self.preview(ids[:900])
        self.assertEqual((self.deltas(result), result.expense_total_delta_minor),
                         ({self.wallet: 900 * 10**13}, -900 * 10**13))
        self.assertPreviewRefused("amount.aggregate_limit", ids)


class RecordingConnection:
    """Test double, passed explicitly: forwards every call to the real connection and records each SQL text."""

    def __init__(self, connection, statements: list[str]) -> None:
        self._connection = connection
        self._statements = statements

    def execute(self, sql: str, *parameters):
        self._statements.append(sql.strip())
        return self._connection.execute(sql, *parameters)

    def __getattr__(self, name: str):
        return getattr(self._connection, name)


if __name__ == "__main__":
    unittest.main()
