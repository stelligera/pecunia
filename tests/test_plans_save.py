"""Tests of the creation and edit of ORDINARY planned items (`pecunia.plans.save_plan`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plans_save -v

One `storage.write` inserts or updates ONE `planned` row (Income or Expense); movements, matches and import batches
are never written. A matched planned item may change its date, its amount (same sign), its category and its
description, never its product or its kind; an unmatched one may change everything. Planned transfers are refused.
Fixtures: real encrypted profiles of `tests/test_transfers.py` (Checking with an opening balance, Wallet, Card;
categories Food and Salary; the manual expense "Groceries" on Checking); matches come from the existing operations
(import confirmation, match_plan, confirm_plan, confirm_transfer_plan). A real crash uses a child process of THIS module
(standard library only).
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
from pecunia.settings import CategoryInput, ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_import_commit import RecordingAllStatements
from tests.test_import_commit_plans import matched
from tests.test_import_preview import OLD_TIME, statement
from tests.test_plans_confirm import TABLES
from tests.test_plans_unmatch import UnmatchTestCase
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish
from tests.test_storage import install_deferred_fk_failure

NEW_DIR = Path(__file__).resolve().parents[1]
ID = re.compile(r"\A[0-9a-f]{32}\Z")
TIMESTAMP = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
CURRENT = object()  # the current revision, so that None can be tested as a malformed one
MATCHED = "cannot change while the planned item is matched; remove the match with unmatch_plan first."


class SaveTestCase(UnmatchTestCase):
    def arguments(self, **changes) -> dict:
        values = {"planned_id": None, "product_id": self.checking, "date": "2026-12-05", "kind": "expense",
                  "amount_minor": -1200, "category_id": None, "description": "Bolletta"}
        values.update(changes)
        return values

    def save(self, connection=None, **changes) -> plans.SavedPlan:
        """Save; on success only `planned` and the revision changed (movements, matches, batches untouched)."""
        before, revision = self.snapshot(), self.revision
        result = plans.save_plan(connection or self.db, revision, **self.arguments(**changes))
        self.assertIsInstance(result, plans.SavedPlan)
        self.assertEqual((result.revision, self.revision), (revision + 1, revision + 1))
        self.assertFalse(self.db.in_transaction)
        changed = [name for name, old, new in zip(TABLES, before, self.snapshot()) if old != new]
        self.assertEqual(changed, ["meta", "planned"])
        return result

    def assertSaveRefused(self, code: str, field: str | None = None, *, expected_revision=CURRENT, **changes
                          ) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            plans.save_plan(self.db, revision if expected_revision is CURRENT else expected_revision,
                            **self.arguments(**changes))
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision), "a refused save changed data")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def plan_row(self, planned_id: str) -> dict:
        cursor = self.db.execute("SELECT * FROM planned WHERE id = ?", (planned_id,))
        return dict(zip([c[0] for c in cursor.description], cursor.fetchone()))

    def movements_and_matches(self) -> tuple:
        return (self.db.execute("SELECT * FROM transactions ORDER BY id").fetchall(), self.matches())


class CreatePlan(SaveTestCase):
    def test_income_and_expense_with_and_without_category_survive_reopening(self) -> None:
        income = self.save(kind="income", amount_minor=10**13, category_id=self.salary, description="  Stipendio  ")
        expense = self.save(product_id=self.wallet, date="2020-01-31", amount_minor=-1, description="Café")
        self.assertRegex(income.id, ID)
        self.assertNotEqual(income.id, expense.id)
        self.reopen()  # reads come from the encrypted file; open_profile checks schema v1 and invariants
        self.assertEqual(self.revision, expense.revision)
        for saved, values in ((income, (self.checking, "2026-12-05", "income", 10**13, self.salary, "Stipendio")),
                              (expense, (self.wallet, "2020-01-31", "expense", -1, None, "Café"))):
            row = self.plan_row(saved.id)
            self.assertEqual(tuple(row[k] for k in ("product_id", "date", "kind", "amount_minor", "category_id",
                                                    "description")), values)
            self.assertEqual(tuple(row[k] for k in ("transfer_id", "transfer_leg", "transfer_peer_leg",
                                                    "transfer_peer_amount_minor")), (None,) * 4)
            self.assertRegex(row["created_at"], TIMESTAMP)
            self.assertEqual(row["updated_at"], row["created_at"])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_nothing_but_one_planned_row_is_written(self) -> None:
        movements_and_matches = self.movements_and_matches()
        planned_before = self.planned_rows()
        saved = self.save()
        self.assertEqual(self.movements_and_matches(), movements_and_matches)  # no movement, no match
        self.assertEqual([row for row in self.planned_rows() if row[0] != saved.id], planned_before)
        self.assertEqual(len(self.planned_rows()), len(planned_before) + 1)


class EditUnmatchedPlan(SaveTestCase):
    def test_every_field_may_change_including_product_and_kind(self) -> None:
        created = self.save(category_id=self.food)
        first = self.plan_row(created.id)
        movements_and_matches = self.movements_and_matches()
        edited = self.save(planned_id=created.id, product_id=self.wallet, date="2027-01-10", kind="income",
                           amount_minor=48000, category_id=self.salary, description="Rimborso")
        self.assertEqual(edited.id, created.id)
        self.reopen()
        row = self.plan_row(created.id)
        self.assertEqual(tuple(row[k] for k in ("product_id", "date", "kind", "amount_minor", "category_id",
                                                "description", "created_at")),
                         (self.wallet, "2027-01-10", "income", 48000, self.salary, "Rimborso", first["created_at"]))
        self.assertRegex(row["updated_at"], TIMESTAMP)
        self.assertEqual(self.movements_and_matches(), movements_and_matches)  # no movement created

    def test_saving_the_same_values_is_still_an_update(self) -> None:
        # Convention of the engine (save_movement, update_transfer): a save always writes, so the revision grows by
        # one and updated_at is refreshed even when every value equals the stored one. No change detection.
        planned_id = self.planned(self.checking, -1200, day="2026-12-05", description="Bolletta")
        before = self.plan_row(planned_id)
        self.assertEqual(before["updated_at"], OLD_TIME)
        self.save(planned_id=planned_id)
        after = self.plan_row(planned_id)
        self.assertNotEqual(after["updated_at"], OLD_TIME)
        self.assertEqual({k: v for k, v in after.items() if k != "updated_at"},
                         {k: v for k, v in before.items() if k != "updated_at"})


class EditMatchedPlan(SaveTestCase):
    def test_an_explicit_match_allows_date_amount_category_and_description(self) -> None:
        planned_id, movement_id = self.matched_expense(-700)
        movement, matches = self.row(movement_id), self.matches()
        self.save(planned_id=planned_id, date="2026-12-24", amount_minor=-950, category_id=self.food,
                  description="Bolletta rivista")
        self.reopen()
        row = self.plan_row(planned_id)
        self.assertEqual((row["date"], row["amount_minor"], row["category_id"], row["description"], row["kind"],
                          row["product_id"]), ("2026-12-24", -950, self.food, "Bolletta rivista", "expense",
                                               self.checking))
        self.assertEqual(self.row(movement_id), movement)  # change_count, updated_at and every column
        self.assertEqual(self.matches(), matches)  # the match stays although date and amount now differ

    def test_an_import_match_keeps_the_movement_its_provenance_and_the_batch(self) -> None:
        planned_id = self.plan(self.checking, -150, day="2026-11-21")
        result = self.commit(statement("21/11/2026;Caffè;-1,50"), [matched(2, planned_id, self.food)])
        movements, batch, matches = (self.batch_movements(result.batch_id), self.batch_row(result.batch_id),
                                     self.matches())
        self.save(planned_id=planned_id, date="2026-11-30", amount_minor=-175, description="Colazione")
        self.assertEqual(self.batch_movements(result.batch_id), movements)
        self.assertEqual(self.batch_row(result.batch_id), batch)
        self.assertEqual(self.matches(), matches)

    def test_product_and_kind_are_locked_only_while_matched(self) -> None:
        planned_id, _ = self.matched_expense(-700)
        error = self.assertSaveRefused("data.invalid", "product_id", planned_id=planned_id, product_id=self.wallet,
                                       amount_minor=-700)
        self.assertEqual(str(error), f"Invalid field 'product_id': {MATCHED}")
        error = self.assertSaveRefused("data.invalid", "kind", planned_id=planned_id, kind="income", amount_minor=700)
        self.assertEqual(str(error), f"Invalid field 'kind': {MATCHED}")
        self.assertSaveRefused("data.invalid", "product_id", planned_id=planned_id, product_id=self.card,
                               kind="income", amount_minor=700)  # both: the product is reported first
        self.unmatch(planned_id)  # unmatch_plan is a separate action of the user; save_plan never unmatches by itself
        self.save(planned_id=planned_id, product_id=self.wallet, kind="income", amount_minor=700)

    def test_a_confirmed_item_keeps_its_movement_and_changes_only_the_allowed_fields(self) -> None:
        planned_id = self.planned(self.wallet, -3000, day="2026-11-20")
        saved = self.confirm(planned_id, day="2026-11-20", amount=-3000)
        movement, balances = self.row(saved.id), self.balances()
        self.save(planned_id=planned_id, product_id=self.wallet, date="2026-11-22", amount_minor=-3100)
        self.assertSaveRefused("data.invalid", "product_id", planned_id=planned_id, product_id=self.checking)
        self.assertSaveRefused("data.invalid", "kind", planned_id=planned_id, product_id=self.wallet, kind="income",
                               amount_minor=3100)
        self.unmatch(planned_id)
        self.save(planned_id=planned_id, product_id=self.checking, kind="income", amount_minor=3100)
        self.assertEqual(self.row(saved.id), movement)  # the confirmed movement never changed
        self.assertEqual(self.balances(), balances)

    def test_planned_transfer_sides_are_refused_matched_or_not(self) -> None:
        _, out_planned, in_planned = self.planned_pair(self.checking, self.wallet, 500)
        _, confirmed_out, confirmed_in = self.planned_pair(self.card, self.wallet, 800)
        self.confirm_pair(confirmed_out, amount=800)
        planned_before, movements_and_matches = self.planned_rows(), self.movements_and_matches()
        for side in (out_planned, in_planned, confirmed_out, confirmed_in):
            with self.subTest(side=side):
                error = self.assertSaveRefused("data.invalid", "planned_id", planned_id=side)
                self.assertIn("is one side of a planned transfer", str(error))
        self.assertEqual(self.planned_rows(), planned_before)
        self.assertEqual(self.movements_and_matches(), movements_and_matches)


class RefusedSave(SaveTestCase):
    def test_malformed_identifiers_and_revisions(self) -> None:
        planned_id = self.planned(self.checking, -100)
        for value in (True, "", "ABC", planned_id.upper(), planned_id + "0", 7):
            with self.subTest(planned_id=value):
                self.assertSaveRefused("data.invalid", "planned_id", planned_id=value)
        for value in (None, True, "", self.checking.upper(), 7):
            with self.subTest(product_id=value):
                self.assertSaveRefused("data.invalid", "product_id", product_id=value)
        for value in (True, "", "ABC", 7):
            with self.subTest(category_id=value):
                self.assertSaveRefused("data.invalid", "category_id", category_id=value)
        for value in (None, True, False, -1, 1.0, "1"):
            with self.subTest(expected_revision=value):
                self.assertSaveRefused("data.invalid", "expected_revision", expected_revision=value)
        self.assertSaveRefused("data.conflict", expected_revision=self.revision - 1)
        self.assertSaveRefused("data.conflict", expected_revision=self.revision + 1)

    def test_kind_amount_and_sign(self) -> None:
        for value in ("transfer", "Income", "", None, 1, True):
            with self.subTest(kind=value):
                self.assertSaveRefused("data.invalid", "kind", kind=value)
        for value in (0, True, False, 1.5, -100.0, "100", None, Decimal("-1"), 10**13 + 1, -(10**13 + 1)):
            with self.subTest(amount=value):
                self.assertSaveRefused("data.invalid", "amount_minor", amount_minor=value)
        for kind, amount in (("expense", 100), ("income", -100)):
            with self.subTest(kind=kind, amount=amount):  # the sign is never corrected
                error = self.assertSaveRefused("data.invalid", "amount_minor", kind=kind, amount_minor=amount)
                self.assertIn("positive for an Income and negative for an Expense", str(error))

    def test_dates_and_descriptions(self) -> None:
        for value in ("2026-02-30", "05/12/2026", "1899-12-31", "2200-01-01", None, 20261205):
            with self.subTest(date=value):
                self.assertSaveRefused("data.invalid", "date", date=value)
        for value in ("", "   ", "x" * 501, None, 5, "\ud800"):
            with self.subTest(description=ascii(value)):
                self.assertSaveRefused("data.invalid", "description", description=value)

    def test_unknown_references_and_planned_items(self) -> None:
        self.assertSaveRefused("data.invalid", "product_id", product_id=secrets.token_hex(16))
        self.assertSaveRefused("data.invalid", "category_id", category_id=secrets.token_hex(16))
        error = self.assertSaveRefused("data.invalid", "planned_id", planned_id=secrets.token_hex(16))
        self.assertIn("no planned item has this identifier", str(error))

    def test_values_outside_the_contract_cannot_be_given(self) -> None:
        before, revision = self.snapshot(), self.revision
        for extra in ({"note": "x"}, {"transfer_id": secrets.token_hex(16)}, {"accept_differences": True}):
            with self.subTest(extra=extra), self.assertRaises(TypeError):
                plans.save_plan(self.db, revision, **self.arguments(), **extra)
        self.assertEqual((self.snapshot(), self.revision), (before, revision))

    def test_precedence_and_exact_messages_without_financial_data(self) -> None:
        unmatched = self.planned(self.checking, -100, description="Testo riservato")
        matched_id, _ = self.matched_expense(-700)
        _, transfer_side, _ = self.planned_pair(self.checking, self.wallet, 500)
        unknown = secrets.token_hex(16)
        stale = self.revision - 1
        cases = [
            ({"planned_id": "ABC", "expected_revision": stale}, "data.invalid",
             "Invalid field 'planned_id': must be an identifier of 32 lowercase hexadecimal characters."),
            ({"kind": "expense", "amount_minor": 100, "expected_revision": stale}, "data.invalid",
             "Invalid field 'amount_minor': must be positive for an Income and negative for an Expense."),
            ({"planned_id": unknown, "expected_revision": stale}, "data.conflict",
             "The data changed after it was read; nothing was written."),
            ({"planned_id": unknown, "product_id": unknown}, "data.invalid",
             "Invalid field 'planned_id': no planned item has this identifier."),
            ({"planned_id": transfer_side, "product_id": unknown}, "data.invalid",
             "Invalid field 'planned_id': is one side of a planned transfer; planned transfers are not edited here."),
            ({"planned_id": unmatched, "product_id": unknown, "category_id": unknown}, "data.invalid",
             "Invalid field 'product_id': no product has this identifier."),
            ({"planned_id": unmatched, "category_id": unknown}, "data.invalid",
             "Invalid field 'category_id': no category has this identifier."),
            ({"planned_id": matched_id, "product_id": self.wallet, "category_id": unknown}, "data.invalid",
             "Invalid field 'category_id': no category has this identifier."),
            ({"planned_id": matched_id, "product_id": self.wallet, "kind": "income", "amount_minor": 700},
             "data.invalid", f"Invalid field 'product_id': {MATCHED}"),
        ]
        for changes, code, message in cases:
            with self.subTest(message=message):
                error = self.assertSaveRefused(code, **changes)
                self.assertEqual(str(error), message)
                self.assertNotIn("Testo riservato", str(error))
                self.assertNotIn("700", str(error))


class DeletedCategory(SaveTestCase):
    def test_a_deleted_category_leaves_a_valid_plan_and_is_never_recreated(self) -> None:
        settings.save_settings(self.db, self.revision, categories=[
            CategoryInput(id=self.food, name="Food"), CategoryInput(id=self.salary, name="Salary"),
            CategoryInput(name="Svago")])
        fun = self.id_of("categories", "Svago")
        saved = self.save(category_id=fun)
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food"),
                                                                    CategoryInput(id=self.salary, name="Salary")])
        self.assertIsNone(self.plan_row(saved.id)["category_id"])  # ON DELETE SET NULL
        categories = self.db.execute("SELECT * FROM categories ORDER BY id").fetchall()
        self.save(planned_id=saved.id, category_id=None, description="Senza categoria")
        error = self.assertSaveRefused("data.invalid", "category_id", planned_id=saved.id, category_id=fun)
        self.assertIn("no category has this identifier", str(error))  # never turned into NULL silently
        self.assertEqual(self.db.execute("SELECT * FROM categories ORDER BY id").fetchall(), categories)


class AtomicSave(SaveTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.planned_id, self.movement_id = self.matched_expense(-700)
        self.edit = {"planned_id": self.planned_id, "date": "2026-12-24", "amount_minor": -950}

    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str, changes: dict) -> None:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            plans.save_plan(self.db, revision, **self.arguments(**changes))
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)  # planned items, movements, matches and the revision
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.save(**changes)  # a new attempt succeeds

    def test_one_transaction_one_write_and_no_movement_or_match_statement(self) -> None:
        for changes, expected in (({}, "INSERT INTO planned"), (self.edit, "UPDATE planned SET")):
            with self.subTest(expected=expected):
                statements: list[str] = []
                self.save(connection=RecordingAllStatements(self.db, statements), **changes)
                self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))],
                                 ["BEGIN IMMEDIATE"])
                writes = [" ".join(s.split()[:3]) for s in statements
                          if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
                self.assertEqual(writes, [expected, "UPDATE meta SET"])
                self.assertEqual(statements[-1], "COMMIT")

    def test_failures_before_and_after_the_write(self) -> None:
        for attempt, timing in enumerate(("BEFORE", "AFTER")):
            # Each retry of the edit uses a new amount: the same values saved twice in one second leave the row
            # byte-identical, which the success helper would rightly report as "planned not changed".
            for event, changes in (("INSERT", {}), ("UPDATE", dict(self.edit, amount_minor=-950 - attempt))):
                with self.subTest(timing=timing, event=event):
                    self.db.execute(f"CREATE TEMP TRIGGER fail_write {timing} {event} ON main.planned"
                                    " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
                    self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_write", changes)

    def test_failure_at_the_revision_step(self) -> None:
        for changes in ({}, self.edit):
            with self.subTest(edit=bool(changes)):
                self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                                " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
                self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_revision", changes)

    def test_failure_at_commit(self) -> None:
        # The reciprocal transfer foreign key of transactions is DEFERRABLE INITIALLY DEFERRED: the transfer side
        # without peer added by the trigger is refused only at COMMIT, after the planned write and the revision.
        # (The foreign keys of plan_matches are immediate; they are not what this test exercises.)
        for event, changes in (("INSERT", {}), ("UPDATE", self.edit)):
            with self.subTest(event=event):
                # Inject after I1 to keep the deferred-COMMIT rollback proof.
                install_deferred_fk_failure(self.db, "orphan")
                self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed",
                                                   "orphan", changes)


# A real crash: a child process of this module dies inside the edit of a matched plan, after the UPDATE, before
# COMMIT.


def child_main(data_dir: str, profile_id: str, planned_id: str, product_id: str) -> None:
    password = sys.stdin.readline().rstrip("\n")
    lock = profiles.acquire_instance_lock(Path(data_dir))
    connection = profiles.open_profile(lock, profile_id, password)
    connection.execute("PRAGMA cache_size = 8")

    def crash(db):  # called by storage.write after the operation (the UPDATE done), before the revision and COMMIT
        add_uncommitted_rows(db)  # existing helper: enough pages written to the file to leave a hot journal
        print("CRASHING", flush=True)
        os._exit(0)  # no COMMIT, no ROLLBACK, no close

    with mock.patch.object(storage, "_find_invariant_violation", crash):
        plans.save_plan(connection, storage.read_revision(connection), planned_id=planned_id, product_id=product_id,
                        date="2026-12-24", kind="expense", amount_minor=-950, description="Rivista")
    print("NOT CRASHED", flush=True)


class RealCrash(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-plan-save-crash-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        self.planned_id, movement_id = secrets.token_hex(16), secrets.token_hex(16)
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            self.profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                layout = ProductLayout(groups=[], ungrouped_position=0,
                                       ungrouped_products=[ProductInput(name="Checking", type="checking")])
                settings.save_settings(connection, storage.read_revision(connection), product_layout=layout)
                self.checking = connection.execute("SELECT id FROM products WHERE name = 'Checking'").fetchone()[0]

                def insert_matched_plan(db) -> None:
                    db.execute("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at,"
                               " updated_at) VALUES (?, ?, '2026-11-01', 'expense', -100, 'Plan', ?, ?)",
                               (self.planned_id, self.checking, OLD_TIME, OLD_TIME))
                    db.execute("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                               " created_at, updated_at) VALUES (?, ?, '2026-11-01', 'expense', -100, 'Paid', ?, ?)",
                               (movement_id, self.checking, OLD_TIME, OLD_TIME))
                    db.execute("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
                               " VALUES (?, ?, ?, ?)", (self.planned_id, movement_id, self.checking, OLD_TIME))

                storage.write(connection, storage.read_revision(connection), insert_matched_plan)
                self.revision = storage.read_revision(connection)
                self.before = tuple(connection.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES)
            finally:
                connection.close()
        self.journal = self.data_dir / "profiles" / f"{self.profile.id}.db-journal"

    def test_a_crash_before_commit_keeps_the_planned_item(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_plans_save", "child",
                                  str(self.data_dir), self.profile.id, self.planned_id, self.checking],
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
                self.assertEqual(after, self.before)  # the planned item, the movement, the match, the revision
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                saved = plans.save_plan(connection, storage.read_revision(connection), planned_id=self.planned_id,
                                        product_id=self.checking, date="2026-12-24", kind="expense",
                                        amount_minor=-950, description="Rivista")
                self.assertEqual(saved.revision, self.revision + 1)
                self.assertEqual(connection.execute("SELECT date, amount_minor FROM planned WHERE id = ?",
                                                    (self.planned_id,)).fetchone(), ("2026-12-24", -950))
            finally:
                connection.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
