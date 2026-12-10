"""Tests of the ordinary income and expense by category (`pecunia.reports.read_category_report`), reconciled with the
ordinary flows of the annual report.

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_category_report -v

Every test uses real encrypted SQLCipher profiles under the instance lock (helpers of `tests/test_reports.py`).
Categories, groups and products come from `settings.save_settings`, movements and transfers from the ledger, planned
items and matches from `pecunia.plans`. Test-only SQL is used only for the many large rows of the limit tests (each
within the schema limit) and for one deliberately damaged row. Every expected number is written by hand; every read
is reconciled with the annual report's ordinary income and expense of the same period, scope, scenario and revision.
"""

from __future__ import annotations

import dataclasses
import hashlib
import secrets
import unittest
from unittest import mock

import sqlcipher3

from pecunia import ledger, plans, profiles, reports, settings, storage
from pecunia.settings import CategoryInput, GroupInput, ProductInput, ProductLayout, RuleInput
from pecunia.storage import StorageError
from tests.test_balances import LIMIT, ROW_MAX, FailingSumConnection, state
from tests.test_import_commit import RecordingAllStatements
from tests.test_reports import JAN, FailingStatement, ReportTestCase, build_type_example, change_products

R = "2026-11-25"
OLD_TIME = "2026-11-21T09:00:00Z"


class CategoryTestCase(ReportTestCase):
    def by_category(self, connection, year: int = 2026, reconcile: bool = True, **arguments) -> reports.CategoryReport:
        """Read; nothing may change, no transaction may stay open; totals, counts, order and the annual report must
        agree."""
        arguments.setdefault("as_of_date", R)
        before = state(connection)
        result = reports.read_category_report(connection, year=year, **arguments)
        self.assertEqual(state(connection), before, "the reader changed data, the revision or a counter")
        self.assertFalse(connection.in_transaction, "the reader left a transaction open")
        self.assertIsInstance(result, reports.CategoryReport)
        self.assertEqual((result.revision, result.year, result.month), (before[1], year, arguments.get("month")))
        self.assertEqual((result.group_id, result.product_id, result.product_type),  # the scope applied, as asked
                         (arguments.get("group_id"), arguments.get("product_id"), arguments.get("product_type")))
        keys = dict(connection.execute("SELECT id, name_key FROM categories").fetchall())
        for totals in (result.actual, result.scenario):
            flows = totals.categories
            self.assertEqual(totals.income_total_minor, sum(f.income_minor for f in flows))
            self.assertEqual(totals.expense_total_minor, sum(f.expense_minor for f in flows))
            self.assertEqual(totals.income_count, sum(f.income_count for f in flows))
            self.assertEqual(totals.expense_count, sum(f.expense_count for f in flows))
            unclassified = [f for f in flows if f.category_id is None]
            self.assertLessEqual(len(unclassified), 1)
            self.assertEqual(totals.unclassified_count, sum(f.income_count + f.expense_count for f in unclassified))
            self.assertEqual(len({f.category_id for f in flows}), len(flows))  # one row per id
            expected_order = sorted(flows, key=lambda f: (-f.expense_minor, f.category_id is None,
                                                          keys.get(f.category_id, ""), f.category_id or ""))
            self.assertEqual(list(flows), expected_order)
            for flow in flows:
                self.assertTrue(flow.income_count + flow.expense_count > 0, "a row without activity")
                self.assertEqual(flow.category_name is None, flow.category_id is None)
                for value in (flow.income_minor, flow.expense_minor, flow.income_count, flow.expense_count):
                    self.assertIs(type(value), int)
        if not result.include_planned:
            self.assertEqual(result.scenario, result.actual)
        # The annual report on the same revision: its ordinary income and expense, never its total_* fields
        if reconcile:
            annual = reports.read_annual_report(connection, year=year, as_of_date=arguments["as_of_date"],
                                             include_planned=arguments.get("include_planned", False),
                                             group_id=arguments.get("group_id"),
                                             product_id=arguments.get("product_id"),
                                             product_type=arguments.get("product_type"))
            self.assertEqual(annual.revision, result.revision)
            month = arguments.get("month")
            actual = annual.year_actual if month is None else annual.months[month - 1].actual
            scenario = annual.year_scenario if month is None else annual.months[month - 1].scenario
            self.assertEqual((result.actual.income_total_minor, result.actual.expense_total_minor),
                             (actual.income_minor, actual.expense_minor))
            self.assertEqual((result.scenario.income_total_minor, result.scenario.expense_total_minor),
                             (scenario.income_minor, scenario.expense_minor))
        return result

    def assertCategoryRefused(self, code: str, connection, field: str | None = None, **arguments) -> StorageError:
        arguments.setdefault("year", 2026)
        arguments.setdefault("as_of_date", R)
        before = state(connection)
        with self.assertRaises(StorageError) as caught:
            reports.read_category_report(connection, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(state(connection), before, "a refused read changed something")
        self.assertFalse(connection.in_transaction, "a refused read left a transaction open")
        return caught.exception

    @staticmethod
    def categories(connection, *names: str) -> dict[str, str]:
        settings.save_settings(connection, storage.read_revision(connection),
                               categories=[CategoryInput(name=name) for name in names])
        return dict(connection.execute("SELECT name, id FROM categories").fetchall())

    @staticmethod
    def move(connection, product_id: str, kind: str, amount: int, day: str, category_id: str | None = None,
             deduction: int | None = None) -> str:
        return ledger.save_movement(connection, storage.read_revision(connection), product_id=product_id, kind=kind,
                                    amount_minor=amount, date=day, description="Mov", category_id=category_id,
                                    deduction_minor=deduction).id

    @staticmethod
    def planned(connection, product_id: str, signed_amount: int, day: str, category_id: str | None = None) -> str:
        return plans.save_plan(connection, storage.read_revision(connection), product_id=product_id, date=day,
                               kind="income" if signed_amount > 0 else "expense", amount_minor=signed_amount,
                               category_id=category_id, description="Previsione").id

    @staticmethod
    def rows(totals: reports.CategoryTotals) -> list[tuple]:
        return [(f.category_name, f.income_minor, f.expense_minor, f.income_count, f.expense_count)
                for f in totals.categories]

    @staticmethod
    def summary(totals: reports.CategoryTotals) -> tuple:
        return (totals.income_total_minor, totals.expense_total_minor, totals.income_count, totals.expense_count,
                totals.unclassified_count)


class ExampleA(CategoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.conn, ids = self.grouped_profile({"G": [ProductInput(name="A", type="checking")], "Other": []},
                                            ungrouped=[ProductInput(name="B", type="wallet")])
        self.a, self.b, self.group, self.other_group = ids["A"], ids["B"], ids["G"], ids["Other"]
        self.cat = self.categories(self.conn, "Casa", "Alimentari", "Stipendio", "Da classificare")
        db, a, b, c = self.conn, self.a, self.b, self.cat
        self.move(db, a, "income", 100_000, "2026-01-02", c["Stipendio"])
        self.move(db, a, "expense", 30_000, "2026-01-03", c["Casa"])
        self.move(db, a, "expense", 10_000, "2026-01-04", c["Alimentari"], deduction=2_000)
        self.move(db, a, "expense", 5_000, "2026-01-05", c["Alimentari"])
        self.move(db, a, "income", 2_000, "2026-01-06")  # no category
        self.move(db, a, "expense", 4_000, "2026-01-07")  # no category
        self.move(db, a, "expense", 4_000, "2026-01-08", c["Da classificare"])  # a REAL category with that name
        self.move(db, b, "income", 20_000, "2026-01-09", c["Stipendio"])
        self.move(db, b, "expense", 10_000, "2026-01-10", c["Casa"])
        self.move(db, b, "expense", 1_000, "2026-01-11")
        self.saved = self.transfer(db, a, b, 25_000, "2026-01-15")

    def test_the_global_table(self) -> None:
        result = self.by_category(self.conn, month=1)
        self.assertEqual(self.rows(result.actual), [("Casa", 0, 40_000, 0, 2), ("Alimentari", 0, 15_000, 0, 2),
                                                    (None, 2_000, 5_000, 1, 2), ("Da classificare", 0, 4_000, 0, 1),
                                                    ("Stipendio", 120_000, 0, 2, 0)])
        self.assertEqual(self.summary(result.actual), (122_000, 64_000, 3, 7, 3))
        self.assertEqual(result.actual.categories[3].category_id, self.cat["Da classificare"])  # an id, not the null
        self.assertEqual(self.by_category(self.conn).actual, result.actual)  # the year has only January

    def test_product_and_group_scopes(self) -> None:
        for scope in ({"product_id": self.a}, {"group_id": self.group}):
            with self.subTest(scope=list(scope)):
                result = self.by_category(self.conn, month=1, **scope)
                self.assertEqual(self.rows(result.actual), [("Casa", 0, 30_000, 0, 1), ("Alimentari", 0, 15_000, 0, 2),
                                                            ("Da classificare", 0, 4_000, 0, 1), (None, 2_000, 4_000, 1, 1),
                                                            ("Stipendio", 100_000, 0, 1, 0)])  # real before null at 4000
                self.assertEqual(self.summary(result.actual), (102_000, 53_000, 2, 5, 2))
        b = self.by_category(self.conn, month=1, product_id=self.b)
        self.assertEqual(self.summary(b.actual), (20_000, 11_000, 1, 2, 1))
        empty = self.by_category(self.conn, group_id=self.other_group)
        self.assertEqual((empty.actual.categories, self.summary(empty.actual)), ((), (0, 0, 0, 0, 0)))
        self.assertCategoryRefused("data.invalid", self.conn, "group_id", group_id=secrets.token_hex(16))
        self.assertCategoryRefused("data.invalid", self.conn, "product_id", product_id=secrets.token_hex(16))
        self.assertCategoryRefused("data.invalid", self.conn, "product_id", product_id=self.a, group_id=self.group)

    def test_transfer_sides_never_count_even_across_months_and_years(self) -> None:
        ledger.update_transfer(self.conn, storage.read_revision(self.conn), transfer_id=self.saved.transfer_id,
                               in_date="2026-02-03")
        self.assertEqual(self.by_category(self.conn, month=2).actual.categories, ())
        ledger.update_transfer(self.conn, storage.read_revision(self.conn), transfer_id=self.saved.transfer_id,
                               out_date="2026-12-31", in_date="2027-01-01")
        self.assertEqual(self.by_category(self.conn, year=2027).actual.categories, ())
        self.assertEqual(self.summary(self.by_category(self.conn).actual), (122_000, 64_000, 3, 7, 3))

    def test_planned_items_follow_the_scope(self) -> None:
        self.planned(self.conn, self.b, -700, "2026-12-10", self.cat["Casa"])
        self.planned(self.conn, self.a, -300, "2026-12-11")
        for scope, expected in (({"product_id": self.a}, [(None, 0, 300, 0, 1)]),
                                ({"group_id": self.group}, [(None, 0, 300, 0, 1)]),
                                ({"product_id": self.b}, [("Casa", 0, 700, 0, 1)]),
                                ({}, [("Casa", 0, 700, 0, 1), (None, 0, 300, 0, 1)])):
            with self.subTest(scope=list(scope)):
                result = self.by_category(self.conn, month=12, include_planned=True, **scope)
                self.assertEqual(result.actual.categories, ())
                self.assertEqual(self.rows(result.scenario), expected)

    def test_the_group_is_the_one_a_product_belongs_to_now(self) -> None:
        layout = settings.read_settings(self.conn).product_layout
        settings.save_settings(self.conn, storage.read_revision(self.conn), product_layout=ProductLayout(
            groups=[GroupInput(id=layout.groups[0].id, name="G", products=[]),
                    GroupInput(id=layout.groups[1].id, name="Other", products=list(layout.groups[0].products))],
            ungrouped_products=list(layout.ungrouped_products), ungrouped_position=layout.ungrouped_position))
        self.assertEqual(self.by_category(self.conn, group_id=self.group).actual.categories, ())
        self.assertEqual(self.summary(self.by_category(self.conn, group_id=self.other_group).actual),
                         (102_000, 53_000, 2, 5, 2))


class ExampleB(CategoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.conn, ids = self.new_profile([ProductInput(name="P", type="checking"), ProductInput(name="Q", type="cash")])
        self.p, self.q = ids["P"], ids["Q"]
        self.cat = self.categories(self.conn, "Stipendio", "Casa", "Alimentari", "Trasporti")
        db, p, c = self.conn, self.p, self.cat
        self.move(db, p, "income", 250_000, "2026-12-01", c["Stipendio"])
        self.move(db, p, "expense", 85_000, "2026-12-01", c["Casa"])
        self.move(db, p, "expense", 42_000, "2026-12-20", c["Alimentari"])  # after the reference day: still real
        self.move(db, p, "expense", 10_000, "2026-12-31")
        self.planned(db, p, -65_000, "2026-12-05", c["Casa"])  # on the reference day: pending
        self.planned(db, p, -10_000, "2026-12-15", c["Alimentari"])
        self.planned(db, p, -5_000, "2026-12-31", c["Trasporti"])
        self.planned(db, p, 20_000, "2026-12-05")  # unclassified income
        self.planned(db, p, -1_111, "2026-12-04", c["Casa"])  # expired
        self.planned(db, p, -2_222, "2027-01-01", c["Casa"])  # after the period
        self.matched = self.planned(db, p, -3_333, "2026-12-10", c["Alimentari"])
        late = self.move(db, p, "expense", 4_444, "2027-01-05", c["Casa"])  # another amount, day, year, category
        plans.match_plan(db, storage.read_revision(db), planned_id=self.matched, transaction_id=late,
                         accept_differences=True)
        pair = plans.save_planned_transfer(db, storage.read_revision(db), from_product_id=p, to_product_id=self.q,
                                           amount_minor=7_000, out_date="2026-12-10", in_date="2026-12-12",
                                           out_description="Giro", in_description="Giro")
        received = self.move(db, self.q, "income", 7_000, "2026-12-12")
        plans.match_plan(db, storage.read_revision(db), planned_id=pair.in_planned_id, transaction_id=received,
                         accept_differences=False)  # a planned transfer, partly matched: never in the category report

    def test_actual_and_scenario_in_december(self) -> None:
        result = self.by_category(self.conn, month=12, as_of_date="2026-12-05", include_planned=True, product_id=self.p)
        self.assertEqual(self.rows(result.actual), [("Casa", 0, 85_000, 0, 1), ("Alimentari", 0, 42_000, 0, 1),
                                                    (None, 0, 10_000, 0, 1), ("Stipendio", 250_000, 0, 1, 0)])
        self.assertEqual(self.summary(result.actual), (250_000, 137_000, 1, 3, 1))
        self.assertEqual(self.rows(result.scenario), [("Casa", 0, 150_000, 0, 2), ("Alimentari", 0, 52_000, 0, 2),
                                                      (None, 20_000, 10_000, 1, 1), ("Trasporti", 0, 5_000, 0, 1),
                                                      ("Stipendio", 250_000, 0, 1, 0)])
        self.assertEqual(self.summary(result.scenario), (270_000, 217_000, 2, 6, 2))
        without = self.by_category(self.conn, month=12, as_of_date="2026-12-05", product_id=self.p)
        self.assertNotIn("Trasporti", [f.category_name for f in without.scenario.categories])

    def test_only_transfers_real_and_planned_give_an_empty_report(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking"), ProductInput(name="Q", type="cash")])
        self.transfer(db, ids["P"], ids["Q"], 9_000, "2026-12-01")
        plans.save_planned_transfer(db, storage.read_revision(db), from_product_id=ids["P"], to_product_id=ids["Q"],
                                    amount_minor=4_000, out_date="2026-12-10", in_date="2026-12-12",
                                    out_description="Giro", in_description="Giro")
        for scope in ({}, {"product_id": ids["P"]}, {"product_id": ids["Q"]}):
            with self.subTest(scope=list(scope)):
                result = self.by_category(db, month=12, as_of_date="2026-12-05", include_planned=True, **scope)
                self.assertEqual((result.actual.categories, result.scenario.categories), ((), ()))
                self.assertEqual(self.summary(result.scenario), (0, 0, 0, 0, 0))

    def test_other_reference_days_and_an_unmatch(self) -> None:
        later = self.by_category(self.conn, month=12, as_of_date="2026-12-16", include_planned=True, product_id=self.p)
        self.assertEqual(self.summary(later.scenario), (250_000, 142_000, 1, 4, 1))  # only Trasporti still pending
        plans.unmatch_plan(self.conn, storage.read_revision(self.conn), planned_id=self.matched)
        again = self.by_category(self.conn, month=12, as_of_date="2026-12-05", include_planned=True, product_id=self.p)
        self.assertEqual(self.summary(again.scenario), (270_000, 220_333, 2, 7, 2))  # the unmatched item counts now

    def test_the_scenario_has_its_own_order(self) -> None:
        self.planned(self.conn, self.p, -100_000, "2026-12-20", self.cat["Alimentari"])  # 152000 passes 150000
        result = self.by_category(self.conn, month=12, as_of_date="2026-12-05", include_planned=True, product_id=self.p)
        self.assertEqual([f.category_name for f in result.actual.categories][:2], ["Casa", "Alimentari"])
        self.assertEqual([f.category_name for f in result.scenario.categories][:2], ["Alimentari", "Casa"])


class ExampleC(CategoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.conn, ids = self.new_profile([ProductInput(name="P", type="checking", opening_date="2027-06-01",
                                                      opening_balance_minor=-50_000)])
        self.p = ids["P"]
        self.cat = self.categories(self.conn, "Casa", "Svago", "Mai usata")

    def test_rename_reclassify_and_delete(self) -> None:
        moved = self.move(self.conn, self.p, "expense", 700, "2026-05-01", self.cat["Casa"])
        self.planned(self.conn, self.p, -300, "2026-12-01", self.cat["Svago"])
        settings.save_settings(self.conn, storage.read_revision(self.conn), categories=[
            CategoryInput(id=self.cat["Casa"], name="Abitazione"), CategoryInput(id=self.cat["Svago"], name="Svago"),
            CategoryInput(id=self.cat["Mai usata"], name="Mai usata")])
        self.assertEqual(self.rows(self.by_category(self.conn).actual), [("Abitazione", 0, 700, 0, 1)])
        ledger.save_movement(self.conn, storage.read_revision(self.conn), movement_id=moved, product_id=self.p,
                             kind="expense", amount_minor=700, date="2026-05-01", description="Mov",
                             category_id=self.cat["Svago"])
        moved_once = self.by_category(self.conn, include_planned=True)
        self.assertEqual(self.rows(moved_once.actual), [("Svago", 0, 700, 0, 1)])
        self.assertEqual(self.rows(moved_once.scenario), [("Svago", 0, 1_000, 0, 2)])
        settings.save_settings(self.conn, storage.read_revision(self.conn), categories=[
            CategoryInput(id=self.cat["Casa"], name="Abitazione"), CategoryInput(id=self.cat["Mai usata"],
                                                                                 name="Mai usata")])  # Svago deleted
        result = self.by_category(self.conn, include_planned=True)  # real and planned rows of Svago: unclassified
        self.assertEqual(self.rows(result.actual), [(None, 0, 700, 0, 1)])
        self.assertEqual(self.rows(result.scenario), [(None, 0, 1_000, 0, 2)])
        self.assertEqual((result.actual.unclassified_count, result.scenario.unclassified_count), (1, 2))

    def test_income_only_net_zero_unused_and_empty_periods(self) -> None:
        self.move(self.conn, self.p, "income", 500, "2026-03-01", self.cat["Svago"])
        self.move(self.conn, self.p, "expense", 500, "2026-03-02", self.cat["Svago"])
        self.move(self.conn, self.p, "income", 900, "2026-03-03", self.cat["Casa"])
        march = self.by_category(self.conn, month=3)
        self.assertEqual(self.rows(march.actual), [("Svago", 500, 500, 1, 1), ("Casa", 900, 0, 1, 0)])
        self.assertNotIn("Mai usata", [f.category_name for f in march.actual.categories])
        april = self.by_category(self.conn, month=4)
        self.assertEqual((april.actual.categories, self.summary(april.actual)), ((), (0, 0, 0, 0, 0)))
        self.assertEqual(self.by_category(self.conn, year=2025).actual.categories, ())  # the opening is never a flow

    def test_month_ends_leap_years_and_the_domain(self) -> None:
        for amount, day in ((1, "2028-02-29"), (10, "2027-02-28"), (100, "2027-03-01"), (1_000, "1900-01-01"),
                            (10_000, "2199-12-31"), (5, "2026-01-01"), (50, "2026-12-31")):
            self.move(self.conn, self.p, "expense", amount, day, self.cat["Casa"])
        for (year, month), expected in (((2028, 2), 1), ((2027, 2), 10), ((2027, 3), 100), ((1900, 1), 1_000),
                                        ((2199, 12), 10_000), ((2026, 1), 5), ((2026, 12), 50)):
            with self.subTest(year=year, month=month):
                result = self.by_category(self.conn, year=year, month=month, as_of_date="2199-12-31")
                self.assertEqual(result.actual.expense_total_minor, expected)

    def test_months_add_up_to_the_year_for_each_category(self) -> None:
        for amount, day, name in ((100, "2026-01-10", "Casa"), (200, "2026-04-10", "Casa"), (300, "2026-04-11", None),
                                  (400, "2026-09-10", "Svago")):
            self.move(self.conn, self.p, "expense", amount, day, self.cat.get(name) if name else None)
        self.move(self.conn, self.p, "income", 999, "2026-11-30", self.cat["Svago"])
        year = {f.category_id: f for f in self.by_category(self.conn).actual.categories}
        sums: dict = {}
        for month in range(1, 13):
            for f in self.by_category(self.conn, month=month).actual.categories:
                total = sums.setdefault(f.category_id, [0, 0, 0, 0])
                for index, value in enumerate((f.income_minor, f.expense_minor, f.income_count, f.expense_count)):
                    total[index] += value
        self.assertEqual({k: [f.income_minor, f.expense_minor, f.income_count, f.expense_count]
                          for k, f in year.items()}, sums)

    def test_links_unlinks_rules_and_unicode_names_with_equal_amounts(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="wallet")])
        cat = self.categories(db, "Zeta", "àlfa", "beta")
        settings.save_settings(db, storage.read_revision(db), rules=[RuleInput(pattern=p, category_id=cat["Zeta"])
                                                                     for p in ("a", "b", "c")])
        for name in ("Zeta", "àlfa", "beta"):
            self.move(db, ids["A"], "expense", 100, "2026-06-01", cat[name])
        self.assertEqual([f.category_name for f in self.by_category(db, month=6).actual.categories],
                         ["beta", "Zeta", "àlfa"])  # equal amounts: by name key (b, z, à; by name Z < b), rules never repeat
        out_id = self.move(db, ids["A"], "expense", 250, "2026-06-02", cat["beta"])
        in_id = self.move(db, ids["B"], "income", 250, "2026-06-02", cat["Zeta"])
        linked = ledger.link_transfer(db, storage.read_revision(db), a_id=out_id, b_id=in_id)
        self.assertEqual(self.summary(self.by_category(db, month=6).actual), (0, 300, 0, 3, 0))  # sides excluded
        ledger.unlink_transfer(db, storage.read_revision(db), transfer_id=linked.transfer_id)
        self.assertEqual(self.summary(self.by_category(db, month=6).actual), (250, 550, 1, 4, 0))  # back, categories


class ProductTypeScope(CategoryTestCase):
    """Product type scope: the reference example of `tests/test_reports.py` (January 2027) by category, for each
    type."""

    def setUp(self) -> None:
        super().setUp()
        self.conn, self.ids, self.cat = build_type_example(self)

    def read(self, **arguments) -> reports.CategoryReport:
        return self.by_category(self.conn, year=2027, as_of_date=JAN, **arguments)

    def test_the_owner_example_for_each_type(self) -> None:
        cards = self.read(month=1, include_planned=True, product_type="prepaid_card")
        self.assertEqual(self.rows(cards.actual), [("Carta", 0, 15_000, 0, 1), (None, 0, 5_000, 0, 1),
                                                   ("Rimborso", 20_000, 0, 1, 0), ("Stipendio", 30_000, 0, 1, 0)])
        self.assertEqual(self.summary(cards.actual), (50_000, 20_000, 2, 2, 1))  # transfers: no amount, no count
        self.assertEqual(self.rows(cards.scenario), [("Carta", 0, 15_000, 0, 1), (None, 0, 5_000, 0, 1),
                                                     ("Casa", 0, 2_000, 0, 1), ("Rimborso", 20_000, 0, 1, 0),
                                                     ("Stipendio", 33_000, 0, 2, 0)])
        self.assertEqual(self.summary(cards.scenario), (53_000, 22_000, 3, 3, 1))
        self.assertEqual((cards.currency_code, cards.include_planned), ("EUR", True))
        wallets = self.read(month=1, include_planned=True, product_type="wallet")
        self.assertEqual(self.rows(wallets.scenario), [("Casa", 0, 7_000, 0, 1), (None, 0, 999, 0, 1),
                                                       ("Stipendio", 40_000, 0, 1, 0)])
        self.assertEqual(self.rows(self.read(month=1, product_type="checking").actual),
                         [("Casa", 0, 10_000, 0, 1), ("Stipendio", 100_000, 0, 1, 0)])
        cash = self.read(include_planned=True, product_type="cash")
        self.assertEqual((cash.actual.categories, cash.scenario.categories), ((), ()))
        self.assertEqual((self.summary(cash.actual), self.summary(cash.scenario)), ((0,) * 5, (0,) * 5))
        whole = self.read(month=1)
        self.assertEqual(self.rows(whole.actual), [("Casa", 0, 17_000, 0, 2), ("Carta", 0, 15_000, 0, 1),
                                                   (None, 0, 5_000, 0, 1), ("Rimborso", 20_000, 0, 1, 0),
                                                   ("Stipendio", 170_000, 0, 3, 0)])
        self.assertEqual(self.summary(whole.actual), (190_000, 37_000, 4, 4, 1))

    def test_every_period_of_every_type_reconciles_with_the_annual_report(self) -> None:
        self.transfer(self.conn, self.ids["A"], self.ids["C"], 4_000, "2027-01-31", in_day="2027-02-01")
        for product_type in settings.PRODUCT_TYPES:
            for include_planned in (False, True):
                totals = []
                for month in (*range(1, 13), None):  # `by_category` reconciles each read with the annual report
                    with self.subTest(product_type=product_type, include_planned=include_planned, month=month):
                        totals.append(self.read(month=month, include_planned=include_planned,
                                                product_type=product_type))
                for kind in ("actual", "scenario"):  # twelve months add up to the year, row counts included
                    months, year = [getattr(t, kind) for t in totals[:12]], getattr(totals[12], kind)
                    self.assertEqual(self.summary(year)[:4], tuple(sum(s) for s in zip(*(self.summary(m)[:4]
                                                                                       for m in months))))

    def test_the_type_is_the_current_one_whatever_the_group(self) -> None:
        before = self.read(month=1, include_planned=True, product_type="prepaid_card")
        layout = settings.read_settings(self.conn).product_layout  # C (no group) joins group G, with A and B
        settings.save_settings(self.conn, storage.read_revision(self.conn), product_layout=ProductLayout(
            groups=[GroupInput(id=layout.groups[0].id, name="G", products=[*layout.groups[0].products,
                                                                         *layout.ungrouped_products]),
                    layout.groups[1]], ungrouped_products=[], ungrouped_position=0))
        moved = self.read(month=1, include_planned=True, product_type="prepaid_card")
        self.assertEqual((moved.actual, moved.scenario), (before.actual, before.scenario))
        change_products(self.conn, lambda p: dataclasses.replace(p, type="wallet") if p.name == "C" else p)
        self.assertEqual(self.rows(self.read(month=1, product_type="prepaid_card").actual),
                         [("Carta", 0, 15_000, 0, 1), ("Rimborso", 20_000, 0, 1, 0)])  # B alone
        self.assertEqual(self.summary(self.read(month=1, product_type="wallet").actual), (70_000, 12_000, 2, 2, 1))

    def test_bad_types_and_combined_scopes_are_refused_before_reading(self) -> None:
        for value in ("", "Wallet", " wallet", "wallet\n", "prepaid", "Carta prepagata", "wallet' --", 2, 0, True,
                      ["wallet"], b"wallet"):
            with self.subTest(product_type=value):
                statements: list[str] = []
                with self.assertRaises(StorageError) as caught:
                    reports.read_category_report(RecordingAllStatements(self.conn, statements), year=2027,
                                                 as_of_date=JAN, product_type=value)
                self.assertEqual(caught.exception.code, "data.invalid")
                self.assertIn("'product_type'", str(caught.exception))
                self.assertEqual(statements, [])
        group, product = self.ids["G"], self.ids["A"]
        for scope, field in (({"group_id": group, "product_type": "wallet"}, "product_type"),
                             ({"product_id": product, "product_type": "wallet"}, "product_type"),
                             ({"group_id": group, "product_id": product, "product_type": "wallet"}, "product_id")):
            with self.subTest(scope=list(scope)):
                self.assertCategoryRefused("data.invalid", self.conn, field, year=2027, as_of_date=JAN, **scope)

    def test_one_snapshot_for_the_type_names_and_sums(self) -> None:
        statements: list[str] = []
        reports.read_category_report(RecordingAllStatements(self.conn, statements), year=2027, as_of_date=JAN,
                                     include_planned=True, product_type="prepaid_card")
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        self.assertLessEqual(len(statements), 2 + 5)  # revision, currency, real, planned, names
        self.assertFalse(any("prepaid_card" in s for s in statements), "the type must be a bound parameter")
        statements.clear()
        reports.read_category_report(RecordingAllStatements(self.conn, statements), year=2027, as_of_date=JAN,
                                     product_type="prepaid_card")
        self.assertFalse(any("FROM planned" in s for s in statements), "planned items read without the scenario")
        self.conn.execute("BEGIN")
        self.conn.execute("UPDATE products SET type = 'cash'")
        with self.assertRaises(StorageError) as caught:
            reports.read_category_report(self.conn, year=2027, as_of_date=JAN, product_type="cash")
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.conn.in_transaction)  # the caller's transaction is left as it is
        self.conn.execute("ROLLBACK")
        self.assertEqual(self.read(product_type="cash").actual.categories, ())


class Inputs(CategoryTestCase):
    def test_bad_inputs_are_refused_before_reading(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking")])
        for arguments, field in (({"month": 0}, "month"), ({"month": 13}, "month"), ({"month": True}, "month"),
                                 ({"month": "1"}, "month"), ({"month": 1.0}, "month"), ({"year": 2026.0}, "year"),
                                 ({"year": "2026"}, "year"), ({"year": 1899}, "year"),
                                 ({"as_of_date": "2026-13-01"}, "as_of_date"),
                                 ({"include_planned": "true"}, "include_planned"), ({"group_id": "ABC"}, "group_id"),
                                 ({"product_id": 42}, "product_id")):
            with self.subTest(arguments=arguments):
                self.assertCategoryRefused("data.invalid", db, field, **arguments)
        self.assertEqual(self.by_category(db, as_of_date="1900-01-01").actual.categories, ())

    def test_a_row_naming_a_missing_category_is_refused(self) -> None:
        db, ids = self.new_profile([ProductInput(name="P", type="checking")])
        db.execute("PRAGMA foreign_keys = OFF")
        try:  # test-only damage: a category id that no category has
            storage.write(db, storage.read_revision(db), lambda c: c.execute(
                "INSERT INTO transactions (id, product_id, date, kind, amount_minor, category_id, description,"
                " created_at, updated_at) VALUES (?, ?, '2026-05-01', 'expense', -10, ?, 'X', ?, ?)",
                (secrets.token_hex(16), ids["P"], secrets.token_hex(16), OLD_TIME, OLD_TIME)))
        finally:
            db.execute("PRAGMA foreign_keys = ON")
        self.assertCategoryRefused("profile.damaged", db)


class Limits(CategoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.conn, ids = self.new_profile([ProductInput(name="P", type="checking"), ProductInput(name="Q", type="cash")])
        self.p, self.q = ids["P"], ids["Q"]
        self.cat = self.categories(self.conn, "Uno", "Due")

    def rows_of(self, category: str | None, total: int, sign: int, day: str = "2026-03-01", table="transactions",
                product: str | None = None):
        full, rest = divmod(total, ROW_MAX)
        amounts = [sign * ROW_MAX] * full + ([sign * rest] if rest else [])
        category_id = self.cat.get(category) if category else None

        def run(db) -> None:
            for amount in amounts:
                db.execute(f"INSERT INTO {table} (id, product_id, date, kind, amount_minor, category_id, description,"
                           " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'Big', ?, ?)",
                           (secrets.token_hex(16), product or self.p, day, "income" if amount > 0 else "expense",
                            amount, category_id, OLD_TIME, OLD_TIME))

        storage.write(self.conn, storage.read_revision(self.conn), run)  # constant table names, test-only rows

    def test_a_category_at_the_limit_and_one_past_it(self) -> None:
        self.rows_of("Uno", LIMIT, +1)
        flow = self.by_category(self.conn).actual.categories[0]
        self.assertEqual((flow.income_minor, type(flow.income_minor)), (LIMIT, int))
        self.rows_of("Uno", 1, +1, day="2026-03-02")
        self.assertCategoryRefused("amount.aggregate_limit", self.conn)

    def test_a_total_past_the_limit_with_every_category_inside_it(self) -> None:
        self.rows_of("Uno", LIMIT // 2 + 1, -1)
        self.rows_of("Due", LIMIT // 2 + 1, -1)
        self.assertCategoryRefused("amount.aggregate_limit", self.conn)
        self.assertEqual(self.by_category(self.conn, year=2025).actual.categories, ())  # still usable

    def test_rows_of_other_types_never_count_toward_the_limit_of_a_type(self) -> None:
        self.rows_of("Uno", LIMIT, +1)  # checking P
        self.rows_of("Due", LIMIT, +1, product=self.q)  # cash Q
        self.assertCategoryRefused("amount.aggregate_limit", self.conn)  # the whole profile is past the limit
        self.assertEqual(self.summary(self.by_category(self.conn, product_type="checking").actual)[:3], (LIMIT, 0, 901))
        self.assertEqual(self.by_category(self.conn, product_type="cash").actual.income_total_minor, LIMIT)
        self.rows_of("Due", 1, +1, day="2026-03-02", product=self.q)
        self.assertCategoryRefused("amount.aggregate_limit", self.conn, product_type="cash")
        self.assertEqual(self.by_category(self.conn, product_type="checking").actual.income_total_minor, LIMIT)

    def test_the_scenario_past_the_limit_while_the_actual_is_valid(self) -> None:
        self.rows_of("Uno", LIMIT, -1, day="2026-03-01")
        self.rows_of("Uno", 1, -1, day="2026-12-01", table="planned")
        self.assertEqual(self.by_category(self.conn, reconcile=False).actual.expense_total_minor, LIMIT)
        self.assertCategoryRefused("amount.aggregate_limit", self.conn, include_planned=True)

    def test_transfer_metrics_past_the_limit_do_not_stop_a_valid_report(self) -> None:
        # 901 transfers of 10^13: the annual report's transfer flows pass 2^53 - 1, the ordinary flows stay small
        sides = []
        for _ in range(901):
            transfer_id = secrets.token_hex(16)
            for product, amount, leg, peer in ((self.p, -ROW_MAX, "out", "in"), (self.q, ROW_MAX, "in", "out")):
                sides.append((secrets.token_hex(16), product, amount, transfer_id, leg, peer, -amount))

        def run(db) -> None:
            for side in sides:
                db.execute("INSERT INTO transactions (id, product_id, date, kind, amount_minor, transfer_id,"
                           " transfer_leg, transfer_peer_leg, transfer_peer_amount_minor, description, created_at,"
                           " updated_at) VALUES (?, ?, '2026-04-01', 'transfer', ?, ?, ?, ?, ?, 'Giro', ?, ?)",
                           (*side, OLD_TIME, OLD_TIME))

        storage.write(self.conn, storage.read_revision(self.conn), run)
        self.move(self.conn, self.p, "expense", 5, "2026-04-02", self.cat["Uno"])
        with self.assertRaises(StorageError) as caught:
            reports.read_annual_report(self.conn, year=2026, as_of_date=R)
        self.assertEqual(caught.exception.code, "amount.aggregate_limit")
        self.assertEqual(self.summary(self.by_category(self.conn, reconcile=False).actual), (0, 5, 0, 1, 0))

    def test_a_sum_overflow_becomes_the_aggregate_limit_and_other_errors_pass(self) -> None:
        for message, expected in (("integer overflow", StorageError), ("disk I/O error", sqlcipher3.OperationalError)):
            with self.subTest(message=message):
                failing = FailingSumConnection(self.conn, sqlcipher3.OperationalError(message))
                with self.assertRaises(expected) as caught:
                    reports.read_category_report(failing, year=2026, as_of_date=R)
                if expected is StorageError:
                    self.assertEqual(caught.exception.code, "amount.aggregate_limit")
                self.assertEqual(failing.statements[-1], "ROLLBACK")
                self.assertFalse(self.conn.in_transaction)
        self.assertEqual(self.by_category(self.conn).actual.categories, ())


class Snapshot(CategoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.conn, ids = self.new_profile([ProductInput(name="P", type="checking")])
        self.p = ids["P"]
        self.cat = self.categories(self.conn, "Casa")
        self.move(self.conn, self.p, "expense", 1_000, "2026-11-20", self.cat["Casa"])
        self.planned(self.conn, self.p, -300, "2026-12-01", self.cat["Casa"])

    def test_one_read_transaction_with_a_few_selects(self) -> None:
        statements: list[str] = []
        reports.read_category_report(RecordingAllStatements(self.conn, statements), year=2026, as_of_date=R,
                                     include_planned=True, product_id=self.p)
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        self.assertLessEqual(len(statements), 2 + 6)  # revision, currency, scope, real, planned, names
        statements.clear()
        reports.read_category_report(RecordingAllStatements(self.conn, statements), year=2026, as_of_date=R)
        self.assertFalse(any("FROM planned" in s for s in statements), "planned items read without the scenario")

    def test_repeated_reads_agree(self) -> None:
        self.assertEqual(self.by_category(self.conn, include_planned=True), self.by_category(self.conn,
                                                                                            include_planned=True))

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.conn.execute("BEGIN")
        self.conn.execute("UPDATE categories SET name = 'Uncommitted', name_key = 'uncommitted'")
        with self.assertRaises(StorageError) as caught:
            reports.read_category_report(self.conn, year=2026, as_of_date=R)
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.conn.in_transaction)
        self.assertEqual(self.conn.execute("SELECT name FROM categories").fetchone()[0], "Uncommitted")
        self.conn.execute("ROLLBACK")
        self.assertEqual(self.by_category(self.conn).actual.categories[0].category_name, "Casa")

    def test_a_concurrent_rename_cannot_slip_into_the_snapshot(self) -> None:
        other = profiles.open_profile(self.lock, self.profile_of(self.conn), self.password)
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        revision, before, attempt = storage.read_revision(self.conn), self.by_category(self.conn), []
        original = storage.read_revision
        renamed = [CategoryInput(id=self.cat["Casa"], name="Abitazione")]

        def read_revision_then_write(db):
            value = original(db)
            if db is not self.conn:
                return value
            try:
                settings.save_settings(other, value, categories=renamed)
                attempt.append("committed")
            except Exception as error:  # the expected refusal of the concurrent commit
                attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_write):
            result = reports.read_category_report(self.conn, year=2026, as_of_date=R)
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)  # names, amounts and revision of ONE state
        settings.save_settings(other, revision, categories=renamed)  # after the read the same write goes on
        after = self.by_category(self.conn)
        self.assertEqual((after.revision, after.actual.categories[0].category_name), (revision + 1, "Abitazione"))

    def test_an_error_while_reading_returns_nothing_and_ends_only_the_own_transaction(self) -> None:
        failing = FailingStatement(self.conn, "FROM categories", sqlcipher3.OperationalError("disk I/O error"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
            reports.read_category_report(failing, year=2026, as_of_date=R)
        self.assertEqual(failing.statements[-1], "ROLLBACK")
        failing = FailingStatement(self.conn, "BEGIN", sqlcipher3.OperationalError("database is locked"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "database is locked"):
            reports.read_category_report(failing, year=2026, as_of_date=R)
        self.assertEqual(failing.statements, ["BEGIN"])
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(self.by_category(self.conn).actual.expense_total_minor, 1_000)

    def test_the_encrypted_file_is_unchanged_by_reads(self) -> None:
        profile_id = self.profile_of(self.conn)
        path = self.data_dir / "profiles" / f"{profile_id}.db"
        self.conn.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.conn = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.conn.close)
        self.by_category(self.conn, include_planned=True)
        self.by_category(self.conn, month=11, product_id=self.p)
        self.conn.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.conn = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.conn.close)

    def profile_of(self, connection) -> str:
        (file_name,) = [row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"]
        return file_name.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".db")


if __name__ == "__main__":
    unittest.main()
