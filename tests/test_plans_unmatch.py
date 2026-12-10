"""Tests of the removal of one plan match (`pecunia.plans.unmatch_plan`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plans_unmatch -v

One `storage.write` deletes exactly one `plan_matches` row, the one of the named planned item; the movement and the
planned item are never changed. For a planned transfer only the named side loses its match: the other match and the
effective transfer pair stay. Fixtures: real encrypted profiles of `tests/test_transfers.py` (Checking with an
opening balance, Wallet, Card; categories Food and Salary; the manual expense "Groceries" on Checking); planned items
are written with test-only SQL and matched with the existing operations (import confirmation, match_plan, confirm_plan,
confirm_transfer_plan). A real crash
uses a child process of THIS module (standard library only).
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import plans, profiles, settings, storage
from pecunia.settings import ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_import_commit import RecordingAllStatements
from tests.test_import_commit_plans import matched
from tests.test_import_preview import OLD_TIME, statement
from tests.test_plans_confirm import TABLES
from tests.test_plans_confirm_transfers import TransferConfirmTestCase
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish
from tests.test_storage import install_deferred_fk_failure

NEW_DIR = Path(__file__).resolve().parents[1]
CURRENT = object()  # the current revision, so that None can be tested as a malformed one


class UnmatchTestCase(TransferConfirmTestCase):
    def unmatch(self, planned_id: str, connection=None) -> int:
        """Unmatch; on success exactly the match of `planned_id` is gone, the revision grew by 1 and nothing else
        changed (movements, planned items, import batches and the other matches included)."""
        before, revision = self.snapshot(), self.revision
        other_matches = [m for m in self.matches() if m[0] != planned_id]
        self.assertEqual(len(other_matches), len(self.matches()) - 1, "the planned item had no match to remove")
        result = plans.unmatch_plan(connection or self.db, revision, planned_id=planned_id)
        self.assertEqual((result, self.revision), (revision + 1, revision + 1))
        self.assertFalse(self.db.in_transaction)
        changed = [name for name, old, new in zip(TABLES, before, self.snapshot()) if old != new]
        self.assertEqual(changed, ["meta", "plan_matches"])
        self.assertEqual(self.matches(), other_matches)
        return result

    def assertUnmatchRefused(self, code: str, planned_id, field: str | None = None, *, expected_revision=CURRENT
                             ) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            plans.unmatch_plan(self.db, revision if expected_revision is CURRENT else expected_revision,
                               planned_id=planned_id)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision), "a refused unmatch changed data")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def matched_expense(self, amount: int = -700) -> tuple[str, str]:
        """An ordinary planned expense on Checking matched with match_plan to a manual movement: (planned id, movement
        id)."""
        planned_id = self.planned(self.checking, amount, description="Bolletta")
        movement_id = self.manual(self.checking, amount, date="2026-11-21", description="Bolletta pagata")
        plans.match_plan(self.db, self.revision, planned_id=planned_id, transaction_id=movement_id,
                         accept_differences=False)
        return planned_id, movement_id

    def balances(self) -> dict:
        return dict(self.db.execute("SELECT product_id, sum(amount_minor) FROM transactions GROUP BY product_id"))


class SuccessfulUnmatch(UnmatchTestCase):
    def test_an_explicit_match_is_removed_and_both_rows_stay_identical(self) -> None:
        planned_id, movement_id = self.matched_expense()
        movement, planned_before = self.row(movement_id), self.planned_rows()
        revision = self.unmatch(planned_id)
        self.reopen()  # the removal is in the encrypted file; open_profile checks schema v1 and invariants
        self.assertEqual(self.revision, revision)
        self.assertEqual(self.matches(), [])
        self.assertEqual(self.row(movement_id), movement)  # every column, change_count and updated_at included
        self.assertEqual(self.planned_rows(), planned_before)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_an_import_match_keeps_the_movement_its_provenance_and_the_batch(self) -> None:
        planned_id = self.plan(self.checking, -150, day="2026-11-21")
        result = self.commit(statement("21/11/2026;Caffè;-1,50"), [matched(2, planned_id, self.food)])
        movements, batch = self.batch_movements(result.batch_id), self.batch_row(result.batch_id)
        self.assertEqual(self.matches()[0][:2], (planned_id, movements[0]["id"]))
        self.unmatch(planned_id)
        self.assertEqual(self.batch_movements(result.batch_id), movements)  # import_batch_id, source_row, import_key,
        self.assertEqual(self.batch_row(result.batch_id), batch)            # bank_category and the batch: unchanged

    def test_a_confirmed_plan_keeps_its_movement_and_the_real_balances(self) -> None:
        planned_id = self.planned(self.wallet, -3000, day="2026-11-20")
        saved = self.confirm(planned_id, day="2026-11-20", amount=-3000)
        movement, balances = self.row(saved.id), self.balances()
        self.unmatch(planned_id)
        self.assertEqual(self.row(saved.id), movement)  # the effective movement remains
        self.assertEqual(self.balances(), balances)

    def test_one_side_of_a_confirmed_planned_transfer_at_a_time(self) -> None:
        for first in ("out", "in"):
            with self.subTest(first=first):
                _, out_planned, in_planned = self.planned_pair(self.checking, self.wallet, 4000)
                saved = self.confirm_pair(out_planned, amount=4000)
                pair = (self.row(saved.out_id), self.row(saved.in_id))
                balances = self.balances()
                named, other = (out_planned, in_planned) if first == "out" else (in_planned, out_planned)
                other_match = [m for m in self.matches() if m[0] == other]
                self.unmatch(named)  # the helper also checks that every other match stays
                self.assertEqual([m for m in self.matches() if m[0] == other], other_match)
                self.assertEqual((self.row(saved.out_id), self.row(saved.in_id)), pair)  # still a whole transfer
                self.assertEqual(self.balances(), balances)
                self.unmatch(other)  # the other side, separately
                self.assertEqual((self.row(saved.out_id), self.row(saved.in_id)), pair)
        self.reopen()
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_a_planned_transfer_with_one_side_matched_explicitly(self) -> None:
        _, out_planned, in_planned = self.planned_pair(self.checking, self.wallet, 700)
        paid = self.manual(self.checking, -700, date="2026-11-21", description="Pagato a parte")
        plans.match_plan(self.db, self.revision, planned_id=out_planned, transaction_id=paid, accept_differences=False)
        self.assertUnmatchRefused("data.invalid", in_planned, "planned_id")  # the unmatched side stays refused
        self.unmatch(out_planned)
        # Both planned sides are unmatched again, so confirm_transfer_plan is allowed (it was refused before).
        self.confirm_pair(in_planned, amount=700)

    def test_a_new_explicit_match_follows_all_match_checks_and_nothing_is_rematched_by_itself(self) -> None:
        planned_id, movement_id = self.matched_expense(-700)
        self.unmatch(planned_id)
        self.assertEqual(self.matches(), [])  # no automatic reconciliation
        other = self.manual(self.checking, -650, date="2026-11-21", description="Altro importo")
        with self.assertRaises(StorageError) as caught:
            plans.match_plan(self.db, self.revision, planned_id=planned_id, transaction_id=other,
                             accept_differences=False)
        self.assertEqual(caught.exception.code, "plan.match_differences")
        plans.match_plan(self.db, self.revision, planned_id=planned_id, transaction_id=movement_id,
                         accept_differences=False)
        self.assertEqual([m[:2] for m in self.matches()], [(planned_id, movement_id)])


class RefusedUnmatch(UnmatchTestCase):
    def test_malformed_input(self) -> None:
        planned_id, _ = self.matched_expense()
        for value in (True, "", "ABC", planned_id.upper(), planned_id + "0", 7, None):
            with self.subTest(planned_id=value):
                self.assertUnmatchRefused("data.invalid", value, "planned_id")
        for value in (True, False, -1, 1.0, "1", None):
            with self.subTest(expected_revision=value):
                self.assertUnmatchRefused("data.invalid", planned_id, "expected_revision", expected_revision=value)

    def test_unknown_and_unmatched_planned_items_write_nothing(self) -> None:
        error = self.assertUnmatchRefused("data.invalid", secrets.token_hex(16), "planned_id")
        self.assertIn("no planned item has this identifier", str(error))
        never_matched = self.planned(self.checking, -100)
        error = self.assertUnmatchRefused("data.invalid", never_matched, "planned_id")
        self.assertIn("is not matched to a movement", str(error))

    def test_a_double_request(self) -> None:
        planned_id, _ = self.matched_expense()
        stale = self.revision
        self.unmatch(planned_id)
        self.assertUnmatchRefused("data.conflict", planned_id, expected_revision=stale)
        self.assertUnmatchRefused("data.invalid", planned_id, "planned_id")

    def test_precedence_and_exact_messages_without_financial_data(self) -> None:
        planned_id, _ = self.matched_expense()
        unmatched = self.planned(self.checking, -100, description="Testo riservato")
        cases = [
            ("ABC", {"expected_revision": self.revision - 1}, "data.invalid",
             "Invalid field 'planned_id': must be an identifier of 32 lowercase hexadecimal characters."),
            (secrets.token_hex(16), {"expected_revision": self.revision - 1}, "data.conflict",
             "The data changed after it was read; nothing was written."),
            (secrets.token_hex(16), {}, "data.invalid", "Invalid field 'planned_id': no planned item has this identifier."),
            (unmatched, {}, "data.invalid", "Invalid field 'planned_id': is not matched to a movement."),
        ]
        for value, arguments, code, message in cases:
            with self.subTest(message=message):
                error = self.assertUnmatchRefused(code, value, **arguments)
                self.assertEqual(str(error), message)
                self.assertNotIn("Testo riservato", str(error))
                self.assertNotIn("100", str(error))
        self.assertEqual(len(self.matches()), 1)
        self.assertEqual(self.matches()[0][0], planned_id)


class AtomicUnmatch(UnmatchTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.planned_id, self.movement_id = self.matched_expense()

    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str) -> BaseException:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            plans.unmatch_plan(self.db, revision, planned_id=self.planned_id)
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)  # the match, the movement, the planned item and the revision
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.unmatch(self.planned_id)  # a new attempt succeeds
        return caught.exception

    def test_one_transaction_one_delete_and_no_update_of_movements_or_planned_items(self) -> None:
        statements: list[str] = []
        self.unmatch(self.planned_id, connection=RecordingAllStatements(self.db, statements))
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        writes = [" ".join(s.split()[:3]) for s in statements if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, ["DELETE FROM plan_matches", "UPDATE meta SET"])
        self.assertEqual(statements[-1], "COMMIT")

    def test_failure_before_the_delete(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_delete BEFORE DELETE ON main.plan_matches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_delete")

    def test_failure_after_the_delete_before_the_revision(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_after_delete AFTER DELETE ON main.plan_matches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_after_delete")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_revision")

    def test_failure_at_commit(self) -> None:
        # The reciprocal transfer foreign key of transactions is DEFERRABLE INITIALLY DEFERRED: the transfer side
        # without peer added by the trigger is refused only at COMMIT, after the DELETE and the revision step.
        # Inject after I1 to keep the deferred-COMMIT rollback proof.
        install_deferred_fk_failure(self.db, "orphan")
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed", "orphan")

    def test_a_delete_that_removes_no_row_fails_the_whole_operation(self) -> None:
        # Anomaly probe: RAISE(IGNORE) skips the DELETE of the row the operation has just found. Success with zero
        # rows deleted must be impossible: the operation fails and the revision is not consumed.
        self.db.execute("CREATE TEMP TRIGGER skip_delete BEFORE DELETE ON main.plan_matches"
                        " BEGIN SELECT RAISE(IGNORE); END")
        error = self.assertFailsAndKeepsEverything(StorageError, "nothing was written", "skip_delete")
        self.assertEqual(error.code, "internal")


# A real crash: a child process of this module dies inside the unmatch, after the DELETE, before COMMIT.


def child_main(data_dir: str, profile_id: str, planned_id: str) -> None:
    password = sys.stdin.readline().rstrip("\n")
    lock = profiles.acquire_instance_lock(Path(data_dir))
    connection = profiles.open_profile(lock, profile_id, password)
    connection.execute("PRAGMA cache_size = 8")

    def crash(db):  # called by storage.write after the operation (the DELETE done), before the revision and COMMIT
        add_uncommitted_rows(db)  # existing helper: enough pages written to the file to leave a hot journal
        print("CRASHING", flush=True)
        os._exit(0)  # no COMMIT, no ROLLBACK, no close

    with mock.patch.object(storage, "_find_invariant_violation", crash):
        plans.unmatch_plan(connection, storage.read_revision(connection), planned_id=planned_id)
    print("NOT CRASHED", flush=True)


class RealCrash(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-plan-unmatch-crash-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        self.planned_id, movement_id = secrets.token_hex(16), secrets.token_hex(16)
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            self.profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                settings.save_settings(connection, storage.read_revision(connection), product_layout=ProductLayout(
                    groups=[], ungrouped_position=0, ungrouped_products=[ProductInput(name="Checking", type="checking")]))
                checking = connection.execute("SELECT id FROM products WHERE name = 'Checking'").fetchone()[0]

                def insert_matched_plan(db) -> None:
                    db.execute("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at,"
                               " updated_at) VALUES (?, ?, '2026-11-01', 'expense', -100, 'Plan', ?, ?)",
                               (self.planned_id, checking, OLD_TIME, OLD_TIME))
                    db.execute("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                               " created_at, updated_at) VALUES (?, ?, '2026-11-01', 'expense', -100, 'Paid', ?, ?)",
                               (movement_id, checking, OLD_TIME, OLD_TIME))
                    db.execute("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
                               " VALUES (?, ?, ?, ?)", (self.planned_id, movement_id, checking, OLD_TIME))

                storage.write(connection, storage.read_revision(connection), insert_matched_plan)
                self.revision = storage.read_revision(connection)
                self.before = tuple(connection.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES)
            finally:
                connection.close()
        self.journal = self.data_dir / "profiles" / f"{self.profile.id}.db-journal"

    def test_a_crash_before_commit_keeps_the_match(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_plans_unmatch", "child",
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
                self.assertEqual(after, self.before)  # the match, the movement, the planned item, the revision
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                revision = plans.unmatch_plan(connection, storage.read_revision(connection), planned_id=self.planned_id)
                self.assertEqual(revision, self.revision + 1)
                self.assertEqual(connection.execute("SELECT count(*) FROM plan_matches").fetchone()[0], 0)
            finally:
                connection.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
