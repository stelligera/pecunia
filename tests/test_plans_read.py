"""Tests of the read-only view of the planned items (`pecunia.plans.list_plans`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plans_read -v

`list_plans` returns every `planned` row (a planned transfer gives its two sides), its current match if a
`plan_matches` row exists, and a status derived at read time for each row: matched, else expired (date before
`as_of_date`), else pending. One read transaction (BEGIN, only SELECT, ROLLBACK) gives the revision and the rows from
the same snapshot; nothing is ever written. Fixtures: real encrypted profiles of `tests/test_transfers.py` (Checking
with an opening balance, Wallet, Card; categories Food and Salary; the manual expense "Groceries" on Checking).
"""

from __future__ import annotations

import secrets
import unittest
from datetime import date
from unittest import mock

from pecunia import plans, storage
from pecunia.storage import StorageError
from tests.test_import_commit import RecordingAllStatements
from tests.test_import_commit_plans import matched
from tests.test_import_preview import OLD_TIME, statement
from tests.test_plans_confirm import TABLES
from tests.test_plans_delete import DeleteTestCase

TODAY = "2026-11-24"


class ReadTestCase(DeleteTestCase):
    def read(self, as_of_date: str = TODAY, connection=None) -> plans.PlansSnapshot:
        """Read; the result carries the current revision and the given day, and nothing in the file changed."""
        before, revision, changes = self.snapshot(), self.revision, self.db.total_changes
        result = plans.list_plans(connection or self.db, as_of_date=as_of_date)
        self.assertIsInstance(result, plans.PlansSnapshot)
        self.assertEqual((result.revision, result.as_of_date), (revision, as_of_date))
        self.assertEqual((self.snapshot(), self.revision, self.db.total_changes), (before, revision, changes))
        self.assertFalse(self.db.in_transaction)
        self.assertIsInstance(result.items, tuple)
        return result

    def view(self, result: plans.PlansSnapshot, planned_id: str) -> plans.PlanView:
        found = [item for item in result.items if item.id == planned_id]
        self.assertEqual(len(found), 1, planned_id)
        return found[0]

    def statuses(self, result: plans.PlansSnapshot) -> dict[str, tuple[str, str | None]]:
        return {item.id: (item.status, item.matched_transaction_id) for item in result.items}

    def assertReadRefused(self, code: str, field: str | None = None, **arguments) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            plans.list_plans(self.db, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        return caught.exception


class ReadOrdinaryPlans(ReadTestCase):
    def test_no_planned_items(self) -> None:
        result = self.read()
        self.assertEqual(result.items, ())
        self.assertEqual(result, plans.PlansSnapshot(self.revision, TODAY, ()))

    def test_every_field_of_ordinary_items_in_a_stable_order(self) -> None:
        salary = self.planned(self.checking, 150000, day="2026-12-05", category_id=self.salary,
                              description="Stipendio")
        first = self.planned(self.wallet, -1200, day="2026-11-01", description="Bolletta")
        second = self.planned(self.card, -500, day="2026-11-01", description="Ricarica")
        result = self.read()
        same_day = sorted((first, second))
        self.assertEqual([item.id for item in result.items], [*same_day, salary])  # date, then id
        self.assertEqual(self.view(result, salary), plans.PlanView(
            id=salary, product_id=self.checking, date="2026-12-05", kind="income", amount_minor=150000,
            category_id=self.salary, description="Stipendio", transfer_id=None, transfer_leg=None,
            matched_transaction_id=None, status="pending"))
        bill = self.view(result, first)
        self.assertEqual((bill.kind, bill.amount_minor, bill.category_id, bill.status), ("expense", -1200, None,
                                                                                         "expired"))
        self.assertIs(type(bill.amount_minor), int)

    def test_status_follows_the_reference_day(self) -> None:
        before = self.planned(self.checking, -100, day="2026-11-23")
        same = self.planned(self.checking, -100, day="2026-11-24")
        after = self.planned(self.checking, -100, day="2026-11-25")
        self.assertEqual(self.statuses(self.read("2026-11-24")),
                         {before: ("expired", None), same: ("pending", None), after: ("pending", None)})
        self.assertEqual(self.statuses(self.read("2026-11-23"))[before], ("pending", None))
        self.assertEqual(self.statuses(self.read("2026-11-26"))[after], ("expired", None))

    def test_leap_days_and_the_date_limits(self) -> None:
        leap_eve = self.planned(self.checking, -100, day="2028-02-28")
        leap_day = self.planned(self.checking, -100, day="2028-02-29")
        oldest = self.planned(self.checking, -100, day="1900-01-01")
        newest = self.planned(self.checking, -100, day="2199-12-31")
        self.assertEqual(self.statuses(self.read("2028-02-29")),
                         {leap_eve: ("expired", None), leap_day: ("pending", None), oldest: ("expired", None),
                          newest: ("pending", None)})
        self.assertEqual(self.statuses(self.read("1900-01-01"))[oldest], ("pending", None))
        self.assertEqual(self.statuses(self.read("2199-12-31"))[newest], ("pending", None))

    def test_a_malformed_reference_day_is_refused(self) -> None:
        self.planned(self.checking, -100)
        for value in ("2026-02-30", "2027-02-29", "2026-13-01", "24/11/2026", "20261124", " 2026-11-24", "",
                      "1899-12-31", "2200-01-01", None, 20261124, date(2026, 11, 24)):
            with self.subTest(as_of_date=value):
                self.assertReadRefused("data.invalid", "as_of_date", as_of_date=value)
        with self.assertRaises(TypeError):
            plans.list_plans(self.db, TODAY)  # keyword only
        with self.assertRaises(TypeError):
            plans.list_plans(self.db)  # the reference day is explicit: no clock is read


class ReadMatches(ReadTestCase):
    def test_explicit_confirmed_and_imported_matches_carry_the_persisted_movement(self) -> None:
        manual = self.planned(self.checking, -700, day="2026-11-20")
        movement = self.manual(self.checking, -650, date="2026-11-22", description="Pagata diversa")
        plans.match_plan(self.db, self.revision, planned_id=manual, transaction_id=movement, accept_differences=True)
        confirmed = self.planned(self.wallet, -3000, day="2026-11-30")
        saved = self.confirm(confirmed, day="2026-11-18", amount=-3100)
        imported = self.plan(self.checking, -150, day="2026-11-21")
        batch = self.commit(statement("21/11/2026;Caffè;-1,50"), [matched(2, imported, self.food)])
        statuses = self.statuses(self.read())
        self.assertEqual(statuses[manual], ("matched", movement))  # different date and amount: still matched
        self.assertEqual(statuses[confirmed], ("matched", saved.id))  # a future date does not matter
        self.assertEqual(statuses[imported], ("matched", self.batch_movements(batch.batch_id)[0]["id"]))

    def test_a_similar_movement_is_not_a_match(self) -> None:
        planned_id = self.planned(self.checking, -999, day="2026-11-21", description="Identica")
        self.manual(self.checking, -999, date="2026-11-21", description="Identica")
        self.assertEqual(self.statuses(self.read())[planned_id], ("expired", None))

    def test_after_an_unmatch_the_date_decides_again_and_the_movement_stays(self) -> None:
        planned_id, movement_id = self.matched_expense(-700)  # planned on 2026-11-21
        self.assertEqual(self.statuses(self.read())[planned_id], ("matched", movement_id))
        movement = self.row(movement_id)
        self.unmatch(planned_id)
        self.assertEqual(self.statuses(self.read("2026-11-24"))[planned_id], ("expired", None))
        self.assertEqual(self.statuses(self.read("2026-11-20"))[planned_id], ("pending", None))
        self.assertEqual(self.row(movement_id), movement)


class ReadPlannedTransfers(ReadTestCase):
    def test_both_sides_with_their_own_values_even_when_not_adjacent(self) -> None:
        saved = self.create(amount_minor=4000, out_date="2026-11-01", in_date="2026-12-15", out_description="Esce",
                            in_description="Entra")
        between = self.planned(self.checking, -100, day="2026-11-20")
        result = self.read()
        ids = [item.id for item in result.items]
        self.assertEqual(ids, [saved.out_planned_id, between, saved.in_planned_id])
        self.assertEqual(self.view(result, saved.out_planned_id), plans.PlanView(
            id=saved.out_planned_id, product_id=self.checking, date="2026-11-01", kind="transfer",
            amount_minor=-4000, category_id=None, description="Esce", transfer_id=saved.transfer_id,
            transfer_leg="out", matched_transaction_id=None, status="expired"))
        self.assertEqual(self.view(result, saved.in_planned_id), plans.PlanView(
            id=saved.in_planned_id, product_id=self.wallet, date="2026-12-15", kind="transfer",
            amount_minor=4000, category_id=None, description="Entra", transfer_id=saved.transfer_id,
            transfer_leg="in", matched_transaction_id=None, status="pending"))

    def test_each_side_has_its_own_status(self) -> None:
        only_out = self.create(amount_minor=700, out_date="2026-11-21", in_date="2026-11-21")
        only_in = self.create(amount_minor=800, out_date="2026-11-21", in_date="2026-11-21",
                              from_product_id=self.card, to_product_id=self.wallet)
        both = self.create(amount_minor=900, out_date="2026-11-21", in_date="2026-11-21",
                           from_product_id=self.wallet, to_product_id=self.card)
        out_movement = self.match_side(only_out, "out")
        in_movement = self.match_side(only_in, "in")
        confirmed = self.confirm_pair(both.in_planned_id, amount=900)
        statuses = self.statuses(self.read())
        self.assertEqual((statuses[only_out.out_planned_id], statuses[only_out.in_planned_id]),
                         (("matched", out_movement), ("expired", None)))
        self.assertEqual((statuses[only_in.out_planned_id], statuses[only_in.in_planned_id]),
                         (("expired", None), ("matched", in_movement)))
        self.assertEqual((statuses[both.out_planned_id], statuses[both.in_planned_id]),
                         (("matched", confirmed.out_id), ("matched", confirmed.in_id)))

    def test_edits_and_deletions_are_reflected_without_resurrecting_rows(self) -> None:
        ordinary = self.save(description="Prima")
        self.save(planned_id=ordinary.id, product_id=self.wallet, kind="income", amount_minor=800,
                  description="Dopo")  # save_plan
        pair = self.create(amount_minor=700, out_date="2026-11-21", in_date="2026-11-21")
        movement = self.match_side(pair, "out")
        self.update(pair, named="in", amount_minor=750, out_date="2026-11-26", in_date="2026-11-27",
                    out_description="Rivista")  # update_planned_transfer on a pair with one matched side
        result = self.read()
        edited = self.view(result, ordinary.id)
        self.assertEqual((edited.product_id, edited.kind, edited.amount_minor, edited.description),
                         (self.wallet, "income", 800, "Dopo"))
        out_side, in_side = self.view(result, pair.out_planned_id), self.view(result, pair.in_planned_id)
        self.assertEqual((out_side.amount_minor, out_side.date, out_side.description, out_side.status,
                          out_side.matched_transaction_id), (-750, "2026-11-26", "Rivista", "matched", movement))
        self.assertEqual((in_side.amount_minor, in_side.date, in_side.status), (750, "2026-11-27", "pending"))
        self.delete(ordinary.id, gone=(ordinary.id,))  # delete_plan
        self.delete(pair.in_planned_id, gone=self.pair_ids(pair))
        self.assertEqual(self.read().items, ())  # no lone side, nothing resurrected


class ReadOnlySnapshot(ReadTestCase):
    def test_one_read_transaction_with_only_selects(self) -> None:
        self.create()
        self.matched_expense()
        statements: list[str] = []
        self.read(connection=RecordingAllStatements(self.db, statements))
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        self.reopen()  # the file is unchanged: schema v1 and invariants checked at opening
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertIsNone(storage._find_invariant_violation(self.db))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.planned(self.checking, -100)
        self.db.execute("BEGIN")
        self.db.execute("SELECT 1 FROM planned").fetchall()
        with self.assertRaises(StorageError) as caught:
            plans.list_plans(self.db, as_of_date=TODAY)
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.db.in_transaction)  # not committed or rolled back by list_plans
        self.db.execute("ROLLBACK")

    def test_a_concurrent_write_cannot_slip_between_the_revision_and_the_rows(self) -> None:
        # While list_plans holds its read snapshot, a second connection to the same profile tries to commit a new
        # planned item; it cannot commit while the snapshot is held, so the result is the state of ONE revision.
        self.planned(self.checking, -100, day="2026-11-01")
        other = self.open()
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        revision, attempt = self.revision, []
        original = storage.read_revision

        def read_revision_then_write(db):
            value = original(db)
            if db is not self.db:  # storage.write on the other connection reads its own revision: pass through
                return value
            insert = ("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at,"
                      " updated_at) VALUES (?, ?, '2026-11-02', 'expense', -1, 'Concorrente', ?, ?)")
            try:
                storage.write(other, value, lambda w: w.execute(insert, (secrets.token_hex(16), self.checking,
                                                                         OLD_TIME, OLD_TIME)))
                attempt.append("committed")
            except Exception as error:  # the expected refusal of the concurrent commit
                attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_write):
            result = plans.list_plans(self.db, as_of_date=TODAY)
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual((result.revision, len(result.items)), (revision, 1))
        self.assertFalse(other.in_transaction)
        self.assertEqual((self.revision, len(self.read().items)), (revision, 1))  # the refused write left nothing

    def test_a_damaged_planned_pair_is_refused_never_shown(self) -> None:
        # Test-only damage, written with foreign keys off on this connection: a lone planned side.
        self.db.execute("PRAGMA foreign_keys = OFF")
        try:
            # Direct fixture SQL is required: storage.write rejects this damage.
            self.db.execute("INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
                           " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
                           " VALUES (?, ?, '2026-11-21', 'transfer', -100, ?, 'out', 'in', 100, 'Solo', ?, ?)",
                           (secrets.token_hex(16), self.checking, secrets.token_hex(16), OLD_TIME, OLD_TIME))
        finally:
            self.db.execute("PRAGMA foreign_keys = ON")
        self.assertReadRefused("profile.damaged", as_of_date=TODAY)


if __name__ == "__main__":
    unittest.main()
