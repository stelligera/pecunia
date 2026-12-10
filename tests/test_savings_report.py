"""Tests of the savings goals and spending budgets of one product (`pecunia.reports.read_savings_report`), reconciled
with the flows of the annual report.

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_savings_report -v

Every test uses real encrypted SQLCipher profiles under the instance lock (helpers of `tests/test_reports.py`).
Products and goals come from `settings.save_settings`, movements and transfers from the ledger, planned items and
matches from `pecunia.plans`. Test-only SQL is used only for the many large rows of the limit tests (each within
the schema limit) and for one deliberately damaged goal. Every expected number is written by hand from the documented
 formulas (amounts in cents); every read is also compared with the annual report flows of the same product and revision.
"""

from __future__ import annotations

import hashlib
import unittest
from decimal import ROUND_FLOOR, Decimal, localcontext
from unittest import mock

import sqlcipher3

from pecunia import ledger, plans, profiles, reports, settings, storage
from pecunia.settings import ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_balances import LIMIT, ROW_MAX, FailingSumConnection, state
from tests.test_import_commit import RecordingAllStatements
from tests.test_reports import FailingStatement, ReportTestCase

R = "2026-11-25"
EMPTY = (0, 0, 0, 0, "no_data", None, None, None, None)


def goal(name: str = "P", mode: str = "none", bps: int = 0, fixed: int = 0, **extra) -> ProductInput:
    return ProductInput(name=name, type="checking", savings_mode=mode, savings_bps=bps, savings_fixed_minor=fixed,
                        **extra)


class SavingsTestCase(ReportTestCase):
    def read_goals(self, connection, product_id: str, year: int = 2026, **arguments) -> reports.SavingsReport:
        """Read; nothing may change, no transaction may stay open; the flows must be exactly those of the annual
        report."""
        arguments.setdefault("as_of_date", R)
        before = state(connection)
        result = reports.read_savings_report(connection, product_id=product_id, year=year, **arguments)
        self.assertEqual(state(connection), before, "the reader changed data, the revision or a counter")
        self.assertFalse(connection.in_transaction, "the reader left a transaction open")
        self.assertIsInstance(result, reports.SavingsReport)
        self.assertEqual((result.revision, result.product_id, result.year), (before[1], product_id, year))
        self.assertEqual([m.month for m in result.months], list(range(1, 13)))
        annual = reports.read_annual_report(connection, year=year, as_of_date=arguments["as_of_date"],
                                         include_planned=arguments.get("include_planned", False),
                                         product_id=product_id)
        self.assertEqual(annual.revision, result.revision)
        for month, flows in zip(result.months, annual.months):
            self.assertEqual((month.actual.flows, month.scenario.flows), (flows.actual, flows.scenario))
        self.assertEqual((result.year_actual.flows, result.year_scenario.flows), (annual.year_actual, annual.year_scenario))
        periods = [*(m.actual for m in result.months), *(m.scenario for m in result.months), result.year_actual,
                   result.year_scenario]
        for period in periods:  # exact types: an int is never a float or a bool, a rate is a Decimal with one decimal
            for value in (period.activity_count, period.target_minor, period.spending_budget_minor,
                          period.remaining_budget_minor):
                self.assertTrue(value is None or type(value) is int, repr(value))
            self.assertTrue(period.savings_rate is None or (type(period.savings_rate) is Decimal
                                                            and period.savings_rate.as_tuple().exponent == -1))
            self.assertIn(period.status, reports.GOAL_STATUSES)
        if not result.include_planned:
            self.assertTrue(all(m.scenario == m.actual for m in result.months))
            self.assertEqual(result.year_scenario, result.year_actual)
        return result

    def assertSavingsRefused(self, code: str, connection, field: str | None = None, **arguments) -> StorageError:
        arguments.setdefault("year", 2026)
        arguments.setdefault("as_of_date", R)
        before = state(connection)
        with self.assertRaises(StorageError) as caught:
            reports.read_savings_report(connection, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(state(connection), before, "a refused read changed something")
        self.assertFalse(connection.in_transaction, "a refused read left a transaction open")
        return caught.exception

    @staticmethod
    def values(period: reports.GoalPeriod) -> tuple:
        """I, U, N, C, status, T, B, R, rate."""
        return (period.flows.total_in_minor, period.flows.total_out_minor, period.flows.total_net_minor,
                period.activity_count, period.status, period.target_minor, period.spending_budget_minor,
                period.remaining_budget_minor, period.savings_rate)

    def income(self, connection, product_id: str, amount: int, day: str) -> str:
        return self.add(connection, product_id, "income", amount, day)


class ExampleA(SavingsTestCase):
    def test_a_fixed_goal_with_empty_months(self) -> None:
        db, ids = self.new_profile([goal(mode="fixed", fixed=50_000)])
        p = ids["P"]
        self.income(db, p, 200_000, "2026-01-05")
        self.expense(db, p, 120_000, "2026-01-20")
        self.expense(db, p, 10_000, "2026-02-10")  # February: spending without income
        result = self.read_goals(db, p)
        self.assertEqual(result.goal, reports.SavingsGoal("fixed", 0, 50_000))
        self.assertEqual(self.values(result.months[0].actual),
                         (200_000, 120_000, 80_000, 2, "on_track", 50_000, 150_000, 30_000, Decimal("40.0")))
        self.assertEqual(self.values(result.months[1].actual),
                         (0, 10_000, -10_000, 1, "over_budget", 50_000, -50_000, -60_000, None))
        for month in result.months[2:]:
            self.assertEqual(self.values(month.actual), EMPTY)  # no goal in an empty month, also with a fixed goal
        self.assertEqual(self.values(result.year_actual),
                         (200_000, 130_000, 70_000, 3, "over_budget", 100_000, 100_000, -30_000, Decimal("35.0")))

    def test_eight_active_months_give_eight_goals_not_twelve(self) -> None:
        db, ids = self.new_profile([goal(mode="fixed", fixed=50_000)])
        for month in range(1, 9):
            self.expense(db, ids["P"], 1, f"2026-{month:02d}-15")
        year = self.read_goals(db, ids["P"]).year_actual
        self.assertEqual((year.target_minor, year.spending_budget_minor, year.remaining_budget_minor),
                         (400_000, -400_000, -400_008))

    def test_income_below_the_fixed_goal_and_a_remaining_budget_of_zero(self) -> None:
        db, ids = self.new_profile([goal(mode="fixed", fixed=50_000)])
        self.income(db, ids["P"], 30_000, "2026-04-01")
        self.income(db, ids["P"], 100_000, "2026-05-01")
        self.expense(db, ids["P"], 50_000, "2026-05-02")
        result = self.read_goals(db, ids["P"])
        self.assertEqual(self.values(result.months[3].actual),
                         (30_000, 0, 30_000, 1, "over_budget", 50_000, -20_000, -20_000, Decimal("100.0")))
        self.assertEqual(self.values(result.months[4].actual),
                         (100_000, 50_000, 50_000, 2, "on_track", 50_000, 50_000, 0, Decimal("50.0")))  # R = 0


class ExampleB(SavingsTestCase):
    def test_a_percentage_goal_rounded_per_month(self) -> None:
        db, ids = self.new_profile([goal(mode="percentage", bps=5_000)])
        p = ids["P"]
        self.income(db, p, 1, "2026-01-10")
        self.income(db, p, 1, "2026-02-10")
        self.expense(db, p, 1, "2026-03-10")
        result = self.read_goals(db, p)
        for month in (0, 1):
            self.assertEqual(self.values(result.months[month].actual),
                             (1, 0, 1, 1, "on_track", 1, 0, 0, Decimal("100.0")))  # 0.5 rounds up to 1
        self.assertEqual(self.values(result.months[2].actual), (0, 1, -1, 1, "no_income", None, None, None, None))
        self.assertEqual(self.values(result.year_actual),
                         (2, 1, 1, 3, "over_budget", 2, 0, -1, Decimal("50.0")))  # T = 1 + 1, not 50% of 2 = 1

    def test_half_up_targets_and_an_active_goal_of_zero(self) -> None:
        cases = {"Three": (5_000, 3, 2), "Thirty": (3_000, 12_345, 3_704), "Tiny": (1, 1, 0),
                 "All": (10_000, 777, 777), "Minimum": (1, 5_000, 1)}
        db, ids = self.new_profile([goal(name, mode="percentage", bps=bps) for name, (bps, _, _) in cases.items()])
        for name, (_, income, _) in cases.items():
            self.income(db, ids[name], income, "2026-06-01")
        for name, (_, income, target) in cases.items():
            with self.subTest(case=name):
                june = self.read_goals(db, ids[name]).months[5].actual
                self.assertEqual((june.target_minor, june.spending_budget_minor, june.status),
                                 (target, income - target, "on_track"))  # T = 0 is a goal, not "none"

    def test_savings_rates_with_exact_ties_signs_and_large_values(self) -> None:
        cases = {"UpTie": (2_000, 1_999, "0.1"), "DownTie": (2_000, 2_001, "-0.1"), "Zero": (2_000, 2_000, "0.0"),
                 "TinyLoss": (100_000, 100_001, "0.0"), "Huge": (1, ROW_MAX, "-999999999999900.0"),
                 "Third": (3, 2, "33.3"), "TwoThirds": (3, 1, "66.7")}
        db, ids = self.new_profile([goal(name, mode="percentage", bps=1) for name in cases])
        for name, (income, spent, _) in cases.items():
            self.income(db, ids[name], income, "2026-07-01")
            self.expense(db, ids[name], spent, "2026-07-02")
        for name, (_, _, rate) in cases.items():
            with self.subTest(case=name):
                with localcontext() as context:  # a hostile environment context must not change the exact rate
                    context.prec, context.rounding = 2, ROUND_FLOOR
                    july = self.read_goals(db, ids[name]).months[6].actual
                self.assertEqual(str(july.savings_rate), rate)  # "0.0", never "-0.0"

    def test_the_year_rate_is_weighted_by_income_not_a_mean_of_months(self) -> None:
        db, ids = self.new_profile([goal(mode="percentage", bps=1_000)])
        self.income(db, ids["P"], 100_000, "2026-01-01")  # January: rate 100.0
        self.income(db, ids["P"], 100, "2026-02-01")
        self.expense(db, ids["P"], 100, "2026-02-02")  # February: rate 0.0; mean 50.0
        result = self.read_goals(db, ids["P"])
        self.assertEqual([result.months[0].actual.savings_rate, result.months[1].actual.savings_rate,
                          result.year_actual.savings_rate], [Decimal("100.0"), Decimal("0.0"), Decimal("99.9")])


class ExampleC(SavingsTestCase):
    def test_transfers_count_deductions_never_do(self) -> None:
        db, ids = self.new_profile([goal("A", mode="percentage", bps=3_000), goal("B", mode="percentage", bps=3_000)])
        a, b = ids["A"], ids["B"]
        self.income(db, a, 100_000, "2026-01-05")
        self.expense(db, a, 10_000, "2026-01-06", deduction=2_000)
        self.transfer(db, a, b, 30_000, "2026-01-20")
        self.assertEqual(self.values(self.read_goals(db, a).months[0].actual),
                         (100_000, 40_000, 60_000, 3, "on_track", 30_000, 70_000, 30_000, Decimal("60.0")))
        self.assertEqual(self.values(self.read_goals(db, b).months[0].actual),
                         (30_000, 0, 30_000, 1, "on_track", 9_000, 21_000, 21_000, Decimal("100.0")))
        global_flows = reports.read_annual_report(db, year=2026, as_of_date=R).months[0].actual
        # The annual report, unchanged
        self.assertEqual((global_flows.income_minor, global_flows.total_in_minor), (100_000, None))

    def test_a_side_in_the_next_month_and_a_disabled_goal(self) -> None:
        db, ids = self.new_profile([goal("A", mode="percentage", bps=3_000), goal("B")])  # B: mode none
        self.transfer(db, ids["A"], ids["B"], 30_000, "2026-01-20", in_day="2026-02-02")
        self.income(db, ids["B"], 500, "2026-03-01")
        self.expense(db, ids["B"], 500, "2026-03-02")  # I = U with two rows: an active month, net zero
        result = self.read_goals(db, ids["B"])
        self.assertEqual(self.values(result.months[0].actual), EMPTY)
        self.assertEqual(self.values(result.months[1].actual),
                         (30_000, 0, 30_000, 1, "not_applicable", None, None, None, None))
        self.assertEqual(self.values(result.months[2].actual), (500, 500, 0, 2, "not_applicable", None, None, None,
                                                                None))
        self.assertEqual(result.year_actual.status, "not_applicable")
        self.assertEqual(self.read_goals(db, ids["A"]).months[0].actual.flows.total_out_minor, 30_000)
        # the out side stays in January: A has nothing in February
        self.assertEqual(self.read_goals(db, ids["A"]).months[1].actual.status, "no_data")


    def test_a_month_with_zero_net_is_active_under_a_goal(self) -> None:
        db, ids = self.new_profile([goal(mode="percentage", bps=3_000)])
        self.income(db, ids["P"], 500, "2026-10-01")
        self.expense(db, ids["P"], 500, "2026-10-02")  # N = 0, but two rows: the month has activity
        self.assertEqual(self.values(self.read_goals(db, ids["P"]).months[9].actual),
                         (500, 500, 0, 2, "over_budget", 150, 350, -150, Decimal("0.0")))


class ExampleD(SavingsTestCase):
    def test_actual_and_scenario_in_december(self) -> None:
        db, ids = self.new_profile([goal(mode="percentage", bps=3_000), goal("Q")])
        p = ids["P"]
        self.income(db, p, 250_000, "2026-12-05")
        self.expense(db, p, 140_000, "2026-12-07")
        self.plan(db, p, 30_000, "2026-12-15")
        self.plan(db, p, -50_000, "2026-12-20")
        self.plan(db, p, -7_000, "2026-11-24")  # expired on R
        matched = self.plan(db, p, -9_000, "2026-12-10")
        late = self.expense(db, p, 9_500, "2027-01-03")
        plans.match_plan(db, storage.read_revision(db), planned_id=matched, transaction_id=late,
                         accept_differences=True)
        self.plan(db, p, -4_000, "2027-01-15")  # pending, outside 2026
        self.plan(db, p, 1_000, R)  # pending today: November becomes active in the scenario only
        result = self.read_goals(db, p, include_planned=True)
        december = result.months[11]
        self.assertEqual(self.values(december.actual),
                         (250_000, 140_000, 110_000, 2, "on_track", 75_000, 175_000, 35_000, Decimal("44.0")))
        self.assertEqual(self.values(december.scenario),
                         (280_000, 190_000, 90_000, 4, "on_track", 84_000, 196_000, 6_000, Decimal("32.1")))
        november = result.months[10]
        self.assertEqual(self.values(november.actual), EMPTY)
        self.assertEqual(self.values(november.scenario),
                         (1_000, 0, 1_000, 1, "on_track", 300, 700, 700, Decimal("100.0")))
        without = self.read_goals(db, p)
        self.assertEqual([m.actual for m in without.months], [m.actual for m in result.months])

    def test_planned_transfer_sides_openings_and_other_years(self) -> None:
        db, ids = self.new_profile([goal(mode="fixed", fixed=100, opening_date="2027-06-01",
                                         opening_balance_minor=900_000), goal("Q")])
        p, q = ids["P"], ids["Q"]
        self.income(db, p, 5_000, "2026-03-01")  # before the opening (in 2027): still a flow
        pair = plans.save_planned_transfer(db, storage.read_revision(db), from_product_id=p, to_product_id=q,
                                           amount_minor=2_000, out_date="2026-11-30", in_date="2026-12-02",
                                           out_description="Giro", in_description="Giro")
        received = self.income(db, q, 2_000, "2026-12-02")
        plans.match_plan(db, storage.read_revision(db), planned_id=pair.in_planned_id, transaction_id=received,
                         accept_differences=False)
        result = self.read_goals(db, p, include_planned=True)
        self.assertEqual(self.values(result.months[2].actual),
                         (5_000, 0, 5_000, 1, "on_track", 100, 4_900, 4_900, Decimal("100.0")))
        self.assertEqual(self.values(result.months[10].scenario),
                         (0, 2_000, -2_000, 1, "over_budget", 100, -100, -2_100, None))  # the pending out side
        self.assertEqual(self.read_goals(db, p, year=2025, include_planned=True).year_scenario.status, "no_data")
        self.assertEqual(self.read_goals(db, p, year=2027, include_planned=True).year_actual.status, "no_data")


class InputsConfigurationAndDamage(SavingsTestCase):
    def test_bad_inputs_are_refused_before_reading(self) -> None:
        db, ids = self.new_profile([goal()])
        for arguments, field in (({"product_id": None}, "product_id"), ({"product_id": "ABC"}, "product_id"),
                                 ({"year": True}, "year"), ({"year": "2026"}, "year"), ({"year": 2200}, "year"),
                                 ({"as_of_date": "2026-02-30"}, "as_of_date"),
                                 ({"include_planned": 1}, "include_planned")):
            with self.subTest(arguments=arguments):
                arguments.setdefault("product_id", ids["P"])
                self.assertSavingsRefused("data.invalid", db, field, **arguments)
        self.assertSavingsRefused("data.invalid", db, "product_id", product_id="0" * 32)
        self.assertEqual(self.read_goals(db, ids["P"], year=1900).year_actual.status, "no_data")

    def test_the_current_goal_applies_and_a_change_is_read_at_the_next_revision(self) -> None:
        db, ids = self.new_profile([goal(mode="percentage", bps=2_000)])
        self.income(db, ids["P"], 10_000, "2026-02-01")
        first = self.read_goals(db, ids["P"])
        self.assertEqual((first.goal, first.months[1].actual.target_minor),
                         (reports.SavingsGoal("percentage", 2_000, 0), 2_000))
        settings.save_settings(db, storage.read_revision(db), product_layout=ProductLayout(
            groups=[], ungrouped_position=0, ungrouped_products=[goal(mode="fixed", fixed=777, id=ids["P"])]))
        second = self.read_goals(db, ids["P"])
        self.assertEqual((second.revision, second.goal, second.months[1].actual.target_minor),
                         (first.revision + 1, reports.SavingsGoal("fixed", 0, 777), 777))

    def test_a_stored_goal_that_breaks_the_goal_rule_is_refused_not_guessed(self) -> None:
        db, ids = self.new_profile([goal(mode="percentage", bps=100)])
        for label, values in (("percentage with 0 bps", ("percentage", 0, 0)), ("fixed with 0", ("fixed", 0, 0)),
                              ("none with a value", ("none", 0, 5))):
            with self.subTest(label):
                storage.write(db, storage.read_revision(db), lambda c, v=values: c.execute(
                    "UPDATE products SET savings_mode = ?, savings_bps = ?, savings_fixed_minor = ? WHERE id = ?",
                    (*v, ids["P"])))  # test-only SQL: the schema allows it, the goal rule of save_settings does not
                self.assertSavingsRefused("profile.damaged", db, product_id=ids["P"])


class Limits(SavingsTestCase):
    @staticmethod
    def rows(total: int, sign: int) -> list[int]:
        full, rest = divmod(total, ROW_MAX)
        return [sign * ROW_MAX] * full + ([sign * rest] if rest else [])

    def test_a_large_exact_intermediate_and_a_derived_amount_past_the_limit(self) -> None:
        db, ids = self.new_profile([goal("Pct", mode="percentage", bps=10_000), goal("Fix", mode="fixed",
                                                                                    fixed=ROW_MAX)])
        self.bulk(db, ids["Pct"], self.rows(LIMIT, +1), "2026-01-10")  # I * bps is about 9e19: exact in Python
        january = self.read_goals(db, ids["Pct"]).months[0].actual
        self.assertEqual((january.target_minor, january.spending_budget_minor, january.remaining_budget_minor),
                         (LIMIT, 0, 0))
        self.bulk(db, ids["Fix"], self.rows(LIMIT - ROW_MAX, -1), "2026-02-10")  # R = -10^13 - U = -LIMIT exactly
        self.assertEqual(self.read_goals(db, ids["Fix"]).months[1].actual.remaining_budget_minor, -LIMIT)
        self.bulk(db, ids["Fix"], [-1], "2026-02-11")  # R = -LIMIT - 1 while I, U and T are valid
        self.assertSavingsRefused("amount.aggregate_limit", db, product_id=ids["Fix"])

    def test_an_extreme_negative_rate_stays_exact(self) -> None:
        # I = 1, U = LIMIT - 1: the rate is -(LIMIT - 2) * 100 %, far beyond what a float keeps to one decimal.
        db, ids = self.new_profile([goal(mode="fixed", fixed=1)])
        self.income(db, ids["P"], 1, "2026-09-01")
        self.bulk(db, ids["P"], self.rows(LIMIT - 1, -1), "2026-09-02")
        september = self.read_goals(db, ids["P"]).months[8].actual
        self.assertEqual(september.savings_rate, Decimal("-900719925474098900.0"))
        self.assertEqual(str(september.savings_rate), "-900719925474098900.0")

    def test_only_the_year_past_the_limit(self) -> None:
        db, ids = self.new_profile([goal(mode="fixed", fixed=ROW_MAX)])
        self.bulk(db, ids["P"], self.rows(4_500_000_000_000_000, -1), "2026-01-10")
        self.bulk(db, ids["P"], self.rows(4_500_000_000_000_000, -1), "2026-02-10")
        # Each month R = -1e13 - 4.5e15 (valid); U_year = 9e15 (valid), T_year = 2e13: R_year = -9.02e15, past it.
        self.assertLessEqual(9_000_000_000_000_000, LIMIT)
        self.assertSavingsRefused("amount.aggregate_limit", db, product_id=ids["P"])

    def test_a_sum_overflow_becomes_the_aggregate_limit_and_other_errors_pass(self) -> None:
        db, ids = self.new_profile([goal(mode="fixed", fixed=100)])
        for message, expected in (("integer overflow", StorageError), ("disk I/O error", sqlcipher3.OperationalError)):
            with self.subTest(message=message):
                failing = FailingSumConnection(db, sqlcipher3.OperationalError(message))
                with self.assertRaises(expected) as caught:
                    reports.read_savings_report(failing, product_id=ids["P"], year=2026, as_of_date=R)
                if expected is StorageError:
                    self.assertEqual(caught.exception.code, "amount.aggregate_limit")
                self.assertEqual(failing.statements[-1], "ROLLBACK")
                self.assertFalse(db.in_transaction)
        self.assertEqual(self.read_goals(db, ids["P"]).year_actual.status, "no_data")


class Snapshot(SavingsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([goal(mode="percentage", bps=1_000)])
        self.product = ids["P"]
        self.income(self.p, self.product, 10_000, "2026-11-20")
        self.plan(self.p, self.product, -300, "2026-12-01")

    def test_one_read_transaction_with_a_few_selects(self) -> None:
        statements: list[str] = []
        reports.read_savings_report(RecordingAllStatements(self.p, statements), product_id=self.product, year=2026,
                                    as_of_date=R, include_planned=True)
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        self.assertLessEqual(len(statements), 2 + 5)  # revision, currency, goal, real and planned sums

    def test_repeated_reads_agree(self) -> None:
        self.assertEqual(self.read_goals(self.p, self.product, include_planned=True),
                         self.read_goals(self.p, self.product, include_planned=True))

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.p.execute("BEGIN")
        self.p.execute("UPDATE products SET savings_bps = 5000")
        with self.assertRaises(StorageError) as caught:
            reports.read_savings_report(self.p, product_id=self.product, year=2026, as_of_date=R)
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.p.in_transaction)
        self.assertEqual(self.p.execute("SELECT savings_bps FROM products").fetchone()[0], 5000)
        self.p.execute("ROLLBACK")
        self.assertEqual(self.read_goals(self.p, self.product).goal.bps, 1_000)

    def test_a_concurrent_goal_change_cannot_slip_into_the_snapshot(self) -> None:
        other = profiles.open_profile(self.lock, self.profile_of(self.p), self.password)
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        revision, before, attempt = storage.read_revision(self.p), self.read_goals(self.p, self.product), []
        original = storage.read_revision
        changed = ProductLayout(groups=[], ungrouped_position=0,
                                ungrouped_products=[goal(mode="fixed", fixed=5, id=self.product)])

        def read_revision_then_write(db):
            value = original(db)
            if db is not self.p:
                return value
            try:
                settings.save_settings(other, value, product_layout=changed)
                attempt.append("committed")
            except Exception as error:  # the expected refusal of the concurrent commit
                attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_write):
            result = reports.read_savings_report(self.p, product_id=self.product, year=2026, as_of_date=R)
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)  # goal and flows of ONE revision
        settings.save_settings(other, revision, product_layout=changed)  # after the read the same write goes on
        after = self.read_goals(self.p, self.product)
        self.assertEqual((after.revision, after.goal.mode, after.months[10].actual.target_minor),
                         (revision + 1, "fixed", 5))

    def test_an_error_after_the_goal_was_read_returns_nothing(self) -> None:
        failing = FailingStatement(self.p, "FROM transactions", sqlcipher3.OperationalError("disk I/O error"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
            reports.read_savings_report(failing, product_id=self.product, year=2026, as_of_date=R)
        self.assertTrue(any("FROM products" in s for s in failing.statements))  # the goal had been read
        self.assertEqual(failing.statements[-1], "ROLLBACK")
        failing = FailingStatement(self.p, "BEGIN", sqlcipher3.OperationalError("database is locked"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "database is locked"):
            reports.read_savings_report(failing, product_id=self.product, year=2026, as_of_date=R)
        self.assertEqual(failing.statements, ["BEGIN"])
        self.assertFalse(self.p.in_transaction)
        self.assertEqual(self.read_goals(self.p, self.product).months[10].actual.target_minor, 1_000)

    def test_the_encrypted_file_is_unchanged_by_reads(self) -> None:
        profile_id = self.profile_of(self.p)
        path = self.data_dir / "profiles" / f"{profile_id}.db"
        self.p.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.p = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.p.close)
        self.read_goals(self.p, self.product, include_planned=True)
        self.p.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.p = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.p.close)

    def profile_of(self, connection) -> str:
        (file_name,) = [row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"]
        return file_name.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".db")


if __name__ == "__main__":
    unittest.main()
