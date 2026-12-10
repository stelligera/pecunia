"""Tests of the confirmation of an ordinary planned item as happened (`pecunia.plans.confirm_plan`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plans_confirm -v

One `storage.write` inserts the effective Income/Expense and its `plan_matches` row; the planned item is never
changed. Fixtures: real encrypted profiles of `tests/test_transfers.py` (Checking with an opening balance, Wallet,
Card; categories Food and Salary; the manual expense "Groceries" on Checking); planned items are written with
test-only SQL. A real crash uses a child process of THIS module (standard library only).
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
from datetime import date
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import ledger, plans, profiles, settings, storage
from pecunia.settings import CategoryInput, ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_import_commit import RecordingAllStatements
from tests.test_import_commit_plans import PlanTestCase
from tests.test_import_preview import OLD_TIME
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish
from tests.test_storage import install_deferred_fk_failure

NEW_DIR = Path(__file__).resolve().parents[1]
TODAY = date(2026, 11, 24)
TIMESTAMP = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
TABLES = ("meta", "product_groups", "products", "categories", "rules", "import_models", "transactions", "planned",
          "plan_matches", "import_batches")


class ConfirmTestCase(PlanTestCase):
    def planned(self, product_id: str, amount: int, *, day: str = "2026-11-21", category_id: str | None = None,
                description: str = "Plan") -> str:
        """Test-only SQL: an ordinary planned item (signed `amount`) with an optional category."""
        planned_id = secrets.token_hex(16)
        self.fixture([("INSERT INTO planned (id, product_id, date, kind, amount_minor, category_id, description,"
                       " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (planned_id, product_id, day, "income" if amount > 0 else "expense", amount, category_id,
                        description, OLD_TIME, OLD_TIME))])
        return planned_id

    def confirm(self, planned_id: str, *, day: str = "2026-11-21", amount: int, description: str = "Fatto",
                connection=None) -> ledger.SavedMovement:
        """Confirm; on success exactly one movement and one match are added, the revision grows by 1 and nothing
        else changes (the planned items included)."""
        before, revision = self.snapshot(), self.revision
        result = plans.confirm_plan(connection or self.db, revision, planned_id=planned_id, date=day,
                                    amount_minor=amount, description=description)
        self.assertEqual((result.revision, self.revision), (revision + 1, revision + 1))
        self.assertFalse(self.db.in_transaction)
        changed = [name for name, old, new in zip(TABLES, before, self.snapshot()) if old != new]
        self.assertEqual(changed, ["meta", "transactions", "plan_matches"])
        return result

    def assertConfirmRefused(self, code: str, planned_id, field: str | None = None, *, day="2026-11-21", amount=-100,
                             description="Fatto", expected_revision=None) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            plans.confirm_plan(self.db, revision if expected_revision is None else expected_revision,
                               planned_id=planned_id, date=day, amount_minor=amount, description=description)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision), "a refused confirmation changed data")
        self.assertFalse(self.db.in_transaction)
        return caught.exception


class SuccessfulConfirmations(ConfirmTestCase):
    def test_income_and_expense_with_the_planned_values(self) -> None:
        salary = self.planned(self.checking, 150000, category_id=self.salary, description="Stipendio")
        rent = self.planned(self.wallet, -80000, day="2026-11-05", category_id=self.food, description="Affitto")
        planned_before = self.planned_rows()
        income = self.confirm(salary, amount=150000, description="Stipendio")
        expense = self.confirm(rent, day="2026-11-05", amount=-80000, description="Affitto")
        self.reopen()
        for saved, planned_id, product, kind, amount, day, category, text in (
                (income, salary, self.checking, "income", 150000, "2026-11-21", self.salary, "Stipendio"),
                (expense, rent, self.wallet, "expense", -80000, "2026-11-05", self.food, "Affitto")):
            row = self.row(saved.id)
            self.assertEqual((row["product_id"], row["kind"], row["amount_minor"], row["date"], row["category_id"],
                              row["description"], row["note"]), (product, kind, amount, day, category, text, ""))
            self.assertEqual(tuple(row[k] for k in ("import_batch_id", "source_row", "import_key", "bank_category",
                                                    "deduction_minor", "transfer_id", "transfer_leg",
                                                    "transfer_peer_leg", "transfer_peer_amount_minor",
                                                    "category_before_transfer_id", "change_count")),
                             (None,) * 10 + (0,))
            match = self.db.execute("SELECT transaction_id, product_id, matched_at FROM plan_matches WHERE"
                                    " planned_id = ?", (planned_id,)).fetchone()
            self.assertEqual(match, (saved.id, product, row["created_at"]))
            self.assertRegex(row["created_at"], TIMESTAMP)
            self.assertEqual(row["updated_at"], row["created_at"])
        self.assertEqual(self.planned_rows(), planned_before)  # no UPDATE or DELETE of a planned item
        self.assertEqual(expense.revision, self.revision)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_final_values_may_differ_but_never_the_sign_or_the_product(self) -> None:
        bill = self.planned(self.checking, -12000, day="2026-11-10", category_id=self.food, description="Bolletta")
        planned_before = self.planned_rows()
        saved = self.confirm(bill, day="2026-11-13", amount=-12345, description="  Bolletta luce novembre  ")
        row = self.row(saved.id)
        self.assertEqual((row["date"], row["amount_minor"], row["description"], row["product_id"], row["kind"]),
                         ("2026-11-13", -12345, "Bolletta luce novembre", self.checking, "expense"))
        self.assertEqual(self.planned_rows(), planned_before)

    def test_expired_items_and_a_deleted_category(self) -> None:
        settings.save_settings(self.db, self.revision, categories=[
            CategoryInput(id=self.food, name="Food"), CategoryInput(id=self.salary, name="Salary"),
            CategoryInput(name="Svago")])
        fun = self.id_of("categories", "Svago")
        expired = self.planned(self.card, -2500, day="2020-03-01", category_id=fun, description="Vecchio")
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food"),
                                                                    CategoryInput(id=self.salary, name="Salary")])
        self.assertIsNone(self.db.execute("SELECT category_id FROM planned WHERE id = ?", (expired,)).fetchone()[0])
        saved = self.confirm(expired, day="2026-11-21", amount=-2500)  # expired: no clock is read
        self.assertIsNone(self.row(saved.id)["category_id"])

    def test_balances_count_the_movement_and_the_item_is_matched(self) -> None:
        planned_id = self.planned(self.wallet, -3000, day="2026-11-20")
        before = dict(self.db.execute("SELECT product_id, sum(amount_minor) FROM transactions GROUP BY product_id"))
        saved = self.confirm(planned_id, day="2026-11-20", amount=-3000)
        after = dict(self.db.execute("SELECT product_id, sum(amount_minor) FROM transactions GROUP BY product_id"))
        self.assertEqual(after.get(self.wallet, 0), before.get(self.wallet, 0) - 3000)  # the movement, once
        # The existing deletion preview reads the match: deleting the movement would make the item expired again.
        effects = ledger.preview_delete_movements(self.db, [saved.id], today=TODAY)
        self.assertEqual([(p.id, p.movement_id, p.status) for p in effects.affected_plans],
                         [(planned_id, saved.id, "expired")])


class RefusedConfirmations(ConfirmTestCase):
    def test_malformed_input(self) -> None:
        planned_id = self.planned(self.checking, -100)
        for value in (True, "", "ABC", planned_id.upper(), 7, None):
            with self.subTest(planned_id=value):
                self.assertConfirmRefused("data.invalid", value, "planned_id")
        for value in (0, True, 1.5, "100", None, 10**13 + 1, -(10**13 + 1)):
            with self.subTest(amount=value):
                self.assertConfirmRefused("data.invalid", planned_id, "amount_minor", amount=value)
        for value in ("2026-02-30", "21/11/2026", "1899-12-31", None, 20261121):
            with self.subTest(day=value):
                self.assertConfirmRefused("data.invalid", planned_id, "date", day=value)
        for value in ("", "   ", "x" * 501, None, 5):
            with self.subTest(description=value):
                self.assertConfirmRefused("data.invalid", planned_id, "description", description=value)
        for value in (True, -1, "1"):
            with self.subTest(expected_revision=value):
                self.assertConfirmRefused("data.invalid", planned_id, expected_revision=value)
        self.assertConfirmRefused("data.conflict", planned_id, expected_revision=self.revision - 1)

    def test_unknown_matched_transfer_and_wrong_sign(self) -> None:
        self.assertConfirmRefused("data.invalid", secrets.token_hex(16), "planned_id")
        resolver = self.manual(self.checking, -100, date="2026-11-01", description="Già pagato")
        matched = self.plan(self.checking, -100, day="2026-11-21", matched_to=resolver)
        error = self.assertConfirmRefused("data.invalid", matched, "planned_id")
        self.assertIn("already matched", str(error))
        out_leg, in_leg = self.planned_transfer(self.checking, self.wallet, 3000, day="2026-11-21")
        for leg, amount in ((out_leg, -3000), (in_leg, 3000)):
            with self.subTest(leg=leg):
                error = self.assertConfirmRefused("data.invalid", leg, "planned_id", amount=amount)
                self.assertIn("planned transfer", str(error))
        income = self.planned(self.checking, 500)
        expense = self.planned(self.checking, -500)
        self.assertConfirmRefused("data.invalid", income, "amount_minor", amount=-500)
        self.assertConfirmRefused("data.invalid", expense, "amount_minor", amount=500)

    def test_a_second_confirmation_adds_nothing(self) -> None:
        planned_id = self.planned(self.checking, -700)
        self.confirm(planned_id, amount=-700)
        movements, revision = self.db.execute("SELECT count(*) FROM transactions").fetchone()[0], self.revision
        self.assertConfirmRefused("data.invalid", planned_id, "planned_id", amount=-700)
        self.assertEqual((self.db.execute("SELECT count(*) FROM transactions").fetchone()[0], self.revision),
                         (movements, revision))

    def test_precedence_of_the_errors(self) -> None:
        # Input first, then the revision, then the planned item (exists, not matched, not a transfer), then the sign.
        resolver = self.manual(self.checking, -100, date="2026-11-01", description="Già pagato")
        matched_leg = self.planned_transfer(self.checking, self.wallet, 100, day="2026-11-21")[0]
        self.fixture([("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
                       " VALUES (?, ?, ?, ?)", (matched_leg, resolver, self.checking, OLD_TIME))])
        transfer_leg = self.planned_transfer(self.checking, self.wallet, 200, day="2026-11-21")[0]
        unknown = secrets.token_hex(16)
        cases = [
            ({"planned_id": unknown, "amount": 0}, "data.invalid", "Invalid field 'amount_minor': must be a whole"
             " number of minor units, not 0, from -10^13 to 10^13."),
            ({"planned_id": unknown, "expected_revision": self.revision - 1}, "data.conflict",
             "The data changed after it was read; nothing was written."),
            ({"planned_id": unknown}, "data.invalid", "Invalid field 'planned_id': no planned item has this identifier."),
            ({"planned_id": matched_leg, "amount": 999}, "data.invalid",
             "Invalid field 'planned_id': is already matched to a movement."),
            ({"planned_id": transfer_leg, "amount": 999}, "data.invalid", "Invalid field 'planned_id': is a planned"
             " transfer; only a planned Income or Expense can be confirmed here."),
        ]
        for arguments, code, message in cases:
            with self.subTest(message=message):
                planned_id = arguments.pop("planned_id")
                self.assertEqual(str(self.assertConfirmRefused(code, planned_id, **arguments)), message)


class AtomicConfirmation(ConfirmTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.planned_id = self.planned(self.checking, -2500, category_id=self.food)

    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str) -> None:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            plans.confirm_plan(self.db, revision, planned_id=self.planned_id, date="2026-11-21", amount_minor=-2500,
                               description="Fatto")
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.confirm(self.planned_id, amount=-2500)  # a new attempt succeeds

    def test_one_transaction_and_two_inserts(self) -> None:
        statements: list[str] = []
        self.confirm(self.planned_id, amount=-2500, connection=RecordingAllStatements(self.db, statements))
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        writes = [" ".join(s.split()[:3]) for s in statements if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, ["INSERT INTO transactions", "INSERT INTO plan_matches", "UPDATE meta SET"])
        self.assertEqual(statements[-1], "COMMIT")

    def test_failure_after_the_movement(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_match BEFORE INSERT ON main.plan_matches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_match")

    def test_failure_after_the_match(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_after_match AFTER INSERT ON main.plan_matches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_after_match")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_revision")

    def test_the_native_primary_key_backs_the_checks(self) -> None:
        # Another match of the same planned item appears between the checks and the INSERT: the primary key refuses.
        other = self.manual(self.checking, -2500, date="2026-11-21", description="Altro")
        self.db.execute(f"CREATE TEMP TRIGGER sneak BEFORE INSERT ON main.plan_matches WHEN NEW.transaction_id <>"
                        f" '{other}' BEGIN INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
                        f" VALUES (NEW.planned_id, '{other}', NEW.product_id, NEW.matched_at); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "UNIQUE constraint failed", "sneak")

    def test_deferred_foreign_key_failing_at_commit(self) -> None:
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'orphan')
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed", "orphan")


# A real crash: a child process of this module dies inside the confirmation, after both INSERTs, before COMMIT.


def child_main(data_dir: str, profile_id: str, planned_id: str) -> None:
    password = sys.stdin.readline().rstrip("\n")
    lock = profiles.acquire_instance_lock(Path(data_dir))
    connection = profiles.open_profile(lock, profile_id, password)
    connection.execute("PRAGMA cache_size = 8")

    def crash(db):  # called by storage.write after the operation (both INSERTs done), before the revision and COMMIT
        add_uncommitted_rows(db)  # existing helper: enough pages written to the file to leave a hot journal
        print("CRASHING", flush=True)
        os._exit(0)  # no COMMIT, no ROLLBACK, no close

    with mock.patch.object(storage, "_find_invariant_violation", crash):
        plans.confirm_plan(connection, storage.read_revision(connection), planned_id=planned_id, date="2026-11-21",
                           amount_minor=-100, description="Fatto")
    print("NOT CRASHED", flush=True)


class RealCrash(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-plan-confirm-crash-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        self.planned_id = secrets.token_hex(16)
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            self.profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                settings.save_settings(connection, storage.read_revision(connection), product_layout=ProductLayout(
                    groups=[], ungrouped_position=0, ungrouped_products=[ProductInput(name="Checking", type="checking")]))
                checking = connection.execute("SELECT id FROM products").fetchone()[0]
                storage.write(connection, storage.read_revision(connection), lambda db: db.execute(
                    "INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at, updated_at)"
                    " VALUES (?, ?, '2026-11-01', 'expense', -100, 'Plan', ?, ?)",
                    (self.planned_id, checking, OLD_TIME, OLD_TIME)))
                self.before = tuple(connection.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES)
            finally:
                connection.close()
        self.journal = self.data_dir / "profiles" / f"{self.profile.id}.db-journal"

    def test_a_crash_before_commit_leaves_nothing(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_plans_confirm", "child",
                                  str(self.data_dir), self.profile.id, self.planned_id],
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
                self.assertEqual(after, self.before)  # no movement, no match, no stray row, same revision
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                saved = plans.confirm_plan(connection, storage.read_revision(connection), planned_id=self.planned_id,
                                           date="2026-11-21", amount_minor=-100, description="Fatto")
                self.assertEqual(saved.revision, 3)
            finally:
                connection.close()
        self.assertFalse(self.journal.exists())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
