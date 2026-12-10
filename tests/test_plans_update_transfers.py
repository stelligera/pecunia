"""Tests of the edit of an existing PLANNED TRANSFER (`pecunia.plans.update_planned_transfer`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plans_update_transfers -v

One `storage.write` updates BOTH `planned` rows of the pair (same ids, same `transfer_id`, `out` -X, `in` +X,
reciprocal peer amounts). Without matches the products may change too; with at least one matched side the products
of both sides are locked and only the amount, the dates and the descriptions may change. Movements and matches are
never written. Fixtures: real encrypted profiles of `tests/test_transfers.py` (Checking with an opening balance,
Wallet, Card; the manual expense "Groceries" on Checking). A real crash uses a child process of THIS module.
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import plans, profiles, settings, storage
from pecunia.settings import ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_import_commit import RecordingAllStatements
from tests.test_import_preview import OLD_TIME
from tests.test_plans_confirm import TABLES
from tests.test_plans_save_transfers import PlannedTransferTestCase
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish
from tests.test_storage import install_deferred_fk_failure

NEW_DIR = Path(__file__).resolve().parents[1]
CURRENT = object()  # the current revision, so that None can be tested as a malformed one
LOCKED = ("cannot change while a side of the planned transfer is matched; remove its matches with unmatch_plan"
          " first.")


class UpdateTestCase(PlannedTransferTestCase):
    def update_arguments(self, planned_id, **changes) -> dict:
        values = {"planned_id": planned_id, **self.transfer_arguments()}
        values.update(changes)
        return values

    def update(self, saved: plans.SavedPlannedTransfer, *, named: str = "out", connection=None, **changes
               ) -> plans.SavedPlannedTransfer:
        """Update the pair through its `named` side; on success the same pair is returned with a revision + 1, only
        its two planned rows (and meta) changed, and every other row of every table is identical."""
        planned_id = saved.out_planned_id if named == "out" else saved.in_planned_id
        before, revision = self.snapshot(), self.revision
        others = [row for row in self.planned_rows() if row[0] not in (saved.out_planned_id, saved.in_planned_id)]
        created = {side: self.plan_row(side)["created_at"] for side in (saved.out_planned_id, saved.in_planned_id)}
        result = plans.update_planned_transfer(connection or self.db, revision,
                                               **self.update_arguments(planned_id, **changes))
        self.assertEqual(result, plans.SavedPlannedTransfer(saved.transfer_id, saved.out_planned_id,
                                                            saved.in_planned_id, revision + 1))
        self.assertEqual(self.revision, revision + 1)
        self.assertFalse(self.db.in_transaction)
        changed = [name for name, old, new in zip(TABLES, before, self.snapshot()) if old != new]
        self.assertEqual(changed, ["meta", "planned"])  # every test call changes at least one value
        self.assertEqual([row for row in self.planned_rows()
                          if row[0] not in (saved.out_planned_id, saved.in_planned_id)], others)
        for side, created_at in created.items():
            row = self.plan_row(side)
            self.assertEqual((row["created_at"], row["kind"], row["category_id"], row["transfer_id"]),
                             (created_at, "transfer", None, saved.transfer_id))
        self.assertPairIsWhole(saved)
        return result

    def assertUpdateRefused(self, code: str, field: str | None = None, *, planned_id, expected_revision=CURRENT,
                            **changes) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            plans.update_planned_transfer(self.db, revision if expected_revision is CURRENT else expected_revision,
                                          **self.update_arguments(planned_id, **changes))
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision), "a refused update changed data")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def sides(self, saved: plans.SavedPlannedTransfer) -> tuple[dict, dict]:
        return self.plan_row(saved.out_planned_id), self.plan_row(saved.in_planned_id)

    def assertSides(self, saved, out_values: tuple, in_values: tuple) -> None:
        """(product, date, amount, description) of each side; peers, legs and ids follow from the pair checks."""
        keys = ("product_id", "date", "amount_minor", "description")
        out_row, in_row = self.sides(saved)
        self.assertEqual((tuple(out_row[k] for k in keys), tuple(in_row[k] for k in keys)), (out_values, in_values))
        self.assertEqual((out_row["transfer_leg"], out_row["transfer_peer_leg"], out_row["transfer_peer_amount_minor"],
                          in_row["transfer_leg"], in_row["transfer_peer_leg"], in_row["transfer_peer_amount_minor"]),
                         ("out", "in", in_values[2], "in", "out", out_values[2]))

    def match_side(self, saved, leg: str) -> str:
        """match_plan: match one planned side to a new manual movement of the same product, sign, date and amount."""
        planned_id = saved.out_planned_id if leg == "out" else saved.in_planned_id
        row = self.plan_row(planned_id)
        movement_id = self.manual(row["product_id"], row["amount_minor"], date=row["date"], description="Fatto")
        plans.match_plan(self.db, self.revision, planned_id=planned_id, transaction_id=movement_id,
                         accept_differences=False)
        return movement_id


class UpdateUnmatchedPair(UpdateTestCase):
    def test_every_field_of_both_sides_through_either_side(self) -> None:
        for named in ("out", "in"):
            with self.subTest(named=named):
                saved = self.create()
                movements_and_matches = self.movements_and_matches()
                self.update(saved, named=named, from_product_id=self.card, to_product_id=self.checking,
                            amount_minor=4000, out_date="2026-12-10", in_date="2026-12-12",
                            out_description="  Ricarica ", in_description="Café ricevuto")
                self.assertSides(saved, (self.card, "2026-12-10", -4000, "Ricarica"),
                                 (self.checking, "2026-12-12", 4000, "Café ricevuto"))
                self.assertEqual(self.movements_and_matches(), movements_and_matches)
        self.reopen()
        self.assertIsNone(storage._find_invariant_violation(self.db))

    def test_one_product_the_other_or_a_full_swap_keeps_the_roles_and_ids(self) -> None:
        saved = self.create()  # checking -> wallet
        self.update(saved, from_product_id=self.card)
        self.assertSides(saved, (self.card, "2026-12-01", -2500, "Giroconto"),
                         (self.wallet, "2026-12-01", 2500, "Giroconto"))
        self.update(saved, named="in", from_product_id=self.card, to_product_id=self.checking)
        self.assertSides(saved, (self.card, "2026-12-01", -2500, "Giroconto"),
                         (self.checking, "2026-12-01", 2500, "Giroconto"))
        self.update(saved, from_product_id=self.checking, to_product_id=self.card)  # full swap of the two products
        self.assertSides(saved, (self.checking, "2026-12-01", -2500, "Giroconto"),
                         (self.card, "2026-12-01", 2500, "Giroconto"))

    def test_smallest_and_largest_amounts(self) -> None:
        saved = self.create()
        for amount in (1, 10**13):
            with self.subTest(amount=amount):
                self.update(saved, amount_minor=amount)
                self.assertSides(saved, (self.checking, "2026-12-01", -amount, "Giroconto"),
                                 (self.wallet, "2026-12-01", amount, "Giroconto"))
        self.reopen()
        self.assertPairIsWhole(saved)

    def test_saving_the_same_values_is_still_an_update(self) -> None:
        # Convention of save_plan and of the ledger: a save always writes, so the revision grows by one and
        # updated_at is refreshed even when every value equals the stored one. The fixture's old timestamp makes the
        # refresh visible without depending on the clock.
        transfer_id, out_id, in_id = self.planned_pair(self.checking, self.wallet, 2500, out_day="2026-12-01",
                                                       out_text="Giroconto")
        saved = plans.SavedPlannedTransfer(transfer_id, out_id, in_id, self.revision)
        before = self.sides(saved)
        self.update(saved)
        after = self.sides(saved)
        for old, new in zip(before, after):
            self.assertEqual(old["updated_at"], OLD_TIME)
            self.assertNotEqual(new["updated_at"], OLD_TIME)
            self.assertEqual({k: v for k, v in new.items() if k != "updated_at"},
                             {k: v for k, v in old.items() if k != "updated_at"})


class UpdateMatchedPair(UpdateTestCase):
    def scenario(self, matched: str) -> plans.SavedPlannedTransfer:
        """A pair with the `out` side, the `in` side or both sides matched (both: confirmed with
        confirm_transfer_plan)."""
        saved = self.create(amount_minor=700, out_date="2026-11-21", in_date="2026-11-21")
        if matched == "both":
            self.confirm_pair(saved.out_planned_id, amount=700)
        else:
            self.match_side(saved, matched)
        return saved

    def test_amount_dates_and_descriptions_change_and_movements_and_matches_stay(self) -> None:
        for matched in ("out", "in", "both"):
            with self.subTest(matched=matched):
                saved = self.scenario(matched)
                movements_and_matches, balances = self.movements_and_matches(), self.balances()
                self.update(saved, named="in" if matched == "out" else "out", amount_minor=950,
                            out_date="2026-11-25", in_date="2026-11-27", out_description="Esce",
                            in_description="Entra")
                self.assertSides(saved, (self.checking, "2026-11-25", -950, "Esce"),
                                 (self.wallet, "2026-11-27", 950, "Entra"))
                # Every movement column (change_count, provenance, timestamps) and every match: unchanged.
                self.assertEqual(self.movements_and_matches(), movements_and_matches)
                self.assertEqual(self.balances(), balances)

    def test_products_are_locked_while_any_side_is_matched(self) -> None:
        for matched in ("out", "in", "both"):
            with self.subTest(matched=matched):
                saved = self.scenario(matched)
                for changes, field in (({"from_product_id": self.card}, "from_product_id"),
                                       ({"to_product_id": self.card}, "to_product_id"),
                                       ({"from_product_id": self.wallet, "to_product_id": self.checking},
                                        "from_product_id")):
                    error = self.assertUpdateRefused("data.invalid", field, planned_id=saved.in_planned_id,
                                                     amount_minor=700, out_date="2026-11-21", in_date="2026-11-21",
                                                     **changes)
                    self.assertEqual(str(error), f"Invalid field '{field}': {LOCKED}")

    def test_products_can_change_only_after_every_match_is_removed(self) -> None:
        one = self.scenario("out")
        self.unmatch(one.out_planned_id)  # unmatch_plan is a separate action of the user; never done by update
        self.update(one, from_product_id=self.card, to_product_id=self.checking, amount_minor=700)
        both = self.scenario("both")
        self.unmatch(both.out_planned_id)
        self.assertUpdateRefused("data.invalid", "from_product_id", planned_id=both.out_planned_id,
                                 from_product_id=self.card, amount_minor=700)  # the in side is still matched
        self.unmatch(both.in_planned_id)
        self.update(both, from_product_id=self.card, to_product_id=self.checking, amount_minor=700)


class WorksWithTheOtherPlanOperations(UpdateTestCase):
    def test_update_then_confirm_from_either_side(self) -> None:
        for named in ("out", "in"):
            with self.subTest(named=named):
                saved = self.create()
                self.update(saved, from_product_id=self.card, to_product_id=self.checking, amount_minor=6000,
                            out_date="2026-12-10", in_date="2026-12-11")
                planned_before = self.planned_rows()
                confirmed = self.confirm_pair(saved.out_planned_id if named == "out" else saved.in_planned_id,
                                              day="2026-12-12", amount=6100, description="Ricarica fatta")
                self.assertEqual((self.row(confirmed.out_id)["product_id"], self.row(confirmed.out_id)["amount_minor"],
                                  self.row(confirmed.in_id)["product_id"], self.row(confirmed.in_id)["amount_minor"]),
                                 (self.card, -6100, self.checking, 6100))
                matches = {m[0]: (m[1], m[2]) for m in self.matches()}
                self.assertEqual((matches[saved.out_planned_id], matches[saved.in_planned_id]),
                                 ((confirmed.out_id, self.card), (confirmed.in_id, self.checking)))
                self.assertEqual(self.planned_rows(), planned_before)

    def test_save_plan_still_refuses_the_sides(self) -> None:
        saved = self.create()
        self.update(saved, amount_minor=3000)
        for side in (saved.out_planned_id, saved.in_planned_id):
            with self.subTest(side=side):
                self.assertSaveRefused("data.invalid", "planned_id", planned_id=side)


class RefusedUpdate(UpdateTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.create()

    def test_malformed_input(self) -> None:
        side = self.saved.out_planned_id
        for value in (None, True, False, -1, 1.0, "1"):
            with self.subTest(expected_revision=value):
                self.assertUpdateRefused("data.invalid", "expected_revision", planned_id=side,
                                         expected_revision=value)
        for value in (None, True, "", "ABC", side.upper(), side + "0", 7):
            with self.subTest(planned_id=value):
                self.assertUpdateRefused("data.invalid", "planned_id", planned_id=value)
        for field in ("from_product_id", "to_product_id"):
            for value in ("", "ABC", self.card.upper(), None, 7, True):
                with self.subTest(field=field, value=value):
                    self.assertUpdateRefused("data.invalid", field, planned_id=side, **{field: value})
        self.assertUpdateRefused("transfer.same_product", planned_id=side, from_product_id=self.card,
                                 to_product_id=self.card)
        for value in (0, -1, -2500, True, False, 1.0, 2500.0, Decimal("1"), "2500", None, 10**13 + 1):
            with self.subTest(amount=value):
                self.assertUpdateRefused("data.invalid", "amount_minor", planned_id=side, amount_minor=value)
        for field in ("out_date", "in_date"):
            for value in ("2026-02-30", "01/12/2026", "1899-12-31", "2200-01-01", None):
                with self.subTest(field=field, value=value):
                    self.assertUpdateRefused("data.invalid", field, planned_id=side, **{field: value})
        for field in ("out_description", "in_description"):
            for value in ("", "   ", "x" * 501, None, "\ud800"):
                with self.subTest(field=field, value=ascii(value)):
                    self.assertUpdateRefused("data.invalid", field, planned_id=side, **{field: value})

    def test_unknown_or_ordinary_planned_items_and_unknown_products(self) -> None:
        error = self.assertUpdateRefused("data.invalid", "planned_id", planned_id=secrets.token_hex(16))
        self.assertIn("no planned item has this identifier", str(error))
        ordinary = self.planned(self.checking, -100)
        error = self.assertUpdateRefused("data.invalid", "planned_id", planned_id=ordinary)
        self.assertIn("is not a planned transfer", str(error))
        for field in ("from_product_id", "to_product_id"):
            with self.subTest(field=field):
                error = self.assertUpdateRefused("data.invalid", field, planned_id=self.saved.in_planned_id,
                                                 **{field: secrets.token_hex(16)})
                self.assertIn("no product has this identifier", str(error))

    def test_values_outside_the_contract_cannot_be_given(self) -> None:
        before, revision = self.snapshot(), self.revision
        for extra in ({"category_id": self.food}, {"kind": "transfer"}, {"transfer_id": secrets.token_hex(16)},
                      {"note": "x"}):
            with self.subTest(extra=extra), self.assertRaises(TypeError):
                plans.update_planned_transfer(self.db, revision, **self.update_arguments(self.saved.out_planned_id),
                                              **extra)
        self.assertEqual((self.snapshot(), self.revision), (before, revision))

    def damaged(self, rows: list[tuple]) -> None:
        """Test-only damage: planned rows written with foreign keys off on this connection (a lone side or a pair
        whose amounts disagree cannot be committed otherwise)."""
        sql = ("INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
               " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
               " VALUES (?, ?, '2026-11-21', 'transfer', ?, ?, ?, ?, ?, 'Danno', ?, ?)")
        self.db.execute("PRAGMA foreign_keys = OFF")
        try:
            # Deliberate damage cannot pass storage.write; only this fixture
            # connection writes it directly, with foreign keys disabled above.
            self.db.executemany(sql, [row + (OLD_TIME, OLD_TIME) for row in rows])
        finally:
            self.db.execute("PRAGMA foreign_keys = ON")

    def test_a_damaged_pair_is_refused_and_never_repaired(self) -> None:
        lone, lone_transfer = secrets.token_hex(16), secrets.token_hex(16)
        self.damaged([(lone, self.checking, -100, lone_transfer, "out", "in", 100)])
        out_id, in_id, transfer_id = (secrets.token_hex(16) for _ in range(3))
        self.damaged([(out_id, self.checking, -100, transfer_id, "out", "in", 100),
                      (in_id, self.wallet, 200, transfer_id, "in", "out", -200)])  # amounts disagree
        for planned_id in (lone, out_id, in_id):
            with self.subTest(planned_id=planned_id):
                error = self.assertUpdateRefused("profile.damaged", planned_id=planned_id)
                self.assertEqual(str(error), "The planned transfer is not a complete, consistent pair; nothing was"
                                             " written.")

    def test_precedence_and_exact_messages(self) -> None:
        side, unknown, stale = self.saved.out_planned_id, secrets.token_hex(16), self.revision - 1
        matched_saved = self.create(amount_minor=700, out_date="2026-11-21", in_date="2026-11-21")
        self.match_side(matched_saved, "in")
        ordinary = self.planned(self.checking, -100)
        cases = [
            ({"planned_id": "ABC", "from_product_id": "ABC", "expected_revision": stale}, "data.invalid",
             "Invalid field 'planned_id': must be an identifier of 32 lowercase hexadecimal characters."),
            ({"planned_id": side, "from_product_id": self.card, "to_product_id": self.card, "amount_minor": 0},
             "transfer.same_product", "A transfer needs two different products; nothing was written."),
            ({"planned_id": side, "amount_minor": 0, "out_date": "2026-02-30"}, "data.invalid",
             "Invalid field 'amount_minor': must be a whole number of minor units from 1 to 10^13."),
            ({"planned_id": side, "in_date": "2026-02-30", "out_description": ""}, "data.invalid",
             "Invalid field 'in_date': is not a real calendar day."),
            ({"planned_id": unknown, "expected_revision": stale}, "data.conflict",
             "The data changed after it was read; nothing was written."),
            ({"planned_id": unknown, "from_product_id": unknown}, "data.invalid",
             "Invalid field 'planned_id': no planned item has this identifier."),
            ({"planned_id": ordinary, "from_product_id": unknown}, "data.invalid",
             "Invalid field 'planned_id': is not a planned transfer; a planned Income or Expense is edited with"
             " save_plan."),
            ({"planned_id": matched_saved.out_planned_id, "from_product_id": unknown}, "data.invalid",
             "Invalid field 'from_product_id': no product has this identifier."),
            ({"planned_id": matched_saved.out_planned_id, "from_product_id": self.card,
              "to_product_id": self.wallet}, "data.invalid", f"Invalid field 'from_product_id': {LOCKED}"),
        ]
        for changes, code, message in cases:
            with self.subTest(message=message):
                self.assertEqual(str(self.assertUpdateRefused(code, **changes)), message)


class AtomicUpdate(UpdateTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.create()  # unmatched: the commit probe below removes a planned side
        self.changes = {"from_product_id": self.card, "to_product_id": self.checking, "amount_minor": 4000,
                        "out_date": "2026-12-10", "in_date": "2026-12-12"}

    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str) -> BaseException:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            plans.update_planned_transfer(self.db, revision,
                                          **self.update_arguments(self.saved.in_planned_id, **self.changes))
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)  # both sides as before, same revision
        self.assertPairIsWhole(self.saved)
        self.update(self.saved, named="in", **self.changes)  # a new attempt succeeds
        return caught.exception

    def test_one_transaction_two_updates_and_no_other_write(self) -> None:
        statements: list[str] = []
        self.update(self.saved, connection=RecordingAllStatements(self.db, statements), **self.changes)
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        writes = [" ".join(s.split()[:3]) for s in statements if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, ["UPDATE planned SET", "UPDATE planned SET", "UPDATE meta SET"])
        self.assertEqual(statements[-1], "COMMIT")

    def test_failure_before_the_first_update(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_out BEFORE UPDATE ON main.planned WHEN OLD.transfer_leg = 'out'"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_out")

    def test_failure_after_the_first_update(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_after_out AFTER UPDATE ON main.planned WHEN NEW.transfer_leg = 'out'"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_after_out")

    def test_failure_after_the_second_update(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_after_in AFTER UPDATE ON main.planned WHEN NEW.transfer_leg = 'in'"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_after_in")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_revision")

    def test_the_deferred_reciprocal_foreign_key_failing_at_commit(self) -> None:
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'drop_in_side', "planned")
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed", "drop_in_side")

    def test_invariant_i1_stops_a_pair_on_one_product_if_the_python_check_were_bypassed(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER same_product AFTER UPDATE OF date ON main.planned"
                        " WHEN NEW.transfer_leg = 'in' BEGIN UPDATE planned SET product_id = (SELECT product_id"
                        " FROM planned WHERE transfer_id = NEW.transfer_id AND transfer_leg = 'out') WHERE id = NEW.id;"
                        " END")
        error = self.assertFailsAndKeepsEverything(StorageError, "Invariant I1 planned", "same_product")
        self.assertEqual(error.code, "data.invalid")


# A real crash: a child process of this module dies inside the update, after the two UPDATEs, before COMMIT.


def child_main(data_dir: str, profile_id: str, planned_id: str, from_product_id: str, to_product_id: str) -> None:
    password = sys.stdin.readline().rstrip("\n")
    lock = profiles.acquire_instance_lock(Path(data_dir))
    connection = profiles.open_profile(lock, profile_id, password)
    connection.execute("PRAGMA cache_size = 8")

    def crash(db):  # called by storage.write after the operation (two UPDATEs done), before the revision and COMMIT
        add_uncommitted_rows(db)  # existing helper: enough pages written to the file to leave a hot journal
        print("CRASHING", flush=True)
        os._exit(0)  # no COMMIT, no ROLLBACK, no close

    with mock.patch.object(storage, "_find_invariant_violation", crash):
        plans.update_planned_transfer(connection, storage.read_revision(connection), planned_id=planned_id,
                                      from_product_id=from_product_id, to_product_id=to_product_id,
                                      amount_minor=900, out_date="2026-12-10", in_date="2026-12-11",
                                      out_description="Esce", in_description="Entra")
    print("NOT CRASHED", flush=True)


class RealCrash(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-planned-transfer-update-crash-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            self.profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                layout = ProductLayout(groups=[], ungrouped_position=0, ungrouped_products=[
                    ProductInput(name="Checking", type="checking"), ProductInput(name="Wallet", type="wallet")])
                settings.save_settings(connection, storage.read_revision(connection), product_layout=layout)
                self.checking, self.wallet = (
                    connection.execute("SELECT id FROM products WHERE name = ?", (name,)).fetchone()[0]
                    for name in ("Checking", "Wallet"))
                self.saved = plans.save_planned_transfer(
                    connection, storage.read_revision(connection), from_product_id=self.checking,
                    to_product_id=self.wallet, amount_minor=100, out_date="2026-12-01", in_date="2026-12-01",
                    out_description="Giroconto", in_description="Giroconto")
                self.before = tuple(connection.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES)
            finally:
                connection.close()
        self.journal = self.data_dir / "profiles" / f"{self.profile.id}.db-journal"

    def test_a_crash_before_commit_keeps_the_pair_as_it_was(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_plans_update_transfers", "child",
                                  str(self.data_dir), self.profile.id, self.saved.in_planned_id, self.wallet,
                                  self.checking],
                                 cwd=NEW_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        child.stdin.write(self.password + "\n")
        child.stdin.flush()
        self.assertEqual(child.stdout.readline().strip(), "CRASHING")
        finish(child)
        self.assertEqual(self.journal.read_bytes()[:8], JOURNAL_MAGIC)
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            # SQLite recovers the hot journal while opening
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                after = tuple(connection.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES)
                self.assertEqual(after, self.before)  # both sides as before, same revision
                self.assertIsNone(storage._find_invariant_violation(connection))
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                result = plans.update_planned_transfer(
                    connection, storage.read_revision(connection), planned_id=self.saved.in_planned_id,
                    from_product_id=self.wallet, to_product_id=self.checking, amount_minor=900, out_date="2026-12-10",
                    in_date="2026-12-11", out_description="Esce", in_description="Entra")
                self.assertEqual(result.revision, self.saved.revision + 1)
                self.assertEqual(connection.execute("SELECT product_id, amount_minor FROM planned WHERE id = ?",
                                                    (self.saved.out_planned_id,)).fetchone(), (self.wallet, -900))
            finally:
                connection.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
