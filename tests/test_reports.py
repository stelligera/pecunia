"""Tests of the monthly and annual flow report (`pecunia.reports.read_annual_report`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_reports -v

Every test uses real encrypted SQLCipher profiles under the instance lock (helpers of `tests/test_balances.py`).
Groups and products come from `settings.save_settings`, movements and transfers from the ledger, planned items and
matches from `pecunia.plans`. Test-only SQL is used only for the many large rows of the limit tests (each within the
schema limit). Every expected number is written by hand from the documented rules (amounts in cents).
"""

from __future__ import annotations

import dataclasses
import hashlib
import secrets
import unittest
from unittest import mock

import sqlcipher3

from pecunia import ledger, plans, profiles, reports, settings, storage
from pecunia.settings import CategoryInput, GroupInput, ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_balances import LIMIT, ROW_MAX, BalancesTestCase, FailingSumConnection, state
from tests.test_import_commit import RecordingAllStatements

R = "2026-11-25"
OLD_TIME = "2026-11-21T09:00:00Z"
ZERO = reports.FlowTotals(0, 0, 0, 0, 0, 0, None, None, None)


class ReportTestCase(BalancesTestCase):
    def report(self, connection, year: int = 2026, **arguments) -> reports.AnnualReport:
        """Read; nothing may change, no transaction may stay open, and the result is well formed."""
        arguments.setdefault("as_of_date", R)
        before = state(connection)
        result = reports.read_annual_report(connection, year=year, **arguments)
        self.assertEqual(state(connection), before, "the report changed data, the revision or a counter")
        self.assertFalse(connection.in_transaction, "the report left a transaction open")
        self.assertIsInstance(result, reports.AnnualReport)
        self.assertEqual(result.revision, before[1])
        self.assertEqual((result.group_id, result.product_id, result.product_type),  # the scope applied, as asked
                         (arguments.get("group_id"), arguments.get("product_id"), arguments.get("product_type")))
        self.assertEqual([m.month for m in result.months], list(range(1, 13)))
        for kind in ("actual", "scenario"):  # the year is always the exact sum of its twelve months
            months = [getattr(m, kind) for m in result.months]
            year_totals = getattr(result, f"year_{kind}")
            for field in ("income_minor", "expense_minor", "transfer_in_minor", "transfer_out_minor",
                          "deduction_minor"):
                self.assertEqual(getattr(year_totals, field), sum(getattr(m, field) for m in months), field)
            for totals in [*months, year_totals]:
                self.assertEqual(totals.ordinary_net_minor, totals.income_minor - totals.expense_minor)
                for value in vars(totals).values():  # exact integers only: 100000.0 == 100000 would hide a REAL
                    self.assertTrue(value is None or type(value) is int, repr(value))
        if not result.include_planned:
            self.assertTrue(all(m.scenario == m.actual for m in result.months))
        return result

    def assertReportRefused(self, code: str, connection, field: str | None = None, **arguments) -> StorageError:
        arguments.setdefault("year", 2026)
        arguments.setdefault("as_of_date", R)
        before = state(connection)
        with self.assertRaises(StorageError) as caught:
            reports.read_annual_report(connection, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(state(connection), before, "a refused report changed something")
        self.assertFalse(connection.in_transaction, "a refused report left a transaction open")
        return caught.exception

    def grouped_profile(self, groups: dict[str, list[ProductInput]], ungrouped: list[ProductInput] = ()):
        """A fresh profile with `groups` (name -> products) and ungrouped products; returns (connection, ids)."""
        db, _ = self.new_profile([])
        settings.save_settings(db, storage.read_revision(db), product_layout=ProductLayout(
            groups=[GroupInput(name=name, products=products) for name, products in groups.items()],
            ungrouped_products=list(ungrouped), ungrouped_position=0))
        ids = dict(db.execute("SELECT name, id FROM products").fetchall())
        ids.update(dict(db.execute("SELECT name, id FROM product_groups").fetchall()))
        return db, ids

    @staticmethod
    def expense(connection, product_id: str, amount: int, day: str, deduction: int | None = None) -> str:
        return ledger.save_movement(connection, storage.read_revision(connection), product_id=product_id,
                                    kind="expense", amount_minor=amount, date=day, description="Spesa",
                                    deduction_minor=deduction).id

    @staticmethod
    def transfer(connection, from_product: str, to_product: str, amount: int, day: str,
                 in_day: str | None = None) -> ledger.SavedTransfer:
        saved = ledger.save_transfer(connection, storage.read_revision(connection), from_product_id=from_product,
                                     to_product_id=to_product, amount_minor=amount, date=day, description="Giro")
        if in_day is not None:
            ledger.update_transfer(connection, storage.read_revision(connection), transfer_id=saved.transfer_id,
                                   in_date=in_day)
        return saved

    @staticmethod
    def plan(connection, product_id: str, signed_amount: int, day: str) -> str:
        return plans.save_plan(connection, storage.read_revision(connection), product_id=product_id, date=day,
                               kind="income" if signed_amount > 0 else "expense", amount_minor=signed_amount,
                               description="Previsione").id

    @staticmethod
    def row(totals: reports.FlowTotals) -> tuple:
        """income, expense, ordinary net, transfer in, transfer out, deduction."""
        return (totals.income_minor, totals.expense_minor, totals.ordinary_net_minor, totals.transfer_in_minor,
                totals.transfer_out_minor, totals.deduction_minor)


class EmptyAndInputs(ReportTestCase):
    def test_a_profile_without_rows_gives_twelve_zero_months(self) -> None:
        db, _ = self.new_profile([], currency="CHF")
        result = self.report(db)
        self.assertEqual((result.revision, result.currency_code, result.year, result.as_of_date, result.include_planned,
                          result.group_id, result.product_id), (0, "CHF", 2026, R, False, None, None))
        self.assertEqual(result.months, tuple(reports.MonthFlows(m, ZERO, ZERO) for m in range(1, 13)))
        self.assertEqual((result.year_actual, result.year_scenario), (ZERO, ZERO))

    def test_an_existing_empty_group_gives_zeros_and_an_unknown_scope_is_refused(self) -> None:
        db, ids = self.grouped_profile({"Empty": [], "Bank": [ProductInput(name="A", type="checking")]})
        self.expense(db, ids["A"], 500, "2026-03-01")
        result = self.report(db, group_id=ids["Empty"])
        self.assertEqual((result.year_actual, result.group_id), (ZERO, ids["Empty"]))
        self.assertReportRefused("data.invalid", db, "group_id", group_id=secrets.token_hex(16))
        self.assertReportRefused("data.invalid", db, "product_id", product_id=secrets.token_hex(16))
        self.assertReportRefused("data.invalid", db, "product_id", product_id=ids["A"], group_id=ids["Bank"])

    def test_bad_inputs_are_refused_before_reading(self) -> None:
        db, _ = self.new_profile([])
        for arguments, field in (({"year": 1899}, "year"), ({"year": 2200}, "year"), ({"year": "2026"}, "year"),
                                 ({"year": True}, "year"), ({"year": 2026.0}, "year"), ({"year": None}, "year"),
                                 ({"as_of_date": "2026-02-30"}, "as_of_date"), ({"as_of_date": 20261125}, "as_of_date"),
                                 ({"include_planned": "yes"}, "include_planned"), ({"include_planned": 1},
                                                                                 "include_planned"),
                                 ({"group_id": "ABC"}, "group_id"), ({"product_id": 7}, "product_id")):
            with self.subTest(arguments=arguments):
                self.assertReportRefused("data.invalid", db, field, **arguments)
        self.assertEqual(self.report(db, year=1900).year_actual, ZERO)  # both ends of the domain are valid years
        self.assertEqual(self.report(db, year=2199).year_actual, ZERO)


class ExampleA(ReportTestCase):
    """January: income 1000.00 and expense 100.00 (deduction 20.00) on A; a transfer of 300.00 from A to B."""

    def fill(self, db, ids) -> ledger.SavedTransfer:
        ledger.save_movement(db, storage.read_revision(db), product_id=ids["A"], kind="income", amount_minor=100_000,
                             date="2026-01-10", description="Stipendio")
        self.expense(db, ids["A"], 10_000, "2026-01-12", deduction=2_000)
        return self.transfer(db, ids["A"], ids["B"], 30_000, "2026-01-20")

    def test_the_owner_table_for_each_scope(self) -> None:
        db, ids = self.grouped_profile({"OnlyA": [ProductInput(name="A", type="checking")],
                                        "OnlyB": [ProductInput(name="B", type="wallet")]})
        self.fill(db, ids)
        together, both = self.grouped_profile({"AB": [ProductInput(name="A", type="checking"),
                                                      ProductInput(name="B", type="wallet")]})
        self.fill(together, both)
        expected = {
            "global": (100_000, 10_000, 90_000, 30_000, 30_000, 2_000),
            "group with only A": (100_000, 10_000, 90_000, 0, 30_000, 2_000),
            "group with A and B": (100_000, 10_000, 90_000, 30_000, 30_000, 2_000),
            "product A": (100_000, 10_000, 90_000, 0, 30_000, 2_000),
            "product B": (0, 0, 0, 30_000, 0, 0),
        }
        results = {"global": self.report(db), "group with only A": self.report(db, group_id=ids["OnlyA"]),
                   "group with A and B": self.report(together, group_id=both["AB"]),
                   "product A": self.report(db, product_id=ids["A"]), "product B": self.report(db, product_id=ids["B"])}
        for scope, values in expected.items():
            with self.subTest(scope=scope):
                self.assertEqual(self.row(results[scope].months[0].actual), values)
                self.assertEqual(self.row(results[scope].year_actual), values)
                self.assertTrue(all(self.row(m.actual) == (0, 0, 0, 0, 0, 0) for m in results[scope].months[1:]))
        a, b = results["product A"].year_actual, results["product B"].year_actual
        self.assertEqual((a.total_in_minor, a.total_out_minor, a.total_net_minor), (100_000, 40_000, 60_000))
        self.assertEqual((b.total_in_minor, b.total_out_minor, b.total_net_minor), (30_000, 0, 30_000))
        self.assertIsNone(results["global"].year_actual.total_in_minor)  # only a single product has these
        self.assertEqual(self.report(db).year_actual.income_minor, 100_000)  # never +300.00 in the ordinary flows

    def test_sides_in_different_months_and_across_new_year(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="wallet")])
        self.transfer(db, ids["A"], ids["B"], 30_000, "2026-01-20", in_day="2026-02-03")
        result = self.report(db)
        self.assertEqual((self.row(result.months[0].actual), self.row(result.months[1].actual)),
                         ((0, 0, 0, 0, 30_000, 0), (0, 0, 0, 30_000, 0, 0)))
        self.transfer(db, ids["A"], ids["B"], 7_000, "2026-12-31", in_day="2027-01-01")
        self.assertEqual(self.row(self.report(db).months[11].actual), (0, 0, 0, 0, 7_000, 0))
        self.assertEqual(self.row(self.report(db, year=2027).months[0].actual), (0, 0, 0, 7_000, 0, 0))
        self.assertEqual(self.report(db, year=2027, product_id=ids["A"]).year_actual.transfer_out_minor, 0)

    def test_an_unlinked_transfer_is_read_by_its_current_kind(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="wallet")])
        saved = self.transfer(db, ids["A"], ids["B"], 30_000, "2026-05-05")
        ledger.unlink_transfer(db, storage.read_revision(db), transfer_id=saved.transfer_id)
        self.assertEqual(self.row(self.report(db).months[4].actual), (30_000, 30_000, 0, 0, 0, 0))

    def test_the_group_is_the_one_a_product_belongs_to_now(self) -> None:
        db, ids = self.grouped_profile({"G1": [ProductInput(name="A", type="checking")], "G2": []})
        self.expense(db, ids["A"], 900, "2026-06-01")
        self.assertEqual(self.report(db, group_id=ids["G1"]).year_actual.expense_minor, 900)
        layout = settings.read_settings(db).product_layout
        settings.save_settings(db, storage.read_revision(db), product_layout=ProductLayout(
            groups=[GroupInput(id=layout.groups[0].id, name="G1", products=[]),
                    GroupInput(id=layout.groups[1].id, name="G2", products=list(layout.groups[0].products))],
            ungrouped_products=[], ungrouped_position=0))
        self.assertEqual((self.report(db, group_id=ids["G1"]).year_actual.expense_minor,
                          self.report(db, group_id=ids["G2"]).year_actual.expense_minor), (0, 900))


class ExampleB(ReportTestCase):
    def test_pending_planned_items_in_the_scenario_only(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking")])
        p = ids["P"]
        ledger.save_movement(db, storage.read_revision(db), product_id=p, kind="income", amount_minor=250_000,
                             date="2026-12-05", description="Entrata")
        self.expense(db, p, 140_000, "2026-12-07", deduction=2_000)
        self.plan(db, p, 30_000, "2026-12-15")
        self.plan(db, p, -50_000, "2026-12-20")
        self.plan(db, p, -7_000, "2026-11-24")  # expired on R
        late = self.expense(db, p, 9_500, "2027-01-03")  # a real movement of another amount, day and year
        matched = self.plan(db, p, -9_000, "2026-12-10")  # created first: the match needs the new revision
        plans.match_plan(db, storage.read_revision(db), planned_id=matched, transaction_id=late,
                         accept_differences=True)
        self.plan(db, p, -4_000, "2027-01-15")  # pending, but outside 2026
        self.plan(db, p, -1_000, R)  # pending today: in November's scenario
        with_plans = self.report(db, include_planned=True)
        december = with_plans.months[11]
        self.assertEqual(self.row(december.actual), (250_000, 140_000, 110_000, 0, 0, 2_000))
        self.assertEqual(self.row(december.scenario), (280_000, 190_000, 90_000, 0, 0, 2_000))  # no planned deduction
        self.assertEqual(self.row(with_plans.months[10].scenario), (0, 1_000, -1_000, 0, 0, 0))
        self.assertEqual(self.row(with_plans.months[10].actual), (0, 0, 0, 0, 0, 0))
        without = self.report(db)
        self.assertEqual([m.actual for m in without.months], [m.actual for m in with_plans.months])
        self.assertTrue(all(m.scenario == m.actual for m in without.months))

    def test_the_scenario_keeps_the_scope_of_the_report(self) -> None:
        db, ids = self.grouped_profile({"G": [ProductInput(name="A", type="checking")]},
                                       ungrouped=[ProductInput(name="B", type="wallet")])
        self.plan(db, ids["A"], -100, "2026-12-01")
        self.plan(db, ids["B"], -1_000, "2026-12-01")
        self.assertEqual((self.report(db, include_planned=True).year_scenario.expense_minor,
                          self.report(db, include_planned=True, group_id=ids["G"]).year_scenario.expense_minor,
                          self.report(db, include_planned=True, product_id=ids["B"]).year_scenario.expense_minor),
                         (1_100, 100, 1_000))

    def test_past_and_future_years_follow_the_same_reference_day(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking")])
        self.plan(db, ids["P"], -300, "2025-06-01")  # before R: expired, never in a scenario
        self.plan(db, ids["P"], -400, "2030-06-01")  # after R: pending
        self.expense(db, ids["P"], 50, "2030-06-02")  # a real movement in a future year counts
        self.assertEqual(self.report(db, year=2025, include_planned=True).year_scenario, ZERO)
        future = self.report(db, year=2030, include_planned=True)
        self.assertEqual((future.year_actual.expense_minor, future.year_scenario.expense_minor), (50, 450))

    def test_a_similar_unmatched_item_stays_and_planned_transfer_sides_count_alone(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="wallet")])
        spent = self.expense(db, ids["A"], 400, "2026-12-01")
        matched = self.plan(db, ids["A"], -400, "2026-12-01")
        self.plan(db, ids["A"], -400, "2026-12-01")  # same values, not matched
        plans.match_plan(db, storage.read_revision(db), planned_id=matched, transaction_id=spent,
                         accept_differences=False)
        pair = plans.save_planned_transfer(db, storage.read_revision(db), from_product_id=ids["A"],
                                           to_product_id=ids["B"], amount_minor=600, out_date="2026-11-30",
                                           in_date="2026-12-02", out_description="Giro", in_description="Giro")
        received = ledger.save_movement(db, storage.read_revision(db), product_id=ids["B"], kind="income",
                                        amount_minor=600, date="2026-12-02", description="Arrivo").id
        plans.match_plan(db, storage.read_revision(db), planned_id=pair.in_planned_id, transaction_id=received,
                         accept_differences=False)  # the in side is matched; the out side is still pending
        result = self.report(db, include_planned=True)
        self.assertEqual(self.row(result.months[10].scenario), (0, 0, 0, 0, 600, 0))  # out side, November
        self.assertEqual(self.row(result.months[11].scenario), (600, 800, -200, 0, 0, 0))  # twin plan + real
        self.assertEqual(self.row(result.months[11].actual), (600, 400, 200, 0, 0, 0))
        on_dec = self.report(db, as_of_date="2026-12-01", include_planned=True)  # the out side is now expired
        self.assertEqual(self.row(on_dec.months[10].scenario), (0, 0, 0, 0, 0, 0))


class ExampleC(ReportTestCase):
    def test_openings_are_never_flows_and_never_limit_them(self) -> None:
        for label, opening in (("on 2026-12-01", {"opening_date": "2026-12-01", "opening_balance_minor": 500_000}),
                               ("none", {}), ("in a later year", {"opening_date": "2027-06-01",
                                                                  "opening_balance_minor": 500_000})):
            with self.subTest(opening=label):
                db, ids = self.new_profile([ProductInput(name="P", type="checking", **opening)])
                ledger.save_movement(db, storage.read_revision(db), product_id=ids["P"], kind="income",
                                     amount_minor=10_000, date="2026-11-10", description="Prima")
                self.expense(db, ids["P"], 5_000, "2026-12-20")
                self.plan(db, ids["P"], -3_000, "2026-11-28")
                result = self.report(db, include_planned=True)
                self.assertEqual(self.row(result.months[10].actual), (10_000, 0, 10_000, 0, 0, 0))
                self.assertEqual(self.row(result.months[10].scenario), (10_000, 3_000, 7_000, 0, 0, 0))
                self.assertEqual(self.row(result.months[11].actual), (0, 5_000, -5_000, 0, 0, 0))
                self.assertEqual(result.year_actual.income_minor, 10_000)  # never the 500000 opening


class TotalsAndBalanceReader(ReportTestCase):
    def test_months_leap_day_and_the_domain_ends(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking")])
        for amount, day in ((1, "2028-01-01"), (10, "2028-02-29"), (100, "2028-07-31"), (1_000, "2028-12-31"),
                            (5, "1900-01-01"), (7, "2199-12-31")):
            self.expense(db, ids["P"], amount, day)
        result = self.report(db, year=2028)
        self.assertEqual([m.actual.expense_minor for m in result.months],
                         [1, 10, 0, 0, 0, 0, 100, 0, 0, 0, 0, 1_000])
        self.assertEqual(result.year_actual.expense_minor, 1_111)
        self.assertEqual(self.report(db, year=1900).months[0].actual.expense_minor, 5)
        self.assertEqual(self.report(db, year=2199).months[11].actual.expense_minor, 7)

    def test_the_global_year_equals_the_balance_reader_totals_for_the_same_year(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking", opening_date="2026-06-01",
                                                 opening_balance_minor=1_000),
                                    ProductInput(name="B", type="wallet")])
        ledger.save_movement(db, storage.read_revision(db), product_id=ids["A"], kind="income", amount_minor=700,
                             date="2026-02-01", description="Prima dell'apertura")
        self.expense(db, ids["B"], 300, "2026-12-30")  # after R: counts in the totals
        self.expense(db, ids["B"], 9_999, "2025-12-31")  # another year
        self.transfer(db, ids["A"], ids["B"], 400, "2026-07-01")
        report = self.report(db)
        real_balances = ledger.read_balances(db, as_of_date=R, period_start="2026-01-01", period_end="2026-12-31")
        self.assertEqual((report.year_actual.income_minor, report.year_actual.expense_minor),
                         (real_balances.income_total_minor, real_balances.expense_total_minor))
        self.assertEqual((report.year_actual.income_minor, report.year_actual.expense_minor), (700, 300))
        self.assertEqual(report.revision, real_balances.revision)

    def test_deductions_never_change_the_expense_and_count_once(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking")])
        with_deduction = self.expense(db, ids["P"], 10_000, "2026-03-01", deduction=2_500)
        self.expense(db, ids["P"], 4_000, "2026-03-02")  # no deduction
        planned = self.plan(db, ids["P"], -10_000, "2026-03-01")
        plans.match_plan(db, storage.read_revision(db), planned_id=planned, transaction_id=with_deduction,
                         accept_differences=False)  # a match must not repeat it
        result = self.report(db, include_planned=True)
        self.assertEqual(self.row(result.months[2].actual), (0, 14_000, -14_000, 0, 0, 2_500))
        self.assertEqual(result.year_scenario.deduction_minor, 2_500)

    def test_categories_and_their_rules_never_repeat_a_flow(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking")])
        settings.save_settings(db, storage.read_revision(db), categories=[settings.CategoryInput(name="Casa")])
        (casa,) = db.execute("SELECT id FROM categories").fetchone()
        settings.save_settings(db, storage.read_revision(db), rules=[settings.RuleInput(pattern="a", category_id=casa),
                                                                     settings.RuleInput(pattern="b", category_id=casa)])
        ledger.save_movement(db, storage.read_revision(db), product_id=ids["P"], kind="expense", amount_minor=600,
                             date="2026-09-01", description="Affitto", category_id=casa)
        self.assertEqual(self.row(self.report(db).months[8].actual), (0, 600, -600, 0, 0, 0))

    def test_a_balance_beyond_the_limit_does_not_stop_a_valid_report(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking")])
        self.bulk(db, ids["P"], [ROW_MAX] * 901, "2025-01-01")  # balance 9.01e15: beyond 2^53 - 1
        with self.assertRaises(StorageError) as caught:
            ledger.read_balances(db, as_of_date=R)
        self.assertEqual(caught.exception.code, "amount.aggregate_limit")
        self.expense(db, ids["P"], 50, "2026-04-01")
        self.assertEqual(self.report(db).year_actual.expense_minor, 50)


JAN = "2027-01-15"  # reference day of the product type examples


def build_type_example(case: ReportTestCase):
    """The product type reference example, January 2027, reference day JAN, amounts in cents, all by the
    supported write APIs: A checking in group G, B prepaid card in G, C prepaid card without a group (opening day
    2027-01-31, after its rows), D wallet in group H; no cash product. Returns (connection, ids, category ids).

    Real January rows: A income 100000, expense 10000; B income 20000 described "Ricarica contanti" with no link
    (ordinary income), expense 15000 (deduction 3000, category "Carta", used by no other row); C income 30000,
    expense 5000 without a category; D income 40000, expense 7000; transfers A->B 30000 and B->C 5000.
    Pending planned items: B -2000 on JAN itself, C +3000, D -999 (another type), C +100 in February. Left out of
    every scenario: B -800 expired, C -5000 matched to C's real expense, B -2500 matched to a real B expense of
    2500 dated in March (outside the period)."""
    db, ids = case.grouped_profile(
        {"G": [ProductInput(name="A", type="checking"), ProductInput(name="B", type="prepaid_card")],
         "H": [ProductInput(name="D", type="wallet")]},
        ungrouped=[ProductInput(name="C", type="prepaid_card", opening_date="2027-01-31",
                                opening_balance_minor=900_000)])
    settings.save_settings(db, storage.read_revision(db), categories=[
        CategoryInput(name=name) for name in ("Stipendio", "Casa", "Rimborso", "Carta")])
    cat = dict(db.execute("SELECT name, id FROM categories").fetchall())
    a, b, c, d = ids["A"], ids["B"], ids["C"], ids["D"]

    def move(product: str, kind: str, amount: int, day: str, category: str | None = None,
             description: str = "Mov", deduction: int | None = None) -> str:
        return ledger.save_movement(db, storage.read_revision(db), product_id=product, kind=kind, amount_minor=amount,
                                    date=day, description=description, deduction_minor=deduction,
                                    category_id=None if category is None else cat[category]).id

    def plan(product: str, signed_amount: int, day: str, category: str | None = None) -> str:
        return plans.save_plan(db, storage.read_revision(db), product_id=product, date=day,
                               kind="income" if signed_amount > 0 else "expense", amount_minor=signed_amount,
                               category_id=None if category is None else cat[category], description="Previsione").id

    def match(planned_id: str, transaction_id: str) -> None:
        plans.match_plan(db, storage.read_revision(db), planned_id=planned_id, transaction_id=transaction_id,
                         accept_differences=True)

    move(a, "income", 100_000, "2027-01-02", "Stipendio")
    move(a, "expense", 10_000, "2027-01-03", "Casa")
    move(b, "income", 20_000, "2027-01-20", "Rimborso", description="Ricarica contanti")  # after JAN: still real
    move(b, "expense", 15_000, "2027-01-05", "Carta", deduction=3_000)
    move(c, "income", 30_000, "2027-01-04", "Stipendio")  # before C's opening day: still a flow
    c_expense = move(c, "expense", 5_000, "2027-01-06")
    move(d, "income", 40_000, "2027-01-07", "Stipendio")
    move(d, "expense", 7_000, "2027-01-08", "Casa")
    case.transfer(db, a, b, 30_000, "2027-01-09")
    case.transfer(db, b, c, 5_000, "2027-01-10")
    plan(b, -2_000, JAN, "Casa")
    plan(c, 3_000, "2027-01-25", "Stipendio")
    plan(d, -999, "2027-01-22")
    plan(c, 100, "2027-02-10", "Stipendio")
    plan(b, -800, "2027-01-10", "Casa")  # before JAN: expired
    match(plan(c, -5_000, "2027-01-16"), c_expense)
    match(plan(b, -2_500, "2027-01-28", "Casa"), move(b, "expense", 2_500, "2027-03-05", "Casa"))
    return db, ids, cat


def change_products(connection, change) -> None:
    """Save the current layout with `change(product)` applied to every product (its group stays the same)."""
    layout = settings.read_settings(connection).product_layout
    settings.save_settings(connection, storage.read_revision(connection), product_layout=ProductLayout(
        groups=[dataclasses.replace(g, products=[change(p) for p in g.products]) for g in layout.groups],
        ungrouped_products=[change(p) for p in layout.ungrouped_products],
        ungrouped_position=layout.ungrouped_position))


class ProductTypeScope(ReportTestCase):
    """Product type scope: the products of one current type, in any group or none, for real rows and planned items
    alike."""

    def setUp(self) -> None:
        super().setUp()
        self.conn, self.ids, self.cat = build_type_example(self)

    def test_the_owner_example_for_each_type(self) -> None:
        expected = {  # January: income, expense, ordinary net, transfer in, transfer out, deduction
            "prepaid_card": ((50_000, 20_000, 30_000, 35_000, 5_000, 3_000),
                             (53_000, 22_000, 31_000, 35_000, 5_000, 3_000)),
            "checking": ((100_000, 10_000, 90_000, 0, 30_000, 0), (100_000, 10_000, 90_000, 0, 30_000, 0)),
            "wallet": ((40_000, 7_000, 33_000, 0, 0, 0), (40_000, 7_999, 32_001, 0, 0, 0)),
            "cash": ((0, 0, 0, 0, 0, 0), (0, 0, 0, 0, 0, 0)),
        }
        for product_type, (actual, scenario) in expected.items():
            with self.subTest(product_type=product_type):
                result = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True,
                                     product_type=product_type)
                january = result.months[0]
                self.assertEqual((self.row(january.actual), self.row(january.scenario)), (actual, scenario))
                for totals in (*(m.actual for m in result.months), *(m.scenario for m in result.months),
                               result.year_actual, result.year_scenario):  # several products: no total_*
                    self.assertEqual((totals.total_in_minor, totals.total_out_minor, totals.total_net_minor),
                                     (None, None, None))
        cash = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True, product_type="cash")
        self.assertEqual((cash.currency_code, cash.months, cash.year_actual, cash.year_scenario),
                         ("EUR", tuple(reports.MonthFlows(m, ZERO, ZERO) for m in range(1, 13)), ZERO, ZERO))
        whole = self.report(self.conn, year=2027, as_of_date=JAN).months[0].actual
        self.assertEqual(self.row(whole), (190_000, 37_000, 153_000, 35_000, 35_000, 3_000))

    def test_the_card_receives_transfers_apart_from_its_income(self) -> None:
        """A received transfer is `transfer_in_minor` of the card, already inside `total_in_minor`;
        an income described "Ricarica" without a link stays ordinary income."""
        for name, row, totals in (("B", (20_000, 15_000, 5_000, 30_000, 5_000, 3_000), (50_000, 20_000, 30_000)),
                                  ("C", (30_000, 5_000, 25_000, 5_000, 0, 0), (35_000, 5_000, 30_000))):
            with self.subTest(product=name):
                january = self.report(self.conn, year=2027, as_of_date=JAN, product_id=self.ids[name]).months[0].actual
                self.assertEqual(self.row(january), row)
                self.assertEqual((january.total_in_minor, january.total_out_minor, january.total_net_minor), totals)
        income = self.conn.execute("SELECT kind, transfer_id FROM transactions WHERE description = 'Ricarica contanti'")
        self.assertEqual(income.fetchall(), [("income", None)])  # the reader classifies nothing by its text

    def test_the_types_split_the_whole_profile_every_month(self) -> None:
        """Each product has exactly one type, so the four types add up to the whole profile, field by field."""
        for include_planned in (False, True):
            whole = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=include_planned)
            parts = [self.report(self.conn, year=2027, as_of_date=JAN, include_planned=include_planned,
                                 product_type=product_type) for product_type in settings.PRODUCT_TYPES]
            for kind in ("actual", "scenario"):
                for index in range(13):  # twelve months and the year
                    def pick(report):
                        return getattr(report, f"year_{kind}") if index == 12 else getattr(report.months[index], kind)
                    with self.subTest(include_planned=include_planned, kind=kind, period=index + 1):
                        summed = [sum(values) for values in zip(*(self.row(pick(part)) for part in parts))]
                        self.assertEqual(summed, list(self.row(pick(whole))))

    def test_transfer_sides_in_other_months_and_planned_transfers_by_type(self) -> None:
        a, b, c = self.ids["A"], self.ids["B"], self.ids["C"]
        self.transfer(self.conn, a, c, 4_000, "2027-01-31", in_day="2027-02-01")  # between types, two months
        self.transfer(self.conn, c, b, 600, "2027-02-27", in_day="2027-03-02")  # inside the type, two months
        plans.save_planned_transfer(self.conn, storage.read_revision(self.conn), from_product_id=b, to_product_id=a,
                                    amount_minor=700, out_date="2027-01-20", in_date="2027-02-02",
                                    out_description="Giro", in_description="Giro")
        cards = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True, product_type="prepaid_card")
        checking = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True, product_type="checking")
        self.assertEqual([(m.actual.transfer_in_minor, m.actual.transfer_out_minor) for m in cards.months[:3]],
                         [(35_000, 5_000), (4_000, 600), (600, 0)])
        self.assertEqual([(m.scenario.transfer_in_minor, m.scenario.transfer_out_minor) for m in cards.months[:3]],
                         [(35_000, 5_700), (4_000, 600), (600, 0)])  # the planned out side, on its own date
        self.assertEqual([(m.scenario.transfer_in_minor, m.scenario.transfer_out_minor) for m in checking.months[:3]],
                         [(0, 34_000), (700, 0), (0, 0)])
        for report in (cards, checking):  # a transfer is never ordinary income or expense of a type
            self.assertEqual((report.months[1].scenario.income_minor, report.months[1].scenario.expense_minor),
                             (100 if report is cards else 0, 0))

    def test_the_type_is_the_current_one_whatever_the_group(self) -> None:
        before = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True, product_type="prepaid_card")
        layout = settings.read_settings(self.conn).product_layout  # C (no group) moves into H, with the wallet
        settings.save_settings(self.conn, storage.read_revision(self.conn), product_layout=ProductLayout(
            groups=[layout.groups[0], dataclasses.replace(layout.groups[1], products=[*layout.groups[1].products,
                                                                                     *layout.ungrouped_products])],
            ungrouped_products=[], ungrouped_position=0))
        moved = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True, product_type="prepaid_card")
        self.assertEqual((moved.months, moved.revision), (before.months, before.revision + 1))
        change_products(self.conn, lambda p: dataclasses.replace(p, type="wallet") if p.name == "C" else p)
        cards = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True, product_type="prepaid_card")
        wallets = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True, product_type="wallet")
        self.assertEqual(self.row(cards.months[0].scenario), (20_000, 17_000, 3_000, 30_000, 5_000, 3_000))  # B alone
        self.assertEqual(self.row(wallets.months[0].actual), (70_000, 12_000, 58_000, 5_000, 0, 0))  # D and C

    def test_a_type_without_products_or_without_activity(self) -> None:
        db, ids = self.grouped_profile({"G": [ProductInput(name="Cash", type="cash")]})
        self.expense(db, ids["Cash"], 500, "2026-04-01")
        for product_type in ("checking", "prepaid_card", "wallet"):  # no products of these types
            with self.subTest(product_type=product_type):
                self.assertEqual(self.report(db, include_planned=True, product_type=product_type).year_scenario, ZERO)
        self.assertEqual(self.report(db, year=2025, product_type="cash").year_actual, ZERO)  # a product, no rows
        self.assertEqual(self.report(db, product_type="cash").year_actual.expense_minor, 500)

    def test_bad_types_and_combined_scopes_are_refused_before_reading(self) -> None:
        db, group, product = self.conn, self.ids["G"], self.ids["A"]
        for value in ("", "Cash", "CASH", " cash", "cash ", "prepaid", "carta prepagata", "Conto corrente",
                      "cash' OR '1'='1", "cash; DROP TABLE products", 1, 0, True, False, 1.0, b"cash", ["cash"],
                      ("cash",), {"cash"}):
            with self.subTest(product_type=value):
                statements: list[str] = []
                with self.assertRaises(StorageError) as caught:
                    reports.read_annual_report(RecordingAllStatements(db, statements), year=2027, as_of_date=JAN,
                                               product_type=value)
                self.assertEqual(caught.exception.code, "data.invalid")
                self.assertIn("'product_type'", str(caught.exception))
                self.assertEqual(statements, [])  # refused before any read
        for scope, field in (({"group_id": group, "product_type": "checking"}, "product_type"),
                             ({"product_id": product, "product_type": "checking"}, "product_type"),
                             ({"group_id": group, "product_id": product}, "product_id"),  # the annual report, unchanged
                             ({"group_id": group, "product_id": product, "product_type": "checking"}, "product_id"),
                             ({"group_id": secrets.token_hex(16), "product_type": "x"}, "product_type")):
            with self.subTest(scope=list(scope)):
                self.assertReportRefused("data.invalid", db, field, year=2027, as_of_date=JAN, **scope)
        # The annual report, unchanged
        self.assertReportRefused("data.invalid", db, "group_id", group_id=secrets.token_hex(16))
        self.assertReportRefused("data.invalid", db, "product_id", product_id=secrets.token_hex(16))
        self.assertEqual(self.report(db, year=2027, as_of_date=JAN).months[0].actual.income_minor, 190_000)

    def test_one_snapshot_for_the_type_and_the_sums(self) -> None:
        statements: list[str] = []
        reports.read_annual_report(RecordingAllStatements(self.conn, statements), year=2027, as_of_date=JAN,
                                   include_planned=True, product_type="prepaid_card")
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        self.assertLessEqual(len(statements), 2 + 4)  # revision, currency, real and planned sums
        self.assertFalse(any("prepaid_card" in s for s in statements), "the type must be a bound parameter")
        statements.clear()
        reports.read_annual_report(RecordingAllStatements(self.conn, statements), year=2027, as_of_date=JAN,
                                   product_type="prepaid_card")
        self.assertFalse(any("FROM planned" in s for s in statements), "planned items read without the scenario")

        (file_name,) = [row[2] for row in self.conn.execute("PRAGMA database_list") if row[1] == "main"]
        profile_id = file_name.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".db")
        other = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        revision, attempt, original = storage.read_revision(self.conn), [], storage.read_revision
        before = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True, product_type="prepaid_card")

        def to_wallet(product: ProductInput) -> ProductInput:
            return dataclasses.replace(product, type="wallet") if product.name == "C" else product

        def read_revision_then_retype(db):
            value = original(db)
            if db is self.conn:
                try:
                    change_products(other, to_wallet)
                    attempt.append("committed")
                except Exception as error:  # the expected refusal of the concurrent commit
                    attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_retype):
            result = reports.read_annual_report(self.conn, year=2027, as_of_date=JAN, include_planned=True,
                                                product_type="prepaid_card")
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)  # the type of C and the sums of ONE state
        change_products(other, to_wallet)  # after the read the same write goes on
        after = self.report(self.conn, year=2027, as_of_date=JAN, product_type="prepaid_card")
        self.assertEqual((after.revision, after.months[0].actual.income_minor), (revision + 1, 20_000))

    def test_the_caller_transaction_and_a_failing_read(self) -> None:
        self.conn.execute("BEGIN")
        self.conn.execute("UPDATE products SET type = 'cash'")
        with self.assertRaises(StorageError) as caught:
            reports.read_annual_report(self.conn, year=2027, as_of_date=JAN, product_type="cash")
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.conn.in_transaction)
        self.assertEqual(self.conn.execute("SELECT DISTINCT type FROM products").fetchall(), [("cash",)])
        self.conn.execute("ROLLBACK")
        failing = FailingStatement(self.conn, "FROM planned", sqlcipher3.OperationalError("disk I/O error"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
            reports.read_annual_report(failing, year=2027, as_of_date=JAN, include_planned=True,
                                       product_type="prepaid_card")
        self.assertEqual(failing.statements[-1], "ROLLBACK")
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(self.report(self.conn, year=2027, as_of_date=JAN, product_type="cash").year_actual, ZERO)

    def test_the_savings_report_keeps_its_own_flows(self) -> None:
        """The savings report still reads one product through the shared helper, with no type filter."""
        savings = reports.read_savings_report(self.conn, product_id=self.ids["B"], year=2027, as_of_date=JAN,
                                              include_planned=True)
        b = self.report(self.conn, year=2027, as_of_date=JAN, include_planned=True, product_id=self.ids["B"])
        self.assertEqual([m.actual.flows for m in savings.months], [m.actual for m in b.months])
        self.assertEqual([m.scenario.flows for m in savings.months], [m.scenario for m in b.months])


class Limits(ReportTestCase):
    """Exact integers at the aggregate limit 2^53 - 1 and one past it; rows by test-only SQL (each within 10^13)."""

    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([ProductInput(name="P", type="checking"), ProductInput(name="Q", type="cash")])
        self.product, self.other = ids["P"], ids["Q"]

    @staticmethod
    def rows(total: int, sign: int) -> list[int]:
        full, rest = divmod(total, ROW_MAX)
        return [sign * ROW_MAX] * full + ([sign * rest] if rest else [])

    def test_a_month_at_the_limit_and_one_past_it(self) -> None:
        self.bulk(self.p, self.product, self.rows(LIMIT, +1), "2026-03-10")
        self.assertEqual(self.report(self.p).months[2].actual.income_minor, LIMIT)
        self.bulk(self.p, self.product, [1], "2026-03-11")
        self.assertReportRefused("amount.aggregate_limit", self.p)
        self.assertEqual(self.report(self.p, year=2025).year_actual, ZERO)  # the connection is still usable

    def test_only_the_year_past_the_limit(self) -> None:
        half = LIMIT // 2 + 1  # each month fits, their sum does not
        self.bulk(self.p, self.product, self.rows(half, -1), "2026-01-10")
        self.bulk(self.p, self.product, self.rows(half, -1), "2026-02-10")
        self.assertReportRefused("amount.aggregate_limit", self.p)

    def test_a_product_total_past_the_limit_with_its_parts_inside(self) -> None:
        self.bulk(self.p, self.product, self.rows(LIMIT, +1), "2026-05-01")  # income = LIMIT
        self.transfer(self.p, self.other, self.product, 1, "2026-05-02")  # transfer in 1: total in LIMIT + 1
        self.assertEqual(self.report(self.p).months[4].actual.income_minor, LIMIT)  # global: no total_in
        self.assertReportRefused("amount.aggregate_limit", self.p, product_id=self.product)

    def test_rows_of_other_types_never_count_toward_the_limit_of_a_type(self) -> None:
        self.bulk(self.p, self.product, self.rows(LIMIT, +1), "2026-04-01")  # checking P: income at the limit
        self.bulk(self.p, self.other, self.rows(LIMIT, +1), "2026-04-02")  # cash Q: the same again
        self.assertReportRefused("amount.aggregate_limit", self.p)  # the whole profile is past it
        for product_type in ("checking", "cash"):
            self.assertEqual(self.report(self.p, product_type=product_type).months[3].actual.income_minor, LIMIT)
        self.bulk(self.p, self.other, [1], "2026-04-03")
        self.assertReportRefused("amount.aggregate_limit", self.p, product_type="cash")  # the type itself past it
        self.assertEqual(self.report(self.p, product_type="checking").year_actual.income_minor, LIMIT)
        failing = FailingSumConnection(self.p, sqlcipher3.OperationalError("integer overflow"))  # simulated overflow
        with self.assertRaises(StorageError) as caught:
            reports.read_annual_report(failing, year=2026, as_of_date=R, product_type="checking")
        self.assertEqual((caught.exception.code, failing.statements[-1]), ("amount.aggregate_limit", "ROLLBACK"))

    def test_large_exact_values_and_a_big_negative_net(self) -> None:
        self.bulk(self.p, self.product, self.rows(LIMIT, -1), "2026-08-01")
        august = self.report(self.p).months[7].actual
        self.assertEqual((august.expense_minor, august.ordinary_net_minor), (LIMIT, -LIMIT))
        self.assertIs(type(august.expense_minor), int)

    def test_a_sum_overflow_becomes_the_aggregate_limit_and_other_errors_pass(self) -> None:
        # SQLite stops a SUM of integers beyond 64 bits (shown by tests/test_balances.py on this runtime); 922337
        # rows would be needed here, so the reader's handling is proven with a test double on the real connection.
        for message, expected in (("integer overflow", StorageError), ("disk I/O error", sqlcipher3.OperationalError)):
            with self.subTest(message=message):
                failing = FailingSumConnection(self.p, sqlcipher3.OperationalError(message))
                with self.assertRaises(expected) as caught:
                    reports.read_annual_report(failing, year=2026, as_of_date=R)
                if expected is StorageError:
                    self.assertEqual(caught.exception.code, "amount.aggregate_limit")
                self.assertEqual(failing.statements[-1], "ROLLBACK")
                self.assertFalse(self.p.in_transaction)
        self.assertEqual(self.report(self.p).year_actual, ZERO)


class Snapshot(ReportTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.grouped_profile({"G": [ProductInput(name="P", type="checking")]})
        self.product, self.group = ids["P"], ids["G"]
        self.expense(self.p, self.product, 1_000, "2026-11-20")
        self.plan(self.p, self.product, -300, "2026-12-01")

    def test_one_read_transaction_with_a_few_aggregate_selects(self) -> None:
        statements: list[str] = []
        reports.read_annual_report(RecordingAllStatements(self.p, statements), year=2026, as_of_date=R,
                                   include_planned=True, group_id=self.group)
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        # revision, currency, scope, real and planned sums: never one read per month or per movement
        self.assertLessEqual(len(statements), 2 + 5)

    def test_repeated_reads_agree(self) -> None:
        self.assertEqual(self.report(self.p, include_planned=True), self.report(self.p, include_planned=True))

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.p.execute("BEGIN")
        self.p.execute("UPDATE transactions SET description = 'Uncommitted'")
        with self.assertRaises(StorageError) as caught:
            reports.read_annual_report(self.p, year=2026, as_of_date=R)
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.p.in_transaction)
        self.assertEqual(self.p.execute("SELECT description FROM transactions").fetchone()[0], "Uncommitted")
        self.p.execute("ROLLBACK")
        self.assertEqual(self.report(self.p).year_actual.expense_minor, 1_000)

    def test_a_concurrent_write_cannot_slip_into_the_snapshot(self) -> None:
        other = profiles.open_profile(self.lock, self.profile_of(self.p), self.password)
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        revision, before, attempt = storage.read_revision(self.p), self.report(self.p, include_planned=True), []
        original = storage.read_revision

        def read_revision_then_write(db):
            value = original(db)
            if db is not self.p:
                return value
            try:
                self.expense(other, self.product, 77, "2026-11-21")
                attempt.append("committed")
            except Exception as error:  # the expected refusal of the concurrent commit
                attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_write):
            result = reports.read_annual_report(self.p, year=2026, as_of_date=R, include_planned=True)
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)
        self.assertFalse(other.in_transaction)
        self.expense(other, self.product, 77, "2026-11-21")  # after the read the same write goes on
        after = self.report(self.p)
        self.assertEqual((after.revision, after.months[10].actual.expense_minor), (revision + 1, 1_077))

    def test_an_error_while_reading_returns_nothing_and_ends_only_the_own_transaction(self) -> None:
        failing = FailingStatement(self.p, "FROM planned", sqlcipher3.OperationalError("disk I/O error"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
            reports.read_annual_report(failing, year=2026, as_of_date=R, include_planned=True)
        self.assertEqual(failing.statements[-1], "ROLLBACK")
        failing = FailingStatement(self.p, "BEGIN", sqlcipher3.OperationalError("database is locked"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "database is locked"):
            reports.read_annual_report(failing, year=2026, as_of_date=R)
        self.assertEqual(failing.statements, ["BEGIN"])
        self.assertFalse(self.p.in_transaction)
        self.assertEqual(self.report(self.p).year_actual.expense_minor, 1_000)

    def test_the_encrypted_file_is_unchanged_by_reads(self) -> None:
        profile_id = self.profile_of(self.p)
        path = self.data_dir / "profiles" / f"{profile_id}.db"
        self.p.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.p = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.p.close)
        self.report(self.p, include_planned=True, group_id=self.group)
        self.report(self.p, product_id=self.product)
        self.p.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.p = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.p.close)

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
