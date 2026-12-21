"""Tests of the real balances and global totals (`pecunia.ledger.read_balances`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_balances -v

Every test uses real encrypted SQLCipher profiles under the instance lock (fixtures of `tests/test_transfers.py` and
the deletion tests). Most scenarios use a fresh profile with only the products they need, created with
`settings.save_settings`; movements and transfers come from the ledger operations. Import batches, planned items,
matches and the large-amount rows have no engine shortcut: they are inserted with test-only SQL through
`storage.write`, inside the schema rules (each amount within 10^13). Every expected number is written by hand from
the balance and total rules of `read_balances`, never computed with the code under test. The reference day R is always
explicit.
"""

from __future__ import annotations

import hashlib
import secrets
import unittest
from datetime import date
from unittest import mock

import sqlcipher3

from pecunia import ledger, plans, profiles, settings, storage
from pecunia.settings import ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_delete_preview import TODAY
from tests.test_import_commit import RecordingAllStatements
from tests.test_import_delete_confirm import ImportConfirmTestCase
from tests.test_transfers import TABLES

R = "2026-11-25"  # the reference day of most scenarios
LIMIT = 2**53 - 1  # the aggregate limit: 9007199254740991
ROW_MAX = 10**13  # the largest single amount (schema CHECK)
OLD_TIME = "2026-11-21T09:00:00Z"


def state(connection) -> tuple:
    """Every table of the profile, the revision and the change counter of the connection."""
    tables = tuple(connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() for table in TABLES)
    return tables, storage.read_revision(connection), connection.total_changes


class BalancesTestCase(ImportConfirmTestCase):
    """The deletion fixtures (Checking with opening 2026-01-01 / 100000, Wallet, Card, Savings with opening
    2026-11-10 / 0, Later with opening 2026-12-01 / 5000, the expense "Groceries" -1250 on Checking on 2026-11-20)
    plus helpers to make a fresh profile with chosen products."""

    profile_count = 0

    def read(self, connection=None, **arguments) -> ledger.BalancesSnapshot:
        """Read; nothing may change, no transaction may stay open, and the result has the current revision."""
        connection = connection or self.db
        arguments.setdefault("as_of_date", R)
        before = state(connection)
        result = ledger.read_balances(connection, **arguments)
        self.assertEqual(state(connection), before, "the reader changed data, the revision or a counter")
        self.assertFalse(connection.in_transaction, "the reader left a transaction open")
        self.assertIsInstance(result, ledger.BalancesSnapshot)
        self.assertEqual(result.revision, before[1])
        return result

    def assertReadRefused(self, code: str, field: str | None = None, connection=None, **arguments) -> StorageError:
        connection = connection or self.db
        arguments.setdefault("as_of_date", R)
        before = state(connection)
        with self.assertRaises(StorageError) as caught:
            ledger.read_balances(connection, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(state(connection), before, "a refused read changed something")
        self.assertFalse(connection.in_transaction, "a refused read left a transaction open")
        return caught.exception

    @staticmethod
    def by_product(result: ledger.BalancesSnapshot) -> dict[str, int]:
        return {item.product_id: item.balance_minor for item in result.product_balances}

    def new_profile(self, products: list[ProductInput], currency: str = "EUR"):
        """A fresh encrypted profile with exactly `products`; returns its open connection and the ids by name."""
        BalancesTestCase.profile_count += 1
        profile = profiles.create_profile(self.lock, f"Balance profile {BalancesTestCase.profile_count}", self.password, currency)
        connection = profiles.open_profile(self.lock, profile.id, self.password)
        self.addCleanup(connection.close)
        if products:
            settings.save_settings(connection, storage.read_revision(connection), product_layout=ProductLayout(
                groups=[], ungrouped_position=0, ungrouped_products=products))
        ids = dict(connection.execute("SELECT name, id FROM products").fetchall())
        return connection, ids

    @staticmethod
    def add(connection, product_id: str, kind: str, amount: int, day: str) -> str:
        """An ordinary movement through the ledger; `amount` is positive, `kind` gives the sign."""
        return ledger.save_movement(connection, storage.read_revision(connection), product_id=product_id, kind=kind,
                                    amount_minor=amount, date=day, description="Balance test").id

    @staticmethod
    def bulk(connection, product_id: str, signed_amounts: list[int], day: str) -> None:
        """Test-only SQL: many Income/Expense rows in one transaction (each amount within the schema limit)."""
        def run(db) -> None:
            for amount in signed_amounts:
                db.execute("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, created_at,"
                           " updated_at) VALUES (?, ?, ?, ?, ?, 'Bulk', ?, ?)",
                           (secrets.token_hex(16), product_id, day, "income" if amount > 0 else "expense", amount,
                            OLD_TIME, OLD_TIME))

        storage.write(connection, storage.read_revision(connection), run)


class ReferenceExample(BalancesTestCase):
    def test_the_owner_example(self) -> None:
        # P with opening 2026-11-01 / 100000; R = 2026-11-25.
        db, ids = self.new_profile([ProductInput(name="P", type="checking", opening_date="2026-11-01",
                                                 opening_balance_minor=100_000)])
        p = ids["P"]
        self.add(db, p, "income", 50_000, "2026-10-20")
        self.add(db, p, "expense", 10_000, "2026-11-01")
        self.add(db, p, "income", 30_000, "2026-11-15")
        self.add(db, p, "expense", 20_000, "2026-12-10")
        result = self.read(db)
        self.assertEqual((self.by_product(result), result.global_balance_minor), ({p: 120_000}, 120_000))
        self.assertEqual((result.income_total_minor, result.expense_total_minor), (80_000, 30_000))
        self.assertEqual((result.currency_code, result.as_of_date, result.period_start, result.period_end),
                         ("EUR", R, None, None))
        period = self.read(db, period_start="2026-11-01", period_end="2026-11-25")
        self.assertEqual((period.income_total_minor, period.expense_total_minor), (30_000, 10_000))
        self.assertEqual((period.period_start, period.period_end), ("2026-11-01", "2026-11-25"))
        self.assertEqual(period.global_balance_minor, 120_000)  # the period changes only the totals
        # Without the opening balance (both fields NULL) every movement up to R counts; the totals do not change.
        settings.save_settings(db, storage.read_revision(db), product_layout=ProductLayout(
            groups=[], ungrouped_position=0, ungrouped_products=[ProductInput(id=p, name="P", type="checking")]))
        without = self.read(db)
        self.assertEqual((without.global_balance_minor, without.income_total_minor, without.expense_total_minor),
                         (70_000, 80_000, 30_000))


class ProductBalances(BalancesTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, self.ids = self.new_profile([
            ProductInput(name="NoOpening", type="wallet"),
            ProductInput(name="Positive", type="checking", opening_date="2026-11-10", opening_balance_minor=1000),
            ProductInput(name="Negative", type="checking", opening_date="2026-11-10", opening_balance_minor=-2500),
            ProductInput(name="Zero", type="cash", opening_date="2026-11-10", opening_balance_minor=0),
            ProductInput(name="Future", type="prepaid_card", opening_date="2026-11-26", opening_balance_minor=7000),
            ProductInput(name="AtR", type="cash", opening_date=R, opening_balance_minor=300),
        ], currency="CHF")

    def balances(self, **arguments) -> dict[str, int]:
        result = self.read(self.p, **arguments)
        return {name: self.by_product(result)[product_id] for name, product_id in self.ids.items()}

    def test_an_empty_profile_has_nothing_and_zero_everywhere(self) -> None:
        db, _ = self.new_profile([], currency="GBP")
        result = self.read(db)
        self.assertEqual(result, ledger.BalancesSnapshot(revision=0, currency_code="GBP", as_of_date=R,
                                                         product_balances=(), global_balance_minor=0,
                                                         period_start=None, period_end=None, income_total_minor=0,
                                                         expense_total_minor=0))

    def test_every_product_once_with_its_applicable_opening_and_a_stable_order(self) -> None:
        result = self.read(self.p)
        self.assertEqual(self.balances(), {"NoOpening": 0, "Positive": 1000, "Negative": -2500, "Zero": 0,
                                           "Future": 0, "AtR": 300})
        self.assertEqual(result.global_balance_minor, -1200)  # 1000 - 2500 + 300
        self.assertEqual(result.currency_code, "CHF")  # the profile currency, not a default
        product_ids = [item.product_id for item in result.product_balances]
        self.assertEqual(product_ids, sorted(self.ids.values()))  # each product once, ordered by product id

    def test_day_d_and_day_r_are_included_the_days_outside_are_not(self) -> None:
        for day, amount in (("2026-11-09", 1), ("2026-11-10", 10), ("2026-11-11", 100), (R, 1000),
                            ("2026-11-26", 10_000)):
            self.add(self.p, self.ids["Positive"], "income", amount, day)
        # 1000 (opening) + 10 (day D) + 100 + 1000 (day R); not 1 (before D) nor 10000 (after R).
        self.assertEqual(self.balances()["Positive"], 2110)
        self.assertEqual(self.balances(as_of_date="2026-11-26")["Positive"], 12_110)
        self.assertEqual(self.balances(as_of_date="2026-11-10")["Positive"], 1010)  # R = D: the opening day counts
        self.assertEqual(self.balances(as_of_date="2026-11-09")["Positive"], 0)  # R before D: nothing yet

    def test_without_opening_every_movement_up_to_r_counts(self) -> None:
        for day, amount in (("1900-01-01", 1), (R, 2), ("2026-11-26", 4)):
            self.add(self.p, self.ids["NoOpening"], "expense", amount, day)
        self.assertEqual(self.balances()["NoOpening"], -3)  # no lower bound; the day after R is out

    def test_a_future_opening_counts_neither_itself_nor_any_movement(self) -> None:
        self.add(self.p, self.ids["Future"], "income", 5, "2026-11-20")  # before D: never in the balance
        self.add(self.p, self.ids["Future"], "income", 50, "2026-11-26")  # on D, after R
        self.assertEqual(self.balances()["Future"], 0)
        self.assertEqual(self.balances(as_of_date="2026-11-26")["Future"], 7050)

    def test_an_opening_on_r_counts_and_a_zero_opening_is_still_a_lower_bound(self) -> None:
        self.add(self.p, self.ids["AtR"], "expense", 20, R)
        self.add(self.p, self.ids["Zero"], "income", 7, "2026-11-09")  # before the zero opening: out
        self.add(self.p, self.ids["Zero"], "expense", 3, "2026-11-10")
        balances = self.balances()
        self.assertEqual((balances["AtR"], balances["Zero"]), (280, -3))  # negative balances stay negative
        self.assertEqual(self.balances(as_of_date="2026-11-24")["AtR"], 0)

    def test_signs_small_amounts_and_the_algebraic_sum(self) -> None:
        self.add(self.p, self.ids["NoOpening"], "income", 1, "2026-11-01")  # one cent
        self.add(self.p, self.ids["NoOpening"], "expense", 1, "2026-11-02")  # cancels it
        self.add(self.p, self.ids["NoOpening"], "expense", 99, "2026-11-03")
        self.add(self.p, self.ids["Negative"], "income", 2501, "2026-11-12")
        balances, result = self.balances(), self.read(self.p)
        self.assertEqual((balances["NoOpening"], balances["Negative"]), (-99, 1))
        self.assertEqual(result.global_balance_minor, -99 + 1000 + 1 + 300)  # 1202
        self.assertTrue(all(type(item.balance_minor) is int for item in result.product_balances))
        self.assertIs(type(result.global_balance_minor), int)


class GlobalTotals(BalancesTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([
            ProductInput(name="A", type="checking", opening_date="2026-11-10", opening_balance_minor=900_000),
            ProductInput(name="B", type="wallet"),
        ])
        self.a, self.b = ids["A"], ids["B"]
        self.add(self.p, self.a, "income", 1, "2026-11-01")  # before A's opening: counts in the totals
        self.add(self.p, self.a, "expense", 20, "2026-11-10")
        self.add(self.p, self.b, "income", 300, R)
        self.add(self.p, self.b, "expense", 4000, "2026-11-26")  # after R: counts without a period
        self.add(self.p, self.b, "income", 50_000, "2027-01-15")
        ledger.save_transfer(self.p, storage.read_revision(self.p), from_product_id=self.a, to_product_id=self.b,
                             amount_minor=600_000, date="2026-11-20", description="Move")  # never in the totals

    def totals(self, **period) -> tuple[int, int]:
        result = self.read(self.p, **period)
        return result.income_total_minor, result.expense_total_minor

    def test_without_a_period_every_ordinary_movement_counts_also_future_ones(self) -> None:
        # Income 1 + 300 + 50000; expense 20 + 4000. Not the opening 900000, not the transfer 600000.
        self.assertEqual(self.totals(), (50_301, 4020))
        self.assertEqual(self.totals(), self.totals(as_of_date="1999-01-01"))  # R does not limit the totals

    def test_a_closed_period_includes_both_ends_only(self) -> None:
        self.assertEqual(self.totals(period_start="2026-11-01", period_end="2026-11-26"), (301, 4020))
        self.assertEqual(self.totals(period_start="2026-11-02", period_end="2026-11-25"), (300, 20))
        self.assertEqual(self.totals(period_start=R, period_end=R), (300, 0))  # a one-day period
        self.assertEqual(self.totals(period_start="2026-11-27", period_end="2026-12-31"), (0, 0))  # no rows: zero
        self.assertEqual(self.totals(period_start="2027-01-01", period_end="2027-12-31"), (50_000, 0))  # after R
        self.assertEqual(self.totals(period_start="2026-11-01", period_end="2026-11-01"), (1, 0))  # before A's D

    def test_an_unlinked_transfer_joins_the_totals_and_the_balances_stay(self) -> None:
        before = self.read(self.p)
        (transfer_id,) = self.p.execute("SELECT DISTINCT transfer_id FROM transactions WHERE kind = 'transfer'"
                                        ).fetchone()
        ledger.unlink_transfer(self.p, storage.read_revision(self.p), transfer_id=transfer_id)
        after = self.read(self.p)
        self.assertEqual((after.income_total_minor, after.expense_total_minor), (50_301 + 600_000, 4020 + 600_000))
        self.assertEqual(self.by_product(after), self.by_product(before))


class Transfers(BalancesTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([
            ProductInput(name="A", type="checking"), ProductInput(name="B", type="wallet"),
            ProductInput(name="C", type="cash", opening_date="2026-11-26", opening_balance_minor=0),
        ])
        self.a, self.b, self.c = ids["A"], ids["B"], ids["C"]

    def transfer(self, to_product: str, day: str = R) -> ledger.SavedTransfer:
        return ledger.save_transfer(self.p, storage.read_revision(self.p), from_product_id=self.a,
                                    to_product_id=to_product, amount_minor=50_000, date=day, description="Move")

    def test_same_day_sides_cancel_in_the_global_balance(self) -> None:
        self.transfer(self.b)
        result = self.read(self.p)
        self.assertEqual(self.by_product(result), {self.a: -50_000, self.b: 50_000, self.c: 0})
        self.assertEqual((result.global_balance_minor, result.income_total_minor, result.expense_total_minor),
                         (0, 0, 0))

    def test_sides_on_different_days_count_each_on_its_own_day(self) -> None:
        # out on 2026-11-25, in on 2026-11-27.
        saved = self.transfer(self.b)
        ledger.update_transfer(self.p, storage.read_revision(self.p), transfer_id=saved.transfer_id,
                               out_date="2026-11-25", in_date="2026-11-27")
        expected = {"2026-11-24": (0, 0, 0), "2026-11-25": (-50_000, 0, -50_000), "2026-11-26": (-50_000, 0, -50_000),
                    "2026-11-27": (-50_000, 50_000, 0)}
        for day, (a, b, total) in expected.items():
            with self.subTest(as_of_date=day):
                result = self.read(self.p, as_of_date=day)
                self.assertEqual((self.by_product(result)[self.a], self.by_product(result)[self.b],
                                  result.global_balance_minor), (a, b, total))
                self.assertEqual((result.income_total_minor, result.expense_total_minor), (0, 0))

    def test_an_opening_can_exclude_one_side(self) -> None:
        self.transfer(self.c, day=R)  # C opens on 2026-11-26: the in side on 2026-11-25 is before D
        for day in (R, "2026-11-26", "2026-12-31"):
            with self.subTest(as_of_date=day):
                result = self.read(self.p, as_of_date=day)
                self.assertEqual(self.by_product(result), {self.a: -50_000, self.b: 0, self.c: 0})
                self.assertEqual(result.global_balance_minor, -50_000)


class PlansAndImports(BalancesTestCase):
    def test_planned_items_never_count_and_a_matched_movement_counts_once(self) -> None:
        before = self.read(as_of_date="2026-11-24")
        spent = self.movement(self.wallet, "expense", 300, date="2026-11-20", description="Matched")
        self.plan_match(spent, "2026-11-20")  # a matched planned item
        earned = self.movement(self.wallet, "income", 200, date="2026-11-21", description="Matched too")
        self.plan_match(earned, "2026-11-21")  # two matches on one product: a join on them would repeat rows
        self.fixture([("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at,"
                       " updated_at) VALUES (?, ?, ?, ?, ?, 'Plan', ?, ?)",
                       (secrets.token_hex(16), self.wallet, day, kind, amount, OLD_TIME, OLD_TIME))
                      for day, kind, amount in (("2026-11-01", "expense", -700), ("2026-11-30", "income", 9000))])
        plans.save_planned_transfer(self.db, self.revision, from_product_id=self.card, to_product_id=self.wallet,
                                    amount_minor=8000, out_date="2026-11-02", in_date="2026-11-03",
                                    out_description="Planned", in_description="Planned")
        after = self.read(as_of_date="2026-11-24")
        changed = {p: v - self.by_product(before)[p] for p, v in self.by_product(after).items()}
        self.assertEqual(changed, {p: (-100 if p == self.wallet else 0) for p in changed})  # once, not 0 or 2 times
        self.assertEqual((after.income_total_minor - before.income_total_minor,
                          after.expense_total_minor - before.expense_total_minor), (200, 300))

    def test_an_imported_movement_follows_the_same_rules_without_deduplication(self) -> None:
        before = self.read(as_of_date="2026-11-24")
        batch_id = self.new_batch()
        self.imported(batch_id, self.savings, "expense", 40, date="2026-11-09", row=1)  # before Savings' D
        self.imported(batch_id, self.savings, "expense", 40, date="2026-11-12", row=2)
        self.movement(self.savings, "expense", 40, date="2026-11-12", description="Imported")  # same values, manual
        after = self.read(as_of_date="2026-11-24")
        self.assertEqual(self.by_product(after)[self.savings] - self.by_product(before)[self.savings], -80)
        self.assertEqual(after.expense_total_minor - before.expense_total_minor, 120)  # totals: all three rows


class Inputs(BalancesTestCase):
    def test_the_reference_day_must_be_a_valid_day(self) -> None:
        for value in (None, 20261125, True, date(2026, 11, 25), "2026-11-5", "2026-02-30", "1899-12-31",
                      "2200-01-01", "2026-11-25T00:00", " 2026-11-25", "2026/11/25"):
            with self.subTest(value=value):
                self.assertReadRefused("data.invalid", "as_of_date", as_of_date=value)
        self.assertEqual(self.read().as_of_date, R)  # the connection is still usable

    def test_a_period_needs_both_valid_days_in_order(self) -> None:
        cases = [({"period_start": R}, "period_end"), ({"period_end": R}, "period_start"),
                 ({"period_start": "2026-11-26", "period_end": R}, "period_end"),
                 ({"period_start": "2026-13-01", "period_end": R}, "period_start"),
                 ({"period_start": R, "period_end": "2026-11-31"}, "period_end"),
                 ({"period_start": date(2026, 11, 1), "period_end": R}, "period_start"),
                 ({"period_start": R, "period_end": 20261125}, "period_end")]
        for period, field in cases:
            with self.subTest(period=period):
                self.assertReadRefused("data.invalid", field, **period)
        self.assertEqual(self.read(period_start=R, period_end=R).period_end, R)


class Limits(BalancesTestCase):
    """Exact integers beyond one row's limit, at the aggregate limit 2^53 - 1 and one past it. Real rows, each inside
    the schema limit; a period in 1900 (which holds no row) keeps the totals out of a balance test."""

    NO_ROWS = {"period_start": "1900-01-01", "period_end": "1900-01-01"}

    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([
            ProductInput(name="Big", type="checking", opening_date="1900-01-01", opening_balance_minor=ROW_MAX),
            ProductInput(name="Other", type="wallet"),
        ])
        self.big, self.other = ids["Big"], ids["Other"]

    def rows_for(self, total: int, sign: int) -> list[int]:
        """Row amounts of at most 10^13 whose sum is sign * total."""
        full, rest = divmod(total, ROW_MAX)
        return [sign * ROW_MAX] * full + ([sign * rest] if rest else [])

    def test_a_product_balance_with_its_opening_up_to_the_limit_and_one_past_it(self) -> None:
        self.bulk(self.p, self.big, self.rows_for(LIMIT - ROW_MAX, +1), "2026-11-01")
        result = self.read(self.p, **self.NO_ROWS)
        self.assertEqual((self.by_product(result)[self.big], result.global_balance_minor), (LIMIT, LIMIT))
        self.bulk(self.p, self.big, [1], "2026-11-02")
        self.assertReadRefused("amount.aggregate_limit", connection=self.p, **self.NO_ROWS)

    def test_a_negative_product_balance_up_to_the_limit_and_one_past_it(self) -> None:
        self.bulk(self.p, self.other, self.rows_for(LIMIT, -1), "2026-11-01")
        result = self.read(self.p, **self.NO_ROWS)
        self.assertEqual(self.by_product(result)[self.other], -LIMIT)
        self.bulk(self.p, self.other, [-1], "2026-11-02")
        self.assertReadRefused("amount.aggregate_limit", connection=self.p, **self.NO_ROWS)

    def test_the_global_balance_past_the_limit_with_every_product_inside_it(self) -> None:
        self.bulk(self.p, self.big, self.rows_for(LIMIT - ROW_MAX, +1), "2026-11-01")  # Big = LIMIT
        self.bulk(self.p, self.other, [1], "2026-11-01")  # Other = 1, global = LIMIT + 1
        self.assertReadRefused("amount.aggregate_limit", connection=self.p, **self.NO_ROWS)

    def test_income_and_expense_totals_past_the_limit_on_their_own(self) -> None:
        # Rows after R: outside every balance, inside the totals without a period.
        self.bulk(self.p, self.other, self.rows_for(LIMIT, +1), "2027-01-01")
        result = self.read(self.p)
        self.assertEqual((result.income_total_minor, result.global_balance_minor), (LIMIT, ROW_MAX))
        self.bulk(self.p, self.other, [1], "2027-01-02")
        self.assertReadRefused("amount.aggregate_limit", connection=self.p)
        self.assertEqual(self.read(self.p, period_start="2027-01-02", period_end="2027-01-02").income_total_minor, 1)
        self.bulk(self.p, self.other, self.rows_for(LIMIT + 1, -1), "2028-01-01")
        self.assertReadRefused("amount.aggregate_limit", connection=self.p, period_start="2028-01-01",
                               period_end="2028-01-01")

    def test_opposite_amounts_beyond_the_limit_give_the_exact_small_result(self) -> None:
        # +9.01e15 and -(9.01e15 - 7) on one product: the intermediate sums pass 2^53, the result is exactly 7.
        self.bulk(self.p, self.other, self.rows_for(LIMIT + 10**12, +1), "2026-11-01")
        self.bulk(self.p, self.other, self.rows_for(LIMIT + 10**12 - 7, -1), "2026-11-02")
        result = self.read(self.p, **self.NO_ROWS)
        self.assertEqual(self.by_product(result)[self.other], 7)
        self.assertIs(type(self.by_product(result)[self.other]), int)
        # Without the period the totals themselves pass the limit: refused, never truncated.
        self.assertReadRefused("amount.aggregate_limit", connection=self.p)
        self.assertEqual(self.read(self.p, **self.NO_ROWS).global_balance_minor, ROW_MAX + 7)  # still usable

    def test_an_opening_plus_a_movement_sum_beyond_2_53_stays_exact(self) -> None:
        # The movement sum is odd and above 2^53, where a float can no longer hold every integer: an implementation
        # that adds through float would be off by one. Opening -10^13 + sum (LIMIT + 10^13 - 2) = LIMIT - 2 exactly.
        db, ids = self.new_profile([ProductInput(name="Debt", type="checking", opening_date="1900-01-01",
                                                 opening_balance_minor=-ROW_MAX)])
        movements_sum = LIMIT + ROW_MAX - 2
        self.assertNotEqual(int(float(movements_sum)), movements_sum)  # the case really is beyond float precision
        self.bulk(db, ids["Debt"], self.rows_for(movements_sum, +1), "2026-11-01")
        result = self.read(db, **self.NO_ROWS)
        self.assertEqual((self.by_product(result)[ids["Debt"]], result.global_balance_minor), (LIMIT - 2, LIMIT - 2))

    def test_sqlite_stops_an_integer_sum_with_an_overflow_error_never_a_real(self) -> None:
        # Primitive check on the real SQLCipher connection (not a profile scenario: 922337 rows of 10^13 would be
        # needed to reach 2^63 with schema-valid rows). SUM of integers stays an integer or fails.
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "^integer overflow$"):
            self.p.execute("SELECT sum(v) FROM (SELECT 9223372036854775807 AS v UNION ALL SELECT 1)").fetchone()
        (value,) = self.p.execute("SELECT sum(v) FROM (SELECT 10000000000000 AS v UNION ALL SELECT -3)").fetchone()
        self.assertIs(type(value), int)

    def test_a_sum_overflow_becomes_the_aggregate_limit_and_other_errors_pass(self) -> None:
        # Fault injection on the connection (a test double): the SUM query of the reader fails as SQLite would.
        for message, expected in (("integer overflow", StorageError), ("disk I/O error", sqlcipher3.OperationalError)):
            with self.subTest(message=message):
                failing = FailingSumConnection(self.p, sqlcipher3.OperationalError(message))
                with self.assertRaises(expected) as caught:
                    ledger.read_balances(failing, as_of_date=R)
                if expected is StorageError:
                    self.assertEqual(caught.exception.code, "amount.aggregate_limit")
                self.assertFalse(self.p.in_transaction, "the snapshot was not closed after the error")
                self.assertEqual(failing.statements[-1], "ROLLBACK")
        self.assertEqual(self.read(self.p).global_balance_minor, ROW_MAX)  # the connection is still usable


class Snapshot(BalancesTestCase):
    def test_one_read_transaction_with_only_selects(self) -> None:
        statements: list[str] = []
        ledger.read_balances(RecordingAllStatements(self.db, statements), as_of_date=R, period_start=R, period_end=R)
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)

    def test_repeated_reads_agree_and_writes_give_a_new_coherent_snapshot(self) -> None:
        first, second = self.read(as_of_date="2026-11-24"), self.read(as_of_date="2026-11-24")
        self.assertEqual(first, second)
        balances = self.by_product(first)
        self.assertEqual((balances[self.checking], balances[self.later], first.expense_total_minor), (98_750, 0, 1250))
        created = self.movement(self.wallet, "income", 500, date="2026-11-22", description="Gift")
        self.assertEqual(self.by_product(self.read(as_of_date="2026-11-24"))[self.wallet], 500)
        self.movement(self.wallet, "income", 700, date="2026-11-22", description="Gift")
        ledger.save_movement(self.db, self.revision, movement_id=created, product_id=self.wallet, kind="income",
                             amount_minor=900, date="2026-11-23", description="Gift")  # edited: 500 -> 900
        result = self.read(as_of_date="2026-11-24")
        self.assertEqual((self.by_product(result)[self.wallet], result.income_total_minor, result.revision),
                         (1600, 1600, self.revision))
        settings.save_settings(self.db, self.revision, product_layout=ProductLayout(
            groups=[], ungrouped_position=0, ungrouped_products=[
                ProductInput(id=self.checking, name="Checking", type="checking", opening_date="2026-11-21",
                             opening_balance_minor=100_000),  # the opening moves after the expense of 2026-11-20
                ProductInput(id=self.wallet, name="Wallet", type="wallet"),
                ProductInput(id=self.card, name="Card", type="prepaid_card"),
                ProductInput(id=self.savings, name="Savings", type="checking", opening_date="2026-11-10",
                             opening_balance_minor=0),
                ProductInput(id=self.later, name="Later", type="cash", opening_date="2026-12-01",
                             opening_balance_minor=5000)]))
        self.assertEqual(self.by_product(self.read(as_of_date="2026-11-24"))[self.checking], 100_000)

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.db.execute("BEGIN")
        self.db.execute("SELECT 1 FROM products").fetchall()
        with self.assertRaises(StorageError) as caught:
            ledger.read_balances(self.db, as_of_date=R)
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.db.in_transaction)  # not committed or rolled back by the reader
        self.db.execute("ROLLBACK")
        self.assertEqual(self.read().revision, self.revision)

    def test_a_concurrent_write_cannot_slip_into_the_snapshot(self) -> None:
        # While read_balances holds its read snapshot, a second connection to the same profile tries to commit a
        # movement between the revision and the amounts; it cannot, so the result is the state of ONE revision.
        other = self.open()
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        revision, before, attempt = self.revision, self.read(as_of_date="2026-11-24"), []
        original = storage.read_revision

        def read_revision_then_write(db):
            value = original(db)
            if db is not self.db:  # storage.write on the other connection reads its own revision: pass through
                return value
            try:
                ledger.save_movement(other, value, product_id=self.wallet, kind="income", amount_minor=12_345,
                                     date="2026-11-22", description="Concurrent")
                attempt.append("committed")
            except Exception as error:  # the expected refusal of the concurrent commit
                attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_write):
            result = ledger.read_balances(self.db, as_of_date="2026-11-24")
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)  # same revision, same amounts: nothing of the other write
        self.assertFalse(other.in_transaction)
        self.assertEqual(self.read(as_of_date="2026-11-24"), before)  # the refused write left nothing
        # Without the reader holding the snapshot the same write commits, and the next read sees it.
        ledger.save_movement(other, revision, product_id=self.wallet, kind="income", amount_minor=12_345,
                             date="2026-11-22", description="Concurrent")
        after = self.read(as_of_date="2026-11-24")
        self.assertEqual((after.revision, self.by_product(after)[self.wallet], after.income_total_minor),
                         (revision + 1, 12_345, 12_345))

    def test_the_encrypted_file_is_unchanged_by_reads(self) -> None:
        path = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.db.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.db = self.open()
        self.read()
        self.read(period_start="2026-01-01", period_end="2026-12-31")
        self.db.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.db = self.open()


class PreviewCoherence(BalancesTestCase):
    """read_balances before and after a real deletion equals the deltas announced by its preview (same R, totals without
    a
    period). The deletion uses the current preview and confirmation operations, unchanged."""

    def assertDeletionMatchesReader(self, ids) -> None:
        before = self.read(as_of_date=TODAY.isoformat())
        preview = self.preview(ids)
        self.confirm(ids, preview=preview)
        after = self.read(as_of_date=TODAY.isoformat())
        announced = dict(preview.balance_deltas_minor)
        changed = {p: v - self.by_product(before)[p] for p, v in self.by_product(after).items()}
        self.assertEqual(changed, {p: announced.get(p, 0) for p in changed})
        self.assertEqual((after.income_total_minor - before.income_total_minor,
                          after.expense_total_minor - before.expense_total_minor),
                         (preview.income_total_delta_minor, preview.expense_total_delta_minor))
        self.assertEqual(after.revision, before.revision + 1)

    def test_ordinary_movements_before_on_and_after_the_opening_and_in_the_future(self) -> None:
        ids = [self.movement(self.savings, "expense", 11, date="2026-11-05", description="Before D"),
               self.movement(self.savings, "income", 22, date="2026-11-10", description="On D"),
               self.movement(self.savings, "expense", 33, date="2026-11-30", description="Future"),
               self.movement(self.later, "income", 44, date="2026-11-20", description="Before a future D")]
        self.assertDeletionMatchesReader(ids)

    def test_a_whole_transfer_and_one_side_of_another(self) -> None:
        whole = self.transfer(amount_minor=700, from_product_id=self.wallet, to_product_id=self.card,
                              date="2026-11-21")
        self.assertDeletionMatchesReader([whole.out_id, whole.in_id])
        half = self.transfer(amount_minor=900, from_product_id=self.checking, to_product_id=self.savings,
                             date="2026-11-22")
        self.assertDeletionMatchesReader([half.in_id])  # the out side survives as an expense

    def test_an_import_batch(self) -> None:
        batch_id = self.new_batch()
        self.imported(batch_id, self.wallet, "income", 1000, date="2026-11-21", row=1)
        self.imported(batch_id, self.checking, "expense", 250, date="2026-11-30", row=2)
        _, out_id, in_id = self.imported_pair(batch_id, None, out_product=self.wallet, in_product=self.card,
                                              amount=300, rows=(3, 4))
        before = self.read(as_of_date=TODAY.isoformat())
        preview = self.import_preview(batch_id)
        self.confirm_batch(batch_id, preview=preview)
        after = self.read(as_of_date=TODAY.isoformat())
        announced = dict(preview.effects.balance_deltas_minor)
        changed = {p: v - self.by_product(before)[p] for p, v in self.by_product(after).items()}
        self.assertEqual(changed, {p: announced.get(p, 0) for p in changed})
        self.assertEqual((after.income_total_minor - before.income_total_minor,
                          after.expense_total_minor - before.expense_total_minor),
                         (preview.effects.income_total_delta_minor, preview.effects.expense_total_delta_minor))
        self.assertEqual(after.income_total_minor - before.income_total_minor, -1000 + 300)  # the manual in side


class OpeningBalanceCalculator(BalancesTestCase):
    def calculate(self, db, product, start=R, end=R, reference=0):
        before = state(db)
        try:
            return ledger.calculate_opening_balance(
                db, expected_revision=before[1], product_id=product, start_date=start, reference_date=end,
                reference_balance_minor=reference)
        finally:
            self.assertEqual(state(db), before)
            self.assertFalse(db.in_transaction)

    def test_inclusive_actual_product_flows_reconstruct_the_reference_balance(self):
        day = "2026-11-20"
        db, ids = self.new_profile([
            ProductInput(name="A", type="checking", opening_date=R, opening_balance_minor=4),
            ProductInput(name="B", type="prepaid_card"),
        ], "CHF")
        a, b = ids["A"], ids["B"]
        self.add(db, a, "income", 999, "2026-11-19")
        self.add(db, a, "income", 2_380_000, day)
        self.add(db, a, "income", 777, "2026-12-01")
        expense = ledger.save_movement(db, storage.read_revision(db), product_id=a, kind="expense",
                                      amount_minor=2_090_000, date=R, description="Synthetic", deduction_minor=100)
        outgoing = ledger.save_transfer(db, storage.read_revision(db), from_product_id=a, to_product_id=b,
                                        amount_minor=30_000, date=R, description="Transfer")
        ledger.update_transfer(db, storage.read_revision(db), transfer_id=outgoing.transfer_id,
                               out_date=R, in_date="2026-11-26")
        ledger.save_transfer(db, storage.read_revision(db), from_product_id=b, to_product_id=a,
                             amount_minor=20_000, date=day, description="Incoming")
        matched = plans.save_plan(db, storage.read_revision(db), product_id=a, date=R, kind="expense",
                                  amount_minor=-2_090_000, description="Matched")
        plans.match_plan(db, storage.read_revision(db), planned_id=matched.id, transaction_id=expense.id,
                         accept_differences=False)
        plans.save_plan(db, storage.read_revision(db), product_id=a, date=R, kind="income",
                        amount_minor=12, description="Pending")
        result = self.calculate(db, a, day, R, 850_000)
        self.assertEqual((result.incoming_minor, result.outgoing_minor, result.net_minor, result.opening_balance_minor),
                         (2_400_000, 2_120_000, 280_000, 570_000))
        self.assertEqual((result.product_id, result.currency_code, result.start_date, result.reference_date),
                         (a, "CHF", day, R))
        self.assertEqual(self.calculate(db, b, day, R).net_minor, -20_000)
        self.assertEqual(self.calculate(db, b, "2026-11-26", "2026-11-26").net_minor, 30_000)
        self.assertEqual(self.calculate(db, a, day, "2026-12-01").net_minor, 280_777)
        layout = ProductLayout(groups=[], ungrouped_position=0, ungrouped_products=[
            ProductInput(id=a, name="A", type="checking", opening_date=day,
                         opening_balance_minor=result.opening_balance_minor),
            ProductInput(id=b, name="B", type="prepaid_card"),
        ])
        self.assertEqual(settings.save_settings(db, result.revision, product_layout=layout), result.revision + 1)
        self.assertEqual(self.by_product(self.read(db))[a], 850_000)

    def test_empty_one_day_and_invalid_ranges_preserve_the_snapshot(self):
        db, ids = self.new_profile([ProductInput(name="Wallet", type="wallet")], "USD")
        wallet = ids["Wallet"]
        for amount in (0, -1, ROW_MAX, -ROW_MAX):
            with self.subTest(amount=amount):
                self.assertEqual(self.calculate(db, wallet, reference=amount).opening_balance_minor, amount)
        self.add(db, wallet, "expense", 1, R)
        result = self.calculate(db, wallet, reference=-100)
        self.assertEqual((result.incoming_minor, result.outgoing_minor, result.net_minor, result.opening_balance_minor),
                         (0, 1, -1, -99))
        for args in (("2026-11-26", R, 0), (R, "2026-02-29", 0), (R, R, True), (R, R, LIMIT + 1)):
            with self.subTest(args=args), self.assertRaises(StorageError) as error:
                self.calculate(db, wallet, *args)
            self.assertEqual(error.exception.code, "data.invalid")
        for product, amount, code in ((wallet, ROW_MAX, "data.invalid"), (wallet, LIMIT, "amount.aggregate_limit"),
                                      ("0"*32, 0, "data.invalid")):
            with self.subTest(product=product, amount=amount), self.assertRaises(StorageError) as error:
                self.calculate(db, product, reference=amount)
            self.assertEqual(error.exception.code, code)

    def test_gross_limit_applies_even_when_the_signed_net_cancels(self):
        db, ids = self.new_profile([ProductInput(name="Cash", type="cash")], "GBP")
        self.bulk(db, ids["Cash"], [ROW_MAX, -ROW_MAX] * (LIMIT // ROW_MAX + 1), R)
        with self.assertRaises(StorageError) as error:
            self.calculate(db, ids["Cash"])
        self.assertEqual(error.exception.code, "amount.aggregate_limit")
        failing = FailingSumConnection(db, sqlcipher3.OperationalError("integer overflow"))
        with self.assertRaises(StorageError) as error:
            ledger.calculate_opening_balance(failing, expected_revision=storage.read_revision(db),
                                             product_id=ids["Cash"], start_date=R, reference_date=R,
                                             reference_balance_minor=0)
        self.assertEqual(error.exception.code, "amount.aggregate_limit")
        self.assertFalse(db.in_transaction)


class FailingSumConnection(RecordingAllStatements):
    """Test double, passed explicitly: records every statement and makes the first SUM query fail with `error`."""

    def __init__(self, connection, error: Exception) -> None:
        super().__init__(connection, [])
        self.statements = self._statements
        self._error = error

    def execute(self, sql: str, *parameters):
        if "sum(" in sql and self._error is not None:
            error, self._error = self._error, None
            self._statements.append(sql.strip())
            raise error
        return super().execute(sql, *parameters)


if __name__ == "__main__":
    unittest.main()
