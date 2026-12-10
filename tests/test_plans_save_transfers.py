"""Tests of the creation of a PLANNED TRANSFER (`pecunia.plans.save_planned_transfer`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plans_save_transfers -v

One `storage.write` inserts two `planned` rows with one new `transfer_id`: the `out` side (-X) on the source product
and the `in` side (+X) on the destination product, each with its own date and description, no category. No movement,
match or import batch is written. Editing and deleting planned transfers are tested elsewhere. Fixtures: real encrypted
profiles of `tests/test_transfers.py` (Checking with an opening balance, Wallet, Card; the manual expense "Groceries"
on Checking). A real crash uses a child process of THIS module (standard library only).
"""

from __future__ import annotations

import os
import re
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
from tests.test_plans_confirm import TABLES
from tests.test_plans_save import SaveTestCase
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish
from tests.test_storage import install_deferred_fk_failure

NEW_DIR = Path(__file__).resolve().parents[1]
ID = re.compile(r"\A[0-9a-f]{32}\Z")
TIMESTAMP = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
CURRENT = object()  # the current revision, so that None can be tested as a malformed one


class PlannedTransferTestCase(SaveTestCase):
    def transfer_arguments(self, **changes) -> dict:
        values = {"from_product_id": self.checking, "to_product_id": self.wallet, "amount_minor": 2500,
                  "out_date": "2026-12-01", "in_date": "2026-12-01", "out_description": "Giroconto",
                  "in_description": "Giroconto"}
        values.update(changes)
        return values

    def create(self, connection=None, **changes) -> plans.SavedPlannedTransfer:
        """Create; on success exactly two planned rows are added, the revision grew by 1 and nothing else changed."""
        before, revision, planned_before = self.snapshot(), self.revision, self.planned_rows()
        result = plans.save_planned_transfer(connection or self.db, revision, **self.transfer_arguments(**changes))
        self.assertIsInstance(result, plans.SavedPlannedTransfer)
        self.assertEqual((result.revision, self.revision), (revision + 1, revision + 1))
        self.assertFalse(self.db.in_transaction)
        changed = [name for name, old, new in zip(TABLES, before, self.snapshot()) if old != new]
        self.assertEqual(changed, ["meta", "planned"])
        new_ids = {row[0] for row in self.planned_rows()} - {row[0] for row in planned_before}
        self.assertEqual(new_ids, {result.out_planned_id, result.in_planned_id})
        self.assertLessEqual(set(planned_before), set(self.planned_rows()))  # existing planned items untouched
        return result

    def assertCreateRefused(self, code: str, field: str | None = None, *, expected_revision=CURRENT, **changes
                            ) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            plans.save_planned_transfer(self.db, revision if expected_revision is CURRENT else expected_revision,
                                        **self.transfer_arguments(**changes))
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision), "a refused creation changed data")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def assertPairIsWhole(self, saved: plans.SavedPlannedTransfer) -> None:
        """Semantic checks that quick_check cannot make: reciprocity, opposite amounts, two products (I1)."""
        self.assertIsNone(storage._find_invariant_violation(self.db))  # I1-I4 of storage.write, also on planned
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA quick_check").fetchall(), [("ok",)])
        pair = self.db.execute(
            "SELECT a.id, b.id FROM planned a JOIN planned b ON b.transfer_id = a.transfer_id"
            " AND b.transfer_leg = a.transfer_peer_leg AND b.amount_minor = a.transfer_peer_amount_minor"
            " AND a.amount_minor = b.transfer_peer_amount_minor AND b.product_id <> a.product_id"
            " WHERE a.transfer_id = ? AND a.transfer_leg = 'out'", (saved.transfer_id,)).fetchall()
        self.assertEqual(pair, [(saved.out_planned_id, saved.in_planned_id)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM planned WHERE transfer_id = ?",
                                         (saved.transfer_id,)).fetchone()[0], 2)


class CreatePlannedTransfer(PlannedTransferTestCase):
    def test_same_and_different_dates_and_descriptions_survive_reopening(self) -> None:
        same = self.create()
        different = self.create(from_product_id=self.card, to_product_id=self.checking, amount_minor=3000,
                                out_date="2026-12-01", in_date="2026-12-03", out_description="  Ricarica carta ",
                                in_description="Café ricevuto")
        for saved in (same, different):
            self.assertEqual(len({saved.transfer_id, saved.out_planned_id, saved.in_planned_id}), 3)
            for identifier in (saved.transfer_id, saved.out_planned_id, saved.in_planned_id):
                self.assertRegex(identifier, ID)
        self.assertNotEqual(same.transfer_id, different.transfer_id)
        self.reopen()  # reads come from the encrypted file; open_profile checks schema v1 and invariants
        self.assertEqual(self.revision, different.revision)
        for saved, out_values, in_values in (
                (same, (self.checking, "2026-12-01", -2500, "Giroconto", 2500),
                 (self.wallet, "2026-12-01", 2500, "Giroconto", -2500)),
                (different, (self.card, "2026-12-01", -3000, "Ricarica carta", 3000),
                 (self.checking, "2026-12-03", 3000, "Café ricevuto", -3000))):
            out_row, in_row = self.plan_row(saved.out_planned_id), self.plan_row(saved.in_planned_id)
            for row, leg, peer_leg, values in ((out_row, "out", "in", out_values), (in_row, "in", "out", in_values)):
                self.assertEqual(tuple(row[k] for k in ("product_id", "date", "amount_minor", "description",
                                                        "transfer_peer_amount_minor")), values)
                self.assertEqual((row["kind"], row["transfer_id"], row["transfer_leg"], row["transfer_peer_leg"],
                                  row["category_id"]), ("transfer", saved.transfer_id, leg, peer_leg, None))
            # One technical timestamp for both sides, created_at = updated_at.
            self.assertRegex(out_row["created_at"], TIMESTAMP)
            self.assertEqual({out_row["created_at"], out_row["updated_at"], in_row["created_at"],
                              in_row["updated_at"]}, {out_row["created_at"]})
            self.assertPairIsWhole(saved)
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_smallest_and_largest_amounts(self) -> None:
        tiny = self.create(amount_minor=1)
        huge = self.create(amount_minor=10**13, from_product_id=self.wallet, to_product_id=self.card)
        self.assertEqual((self.plan_row(tiny.out_planned_id)["amount_minor"],
                          self.plan_row(tiny.in_planned_id)["transfer_peer_amount_minor"]), (-1, -1))
        self.assertEqual((self.plan_row(huge.in_planned_id)["amount_minor"],
                          self.plan_row(huge.out_planned_id)["transfer_peer_amount_minor"]), (10**13, 10**13))
        self.reopen()
        self.assertPairIsWhole(tiny)
        self.assertPairIsWhole(huge)

    def test_no_movement_match_or_real_balance_changes(self) -> None:
        movements_and_matches, balances = self.movements_and_matches(), self.balances()
        total = self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0]
        self.create(amount_minor=90000)
        self.assertEqual(self.movements_and_matches(), movements_and_matches)
        self.assertEqual(self.balances(), balances)
        self.assertEqual(self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0], total)


class WorksWithTheOtherPlanOperations(PlannedTransferTestCase):
    def test_confirmation_of_the_pair_from_either_side_leaves_it_unchanged(self) -> None:
        for named in ("out", "in"):
            with self.subTest(named=named):
                saved = self.create(out_date="2026-12-01", in_date="2026-12-02", out_description="Esce",
                                    in_description="Entra")
                planned_before = self.planned_rows()
                confirmed = self.confirm_pair(saved.out_planned_id if named == "out" else saved.in_planned_id,
                                              day="2026-12-05", amount=2600, description="Giroconto fatto")
                for movement_id, product, amount in ((confirmed.out_id, self.checking, -2600),
                                                     (confirmed.in_id, self.wallet, 2600)):
                    row = self.row(movement_id)
                    self.assertEqual((row["product_id"], row["amount_minor"], row["date"], row["description"]),
                                     (product, amount, "2026-12-05", "Giroconto fatto"))  # the confirmed values
                matches = {m[0]: m[1] for m in self.matches()}
                self.assertEqual((matches[saved.out_planned_id], matches[saved.in_planned_id]),
                                 (confirmed.out_id, confirmed.in_id))
                self.assertEqual(self.planned_rows(), planned_before)  # the planned items stay as they are

    def test_each_side_is_matched_separately_and_one_can_be_unmatched(self) -> None:
        saved = self.create(amount_minor=700, out_date="2026-11-21", in_date="2026-11-21")
        paid = self.manual(self.checking, -700, date="2026-11-21", description="Uscito")
        received = self.manual(self.wallet, 700, date="2026-11-21", description="Entrato")
        plans.match_plan(self.db, self.revision, planned_id=saved.out_planned_id, transaction_id=paid,
                         accept_differences=False)
        self.assertPairRefused("data.invalid", saved.in_planned_id, "planned_id", amount=700)  # one side matched
        plans.match_plan(self.db, self.revision, planned_id=saved.in_planned_id, transaction_id=received,
                         accept_differences=False)
        planned_before, movements = self.planned_rows(), (self.row(paid), self.row(received))
        in_match = [m for m in self.matches() if m[0] == saved.in_planned_id]
        self.unmatch(saved.out_planned_id)
        self.assertEqual([m for m in self.matches() if m[0] == saved.in_planned_id], in_match)
        self.assertEqual(self.planned_rows(), planned_before)
        self.assertEqual((self.row(paid), self.row(received)), movements)
        self.assertPairIsWhole(saved)

    def test_save_plan_refuses_to_edit_a_side(self) -> None:
        saved = self.create()
        for side in (saved.out_planned_id, saved.in_planned_id):
            with self.subTest(side=side):
                error = self.assertSaveRefused("data.invalid", "planned_id", planned_id=side)
                self.assertIn("is one side of a planned transfer", str(error))


class RefusedPlannedTransfer(PlannedTransferTestCase):
    def test_revisions_and_products(self) -> None:
        for value in (None, True, False, -1, 1.0, "1"):
            with self.subTest(expected_revision=value):
                self.assertCreateRefused("data.invalid", "expected_revision", expected_revision=value)
        self.assertCreateRefused("data.conflict", expected_revision=self.revision - 1)
        self.assertCreateRefused("data.conflict", expected_revision=self.revision + 1)
        for field in ("from_product_id", "to_product_id"):
            for value in ("", "ABC", self.wallet.upper(), self.card + "0", None, 7, True):
                with self.subTest(field=field, value=value):
                    self.assertCreateRefused("data.invalid", field, **{field: value})
            with self.subTest(field=field, value="unknown"):
                error = self.assertCreateRefused("data.invalid", field, **{field: secrets.token_hex(16)})
                self.assertIn("no product has this identifier", str(error))
        self.assertCreateRefused("transfer.same_product", from_product_id=self.wallet, to_product_id=self.wallet)

    def test_amounts(self) -> None:
        for value in (0, -1, -2500, True, False, 1.0, 2500.0, Decimal("1"), "2500", None, 10**13 + 1):
            with self.subTest(value=value):
                self.assertCreateRefused("data.invalid", "amount_minor", amount_minor=value)

    def test_dates_and_descriptions_of_each_side(self) -> None:
        for field in ("out_date", "in_date"):
            for value in ("2026-02-30", "01/12/2026", "1899-12-31", "2200-01-01", " 2026-12-01", None, 20261201):
                with self.subTest(field=field, value=value):
                    self.assertCreateRefused("data.invalid", field, **{field: value})
        for field in ("out_description", "in_description"):
            for value in ("", "   ", "x" * 501, None, 5, "\ud800", chr(0xD83D) + chr(0xDE00)):
                with self.subTest(field=field, value=ascii(value)):
                    self.assertCreateRefused("data.invalid", field, **{field: value})

    def test_values_outside_the_contract_cannot_be_given(self) -> None:
        before, revision = self.snapshot(), self.revision
        for extra in ({"planned_id": secrets.token_hex(16)}, {"category_id": self.food}, {"note": "x"}):
            with self.subTest(extra=extra), self.assertRaises(TypeError):
                plans.save_planned_transfer(self.db, revision, **self.transfer_arguments(), **extra)
        self.assertEqual((self.snapshot(), self.revision), (before, revision))

    def test_precedence_and_exact_messages(self) -> None:
        unknown = secrets.token_hex(16)
        stale = self.revision - 1
        cases = [
            ({"expected_revision": True, "from_product_id": "ABC"}, "data.invalid",
             "Invalid field 'expected_revision': must be a whole number from 0."),
            ({"from_product_id": "ABC", "to_product_id": "ABC"}, "data.invalid",
             "Invalid field 'from_product_id': must be an identifier of 32 lowercase hexadecimal characters."),
            ({"from_product_id": self.card, "to_product_id": self.card, "amount_minor": 0}, "transfer.same_product",
             "A transfer needs two different products; nothing was written."),
            ({"amount_minor": 0, "out_date": "2026-02-30"}, "data.invalid",
             "Invalid field 'amount_minor': must be a whole number of minor units from 1 to 10^13."),
            ({"out_date": "2026-02-30", "in_date": "2026-02-30"}, "data.invalid",
             "Invalid field 'out_date': is not a real calendar day."),
            ({"in_date": "2026-02-30", "out_description": ""}, "data.invalid",
             "Invalid field 'in_date': is not a real calendar day."),
            ({"expected_revision": stale, "from_product_id": unknown}, "data.conflict",
             "The data changed after it was read; nothing was written."),
            ({"from_product_id": unknown, "to_product_id": secrets.token_hex(16)}, "data.invalid",
             "Invalid field 'from_product_id': no product has this identifier."),
            ({"to_product_id": unknown}, "data.invalid",
             "Invalid field 'to_product_id': no product has this identifier."),
        ]
        for changes, code, message in cases:
            with self.subTest(changes=sorted(changes)):
                error = self.assertCreateRefused(code, **changes)
                self.assertEqual(str(error), message)
        # The out description is reported before the in description (both empty), then the in one alone.
        self.assertIn("'out_description'", str(self.assertCreateRefused("data.invalid", out_description="",
                                                                        in_description="")))
        self.assertIn("'in_description'", str(self.assertCreateRefused("data.invalid", in_description="")))


class AtomicPlannedTransfer(PlannedTransferTestCase):
    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str) -> BaseException:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            plans.save_planned_transfer(self.db, revision, **self.transfer_arguments())
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)  # no planned side, same revision
        self.assertEqual(self.db.execute("SELECT count(*) FROM planned WHERE kind = 'transfer'").fetchone()[0], 0)
        self.assertPairIsWhole(self.create())  # a new attempt succeeds
        return caught.exception

    def test_one_transaction_two_inserts_and_no_other_write(self) -> None:
        statements: list[str] = []
        self.create(connection=RecordingAllStatements(self.db, statements))
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        writes = [" ".join(s.split()[:3]) for s in statements if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, ["INSERT INTO planned", "INSERT INTO planned", "UPDATE meta SET"])
        self.assertEqual(statements[-1], "COMMIT")

    def test_failure_after_the_first_insert(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_in_side BEFORE INSERT ON main.planned WHEN NEW.transfer_leg = 'in'"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_in_side")

    def test_failure_after_the_second_insert(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_after_in AFTER INSERT ON main.planned WHEN NEW.transfer_leg = 'in'"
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
        # Probe: after the "in" INSERT the trigger moves that side onto the product of the "out" side.
        self.db.execute("CREATE TEMP TRIGGER same_product AFTER INSERT ON main.planned WHEN NEW.transfer_leg = 'in'"
                        " BEGIN UPDATE planned SET product_id = (SELECT product_id FROM planned"
                        " WHERE transfer_id = NEW.transfer_id AND transfer_leg = 'out') WHERE id = NEW.id; END")
        error = self.assertFailsAndKeepsEverything(StorageError, "Invariant I1 planned", "same_product")
        self.assertEqual(error.code, "data.invalid")


# A real crash: a child process of this module dies inside the creation, after the two INSERTs, before COMMIT.


def child_main(data_dir: str, profile_id: str, from_product_id: str, to_product_id: str) -> None:
    password = sys.stdin.readline().rstrip("\n")
    lock = profiles.acquire_instance_lock(Path(data_dir))
    connection = profiles.open_profile(lock, profile_id, password)
    connection.execute("PRAGMA cache_size = 8")

    def crash(db):  # called by storage.write after the operation (two INSERTs done), before the revision and COMMIT
        add_uncommitted_rows(db)  # existing helper: enough pages written to the file to leave a hot journal
        print("CRASHING", flush=True)
        os._exit(0)  # no COMMIT, no ROLLBACK, no close

    with mock.patch.object(storage, "_find_invariant_violation", crash):
        plans.save_planned_transfer(connection, storage.read_revision(connection), from_product_id=from_product_id,
                                    to_product_id=to_product_id, amount_minor=100, out_date="2026-12-01",
                                    in_date="2026-12-02", out_description="Esce", in_description="Entra")
    print("NOT CRASHED", flush=True)


class RealCrash(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-planned-transfer-crash-test-"))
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
                self.revision = storage.read_revision(connection)
                self.before = tuple(connection.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES)
            finally:
                connection.close()
        self.journal = self.data_dir / "profiles" / f"{self.profile.id}.db-journal"

    def test_a_crash_before_commit_leaves_no_planned_side(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_plans_save_transfers", "child",
                                  str(self.data_dir), self.profile.id, self.checking, self.wallet],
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
                self.assertEqual(after, self.before)  # no planned side, same revision
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                saved = plans.save_planned_transfer(connection, storage.read_revision(connection),
                                                    from_product_id=self.checking, to_product_id=self.wallet,
                                                    amount_minor=100, out_date="2026-12-01", in_date="2026-12-02",
                                                    out_description="Esce", in_description="Entra")
                self.assertEqual(saved.revision, self.revision + 1)
                self.assertEqual(connection.execute("SELECT count(*) FROM planned").fetchone()[0], 2)
            finally:
                connection.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
