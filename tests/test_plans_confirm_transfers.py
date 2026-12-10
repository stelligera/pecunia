"""Tests of the confirmation of a planned transfer as happened (`pecunia.plans.confirm_transfer_plan`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plans_confirm_transfers -v

One `storage.write` inserts the two sides of an effective transfer and their two `plan_matches` rows; the planned
items are never changed; if one planned side is already matched nothing is written. Fixtures: real encrypted
profiles of `tests/test_transfers.py` (Checking with an opening balance, Wallet, Card; the manual expense
"Groceries" on Checking); planned items are written with test-only SQL. A real crash uses a child process of THIS
module (standard library only).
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
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import ledger, plans, profiles, settings, storage
from pecunia.settings import ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_import_commit import RecordingAllStatements
from tests.test_import_preview import OLD_TIME
from tests.test_plans_confirm import TABLES, ConfirmTestCase
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish
from tests.test_storage import install_deferred_fk_failure

NEW_DIR = Path(__file__).resolve().parents[1]
TIMESTAMP = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")


class TransferConfirmTestCase(ConfirmTestCase):
    def planned_pair(self, out_product: str, in_product: str, amount: int, *, out_day: str = "2026-11-21",
                     in_day: str | None = None, out_text: str = "Giroconto", in_text: str | None = None
                     ) -> tuple[str, str, str]:
        """Test-only SQL: a planned transfer (-amount out, +amount in); the two sides may have their own date and
        description, as the schema allows. Returns (planned transfer_id, out id, in id)."""
        transfer_id, out_id, in_id = (secrets.token_hex(16) for _ in range(3))
        sql = ("INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
               " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
               " VALUES (?, ?, ?, 'transfer', ?, ?, ?, ?, ?, ?, ?, ?)")
        self.fixture([(sql, (out_id, out_product, out_day, -amount, transfer_id, "out", "in", amount, out_text,
                             OLD_TIME, OLD_TIME)),
                      (sql, (in_id, in_product, in_day or out_day, amount, transfer_id, "in", "out", -amount,
                             in_text or out_text, OLD_TIME, OLD_TIME))])
        return transfer_id, out_id, in_id

    def confirm_pair(self, planned_id: str, *, day: str = "2026-11-21", amount: int, description: str = "Giroconto",
                     connection=None) -> ledger.SavedTransfer:
        """Confirm; on success exactly two movements and two matches are added, the revision grows by 1 and nothing
        else changes (the planned items included)."""
        before, revision = self.snapshot(), self.revision
        result = plans.confirm_transfer_plan(connection or self.db, revision, planned_id=planned_id, date=day,
                                             amount_minor=amount, description=description)
        self.assertEqual((result.revision, self.revision), (revision + 1, revision + 1))
        self.assertFalse(self.db.in_transaction)
        changed = [name for name, old, new in zip(TABLES, before, self.snapshot()) if old != new]
        self.assertEqual(changed, ["meta", "transactions", "plan_matches"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM transactions WHERE transfer_id = ?",
                                         (result.transfer_id,)).fetchone()[0], 2)
        return result

    def assertPairRefused(self, code: str, planned_id, field: str | None = None, *, day="2026-11-21", amount=100,
                          description="Giroconto", expected_revision=None) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            plans.confirm_transfer_plan(self.db, revision if expected_revision is None else expected_revision,
                                        planned_id=planned_id, date=day, amount_minor=amount, description=description)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision), "a refused confirmation changed data")
        self.assertFalse(self.db.in_transaction)
        return caught.exception


class SuccessfulConfirmations(TransferConfirmTestCase):
    def test_from_either_side_the_direction_comes_from_the_plan(self) -> None:
        for named in ("out", "in"):
            with self.subTest(named=named):
                planned_transfer, out_planned, in_planned = self.planned_pair(self.checking, self.wallet, 5000)
                planned_before = self.planned_rows()
                saved = self.confirm_pair(out_planned if named == "out" else in_planned, amount=5000)
                out_row, in_row = self.row(saved.out_id), self.row(saved.in_id)
                self.assertEqual((out_row["product_id"], out_row["amount_minor"], out_row["transfer_leg"],
                                  out_row["transfer_peer_leg"], out_row["transfer_peer_amount_minor"]),
                                 (self.checking, -5000, "out", "in", 5000))
                self.assertEqual((in_row["product_id"], in_row["amount_minor"], in_row["transfer_leg"],
                                  in_row["transfer_peer_leg"], in_row["transfer_peer_amount_minor"]),
                                 (self.wallet, 5000, "in", "out", -5000))
                self.assertEqual({out_row["transfer_id"], in_row["transfer_id"]}, {saved.transfer_id})
                self.assertNotEqual(saved.transfer_id, planned_transfer)  # a new effective pair id
                matches = dict((p, (t, prod)) for p, t, prod, _ in self.matches())
                self.assertEqual((matches[out_planned], matches[in_planned]),
                                 ((saved.out_id, self.checking), (saved.in_id, self.wallet)))
                self.assertEqual(self.planned_rows(), planned_before)  # no UPDATE or DELETE of a planned item
        self.reopen()
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_final_values_and_the_columns_of_the_new_sides(self) -> None:
        _, out_planned, _ = self.planned_pair(self.card, self.wallet, 3000, out_day="2026-11-01", out_text="Ricarica",
                                              in_day="2026-11-03", in_text="Ricarica ricevuta")
        planned_before = self.planned_rows()
        saved = self.confirm_pair(out_planned, day="2026-11-04", amount=3250, description="  Ricarica carta  ")
        for movement_id in (saved.out_id, saved.in_id):
            row = self.row(movement_id)
            self.assertEqual((row["date"], abs(row["amount_minor"]), row["description"], row["kind"], row["note"]),
                             ("2026-11-04", 3250, "Ricarica carta", "transfer", ""))
            self.assertEqual(tuple(row[k] for k in ("category_id", "category_before_transfer_id", "deduction_minor",
                                                    "import_batch_id", "source_row", "import_key", "bank_category",
                                                    "change_count")), (None,) * 7 + (0,))
            self.assertRegex(row["created_at"], TIMESTAMP)
            self.assertEqual(row["updated_at"], row["created_at"])
        self.assertEqual(self.planned_rows(), planned_before)  # the two different planned dates and texts stay

    def test_amount_limits_and_expired_plans(self) -> None:
        _, small, _ = self.planned_pair(self.checking, self.card, 500, out_day="2020-01-01")  # expired: no clock
        _, large, _ = self.planned_pair(self.wallet, self.card, 500)
        tiny = self.confirm_pair(small, amount=1)
        huge = self.confirm_pair(large, amount=10**13)
        self.assertEqual((self.row(tiny.out_id)["amount_minor"], self.row(huge.in_id)["amount_minor"]), (-1, 10**13))
        self.assertNotEqual(tiny.transfer_id, huge.transfer_id)

    def test_balances_move_and_the_global_total_stays(self) -> None:
        _, out_planned, _ = self.planned_pair(self.checking, self.wallet, 4000)
        balances = dict(self.db.execute("SELECT product_id, sum(amount_minor) FROM transactions GROUP BY product_id"))
        total = self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0]
        ordinary = self.db.execute("SELECT sum(amount_minor) FROM transactions WHERE kind <> 'transfer'").fetchone()
        self.confirm_pair(out_planned, amount=4000)
        after = dict(self.db.execute("SELECT product_id, sum(amount_minor) FROM transactions GROUP BY product_id"))
        self.assertEqual((after[self.checking], after[self.wallet]),
                         (balances[self.checking] - 4000, balances.get(self.wallet, 0) + 4000))
        self.assertEqual(self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0], total)
        self.assertEqual(self.db.execute("SELECT sum(amount_minor) FROM transactions WHERE kind <> 'transfer'"
                                         ).fetchone(), ordinary)  # income and expense totals unchanged


class RefusedConfirmations(TransferConfirmTestCase):
    def test_one_or_both_planned_sides_already_matched(self) -> None:
        _, out_planned, in_planned = self.planned_pair(self.checking, self.wallet, 700)
        paid = self.manual(self.checking, -700, date="2026-11-21", description="Pagato a parte")
        plans.match_plan(self.db, self.revision, planned_id=out_planned, transaction_id=paid, accept_differences=False)
        error = self.assertPairRefused("data.invalid", out_planned, "planned_id", amount=700)
        self.assertIn("is already matched", str(error))
        error = self.assertPairRefused("data.invalid", in_planned, "planned_id", amount=700)
        self.assertIn("other side is already matched", str(error))
        received = self.manual(self.wallet, 700, date="2026-11-21", description="Ricevuto a parte")
        plans.match_plan(self.db, self.revision, planned_id=in_planned, transaction_id=received,
                         accept_differences=False)
        for named in (out_planned, in_planned):
            self.assertPairRefused("data.invalid", named, "planned_id", amount=700)

    def test_a_side_matched_to_an_existing_transfer_and_a_second_confirmation(self) -> None:
        _, out_planned, in_planned = self.planned_pair(self.checking, self.card, 900)
        existing = self.transfer(from_product_id=self.wallet, to_product_id=self.card, amount_minor=900,
                                 date="2026-11-21")
        plans.match_plan(self.db, self.revision, planned_id=in_planned, transaction_id=existing.in_id,
                         accept_differences=False)
        self.assertPairRefused("data.invalid", out_planned, "planned_id", amount=900)
        _, again, _ = self.planned_pair(self.checking, self.wallet, 300)
        self.confirm_pair(again, amount=300)
        movements = self.db.execute("SELECT count(*) FROM transactions").fetchone()[0]
        self.assertPairRefused("data.invalid", again, "planned_id", amount=300)
        self.assertEqual(self.db.execute("SELECT count(*) FROM transactions").fetchone()[0], movements)

    def test_malformed_input_and_wrong_planned_items(self) -> None:
        _, out_planned, _ = self.planned_pair(self.checking, self.wallet, 100)
        for value in (True, "", "ABC", out_planned.upper(), 7, None):
            with self.subTest(planned_id=value):
                self.assertPairRefused("data.invalid", value, "planned_id")
        for value in (0, -100, True, 1.5, "100", None, 10**13 + 1):
            with self.subTest(amount=value):
                self.assertPairRefused("data.invalid", out_planned, "amount_minor", amount=value)
        for value in ("2026-02-30", "21/11/2026", None):
            with self.subTest(day=value):
                self.assertPairRefused("data.invalid", out_planned, "date", day=value)
        for value in ("", "   ", "x" * 501, None):
            with self.subTest(description=value):
                self.assertPairRefused("data.invalid", out_planned, "description", description=value)
        for value in (True, -1, "1"):
            with self.subTest(expected_revision=value):
                self.assertPairRefused("data.invalid", out_planned, expected_revision=value)
        self.assertPairRefused("data.conflict", out_planned, expected_revision=self.revision - 1)
        self.assertPairRefused("data.invalid", secrets.token_hex(16), "planned_id")
        ordinary = self.planned(self.checking, -100)
        error = self.assertPairRefused("data.invalid", ordinary, "planned_id")
        self.assertIn("is not a planned transfer", str(error))

    def test_a_damaged_planned_pair_is_refused_not_repaired(self) -> None:
        # Only this fixture connection writes damage directly, with foreign keys
        # disabled. Invariant I1 also refuses it through storage.write.
        lone = secrets.token_hex(16)
        self.db.execute("PRAGMA foreign_keys = OFF")
        try:
            self.db.execute("INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
                           " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
                           " VALUES (?, ?, '2026-11-21', 'transfer', -100, ?, 'out', 'in', 100, 'Solo', ?, ?)",
                           (lone, self.checking, secrets.token_hex(16), OLD_TIME, OLD_TIME))
        finally:
            self.db.execute("PRAGMA foreign_keys = ON")
        self.assertPairRefused("profile.damaged", lone)

    def test_precedence_and_exact_messages(self) -> None:
        _, out_planned, in_planned = self.planned_pair(self.checking, self.wallet, 100)
        paid = self.manual(self.wallet, 100, date="2026-11-21", description="Ricevuto")
        plans.match_plan(self.db, self.revision, planned_id=in_planned, transaction_id=paid, accept_differences=False)
        ordinary = self.planned(self.checking, -100)
        unknown = secrets.token_hex(16)
        cases = [
            (unknown, {"amount": 0}, "data.invalid",
             "Invalid field 'amount_minor': must be a whole number of minor units from 1 to 10^13."),
            (unknown, {"expected_revision": self.revision - 1}, "data.conflict",
             "The data changed after it was read; nothing was written."),
            (unknown, {}, "data.invalid", "Invalid field 'planned_id': no planned item has this identifier."),
            (ordinary, {}, "data.invalid", "Invalid field 'planned_id': is not a planned transfer; a planned Income or"
             " Expense is confirmed with confirm_plan."),
            (in_planned, {}, "data.invalid", "Invalid field 'planned_id': is already matched to a movement."),
            (out_planned, {}, "data.invalid", "Invalid field 'planned_id': belongs to a planned transfer whose other"
             " side is already matched; nothing was confirmed."),
        ]
        for planned_id, arguments, code, message in cases:
            with self.subTest(message=message):
                self.assertEqual(str(self.assertPairRefused(code, planned_id, **arguments)), message)


class AtomicConfirmation(TransferConfirmTestCase):
    def setUp(self) -> None:
        super().setUp()
        _, self.out_planned, self.in_planned = self.planned_pair(self.checking, self.wallet, 2500)

    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str) -> None:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            plans.confirm_transfer_plan(self.db, revision, planned_id=self.in_planned, date="2026-11-21",
                                        amount_minor=2500, description="Giroconto")
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)  # zero movements, zero new matches, same revision
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.confirm_pair(self.in_planned, amount=2500)  # a new attempt succeeds

    def test_one_transaction_four_inserts_and_no_update(self) -> None:
        statements: list[str] = []
        self.confirm_pair(self.out_planned, amount=2500, connection=RecordingAllStatements(self.db, statements))
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        writes = [" ".join(s.split()[:3]) for s in statements if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, ["INSERT INTO transactions", "INSERT INTO transactions", "INSERT INTO plan_matches",
                                  "INSERT INTO plan_matches", "UPDATE meta SET"])
        self.assertEqual(statements[-1], "COMMIT")

    def test_the_sides_are_inserted_by_the_shared_ledger_helper_from_either_side(self) -> None:
        # The same helper as ledger.save_transfer, called once inside the confirmation's only transaction: products
        # and direction come from the planned pair whichever side is named, the note is empty.
        for named in ("out", "in"):
            with self.subTest(named=named):
                _, out_planned, in_planned = self.planned_pair(self.card, self.wallet, 800)
                with mock.patch.object(ledger, "_insert_transfer_sides", wraps=ledger._insert_transfer_sides) as helper:
                    saved = self.confirm_pair(out_planned if named == "out" else in_planned, day="2026-11-22",
                                              amount=800, description=" Ricarica ")
                helper.assert_called_once()
                self.assertEqual(len(helper.call_args.args), 1)
                self.assertIs(helper.call_args.args[0], self.db)  # the caller's connection, already in its transaction
                self.assertEqual(helper.call_args.kwargs, {
                    "transfer_id": saved.transfer_id, "out_id": saved.out_id, "out_product_id": self.card,
                    "in_id": saved.in_id, "in_product_id": self.wallet, "amount": 800, "date": "2026-11-22",
                    "description": "Ricarica", "note": "", "now": self.row(saved.out_id)["created_at"]})

    def test_failure_after_the_first_movement(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_second_side BEFORE INSERT ON main.transactions"
                        " WHEN EXISTS (SELECT 1 FROM main.transactions WHERE transfer_id = NEW.transfer_id)"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_second_side")

    def test_failure_after_both_movements(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_first_match BEFORE INSERT ON main.plan_matches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_first_match")

    def test_failure_after_the_first_match(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_second_match BEFORE INSERT ON main.plan_matches WHEN EXISTS ("
                        "SELECT 1 FROM main.plan_matches AS m JOIN main.transactions AS t ON t.id = m.transaction_id"
                        " WHERE t.transfer_id = (SELECT transfer_id FROM main.transactions WHERE id = NEW.transaction_id))"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_second_match")

    def test_failure_after_both_matches(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_after_matches AFTER INSERT ON main.plan_matches WHEN (SELECT count(*)"
                        " FROM main.plan_matches AS m JOIN main.transactions AS t ON t.id = m.transaction_id"
                        " WHERE t.transfer_id = (SELECT transfer_id FROM main.transactions WHERE id = NEW.transaction_id)"
                        ") = 2 BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_after_matches")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_revision")

    def test_the_deferred_transfer_foreign_key_failing_at_commit(self) -> None:
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'orphan')
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed", "orphan")


# A real crash: a child process of this module dies inside the confirmation, after the four INSERTs, before COMMIT.


def child_main(data_dir: str, profile_id: str, planned_id: str) -> None:
    password = sys.stdin.readline().rstrip("\n")
    lock = profiles.acquire_instance_lock(Path(data_dir))
    connection = profiles.open_profile(lock, profile_id, password)
    connection.execute("PRAGMA cache_size = 8")

    def crash(db):  # called by storage.write after the operation (four INSERTs done), before the revision and COMMIT
        add_uncommitted_rows(db)  # existing helper: enough pages written to the file to leave a hot journal
        print("CRASHING", flush=True)
        os._exit(0)  # no COMMIT, no ROLLBACK, no close

    with mock.patch.object(storage, "_find_invariant_violation", crash):
        plans.confirm_transfer_plan(connection, storage.read_revision(connection), planned_id=planned_id,
                                    date="2026-11-21", amount_minor=100, description="Giroconto")
    print("NOT CRASHED", flush=True)


class RealCrash(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-plan-transfer-crash-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        self.out_planned, in_planned, planned_transfer = (secrets.token_hex(16) for _ in range(3))
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            self.profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                settings.save_settings(connection, storage.read_revision(connection), product_layout=ProductLayout(
                    groups=[], ungrouped_position=0, ungrouped_products=[ProductInput(name="Checking", type="checking"),
                                                                         ProductInput(name="Wallet", type="wallet")]))
                checking, wallet = (connection.execute("SELECT id FROM products WHERE name = ?", (name,)).fetchone()[0]
                                    for name in ("Checking", "Wallet"))
                sql = ("INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
                       " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
                       " VALUES (?, ?, '2026-11-01', 'transfer', ?, ?, ?, ?, ?, 'Plan', ?, ?)")

                def insert_pair(db) -> None:
                    db.execute(sql, (self.out_planned, checking, -100, planned_transfer, "out", "in", 100, OLD_TIME,
                                     OLD_TIME))
                    db.execute(sql, (in_planned, wallet, 100, planned_transfer, "in", "out", -100, OLD_TIME, OLD_TIME))

                storage.write(connection, storage.read_revision(connection), insert_pair)
                self.before = tuple(connection.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES)
            finally:
                connection.close()
        self.journal = self.data_dir / "profiles" / f"{self.profile.id}.db-journal"

    def test_a_crash_before_commit_leaves_nothing(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_plans_confirm_transfers", "child",
                                  str(self.data_dir), self.profile.id, self.out_planned],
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
                self.assertEqual(after, self.before)  # movements, planned items, matches, revision: as before
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                saved = plans.confirm_transfer_plan(connection, storage.read_revision(connection),
                                                    planned_id=self.out_planned, date="2026-11-21", amount_minor=100,
                                                    description="Giroconto")
                self.assertEqual(saved.revision, 3)
            finally:
                connection.close()
        self.assertFalse(self.journal.exists())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
