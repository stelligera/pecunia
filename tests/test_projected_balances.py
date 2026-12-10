"""Tests of the balances at a horizon day, real and projected (`pecunia.ledger.read_projected_balances`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_projected_balances -v

Every test uses real encrypted SQLCipher profiles under the instance lock (helpers of `tests/test_balances.py`).
Products come from `settings.save_settings`, movements and transfers from the ledger, planned items, matches,
confirmations and unmatches from `pecunia.plans`. Test-only SQL is used only for the many large planned rows of the
limit tests (each within the schema limit) and for the one deliberately damaged file. Every expected number is
written by hand from the documented rules; R is the reference day and H the horizon.
"""

from __future__ import annotations

import hashlib
import secrets
import unittest
from unittest import mock

import sqlcipher3

from pecunia import ledger, plans, profiles, storage
from pecunia.settings import ProductInput
from pecunia.storage import StorageError
from tests.test_balances import LIMIT, ROW_MAX, BalancesTestCase, FailingSumConnection, state
from tests.test_import_commit import RecordingAllStatements

R = "2026-11-25"
OLD_TIME = "2026-11-21T09:00:00Z"


class ProjectionTestCase(BalancesTestCase):
    def project(self, connection, horizon: str, as_of: str = R) -> ledger.ProjectedBalancesSnapshot:
        """Read; nothing may change, no transaction may stay open, and the result has the current revision."""
        before = state(connection)
        result = ledger.read_projected_balances(connection, as_of_date=as_of, horizon_date=horizon)
        self.assertEqual(state(connection), before, "the reader changed data, the revision or a counter")
        self.assertFalse(connection.in_transaction, "the reader left a transaction open")
        self.assertIsInstance(result, ledger.ProjectedBalancesSnapshot)
        self.assertEqual((result.revision, result.as_of_date, result.horizon_date), (before[1], as_of, horizon))
        return result

    def assertProjectionRefused(self, code: str, connection, field: str | None = None, **arguments) -> StorageError:
        arguments.setdefault("as_of_date", R)
        before = state(connection)
        with self.assertRaises(StorageError) as caught:
            ledger.read_projected_balances(connection, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(state(connection), before, "a refused read changed something")
        self.assertFalse(connection.in_transaction, "a refused read left a transaction open")
        return caught.exception

    @staticmethod
    def values(result: ledger.ProjectedBalancesSnapshot) -> dict[str, tuple[int, int]]:
        return {item.product_id: (item.real_balance_minor, item.projected_balance_minor)
                for item in result.product_balances}

    @staticmethod
    def plan(connection, product_id: str, signed_amount: int, day: str) -> str:
        """An ordinary planned item through `plans.save_plan` (signed amount: negative for an Expense)."""
        return plans.save_plan(connection, storage.read_revision(connection), product_id=product_id, date=day,
                               kind="income" if signed_amount > 0 else "expense", amount_minor=signed_amount,
                               description="Previsione").id

    @staticmethod
    def match(connection, planned_id: str, movement_id: str) -> None:
        plans.match_plan(connection, storage.read_revision(connection), planned_id=planned_id,
                         transaction_id=movement_id, accept_differences=True)


class ApprovedExamples(ProjectionTestCase):
    def test_example_a_an_ordinary_projection(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking", opening_date="2026-11-01",
                                                 opening_balance_minor=200_000)])
        p = ids["P"]
        self.add(db, p, "income", 150_000, "2026-12-01")
        late = self.add(db, p, "expense", 10_000, "2026-12-20")
        for amount, day in ((-65_000, "2026-12-05"), (-18_000, "2026-12-15"), (20_000, "2026-12-27"),
                            (-30_000, "2026-11-20")):  # the last one is expired on R
            self.plan(db, p, amount, day)
        self.match(db, self.plan(db, p, -10_000, "2026-12-10"), late)  # matched to the movement of 2026-12-20
        result = self.project(db, "2026-12-31")
        self.assertEqual(self.values(result), {p: (340_000, 277_000)})
        self.assertEqual((result.global_real_balance_minor, result.global_projected_balance_minor), (340_000, 277_000))
        self.assertEqual(ledger.read_balances(db, as_of_date=R).global_balance_minor, 200_000)  # read_balances today

    def test_example_b_a_planned_transfer_side_by_side(self) -> None:
        db, ids = self.new_profile([
            ProductInput(name="A", type="checking", opening_date="2026-11-01", opening_balance_minor=200_000),
            ProductInput(name="B", type="wallet", opening_date="2026-11-01", opening_balance_minor=100_000)])
        a, b = ids["A"], ids["B"]
        planned = plans.save_planned_transfer(db, storage.read_revision(db), from_product_id=a, to_product_id=b,
                                              amount_minor=50_000, out_date="2026-12-01", in_date="2026-12-03",
                                              out_description="Giro", in_description="Giro")
        expected = {"2026-11-30": (200_000, 100_000), "2026-12-01": (150_000, 100_000),
                    "2026-12-02": (150_000, 100_000), "2026-12-03": (150_000, 150_000)}
        for horizon, (projected_a, projected_b) in expected.items():
            with self.subTest(horizon=horizon):
                result = self.project(db, horizon)
                self.assertEqual(self.values(result), {a: (200_000, projected_a), b: (100_000, projected_b)})
                self.assertEqual((result.global_real_balance_minor, result.global_projected_balance_minor),
                                 (300_000, projected_a + projected_b))
        # The out side matched to a real expense of another amount and day: it no longer counts as planned; the
        # expense counts as a real movement once it is not after H; the in side is still pending.
        spent = self.add(db, a, "expense", 45_000, "2026-11-28")
        self.match(db, planned.out_planned_id, spent)
        self.assertEqual(self.values(self.project(db, "2026-12-03")), {a: (155_000, 155_000), b: (100_000, 150_000)})
        # The same pair seen on 2026-12-02 with the out side unmatched again: that side is expired, the in side counts.
        plans.unmatch_plan(db, storage.read_revision(db), planned_id=planned.out_planned_id)
        self.assertEqual(self.values(self.project(db, "2026-12-03", as_of="2026-12-02")),
                         {a: (155_000, 155_000), b: (100_000, 150_000)})

    def test_example_c_a_future_opening(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking", opening_date="2026-12-01",
                                                 opening_balance_minor=500_000)])
        p = ids["P"]
        self.add(db, p, "expense", 5_000, "2026-11-30")  # before D: never in the balance
        self.add(db, p, "expense", 10_000, "2026-12-01")
        self.plan(db, p, -20_000, "2026-11-28")  # before D: never in the projection
        self.plan(db, p, -30_000, "2026-12-01")
        self.assertEqual(self.values(self.project(db, "2026-11-30")), {p: (0, 0)})
        self.assertEqual(self.values(self.project(db, "2026-12-01")), {p: (490_000, 460_000)})


class DatesAndRealBalances(ProjectionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([
            ProductInput(name="NoOpening", type="wallet"),
            ProductInput(name="Opened", type="checking", opening_date="2026-11-10", opening_balance_minor=-2_000),
            ProductInput(name="Zero", type="cash", opening_date="2026-11-10", opening_balance_minor=0),
            ProductInput(name="Later", type="cash", opening_date="2026-12-15", opening_balance_minor=7_000),
            ProductInput(name="AtHorizon", type="prepaid_card", opening_date="2026-12-31", opening_balance_minor=300),
            ProductInput(name="Idle", type="checking")], currency="GBP")
        self.ids = ids
        for name, kind, amount, day in (("NoOpening", "income", 1, "1900-01-01"), ("NoOpening", "expense", 2, R),
                                        ("NoOpening", "income", 4, "2026-12-31"),
                                        ("NoOpening", "income", 8, "2027-01-01"),
                                        ("Opened", "income", 16, "2026-11-09"), ("Opened", "income", 32, "2026-11-10"),
                                        ("Zero", "expense", 64, "2026-11-30"), ("Later", "income", 128, "2026-12-14"),
                                        ("Later", "income", 256, "2026-12-15")):
            self.add(self.p, ids[name], kind, amount, day)

    def test_the_real_part_equals_the_real_balance_on_the_horizon_day(self) -> None:
        for horizon in (R, "2026-11-30", "2026-12-14", "2026-12-15", "2026-12-31", "2027-01-01"):
            with self.subTest(horizon=horizon):
                projection = self.project(self.p, horizon)
                real_balances = ledger.read_balances(self.p, as_of_date=horizon)
                self.assertEqual({p: real for p, (real, _) in self.values(projection).items()}, self.by_product(real_balances))
                self.assertEqual(projection.global_real_balance_minor, real_balances.global_balance_minor)
                self.assertEqual(projection.revision, real_balances.revision)
        # H = R: the real part is the current balance of read_balances; nothing is planned, so both parts are equal.
        today = self.project(self.p, R)
        self.assertEqual({p: real for p, (real, _) in self.values(today).items()},
                         self.by_product(ledger.read_balances(self.p, as_of_date=R)))

    def test_hand_written_real_balances_on_the_last_day_of_the_year(self) -> None:
        values = {name: self.values(self.project(self.p, "2026-12-31"))[self.ids[name]] for name in self.ids}
        self.assertEqual({name: real for name, (real, _) in values.items()},
                         {"NoOpening": 3, "Opened": -1_968, "Zero": -64, "Later": 7_256, "AtHorizon": 300,
                          "Idle": 0})  # 1-2+4; -2000+32; -64; 7000+256; 300 (D = H); no events
        self.assertEqual(self.project(self.p, "2026-12-31").currency_code, "GBP")
        self.assertEqual(self.values(self.project(self.p, "2026-12-14"))[self.ids["Later"]], (0, 0))  # D after H

    def test_planned_items_on_each_side_of_both_days(self) -> None:
        p = self.ids["NoOpening"]
        for amount, day in ((-1, "2026-11-24"), (-10, R), (-100, "2026-12-30"), (-1_000, "2026-12-31"),
                            (-10_000, "2027-01-01")):
            self.plan(self.p, p, amount, day)
        real, projected = self.values(self.project(self.p, "2026-12-31"))[p]
        self.assertEqual(projected - real, -1_110)  # R and H included; the day before R (expired) and after H out
        real, projected = self.values(self.project(self.p, R))[p]
        self.assertEqual(projected - real, -10)  # H = R: only the item dated R

    def test_bad_days_are_refused_before_reading(self) -> None:
        for arguments, field in (({"horizon_date": "2026-11-24"}, "horizon_date"),
                                 ({"horizon_date": "2026-02-30"}, "horizon_date"),
                                 ({"horizon_date": 20261231}, "horizon_date"),
                                 ({"as_of_date": "2026-11-5", "horizon_date": "2026-12-31"}, "as_of_date"),
                                 ({"as_of_date": None, "horizon_date": "2026-12-31"}, "as_of_date"),
                                 ({"horizon_date": "2200-01-01"}, "horizon_date")):
            with self.subTest(arguments=arguments):
                self.assertProjectionRefused("data.invalid", self.p, field, **arguments)
        self.assertEqual(len(self.project(self.p, R).product_balances), 6)  # the connection is still usable

    def test_global_totals_are_not_read_so_they_cannot_refuse_the_projection(self) -> None:
        # Income rows after H push the read_balances totals beyond the limit; the projection neither reads nor checks
        # them.
        self.bulk(self.p, self.ids["Idle"], self.rows(LIMIT + 1), "2099-01-01")
        with self.assertRaises(StorageError) as caught:
            ledger.read_balances(self.p, as_of_date=R)
        self.assertEqual(caught.exception.code, "amount.aggregate_limit")
        self.assertEqual(self.values(self.project(self.p, "2026-12-31"))[self.ids["Idle"]], (0, 0))

    @staticmethod
    def rows(total: int) -> list[int]:
        full, rest = divmod(total, ROW_MAX)
        return [ROW_MAX] * full + ([rest] if rest else [])


class PlansAndMatches(ProjectionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([ProductInput(name="P", type="checking")])
        self.product = ids["P"]

    def gap(self, horizon: str = "2026-12-31") -> int:
        real, projected = self.values(self.project(self.p, horizon))[self.product]
        return projected - real

    def test_a_matched_item_never_counts_even_with_its_movement_after_the_horizon(self) -> None:
        planned = self.plan(self.p, self.product, -700, "2026-12-01")
        late = self.add(self.p, self.product, "expense", 999, "2027-02-01")  # other amount, after H
        self.match(self.p, planned, late)
        self.assertEqual(self.values(self.project(self.p, "2026-12-31")), {self.product: (0, 0)})

    def test_a_similar_unmatched_item_still_counts(self) -> None:
        spent = self.add(self.p, self.product, "expense", 400, "2026-12-01")
        matched = self.plan(self.p, self.product, -400, "2026-12-01")
        self.plan(self.p, self.product, -400, "2026-12-01")  # same values, not matched: no matching by similarity
        self.match(self.p, matched, spent)
        other = self.add(self.p, self.product, "income", 50, "2026-12-03")
        self.match(self.p, self.plan(self.p, self.product, 50, "2026-12-03"), other)  # two matches on one product
        self.assertEqual(self.values(self.project(self.p, "2026-12-31")), {self.product: (-350, -750)})

    def test_confirm_unmatch_and_delete_are_read_as_they_are(self) -> None:
        planned = self.plan(self.p, self.product, -250, "2026-12-10")
        self.assertEqual(self.gap(), -250)
        confirmed = plans.confirm_plan(self.p, storage.read_revision(self.p), planned_id=planned, date="2026-12-12",
                                       amount_minor=-260, description="Avvenuta")  # real movement + match
        self.assertEqual(self.values(self.project(self.p, "2026-12-31")), {self.product: (-260, -260)})
        plans.unmatch_plan(self.p, storage.read_revision(self.p), planned_id=planned)
        self.assertEqual(self.values(self.project(self.p, "2026-12-31")), {self.product: (-260, -510)})
        plans.delete_plan(self.p, storage.read_revision(self.p), planned_id=planned)
        self.assertEqual(self.values(self.project(self.p, "2026-12-31")), {self.product: (-260, -260)})
        self.assertTrue(self.p.execute("SELECT 1 FROM transactions WHERE id = ?", (confirmed.id,)).fetchone())


class Transfers(ProjectionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="wallet"),
                                        ProductInput(name="C", type="cash", opening_date="2026-12-10",
                                                     opening_balance_minor=0)])
        self.a, self.b, self.c = ids["A"], ids["B"], ids["C"]

    def test_a_real_transfer_with_a_horizon_between_its_sides(self) -> None:
        saved = ledger.save_transfer(self.p, storage.read_revision(self.p), from_product_id=self.a,
                                     to_product_id=self.b, amount_minor=9_000, date="2026-12-01", description="Giro")
        ledger.update_transfer(self.p, storage.read_revision(self.p), transfer_id=saved.transfer_id,
                               in_date="2026-12-05")
        between = self.project(self.p, "2026-12-03")
        self.assertEqual(self.values(between), {self.a: (-9_000, -9_000), self.b: (0, 0), self.c: (0, 0)})
        self.assertEqual(between.global_real_balance_minor, -9_000)  # no virtual account, no compensation
        self.assertEqual(self.project(self.p, "2026-12-05").global_real_balance_minor, 0)

    def test_planned_transfer_sides_count_alone_and_an_opening_can_exclude_one(self) -> None:
        plans.save_planned_transfer(self.p, storage.read_revision(self.p), from_product_id=self.a,
                                    to_product_id=self.c, amount_minor=3_000, out_date="2026-12-08",
                                    in_date="2026-12-09", out_description="Giro", in_description="Giro")
        # C opens on 2026-12-10: its planned in side (2026-12-09) is before D and never counts.
        for horizon in ("2026-12-09", "2026-12-31"):
            with self.subTest(horizon=horizon):
                result = self.project(self.p, horizon)
                self.assertEqual(self.values(result), {self.a: (0, -3_000), self.b: (0, 0), self.c: (0, 0)})
                self.assertEqual(result.global_projected_balance_minor, -3_000)

    def test_one_matched_side_and_one_expired_side(self) -> None:
        planned = plans.save_planned_transfer(self.p, storage.read_revision(self.p), from_product_id=self.a,
                                              to_product_id=self.b, amount_minor=1_000, out_date="2026-11-20",
                                              in_date="2026-12-02", out_description="Giro", in_description="Giro")
        # On R the out side (2026-11-20) is expired; the in side is pending.
        self.assertEqual(self.values(self.project(self.p, "2026-12-31")),
                         {self.a: (0, 0), self.b: (0, 1_000), self.c: (0, 0)})
        received = self.add(self.p, self.b, "income", 1_000, "2026-12-02")
        self.match(self.p, planned.in_planned_id, received)  # now matched: only the real income counts
        self.assertEqual(self.values(self.project(self.p, "2026-12-31")),
                         {self.a: (0, 0), self.b: (1_000, 1_000), self.c: (0, 0)})


class Limits(ProjectionTestCase):
    """Exact integers at the aggregate limit 2^53 - 1 and one past it, for both values. Planned rows are inserted by
    test-only SQL (each within 10^13), because thousands of saves would only slow the test."""

    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([ProductInput(name="Big", type="checking", opening_date="1900-01-01",
                                                     opening_balance_minor=ROW_MAX),
                                        ProductInput(name="Other", type="wallet")])
        self.big, self.other = ids["Big"], ids["Other"]

    def planned_rows(self, product_id: str, total: int, sign: int, day: str = "2026-12-01") -> None:
        full, rest = divmod(total, ROW_MAX)
        amounts = [sign * ROW_MAX] * full + ([sign * rest] if rest else [])

        def run(db) -> None:
            for amount in amounts:
                db.execute("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at,"
                           " updated_at) VALUES (?, ?, ?, ?, ?, 'Big', ?, ?)",
                           (secrets.token_hex(16), product_id, day, "income" if amount > 0 else "expense", amount,
                            OLD_TIME, OLD_TIME))

        storage.write(self.p, storage.read_revision(self.p), run)

    def test_projected_balance_up_to_the_limit_and_one_past_it_both_signs(self) -> None:
        self.planned_rows(self.big, LIMIT - ROW_MAX, +1)  # Big: real 10^13, projected exactly LIMIT
        self.assertEqual(self.values(self.project(self.p, "2026-12-31"))[self.big], (ROW_MAX, LIMIT))
        self.planned_rows(self.big, 1, +1, day="2026-12-02")
        self.assertProjectionRefused("amount.aggregate_limit", self.p, horizon_date="2026-12-31")
        self.assertEqual(self.values(self.project(self.p, "2026-12-01"))[self.big], (ROW_MAX, LIMIT))  # still usable
        self.planned_rows(self.other, LIMIT, -1, day="2027-01-01")
        self.assertEqual(self.values(self.project(self.p, "2027-01-01", as_of="2027-01-01"))[self.other], (0, -LIMIT))
        self.planned_rows(self.other, 1, -1, day="2027-01-01")
        self.assertProjectionRefused("amount.aggregate_limit", self.p, as_of_date="2027-01-01",
                                     horizon_date="2027-01-01")

    def test_the_real_balance_at_the_limit_and_one_past_it(self) -> None:
        self.bulk(self.p, self.big, DatesAndRealBalances.rows(LIMIT - ROW_MAX), "2026-12-01")
        self.assertEqual(self.values(self.project(self.p, "2026-12-31"))[self.big], (LIMIT, LIMIT))
        self.bulk(self.p, self.big, [1], "2026-12-02")
        self.assertProjectionRefused("amount.aggregate_limit", self.p, horizon_date="2026-12-31")
        self.assertEqual(self.values(self.project(self.p, "2026-12-01"))[self.big], (LIMIT, LIMIT))

    def test_a_global_past_the_limit_with_every_product_inside_it(self) -> None:
        self.planned_rows(self.big, LIMIT - ROW_MAX, +1)  # Big projected = LIMIT
        self.planned_rows(self.other, 1, +1)  # Other projected = 1: the projected global is LIMIT + 1
        self.assertProjectionRefused("amount.aggregate_limit", self.p, horizon_date="2026-12-31")

    def test_opposite_planned_amounts_beyond_2_53_give_the_exact_small_result(self) -> None:
        self.planned_rows(self.other, LIMIT + 10**12, +1, day="2026-12-01")
        self.planned_rows(self.other, LIMIT + 10**12 - 7, -1, day="2026-12-02")
        result = self.project(self.p, "2026-12-31")
        self.assertEqual(self.values(result)[self.other], (0, 7))
        self.assertIs(type(self.values(result)[self.other][1]), int)

    def test_an_opening_plus_planned_items_beyond_2_53_stay_exact(self) -> None:
        # The planned sum is odd and above 2^53, where a float no longer holds every integer: an addition through
        # float would be off by one. Opening -10^13 + planned (LIMIT + 10^13 - 2) = LIMIT - 2 exactly.
        db, ids = self.new_profile([ProductInput(name="Debt", type="checking", opening_date="1900-01-01",
                                                 opening_balance_minor=-ROW_MAX)])
        planned_sum = LIMIT + ROW_MAX - 2
        self.assertNotEqual(int(float(planned_sum)), planned_sum)  # the case really is beyond float precision
        self.p, debt = db, ids["Debt"]
        self.planned_rows(debt, planned_sum, +1)
        self.assertEqual(self.values(self.project(db, "2026-12-31"))[debt], (-ROW_MAX, LIMIT - 2))

    def test_a_sum_overflow_becomes_the_aggregate_limit_and_other_errors_pass(self) -> None:
        # Fault injection on the connection (a test double): the first SUM query fails as SQLite would.
        for message, expected in (("integer overflow", StorageError), ("disk I/O error", sqlcipher3.OperationalError)):
            with self.subTest(message=message):
                failing = FailingSumConnection(self.p, sqlcipher3.OperationalError(message))
                with self.assertRaises(expected) as caught:
                    ledger.read_projected_balances(failing, as_of_date=R, horizon_date="2026-12-31")
                if expected is StorageError:
                    self.assertEqual(caught.exception.code, "amount.aggregate_limit")
                self.assertEqual(failing.statements[-1], "ROLLBACK")
                self.assertFalse(self.p.in_transaction)
        self.assertEqual(self.values(self.project(self.p, R))[self.big], (ROW_MAX, ROW_MAX))


class Snapshot(ProjectionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([ProductInput(name="P", type="checking")])
        self.product = ids["P"]
        self.add(self.p, self.product, "income", 1_000, "2026-11-20")
        self.plan(self.p, self.product, -300, "2026-12-01")

    def test_one_read_transaction_with_only_selects(self) -> None:
        statements: list[str] = []
        ledger.read_projected_balances(RecordingAllStatements(self.p, statements), as_of_date=R,
                                       horizon_date="2026-12-31")
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        self.assertFalse(any("kind = 'income'" in s for s in statements), "the global totals must not be read")

    def test_repeated_reads_agree(self) -> None:
        self.assertEqual(self.project(self.p, "2026-12-31"), self.project(self.p, "2026-12-31"))

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.p.execute("BEGIN")
        self.p.execute("UPDATE planned SET description = 'Uncommitted'")
        with self.assertRaises(StorageError) as caught:
            ledger.read_projected_balances(self.p, as_of_date=R, horizon_date="2026-12-31")
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.p.in_transaction)  # not committed or rolled back by the reader
        self.assertEqual(self.p.execute("SELECT description FROM planned").fetchone()[0], "Uncommitted")
        self.p.execute("ROLLBACK")  # the caller ends its own transaction
        self.assertEqual(self.values(self.project(self.p, "2026-12-31")), {self.product: (1_000, 700)})

    def test_a_concurrent_write_cannot_slip_into_the_snapshot(self) -> None:
        # While the reader holds its snapshot (after the revision, before the balances and the planned items), a
        # second connection to the same profile tries to commit a planned item; it cannot, so the result is ONE state.
        other = profiles.open_profile(self.lock, self.profile_of(self.p), self.password)
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        revision, before, attempt = storage.read_revision(self.p), self.project(self.p, "2026-12-31"), []
        original = storage.read_revision

        def read_revision_then_write(db):
            value = original(db)
            if db is not self.p:  # storage.write on the other connection reads its own revision: pass through
                return value
            try:
                plans.save_plan(other, value, product_id=self.product, date="2026-12-02", kind="expense",
                                amount_minor=-5, description="Concorrente")
                attempt.append("committed")
            except Exception as error:  # the expected refusal of the concurrent commit
                attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_write):
            result = ledger.read_projected_balances(self.p, as_of_date=R, horizon_date="2026-12-31")
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)  # same revision and values: nothing of the other write
        self.assertFalse(other.in_transaction)
        plans.save_plan(other, revision, product_id=self.product, date="2026-12-02", kind="expense", amount_minor=-5,
                        description="Concorrente")  # after the read the same write goes on
        after = self.project(self.p, "2026-12-31")
        self.assertEqual((after.revision, self.values(after)), (revision + 1, {self.product: (1_000, 695)}))

    def test_an_error_while_reading_returns_nothing_and_ends_only_the_own_transaction(self) -> None:
        # Fault injection (test doubles on the real connection): the planned items SELECT fails, then BEGIN fails.
        failing = FailingStatement(self.p, "FROM planned AS pl", sqlcipher3.OperationalError("disk I/O error"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
            ledger.read_projected_balances(failing, as_of_date=R, horizon_date="2026-12-31")
        self.assertEqual(failing.statements[-1], "ROLLBACK")
        failing = FailingStatement(self.p, "BEGIN", sqlcipher3.OperationalError("database is locked"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "database is locked"):
            ledger.read_projected_balances(failing, as_of_date=R, horizon_date="2026-12-31")
        self.assertEqual(failing.statements, ["BEGIN"])
        self.assertFalse(self.p.in_transaction)
        self.assertEqual(self.values(self.project(self.p, "2026-12-31")), {self.product: (1_000, 700)})

    def test_the_encrypted_file_is_unchanged_by_reads(self) -> None:
        profile_id = self.profile_of(self.p)
        path = self.data_dir / "profiles" / f"{profile_id}.db"
        self.p.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.p = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.p.close)
        self.project(self.p, "2026-12-31")
        self.project(self.p, R)
        self.p.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.p = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.p.close)

    def test_a_lone_planned_transfer_side_is_refused_when_the_profile_is_opened(self) -> None:
        # The guarantee the projection relies on (as read_balances does) instead of re-checking pairs at every read: a
        # damaged pair,
        # written here with foreign keys off, makes the file fail the validation of opening.
        self.p.execute("PRAGMA foreign_keys = OFF")
        try:
            # Direct fixture SQL is required: storage.write rejects this damage (I1, cfdf9f3).
            self.p.execute(
                "INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
                " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
                " VALUES (?, ?, '2026-12-01', 'transfer', -100, ?, 'out', 'in', 100, 'Solo', ?, ?)",
                (secrets.token_hex(16), self.product, secrets.token_hex(16), OLD_TIME, OLD_TIME))
        finally:
            self.p.execute("PRAGMA foreign_keys = ON")
        profile_id = self.profile_of(self.p)
        self.p.close()
        with self.assertRaises(StorageError) as caught:
            profiles.open_profile(self.lock, profile_id, self.password)
        self.assertEqual(caught.exception.code, "profile.damaged")

    def profile_of(self, connection) -> str:
        """The profile id of `connection`: the database file name under profiles/."""
        (file_name,) = [row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"]
        return file_name.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".db")


class FailingStatement(RecordingAllStatements):
    """Test double, passed explicitly: records every statement; the first one containing `marker` raises `error`."""

    def __init__(self, connection, marker: str, error: Exception) -> None:
        super().__init__(connection, [])
        self.statements = self._statements
        self._marker, self._error = marker, error

    def execute(self, sql: str, *parameters):
        if self._error is not None and self._marker in sql:
            error, self._error = self._error, None
            self._statements.append(sql.strip())
            raise error
        return super().execute(sql, *parameters)


if __name__ == "__main__":
    unittest.main()
