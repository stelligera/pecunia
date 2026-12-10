"""Tests of the read-only list of real movements (`pecunia.ledger.list_movements`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_movements_read -v

Every test uses real encrypted SQLCipher profiles under the instance lock (fixtures of `tests/test_balances.py` and the
deletion tests). Movements, transfers, links, unlinks, deletions, planned items, matches and one bank import are made
with the current engine operations; test-only SQL is used only where no operation exists (an import batch row of the
deletion fixtures) and for the one deliberately damaged file. Every expected value is written by hand.
"""

from __future__ import annotations

import hashlib
import secrets
import unittest
from datetime import date
from unittest import mock

import sqlcipher3

from pecunia import ledger, plans, profiles, settings, storage
from pecunia.import_commit import commit_import_movements
from pecunia.import_preview import preview_import_duplicates
from pecunia.settings import CategoryInput, GroupInput, ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_balances import BalancesTestCase, state
from tests.test_import_commit import RecordingAllStatements, choice
from tests.test_import_mapping import csv_file
from tests.test_import_preview import model

OLD_TIME = "2026-11-21T09:00:00Z"


class MovementsTestCase(BalancesTestCase):
    """The deletion fixtures (Checking, Wallet, Card, Savings, Later; categories Food and Salary; the expense
    "Groceries" -1250 on Checking on 2026-11-20 in Food) and the fresh-profile helpers of tests/test_balances.py."""

    def listing(self, connection=None, **filters) -> ledger.MovementsSnapshot:
        """List; nothing may change, no transaction may stay open, and the result has the current revision."""
        connection = connection or self.db
        before = state(connection)
        result = ledger.list_movements(connection, **filters)
        self.assertEqual(state(connection), before, "the reader changed data, the revision or a counter")
        self.assertFalse(connection.in_transaction, "the reader left a transaction open")
        self.assertIsInstance(result, ledger.MovementsSnapshot)
        self.assertIsInstance(result.movements, tuple)
        self.assertEqual(result.revision, before[1])
        return result

    def assertListRefused(self, code: str, field: str | None = None, connection=None, **filters) -> StorageError:
        connection = connection or self.db
        before = state(connection)
        with self.assertRaises(StorageError) as caught:
            ledger.list_movements(connection, **filters)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(state(connection), before, "a refused read changed something")
        self.assertFalse(connection.in_transaction, "a refused read left a transaction open")
        return caught.exception

    @staticmethod
    def ids(result: ledger.MovementsSnapshot) -> list[str]:
        return [movement.id for movement in result.movements]

    def view(self, result: ledger.MovementsSnapshot, movement_id: str) -> ledger.MovementView:
        found = [movement for movement in result.movements if movement.id == movement_id]
        self.assertEqual(len(found), 1, "a movement must appear exactly once")
        return found[0]

    @staticmethod
    def stored(connection, movement_id: str) -> dict:
        cursor = connection.execute("SELECT * FROM transactions WHERE id = ?", (movement_id,))
        return dict(zip([c[0] for c in cursor.description], cursor.fetchone()))


class EmptyProfiles(MovementsTestCase):
    def test_a_profile_without_products_or_movements(self) -> None:
        db, _ = self.new_profile([], currency="CHF")
        self.assertEqual(self.listing(db), ledger.MovementsSnapshot(
            revision=0, currency_code="CHF", period_start=None, period_end=None, product_id=None, kind=None,
            category_id=None, movements=()))

    def test_products_with_opening_balances_and_planned_items_are_not_movements(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking", opening_date="2026-11-01",
                                                 opening_balance_minor=100_000)], currency="USD")
        plans.save_plan(db, storage.read_revision(db), product_id=ids["A"], date="2026-11-30", kind="expense",
                        amount_minor=-500, description="Rent")
        result = self.listing(db)
        self.assertEqual((result.movements, result.currency_code, result.revision), ((), "USD", 2))


class Fields(MovementsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([
            ProductInput(name="A", type="checking", opening_date="2026-11-10", opening_balance_minor=500),
            ProductInput(name="B", type="wallet")])
        self.a, self.b = ids["A"], ids["B"]
        settings.save_settings(self.p, storage.read_revision(self.p), categories=[CategoryInput(name="Casa")])
        (self.casa,) = self.p.execute("SELECT id FROM categories").fetchone()

    def test_every_field_of_an_expense_and_an_income_as_stored(self) -> None:
        note = "  Caffè ☕\n\nriga 3 "  # outer spaces and line breaks are the user's note (kept by the engine)
        expense = ledger.save_movement(self.p, storage.read_revision(self.p), product_id=self.a, kind="expense",
                                       amount_minor=12_345, date="2026-11-20", description="Spesa Città",
                                       note=note, category_id=self.casa, deduction_minor=2_000).id
        income = ledger.save_movement(self.p, storage.read_revision(self.p), product_id=self.b, kind="income",
                                      amount_minor=1, date="2026-11-21", description="Rimborso").id
        result = self.listing(self.p)
        self.assertEqual(result.movements, (
            ledger.MovementView(id=income, date="2026-11-21", product_id=self.b, kind="income", amount_minor=1,
                                category_id=None, description="Rimborso", note="", deduction_minor=None,
                                bank_category=None, import_batch_id=None, source_row=None, transfer_id=None,
                                transfer_leg=None, transfer_peer_id=None, matched_planned_id=None),
            ledger.MovementView(id=expense, date="2026-11-20", product_id=self.a, kind="expense", amount_minor=-12_345,
                                category_id=self.casa, description="Spesa Città", note=note, deduction_minor=2_000,
                                bank_category=None, import_batch_id=None, source_row=None, transfer_id=None,
                                transfer_leg=None, transfer_peer_id=None, matched_planned_id=None),
        ))
        self.assertEqual(self.view(result, expense).note, self.stored(self.p, expense)["note"])  # read as stored

    def test_every_movement_counts_before_the_opening_today_and_in_the_future(self) -> None:
        days = ("1900-01-01", "2026-11-09", "2026-11-10", "2026-11-25", "2199-12-31")
        created = [self.add(self.p, self.a, "income", 7, day) for day in days]
        result = self.listing(self.p)
        self.assertEqual(sorted(self.ids(result)), sorted(created))  # no balance window, no "today"
        self.assertEqual([m.date for m in result.movements], sorted(days, reverse=True))

    def test_amounts_are_exact_signed_integers_up_to_the_row_limit(self) -> None:
        self.add(self.p, self.a, "income", 10**13, "2026-11-20")
        self.add(self.p, self.a, "expense", 10**13, "2026-11-20")
        self.add(self.p, self.b, "expense", 1, "2026-11-20")
        amounts = sorted(m.amount_minor for m in self.listing(self.p).movements)
        self.assertEqual(amounts, [-10**13, -1, 10**13])
        self.assertTrue(all(type(m.amount_minor) is int for m in self.listing(self.p).movements))

    def test_two_identical_movements_stay_two(self) -> None:
        first = self.add(self.p, self.a, "expense", 300, "2026-11-20")
        second = self.add(self.p, self.a, "expense", 300, "2026-11-20")
        self.assertEqual(sorted(self.ids(self.listing(self.p))), sorted([first, second]))


class Transfers(MovementsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="wallet"),
                                        ProductInput(name="C", type="cash")])
        self.a, self.b, self.c = ids["A"], ids["B"], ids["C"]

    def transfer(self, from_product: str, to_product: str, day: str = "2026-11-25", amount: int = 50_000):
        return ledger.save_transfer(self.p, storage.read_revision(self.p), from_product_id=from_product,
                                    to_product_id=to_product, amount_minor=amount, date=day, description="Giroconto")

    def test_sides_on_different_days_name_each_other(self) -> None:
        # 500.00 out of A on 2026-11-25, into B on 2026-11-27.
        saved = self.transfer(self.a, self.b)
        ledger.update_transfer(self.p, storage.read_revision(self.p), transfer_id=saved.transfer_id,
                               in_date="2026-11-27")
        result = self.listing(self.p)
        self.assertEqual(self.ids(result), [saved.in_id, saved.out_id])  # date descending
        side_in, side_out = result.movements
        self.assertEqual((side_in.kind, side_in.amount_minor, side_in.product_id, side_in.transfer_leg,
                          side_in.transfer_peer_id, side_in.transfer_id, side_in.category_id),
                         ("transfer", 50_000, self.b, "in", saved.out_id, saved.transfer_id, None))
        self.assertEqual((side_out.kind, side_out.amount_minor, side_out.product_id, side_out.transfer_leg,
                          side_out.transfer_peer_id, side_out.transfer_id, side_out.date),
                         ("transfer", -50_000, self.a, "out", saved.in_id, saved.transfer_id, "2026-11-25"))

    def test_a_filter_that_leaves_out_the_other_side_keeps_the_link(self) -> None:
        saved = self.transfer(self.a, self.b)
        ledger.update_transfer(self.p, storage.read_revision(self.p), transfer_id=saved.transfer_id,
                               in_date="2026-11-27")
        for filters in ({"product_id": self.a}, {"period_start": "2026-11-25", "period_end": "2026-11-25"}):
            with self.subTest(filters=list(filters)):
                result = self.listing(self.p, **filters)
                self.assertEqual(self.ids(result), [saved.out_id])  # one row: the other side is not added
                self.assertEqual((result.movements[0].transfer_peer_id, result.movements[0].kind),
                                 (saved.in_id, "transfer"))  # still a transfer, still linked

    def test_similar_transfers_are_paired_by_structure_never_by_values(self) -> None:
        first = self.transfer(self.a, self.b, amount=700)
        second = self.transfer(self.a, self.b, amount=700)  # same products, day, amount and text
        third = self.transfer(self.c, self.b, amount=700)
        result = self.listing(self.p)
        self.assertEqual(len(result.movements), 6)
        peers = {m.id: m.transfer_peer_id for m in result.movements}
        for saved in (first, second, third):
            self.assertEqual((peers[saved.out_id], peers[saved.in_id]), (saved.in_id, saved.out_id))

    def test_after_unlink_reverse_and_deleting_one_side_the_current_state_is_read(self) -> None:
        unlinked, reversed_, halved = (self.transfer(self.a, self.b, amount=amount) for amount in (100, 200, 300))
        ledger.unlink_transfer(self.p, storage.read_revision(self.p), transfer_id=unlinked.transfer_id)
        ledger.reverse_transfer(self.p, storage.read_revision(self.p), transfer_id=reversed_.transfer_id)
        ledger.confirm_delete_movements(self.p, storage.read_revision(self.p), ids=[halved.in_id],
                                        as_of_date="2026-11-24", today=date(2026, 11, 24))
        result = self.listing(self.p)
        by_id = {m.id: m for m in result.movements}
        self.assertNotIn(halved.in_id, by_id)  # no ghost side
        for movement_id in (unlinked.out_id, unlinked.in_id, halved.out_id):  # now ordinary movements
            stored = self.stored(self.p, movement_id)
            self.assertEqual((by_id[movement_id].kind, by_id[movement_id].transfer_id, by_id[movement_id].transfer_leg,
                              by_id[movement_id].transfer_peer_id, by_id[movement_id].category_id),
                             (stored["kind"], None, None, None, stored["category_id"]))
            self.assertIn(stored["kind"], ("income", "expense"))
        new_transfer = self.stored(self.p, reversed_.out_id)["transfer_id"]
        self.assertNotEqual(new_transfer, reversed_.transfer_id)  # reversed under a new transfer id
        for movement_id in (reversed_.out_id, reversed_.in_id):
            self.assertEqual(by_id[movement_id].transfer_id, new_transfer)
        self.assertEqual(by_id[reversed_.out_id].transfer_peer_id, reversed_.in_id)
        self.assertEqual(by_id[reversed_.in_id].transfer_peer_id, reversed_.out_id)
        self.assertEqual({by_id[reversed_.out_id].transfer_leg, by_id[reversed_.in_id].transfer_leg}, {"out", "in"})


class PlansImportsAndCategories(MovementsTestCase):
    def test_a_match_unmatch_and_plan_deletion_are_read_as_they_are(self) -> None:
        spent = self.movement(self.wallet, "expense", 400, date="2026-11-20", description="Bolletta")
        plan = plans.save_plan(self.db, self.revision, product_id=self.wallet, date="2026-11-20", kind="expense",
                               amount_minor=-400, description="Bolletta").id
        other_plan = plans.save_plan(self.db, self.revision, product_id=self.wallet, date="2026-11-28",
                                     kind="expense", amount_minor=-900, description="Mai abbinata").id
        plans.match_plan(self.db, self.revision, planned_id=plan, transaction_id=spent, accept_differences=False)
        unmatched = self.movement(self.wallet, "expense", 400, date="2026-11-20", description="Bolletta")  # twin
        result = self.listing()
        self.assertEqual(self.view(result, spent).matched_planned_id, plan)
        self.assertIsNone(self.view(result, unmatched).matched_planned_id)  # same product and values, not matched
        self.assertEqual(len(result.movements), 3)  # Groceries, the matched one, its twin; planned items are not rows
        self.assertNotIn(other_plan, self.ids(result))
        plans.unmatch_plan(self.db, self.revision, planned_id=plan)
        self.assertIsNone(self.view(self.listing(), spent).matched_planned_id)
        plans.match_plan(self.db, self.revision, planned_id=plan, transaction_id=spent, accept_differences=False)
        plans.delete_plan(self.db, self.revision, planned_id=plan)  # the match goes, the movement stays
        self.assertIsNone(self.view(self.listing(), spent).matched_planned_id)

    def test_each_side_of_a_transfer_has_its_own_match(self) -> None:
        saved = self.transfer(amount_minor=800, from_product_id=self.checking, to_product_id=self.wallet,
                              date="2026-11-22")
        planned = plans.save_planned_transfer(self.db, self.revision, from_product_id=self.checking,
                                              to_product_id=self.wallet, amount_minor=800, out_date="2026-11-22",
                                              in_date="2026-11-22", out_description="Giro", in_description="Giro")
        plans.match_plan(self.db, self.revision, planned_id=planned.out_planned_id, transaction_id=saved.out_id,
                         accept_differences=False)
        plans.match_plan(self.db, self.revision, planned_id=planned.in_planned_id, transaction_id=saved.in_id,
                         accept_differences=False)
        result = self.listing()
        self.assertEqual((self.view(result, saved.out_id).matched_planned_id,
                          self.view(result, saved.in_id).matched_planned_id),
                         (planned.out_planned_id, planned.in_planned_id))
        plans.unmatch_plan(self.db, self.revision, planned_id=planned.in_planned_id)  # one side only
        result = self.listing()
        self.assertEqual((self.view(result, saved.out_id).matched_planned_id,
                          self.view(result, saved.in_id).matched_planned_id), (planned.out_planned_id, None))

    def test_a_real_import_keeps_its_origin_through_an_edit_and_a_link(self) -> None:
        rich = model(columns={"date": "Data", "amount": "Importo", "category": "Categoria"})
        data = csv_file("Data;Descrizione;Importo;Categoria", "21/11/2026;Caffè;-1,50;Bar",
                        "22/11/2026;Rimborso;3,00;")
        preview = preview_import_duplicates(self.db, data, file_name="estratto.csv", model=rich,
                                            product_id=self.checking)
        result = commit_import_movements(self.db, preview, data, file_name="estratto.csv", model=rich,
                                         product_id=self.checking, sheet_name=preview.application.sheet_name,
                                         rows=[choice(2), choice(3)], confirm_missing_currency=True)
        imported = {m.source_row: m for m in self.listing().movements if m.import_batch_id == result.batch_id}
        self.assertEqual({row: (m.date, m.amount_minor, m.description, m.bank_category, m.product_id)
                          for row, m in imported.items()},
                         {2: ("2026-11-21", -150, "Caffè", "Bar", self.checking),
                          3: ("2026-11-22", 300, "Rimborso", None, self.checking)})
        coffee = imported[2].id
        ledger.save_movement(self.db, self.revision, movement_id=coffee, product_id=self.checking, kind="expense",
                             amount_minor=160, date="2026-11-21", description="Caffè al bar")  # edited
        cash = self.movement(self.wallet, "income", 160, date="2026-11-21", description="Contanti")
        linked = ledger.link_transfer(self.db, self.revision, a_id=coffee, b_id=cash)  # becomes a transfer side
        after = self.view(self.listing(), coffee)
        self.assertEqual((after.import_batch_id, after.source_row, after.bank_category, after.kind,
                          after.transfer_peer_id, after.amount_minor),
                         (result.batch_id, 2, "Bar", "transfer", cash, -160))
        self.assertEqual(linked.transfer_id, after.transfer_id)
        self.assertEqual(len(self.listing().movements), 4)  # Groceries, two imported rows, the manual side

    def test_a_removed_category_becomes_none_and_the_movement_stays(self) -> None:
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.salary, name="Salary")])
        groceries = self.view(self.listing(), self.expense_id)
        self.assertEqual((groceries.category_id, groceries.amount_minor, groceries.description),
                         (None, -1250, "Groceries"))
        self.assertEqual(self.listing(category_id=self.food).movements, ())  # the removed id matches nothing


class Filters(MovementsTestCase):
    """A fixed dataset on a fresh profile: products A and B, categories X and Y.

        m1  A  income   +100  X  2026-11-01
        m2  A  expense  -200  Y  2026-11-15
        m3  B  expense  -300  X  2026-11-15
        m4  B  income   +400  -  2026-11-30
        t   A -> B transfer 500: out on A 2026-11-20, in on B 2026-11-22 (no category)
        l   A expense -600 X and B income +600 Y on 2026-11-25, linked: a transfer whose sides REMEMBER X and Y
    """

    def setUp(self) -> None:
        super().setUp()
        self.p, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="wallet")])
        self.a, self.b = ids["A"], ids["B"]
        settings.save_settings(self.p, storage.read_revision(self.p), categories=[CategoryInput(name="X"),
                                                                                    CategoryInput(name="Y")])
        self.x, self.y = (self.p.execute("SELECT id FROM categories WHERE name = ?", (n,)).fetchone()[0] for n in "XY")

        def save(product, kind, amount, category, day):
            return ledger.save_movement(self.p, storage.read_revision(self.p), product_id=product, kind=kind,
                                        amount_minor=amount, date=day, description="Mov", category_id=category).id

        self.m1 = save(self.a, "income", 100, self.x, "2026-11-01")
        self.m2 = save(self.a, "expense", 200, self.y, "2026-11-15")
        self.m3 = save(self.b, "expense", 300, self.x, "2026-11-15")
        self.m4 = save(self.b, "income", 400, None, "2026-11-30")
        saved = ledger.save_transfer(self.p, storage.read_revision(self.p), from_product_id=self.a,
                                     to_product_id=self.b, amount_minor=500, date="2026-11-20", description="Giro")
        ledger.update_transfer(self.p, storage.read_revision(self.p), transfer_id=saved.transfer_id,
                               in_date="2026-11-22")
        self.t_out, self.t_in = saved.out_id, saved.in_id
        self.l_out, self.l_in = save(self.a, "expense", 600, self.x, "2026-11-25"), save(self.b, "income", 600, self.y,
                                                                                          "2026-11-25")
        ledger.link_transfer(self.p, storage.read_revision(self.p), a_id=self.l_out, b_id=self.l_in)
        assert self.stored(self.p, self.l_out)["category_before_transfer_id"] == self.x  # the historical category

    def found(self, **filters) -> set[str]:
        result = self.listing(self.p, **filters)
        self.assertEqual({k: getattr(result, k) for k in filters}, filters)  # the applied filters are reported
        return set(self.ids(result))

    def test_no_filter_gives_everything(self) -> None:
        self.assertEqual(self.found(), {self.m1, self.m2, self.m3, self.m4, self.t_out, self.t_in, self.l_out,
                                        self.l_in})

    def test_single_filters(self) -> None:
        self.assertEqual(self.found(period_start="2026-11-15", period_end="2026-11-22"),
                         {self.m2, self.m3, self.t_out, self.t_in})  # both ends included
        self.assertEqual(self.found(period_start="2026-11-15", period_end="2026-11-15"), {self.m2, self.m3})
        self.assertEqual(self.found(period_start="2026-11-02", period_end="2026-11-14"), set())
        self.assertEqual(self.found(product_id=self.a), {self.m1, self.m2, self.t_out, self.l_out})
        self.assertEqual(self.found(kind="income"), {self.m1, self.m4})
        self.assertEqual(self.found(kind="expense"), {self.m2, self.m3})
        self.assertEqual(self.found(kind="transfer"), {self.t_out, self.t_in, self.l_out, self.l_in})
        # The CURRENT category only: the linked sides remember X and Y but have no category now.
        self.assertEqual(self.found(category_id=self.x), {self.m1, self.m3})
        self.assertEqual(self.found(category_id=self.y), {self.m2})

    def test_filters_combine_with_and(self) -> None:
        self.assertEqual(self.found(product_id=self.a, kind="expense"), {self.m2})  # OR would also give m1, m3, ...
        self.assertEqual(self.found(product_id=self.b, category_id=self.x), {self.m3})
        self.assertEqual(self.found(period_start="2026-11-15", period_end="2026-11-30", kind="income"), {self.m4})
        self.assertEqual(self.found(product_id=self.b, kind="transfer", period_start="2026-11-21",
                                    period_end="2026-11-30"), {self.t_in, self.l_in})
        self.assertEqual(self.found(product_id=self.a, kind="transfer", category_id=self.x), set())
        self.assertEqual(self.found(period_start="2026-11-01", period_end="2026-11-30", product_id=self.a,
                                    kind="income", category_id=self.x), {self.m1})

    def test_a_well_formed_id_that_matches_nothing_gives_an_empty_snapshot(self) -> None:
        for filters in ({"product_id": secrets.token_hex(16)}, {"category_id": secrets.token_hex(16)}):
            with self.subTest(filters=list(filters)):
                result = self.listing(self.p, **filters)
                self.assertEqual((result.movements, result.currency_code, result.revision),
                                 ((), "EUR", storage.read_revision(self.p)))

    def test_the_order_is_date_then_id_both_descending_also_in_a_subset(self) -> None:
        full = self.listing(self.p).movements
        self.assertEqual([(m.date, m.id) for m in full], sorted(((m.date, m.id) for m in full), reverse=True))
        same_day = [m.id for m in full if m.date == "2026-11-15"]
        self.assertEqual(same_day, sorted([self.m2, self.m3], reverse=True))  # the id breaks the tie, descending
        subset = self.listing(self.p, product_id=self.a).movements
        self.assertEqual(subset, tuple(m for m in full if m.product_id == self.a))
        self.assertEqual(self.listing(self.p), self.listing(self.p))  # repeated reads are identical


class GroupFilter(MovementsTestCase):
    """`group_id`: one more AND filter on the CURRENT group of the movement's product. A fresh profile:
    group G1 with A (opening 2026-11-10) and B, G2 with C, an empty G0, D without a group; categories X and Y.

        a1  A  income   +100  X  2026-11-15 (matched to a planned item)   b1  B  expense -300  X  2026-11-15
        a2  A  expense  -200  Y  2026-11-15 (deduction 50)                c1  C  income  +400  X  2026-11-15
        a0  A  income    +60  -  2026-01-01 (before the opening)          d1  D  expense -500  -  2026-11-15
        af  A  expense   -50  -  2030-01-01 (future)                      bi  B  expense -120  -  imported
        A -> C transfer 700: out on A 2026-11-20, in on C 2026-11-22;     A -> B transfer 800 on 2026-11-21
    Planned items on A and C are never listed.
    """

    def setUp(self) -> None:
        super().setUp()
        self.p, _ = self.new_profile([])
        settings.save_settings(self.p, storage.read_revision(self.p), categories=[
            CategoryInput(name="X"), CategoryInput(name="Y")], product_layout=ProductLayout(
            groups=[GroupInput(name="G1", products=[ProductInput(name="A", type="checking", opening_date="2026-11-10",
                                                                 opening_balance_minor=1_000),
                                                    ProductInput(name="B", type="wallet")]),
                    GroupInput(name="G2", products=[ProductInput(name="C", type="cash")]),
                    GroupInput(name="G0", products=[])],
            ungrouped_products=[ProductInput(name="D", type="prepaid_card")], ungrouped_position=3))
        ids = dict(self.p.execute("SELECT name, id FROM products UNION ALL SELECT name, id FROM product_groups"
                                  " UNION ALL SELECT name, id FROM categories").fetchall())
        self.a, self.b, self.c, self.d = ids["A"], ids["B"], ids["C"], ids["D"]
        self.g1, self.g2, self.g0, self.x, self.y = ids["G1"], ids["G2"], ids["G0"], ids["X"], ids["Y"]

        def save(product, kind, amount, category, day, deduction=None):
            return ledger.save_movement(self.p, storage.read_revision(self.p), product_id=product, kind=kind,
                                        amount_minor=amount, date=day, description="Mov", category_id=category,
                                        deduction_minor=deduction).id

        self.a1, self.a2 = save(self.a, "income", 100, self.x, "2026-11-15"), save(self.a, "expense", 200, self.y,
                                                                                   "2026-11-15", deduction=50)
        self.a0, self.af = save(self.a, "income", 60, None, "2026-01-01"), save(self.a, "expense", 50, None,
                                                                                "2030-01-01")
        self.b1, self.c1 = save(self.b, "expense", 300, self.x, "2026-11-15"), save(self.c, "income", 400, self.x,
                                                                                    "2026-11-15")
        self.d1 = save(self.d, "expense", 500, None, "2026-11-15")
        data = csv_file("Data;Descrizione;Importo", "16/11/2026;Importata;-1,20")
        preview = preview_import_duplicates(self.p, data, file_name="estratto.csv", model=model(), product_id=self.b)
        self.batch = commit_import_movements(self.p, preview, data, file_name="estratto.csv", model=model(),
                                             product_id=self.b, sheet_name=preview.application.sheet_name,
                                             rows=[choice(2)], confirm_missing_currency=True).batch_id
        (self.bi,) = self.p.execute("SELECT id FROM transactions WHERE import_batch_id = ?", (self.batch,)).fetchone()
        across = ledger.save_transfer(self.p, storage.read_revision(self.p), from_product_id=self.a,
                                      to_product_id=self.c, amount_minor=700, date="2026-11-20", description="Giro")
        ledger.update_transfer(self.p, storage.read_revision(self.p), transfer_id=across.transfer_id,
                               in_date="2026-11-22")
        inside = ledger.save_transfer(self.p, storage.read_revision(self.p), from_product_id=self.a,
                                      to_product_id=self.b, amount_minor=800, date="2026-11-21", description="Giro")
        self.ac_out, self.ac_in, self.ab_out, self.ab_in = across.out_id, across.in_id, inside.out_id, inside.in_id
        self.planned = plans.save_plan(self.p, storage.read_revision(self.p), product_id=self.a, date="2026-11-15",
                                       kind="income", amount_minor=100, description="Previsto").id
        plans.match_plan(self.p, storage.read_revision(self.p), planned_id=self.planned, transaction_id=self.a1,
                         accept_differences=False)
        plans.save_plan(self.p, storage.read_revision(self.p), product_id=self.c, date="2026-12-01", kind="expense",
                        amount_minor=-10, description="Pendente")
        self.g1_rows = {self.a1, self.a2, self.a0, self.af, self.b1, self.bi, self.ac_out, self.ab_out, self.ab_in}

    def found(self, **filters) -> set[str]:
        result = self.listing(self.p, **filters)
        applied = ("period_start", "period_end", "product_id", "kind", "category_id", "group_id")
        self.assertEqual({k: getattr(result, k) for k in applied}, {k: filters.get(k) for k in applied})
        return set(self.ids(result))

    def test_each_group_lists_only_the_movements_of_its_products(self) -> None:
        self.assertEqual(self.found(group_id=self.g1), self.g1_rows)  # also before the opening and in the future
        self.assertEqual(self.found(group_id=self.g2), {self.c1, self.ac_in})
        self.assertEqual(self.found(group_id=self.g0), set())  # an existing empty group
        self.assertEqual(self.found(group_id=secrets.token_hex(16)), set())  # a well-formed id of no group
        everything = self.g1_rows | {self.c1, self.ac_in, self.d1}
        self.assertEqual(self.found(), everything)  # without a group filter: every movement, D included
        self.assertNotIn(self.d1, self.found(group_id=self.g1) | self.found(group_id=self.g2))  # D is in no group

    def test_rows_and_links_are_those_of_the_unfiltered_list(self) -> None:
        full = self.listing(self.p).movements
        group = self.listing(self.p, group_id=self.g1).movements
        self.assertEqual(group, tuple(m for m in full if m.product_id in (self.a, self.b)))  # same rows, same order
        out_side = self.view(self.listing(self.p, group_id=self.g1), self.ac_out)
        self.assertEqual((out_side.transfer_peer_id, out_side.transfer_leg), (self.ac_in, "out"))  # C's side named
        self.assertNotIn(self.ac_in, self.ids(self.listing(self.p, group_id=self.g1)))  # ... never added
        in_side = self.view(self.listing(self.p, group_id=self.g2), self.ac_in)
        self.assertEqual(in_side.transfer_peer_id, self.ac_out)
        a1, a2 = (self.view(self.listing(self.p, group_id=self.g1), i) for i in (self.a1, self.a2))
        self.assertEqual((a1.matched_planned_id, a2.deduction_minor, a2.category_id), (self.planned, 50, self.y))
        imported = self.view(self.listing(self.p, group_id=self.g1), self.bi)
        self.assertEqual((imported.import_batch_id, imported.source_row), (self.batch, 2))

    def test_the_group_combines_with_every_other_filter_with_and(self) -> None:
        self.assertEqual(self.found(group_id=self.g1, product_id=self.a),
                         {self.a1, self.a2, self.a0, self.af, self.ac_out, self.ab_out})
        self.assertEqual(self.found(group_id=self.g1, product_id=self.c), set())  # OR would give C's rows
        self.assertEqual(self.found(group_id=self.g2, product_id=self.c), {self.c1, self.ac_in})
        self.assertEqual(self.found(group_id=self.g1, kind="transfer"), {self.ac_out, self.ab_out, self.ab_in})
        self.assertEqual(self.found(group_id=self.g1, category_id=self.x), {self.a1, self.b1})  # not C's c1
        self.assertEqual(self.found(group_id=self.g1, period_start="2026-11-15", period_end="2026-11-15"),
                         {self.a1, self.a2, self.b1})
        same_day = self.ids(self.listing(self.p, group_id=self.g1, period_start="2026-11-15", period_end="2026-11-15"))
        self.assertEqual(same_day, sorted([self.a1, self.a2, self.b1], reverse=True))  # the id breaks the tie
        self.assertEqual(self.found(group_id=self.g1, product_id=self.a, kind="income", category_id=self.x,
                                    period_start="2026-11-01", period_end="2026-11-30"), {self.a1})

    def test_the_group_is_the_one_a_product_belongs_to_now(self) -> None:
        layout = settings.read_settings(self.p).product_layout
        g1, g2, g0 = layout.groups
        b = [product for product in g1.products if product.id == self.b]
        settings.save_settings(self.p, storage.read_revision(self.p), product_layout=ProductLayout(
            groups=[GroupInput(id=g1.id, name=g1.name, products=[p for p in g1.products if p.id != self.b]),
                    GroupInput(id=g2.id, name=g2.name, products=[*g2.products, *b]), g0],
            ungrouped_products=list(layout.ungrouped_products), ungrouped_position=layout.ungrouped_position))
        self.assertEqual(self.found(group_id=self.g1), {self.a1, self.a2, self.a0, self.af, self.ac_out, self.ab_out})
        self.assertEqual(self.found(group_id=self.g2), {self.c1, self.ac_in, self.b1, self.bi, self.ab_in})
        self.assertEqual(self.view(self.listing(self.p, group_id=self.g2), self.ab_in).transfer_peer_id, self.ab_out)

    def test_the_group_is_chosen_by_its_id_never_by_a_name(self) -> None:
        layout = settings.read_settings(self.p).product_layout
        g1, g2, g0 = layout.groups
        settings.save_settings(self.p, storage.read_revision(self.p), product_layout=ProductLayout(  # G2 named G1's id
            groups=[g1, GroupInput(id=g2.id, name=self.g1, products=list(g2.products)), g0],
            ungrouped_products=list(layout.ungrouped_products), ungrouped_position=layout.ungrouped_position))
        self.assertEqual(self.found(group_id=self.g1), self.g1_rows)  # not C's rows
        self.assertEqual(self.found(group_id=self.g2), {self.c1, self.ac_in})

    def test_bad_group_ids_are_refused_naming_the_field_without_repeating_the_value(self) -> None:
        for value in ("", "ABC", "A" * 32, "G1", "' OR 1=1 --", " " + "0" * 31, 7, True, b"0" * 32, ["0" * 32]):
            with self.subTest(group_id=value):
                statements: list[str] = []
                with self.assertRaises(StorageError) as caught:
                    ledger.list_movements(RecordingAllStatements(self.p, statements), group_id=value)
                self.assertEqual(caught.exception.code, "data.invalid")
                self.assertIn("'group_id'", str(caught.exception))
                if isinstance(value, str) and len(value) > 3:
                    self.assertNotIn(value, str(caught.exception))
                self.assertEqual(statements, [])  # refused before any read

    def test_one_snapshot_for_the_group_and_the_rows(self) -> None:
        statements: list[str] = []
        ledger.list_movements(RecordingAllStatements(self.p, statements), group_id=self.g1)
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        self.assertEqual(len(statements), 5)  # revision, currency, the rows: never one read per row or product
        self.assertFalse(any(self.g1 in s for s in statements), "the group must be a bound parameter")

        (file_name,) = [row[2] for row in self.p.execute("PRAGMA database_list") if row[1] == "main"]
        other = profiles.open_profile(self.lock, file_name.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".db"),
                                      self.password)
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        before, attempt, original = self.listing(self.p, group_id=self.g2), [], storage.read_revision

        def move_d_into_g2(connection) -> None:
            layout = settings.read_settings(connection).product_layout
            g1, g2, g0 = layout.groups
            settings.save_settings(connection, storage.read_revision(connection), product_layout=ProductLayout(
                groups=[g1, GroupInput(id=g2.id, name=g2.name, products=[*g2.products, *layout.ungrouped_products]),
                        g0], ungrouped_products=[], ungrouped_position=0))

        def read_revision_then_move(db):
            value = original(db)
            if db is self.p:
                try:
                    move_d_into_g2(other)
                    attempt.append("committed")
                except Exception as error:  # the expected refusal of the concurrent commit
                    attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_move):
            result = ledger.list_movements(self.p, group_id=self.g2)
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)  # group membership and rows of ONE state
        move_d_into_g2(other)  # after the read the same write goes on
        after = self.listing(self.p, group_id=self.g2)
        self.assertEqual((after.revision, set(self.ids(after))), (before.revision + 1, {self.c1, self.ac_in, self.d1}))

        self.p.execute("BEGIN")
        self.p.execute("UPDATE transactions SET note = 'uncommitted' WHERE id = ?", (self.c1,))
        with self.assertRaises(StorageError) as caught:
            ledger.list_movements(self.p, group_id=self.g2)
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.p.in_transaction)  # the caller's transaction is left as it is
        self.p.execute("ROLLBACK")
        failing = FailingConnection(self.p, "FROM transactions AS t", sqlcipher3.OperationalError("disk I/O error"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
            ledger.list_movements(failing, group_id=self.g2)
        self.assertEqual(failing.statements[-1], "ROLLBACK")
        self.assertEqual(set(self.ids(self.listing(self.p, group_id=self.g2))), {self.c1, self.ac_in, self.d1})


class Inputs(MovementsTestCase):
    def test_bad_filters_are_refused_naming_the_field_without_repeating_the_value(self) -> None:
        injection = "' OR 1=1 --"
        cases = [({"period_start": "2026-11-01"}, "period_end"), ({"period_end": "2026-11-01"}, "period_start"),
                 ({"period_start": "2026-11-02", "period_end": "2026-11-01"}, "period_end"),
                 ({"period_start": "2026-02-30", "period_end": "2026-03-01"}, "period_start"),
                 ({"period_start": "1899-12-31", "period_end": "2026-03-01"}, "period_start"),
                 ({"period_start": "2026-11-01", "period_end": 20261130}, "period_end"),
                 ({"product_id": "ABC"}, "product_id"), ({"product_id": "A" * 32}, "product_id"),
                 ({"product_id": 7}, "product_id"), ({"product_id": injection}, "product_id"),
                 ({"category_id": injection}, "category_id"), ({"category_id": b"0" * 32}, "category_id"),
                 ({"kind": "Income"}, "kind"), ({"kind": "planned"}, "kind"), ({"kind": ["income"]}, "kind"),
                 ({"kind": 1}, "kind"), ({"kind": injection}, "kind")]
        for filters, field in cases:
            with self.subTest(filters=filters):
                error = self.assertListRefused("data.invalid", field, **filters)
                for value in filters.values():
                    if isinstance(value, str) and len(value) > 3:
                        self.assertNotIn(value, str(error))
        self.assertEqual(len(self.listing().movements), 1)  # the connection is still usable


class Snapshot(MovementsTestCase):
    def test_one_read_transaction_with_only_selects(self) -> None:
        statements: list[str] = []
        ledger.list_movements(RecordingAllStatements(self.db, statements), kind="expense")
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)

    def test_writes_give_a_new_coherent_snapshot(self) -> None:
        first = self.listing()
        self.assertEqual((self.ids(first), first.currency_code, first.revision), ([self.expense_id], "EUR",
                                                                                 self.revision))
        created = self.movement(self.wallet, "income", 50, date="2026-11-23", description="Nuovo")
        ledger.save_movement(self.db, self.revision, movement_id=created, product_id=self.card, kind="income",
                             amount_minor=70, date="2026-11-23", description="Nuovo")
        second = self.listing()
        self.assertEqual((self.ids(second), second.revision), ([created, self.expense_id], first.revision + 2))
        self.assertEqual((self.view(second, created).product_id, self.view(second, created).amount_minor),
                         (self.card, 70))
        ledger.confirm_delete_movements(self.db, self.revision, ids=[created], as_of_date="2026-11-24",
                                        today=date(2026, 11, 24))
        self.assertEqual(self.ids(self.listing()), [self.expense_id])

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.db.execute("BEGIN")
        self.db.execute("UPDATE transactions SET note = 'uncommitted' WHERE id = ?", (self.expense_id,))
        with self.assertRaises(StorageError) as caught:
            ledger.list_movements(self.db)
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.db.in_transaction)  # not committed or rolled back by the reader
        self.assertEqual(self.stored(self.db, self.expense_id)["note"], "uncommitted")  # the caller's change is there
        self.db.execute("ROLLBACK")  # the caller ends its own transaction
        self.assertEqual(self.view(self.listing(), self.expense_id).note, "")

    def test_a_concurrent_write_cannot_slip_into_the_snapshot(self) -> None:
        # While list_movements holds its snapshot (after the revision is read, before the rows), a second connection
        # to the same profile tries to commit a new movement; it cannot, so revision and rows are of ONE state.
        other = self.open()
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        revision, before, attempt = self.revision, self.listing(), []
        original = storage.read_revision

        def read_revision_then_write(db):
            value = original(db)
            if db is not self.db:  # storage.write on the other connection reads its own revision: pass through
                return value
            try:
                ledger.save_movement(other, value, product_id=self.wallet, kind="income", amount_minor=12_345,
                                     date="2026-11-22", description="Concorrente")
                attempt.append("committed")
            except Exception as error:  # the expected refusal of the concurrent commit
                attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_write):
            result = ledger.list_movements(self.db)
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)  # same revision, same rows: nothing of the other write
        self.assertFalse(other.in_transaction)
        created = ledger.save_movement(other, revision, product_id=self.wallet, kind="income", amount_minor=12_345,
                                       date="2026-11-22", description="Concorrente").id  # after the read: it goes on
        after = self.listing()
        self.assertEqual((after.revision, self.ids(after)), (revision + 1, [created, self.expense_id]))

    def test_an_error_while_reading_returns_nothing_and_ends_only_the_own_transaction(self) -> None:
        # Fault injection (a test double on the real connection): the SELECT of the rows fails.
        failing = FailingConnection(self.db, "FROM transactions AS t", sqlcipher3.OperationalError("disk I/O error"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
            ledger.list_movements(failing)
        self.assertEqual(failing.statements[-1], "ROLLBACK")
        self.assertFalse(self.db.in_transaction)
        # BEGIN itself fails: the original error comes out and nothing else is run.
        failing = FailingConnection(self.db, "BEGIN", sqlcipher3.OperationalError("database is locked"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "database is locked"):
            ledger.list_movements(failing)
        self.assertEqual(failing.statements, ["BEGIN"])
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.ids(self.listing()), [self.expense_id])  # the connection is still usable

    def test_a_transfer_side_without_its_other_side_is_refused_never_shown(self) -> None:
        # Test-only damage, written with foreign keys off on this connection: a lone transfer side.
        self.db.execute("PRAGMA foreign_keys = OFF")
        try:
            # Direct fixture SQL is required: storage.write rejects this damage (I1, cfdf9f3).
            self.db.execute("INSERT INTO transactions (id, product_id, date, kind, amount_minor, transfer_id,"
                            " transfer_leg, transfer_peer_leg, transfer_peer_amount_minor, description, created_at,"
                            " updated_at) VALUES (?, ?, '2026-11-21', 'transfer', -100, ?, 'out', 'in', 100, 'Solo',"
                            " ?, ?)", (secrets.token_hex(16), self.checking, secrets.token_hex(16), OLD_TIME,
                                       OLD_TIME))
        finally:
            self.db.execute("PRAGMA foreign_keys = ON")
        self.assertListRefused("profile.damaged")
        self.assertListRefused("profile.damaged", product_id=self.checking)
        self.assertEqual(self.ids(self.listing(product_id=self.wallet)), [])  # other rows are still readable

    def test_the_encrypted_file_is_unchanged_by_reads(self) -> None:
        path = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.db.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.db = self.open()
        self.listing()
        self.listing(product_id=self.checking, kind="expense", period_start="2026-01-01", period_end="2026-12-31")
        self.db.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.db = self.open()


class FailingConnection(RecordingAllStatements):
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
