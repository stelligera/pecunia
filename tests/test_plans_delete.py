"""Tests of the deletion of planned items (`pecunia.plans.delete_plan`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plans_delete -v

One `storage.write` deletes ONE ordinary planned item, or BOTH sides of a planned transfer (named by either side).
Their `plan_matches` rows go with them through the schema's `ON DELETE CASCADE`; movements, import batches and every
other planned item stay identical. Fixtures: real encrypted profiles of `tests/test_transfers.py` (Checking with an
opening balance, Wallet, Card; categories Food and Salary; the manual expense "Groceries" on Checking); matches come
from the existing operations (import confirmation, match_plan, confirm_plan, confirm_transfer_plan). A real crash uses a
child process of THIS module.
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
from tests.test_plans_update_transfers import UpdateTestCase
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish
from tests.test_storage import install_deferred_fk_failure

NEW_DIR = Path(__file__).resolve().parents[1]
CURRENT = object()  # the current revision, so that None can be tested as a malformed one


class DeleteTestCase(UpdateTestCase):
    def delete(self, planned_id: str, *, gone: tuple[str, ...], connection=None) -> int:
        """Delete; on success exactly the planned rows in `gone` and their matches disappear, the revision grows by
        one, and every other row of every table (movements and import batches included) is identical."""
        before, revision = dict(zip(TABLES, self.snapshot())), self.revision
        self.assertEqual({row[0] for row in before["planned"]} & set(gone), set(gone))
        result = plans.delete_plan(connection or self.db, revision, planned_id=planned_id)
        self.assertEqual((result, self.revision), (revision + 1, revision + 1))
        self.assertFalse(self.db.in_transaction)
        after = dict(zip(TABLES, self.snapshot()))
        self.assertEqual(after["planned"], [row for row in before["planned"] if row[0] not in gone])
        self.assertEqual(after["plan_matches"], [row for row in before["plan_matches"] if row[0] not in gone])
        for table in TABLES:
            if table not in ("meta", "planned", "plan_matches"):
                self.assertEqual(after[table], before[table], table)  # transactions and import_batches included
        self.assertIsNone(storage._find_invariant_violation(self.db))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        return result

    def assertDeleteRefused(self, code: str, planned_id, field: str | None = None, *, expected_revision=CURRENT
                            ) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            plans.delete_plan(self.db, revision if expected_revision is CURRENT else expected_revision,
                              planned_id=planned_id)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision), "a refused deletion changed data")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def pair_ids(self, saved) -> tuple[str, str]:
        return saved.out_planned_id, saved.in_planned_id


class DeleteOrdinaryPlans(DeleteTestCase):
    def test_an_unmatched_item_and_nothing_else(self) -> None:
        target = self.planned(self.checking, -1200, description="Bolletta")
        other = self.planned(self.wallet, 5000, description="Rimborso")
        pair = self.create()
        revision = self.delete(target, gone=(target,))
        self.reopen()  # the deletion is in the encrypted file; open_profile checks schema v1 and invariants
        self.assertEqual(self.revision, revision)
        self.assertEqual({row[0] for row in self.planned_rows()}, {other, *self.pair_ids(pair)})
        self.assertEqual(self.db.execute("PRAGMA quick_check").fetchall(), [("ok",)])
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_a_matched_item_loses_its_match_and_the_movement_stays(self) -> None:
        for source in ("match_plan", "import", "confirm_plan"):
            with self.subTest(source=source):
                if source == "match_plan":
                    planned_id, movement_id = self.matched_expense(-700)
                    batch = None
                elif source == "import":
                    planned_id = self.plan(self.checking, -150, day="2026-11-21")
                    batch = self.commit(statement("21/11/2026;Caffè;-1,50"), [matched(2, planned_id, self.food)])
                    movement_id = self.batch_movements(batch.batch_id)[0]["id"]
                else:
                    planned_id = self.planned(self.wallet, -3000, day="2026-11-20")
                    movement_id = self.confirm(planned_id, day="2026-11-20", amount=-3000).id
                movement, balances = self.row(movement_id), self.balances()
                batch_rows = (self.batch_movements(batch.batch_id), self.batch_row(batch.batch_id)) if batch else None
                self.assertIn(planned_id, [m[0] for m in self.matches()])
                self.delete(planned_id, gone=(planned_id,))  # no unmatch_plan needed first
                self.assertNotIn(movement_id, [m[1] for m in self.matches()])
                self.assertEqual(self.row(movement_id), movement)  # change_count, provenance, timestamps, amount
                self.assertEqual(self.balances(), balances)
                if batch:
                    self.assertEqual((self.batch_movements(batch.batch_id), self.batch_row(batch.batch_id)),
                                     batch_rows)


class DeletePlannedTransfers(DeleteTestCase):
    def test_either_side_deletes_both_sides_of_an_unmatched_pair(self) -> None:
        for named in ("out", "in"):
            with self.subTest(named=named):
                saved, other = self.create(), self.create(from_product_id=self.card, to_product_id=self.wallet)
                out_id, in_id = self.pair_ids(saved)
                self.delete(out_id if named == "out" else in_id, gone=(out_id, in_id))
                self.assertEqual(self.db.execute("SELECT count(*) FROM planned WHERE transfer_id = ?",
                                                 (saved.transfer_id,)).fetchone()[0], 0)
                self.assertPairIsWhole(other)  # another planned transfer stays whole
        self.reopen()
        self.assertIsNone(storage._find_invariant_violation(self.db))

    def test_matched_sides_lose_their_matches_and_every_movement_stays(self) -> None:
        for matched_sides, named in (("out", "in"), ("in", "out"), ("both-confirmed", "in"), ("both-matched", "out")):
            with self.subTest(matched=matched_sides, named=named):
                saved = self.create(amount_minor=700, out_date="2026-11-21", in_date="2026-11-21")
                out_id, in_id = self.pair_ids(saved)
                if matched_sides == "both-confirmed":
                    confirmed = self.confirm_pair(out_id, amount=700)
                    movement_ids = [confirmed.out_id, confirmed.in_id]
                elif matched_sides == "both-matched":
                    movement_ids = [self.match_side(saved, "out"), self.match_side(saved, "in")]
                else:
                    movement_ids = [self.match_side(saved, matched_sides)]
                movements, balances = [self.row(m) for m in movement_ids], self.balances()
                self.delete(out_id if named == "out" else in_id, gone=(out_id, in_id))
                self.assertEqual([self.row(m) for m in movement_ids], movements)
                self.assertEqual(self.balances(), balances)
                self.assertFalse(set(movement_ids) & {m[1] for m in self.matches()})
        self.reopen()
        self.assertIsNone(storage._find_invariant_violation(self.db))  # the confirmed pair is still a transfer
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


class RefusedDelete(DeleteTestCase):
    def test_replay_and_stale_revision(self) -> None:
        planned_id, _ = self.matched_expense()
        stale = self.revision
        self.delete(planned_id, gone=(planned_id,))
        self.assertDeleteRefused("data.conflict", planned_id, expected_revision=stale)
        error = self.assertDeleteRefused("data.invalid", planned_id, "planned_id")  # not idempotent
        self.assertIn("no planned item has this identifier", str(error))

    def test_malformed_input_and_values_outside_the_contract(self) -> None:
        planned_id = self.planned(self.checking, -100)
        for value in (None, True, "", "ABC", planned_id.upper(), planned_id + "0", 7):
            with self.subTest(planned_id=value):
                self.assertDeleteRefused("data.invalid", value, "planned_id")
        for value in (None, True, False, -1, 1.0, "1"):
            with self.subTest(expected_revision=value):
                self.assertDeleteRefused("data.invalid", planned_id, "expected_revision", expected_revision=value)
        before, revision = self.snapshot(), self.revision
        for extra in ({"transfer_id": secrets.token_hex(16)}, {"both_sides": False}, {"keep_matches": True}):
            with self.subTest(extra=extra), self.assertRaises(TypeError):
                plans.delete_plan(self.db, revision, planned_id=planned_id, **extra)
        self.assertEqual((self.snapshot(), self.revision), (before, revision))

    def test_a_damaged_planned_pair_is_refused_and_never_repaired(self) -> None:
        # Test-only damage, written with foreign keys off on this connection: a lone side, and a pair whose amounts
        # disagree. Neither can be committed by the engine.
        sql = ("INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
               " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
               " VALUES (?, ?, '2026-11-21', 'transfer', ?, ?, ?, ?, ?, 'Danno', ?, ?)")
        lone, out_id, in_id, pair_transfer = (secrets.token_hex(16) for _ in range(4))
        self.db.execute("PRAGMA foreign_keys = OFF")
        try:
            # Direct fixture SQL is required: storage.write rejects this damage.
            self.db.executemany(sql, [
                (lone, self.checking, -100, secrets.token_hex(16), "out", "in", 100, OLD_TIME, OLD_TIME),
                (out_id, self.checking, -100, pair_transfer, "out", "in", 100, OLD_TIME, OLD_TIME),
                (in_id, self.wallet, 200, pair_transfer, "in", "out", -200, OLD_TIME, OLD_TIME)])
        finally:
            self.db.execute("PRAGMA foreign_keys = ON")
        for planned_id in (lone, out_id, in_id):
            with self.subTest(planned_id=planned_id):
                error = self.assertDeleteRefused("profile.damaged", planned_id)
                self.assertEqual(str(error), "The planned transfer is not a complete, consistent pair; nothing was"
                                             " written.")

    def test_precedence_and_exact_messages(self) -> None:
        stale, unknown = self.revision - 1, secrets.token_hex(16)
        cases = [
            ("ABC", {"expected_revision": True}, "data.invalid",
             "Invalid field 'expected_revision': must be a whole number from 0."),
            ("ABC", {"expected_revision": stale}, "data.invalid",
             "Invalid field 'planned_id': must be an identifier of 32 lowercase hexadecimal characters."),
            (unknown, {"expected_revision": stale}, "data.conflict",
             "The data changed after it was read; nothing was written."),
            (unknown, {}, "data.invalid", "Invalid field 'planned_id': no planned item has this identifier."),
        ]
        for planned_id, arguments, code, message in cases:
            with self.subTest(message=message):
                self.assertEqual(str(self.assertDeleteRefused(code, planned_id, **arguments)), message)


class AtomicDelete(DeleteTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.create(amount_minor=700, out_date="2026-11-21", in_date="2026-11-21")
        self.confirmed = self.confirm_pair(self.saved.out_planned_id, amount=700)  # both sides matched

    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str) -> BaseException:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            plans.delete_plan(self.db, revision, planned_id=self.saved.in_planned_id)
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)  # both planned sides, both matches, the movements, the revision
        self.assertPairIsWhole(self.saved)
        self.delete(self.saved.in_planned_id, gone=self.pair_ids(self.saved))  # a new attempt succeeds
        return caught.exception

    def test_one_transaction_and_only_planned_deletes(self) -> None:
        ordinary = self.planned(self.checking, -100)
        for planned_id, gone, expected in (
                (ordinary, (ordinary,), ["DELETE FROM planned", "UPDATE meta SET"]),
                (self.saved.out_planned_id, self.pair_ids(self.saved),
                 ["DELETE FROM planned", "DELETE FROM planned", "UPDATE meta SET"])):
            with self.subTest(expected=expected):
                statements: list[str] = []
                self.delete(planned_id, gone=gone, connection=RecordingAllStatements(self.db, statements))
                self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))],
                                 ["BEGIN IMMEDIATE"])
                writes = [" ".join(s.split()[:3]) for s in statements
                          if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
                self.assertEqual(writes, expected)  # the matches go by ON DELETE CASCADE, not by a statement
                self.assertEqual(statements[-1], "COMMIT")

    def test_failure_after_the_first_delete(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_second BEFORE DELETE ON main.planned WHEN OLD.transfer_leg = 'in'"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_second")

    def test_failure_after_the_second_delete(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_after AFTER DELETE ON main.planned WHEN OLD.transfer_leg = 'in'"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_after")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_revision")

    def test_failure_at_commit(self) -> None:
        # The reciprocal transfer foreign key of transactions is DEFERRABLE INITIALLY DEFERRED: the transfer side
        # without peer added by the trigger is refused only at COMMIT, after both deletes and the revision step.
        # Inject after I1 to keep the deferred-COMMIT rollback proof.
        install_deferred_fk_failure(self.db, "orphan")
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed", "orphan")

    def test_a_delete_that_removes_no_row_fails_the_whole_operation(self) -> None:
        # Anomaly probe: RAISE(IGNORE) skips the delete of the in side; a half-deleted pair must never be committed.
        self.db.execute("CREATE TEMP TRIGGER skip_in BEFORE DELETE ON main.planned WHEN OLD.transfer_leg = 'in'"
                        " BEGIN SELECT RAISE(IGNORE); END")
        error = self.assertFailsAndKeepsEverything(StorageError, "nothing was written", "skip_in")
        self.assertEqual(error.code, "internal")


# A real crash: a child process of this module dies inside the deletion of a matched planned transfer, after both
# DELETEs, before COMMIT.


def child_main(data_dir: str, profile_id: str, planned_id: str) -> None:
    password = sys.stdin.readline().rstrip("\n")
    lock = profiles.acquire_instance_lock(Path(data_dir))
    connection = profiles.open_profile(lock, profile_id, password)
    connection.execute("PRAGMA cache_size = 8")

    def crash(db):  # called by storage.write after the operation (both DELETEs done), before the revision and COMMIT
        add_uncommitted_rows(db)  # existing helper: enough pages written to the file to leave a hot journal
        print("CRASHING", flush=True)
        os._exit(0)  # no COMMIT, no ROLLBACK, no close

    with mock.patch.object(storage, "_find_invariant_violation", crash):
        plans.delete_plan(connection, storage.read_revision(connection), planned_id=planned_id)
    print("NOT CRASHED", flush=True)


class RealCrash(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-plan-delete-crash-test-"))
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
                checking, wallet = (connection.execute("SELECT id FROM products WHERE name = ?", (name,)).fetchone()[0]
                                    for name in ("Checking", "Wallet"))
                self.saved = plans.save_planned_transfer(
                    connection, storage.read_revision(connection), from_product_id=checking, to_product_id=wallet,
                    amount_minor=100, out_date="2026-12-01", in_date="2026-12-01", out_description="Giroconto",
                    in_description="Giroconto")
                plans.confirm_transfer_plan(connection, storage.read_revision(connection),
                                            planned_id=self.saved.out_planned_id, date="2026-12-01",
                                            amount_minor=100, description="Giroconto")
                self.revision = storage.read_revision(connection)
                self.before = tuple(connection.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES)
            finally:
                connection.close()
        self.journal = self.data_dir / "profiles" / f"{self.profile.id}.db-journal"

    def test_a_crash_before_commit_deletes_nothing(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_plans_delete", "child",
                                  str(self.data_dir), self.profile.id, self.saved.in_planned_id],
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
                self.assertEqual(after, self.before)  # both sides, both matches, both movements, the revision
                self.assertIsNone(storage._find_invariant_violation(connection))
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                revision = plans.delete_plan(connection, storage.read_revision(connection),
                                             planned_id=self.saved.in_planned_id)
                self.assertEqual(revision, self.revision + 1)
                self.assertEqual(connection.execute("SELECT count(*) FROM planned").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT count(*) FROM plan_matches").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT count(*) FROM transactions").fetchone()[0], 2)
            finally:
                connection.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
