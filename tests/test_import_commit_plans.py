"""Tests of the plan matches of the import confirmation (`ImportRowChoice.match_planned_id` and
`accept_differences`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_import_commit_plans -v

An imported ordinary movement may resolve one unmatched planned item of the same product and sign, chosen by the
user; a different date or amount needs `accept_differences`. Only a `plan_matches` row is written: the planned item
and the movement keep their values. Fixtures: real encrypted profiles of `tests/test_transfers.py` (Checking,
Wallet, Card; categories Food and Salary; the manual expense "Groceries" on Checking); planned items are written
with test-only SQL through `storage.write`, so the fixtures do not depend on save_plan. A real crash uses the child
process
of `tests/test_import_commit.py`.
"""

from __future__ import annotations

import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import sqlcipher3

from pecunia import ledger, profiles, settings, storage
from pecunia.import_commit import ImportRowChoice
from pecunia.import_preview import EXISTING, NEW, POSSIBLE
from pecunia.settings import ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_delete_preview import TODAY
from tests.test_import_commit import NEW_DIR, CommitTestCase, RecordingAllStatements, choice
from tests.test_import_inspect import workbook_bytes
from tests.test_import_mapping import csv_file
from tests.test_import_preview import OLD_TIME, model, statement
from tests.test_storage_recovery import JOURNAL_MAGIC, finish
from tests.test_storage import install_deferred_fk_failure

AS_OF = TODAY.isoformat()


def matched(source_row, planned_id, category_id=None, *, differences=False, possible=False, contended=False,
            link=None) -> ImportRowChoice:
    return ImportRowChoice(source_row=source_row, category_id=category_id, confirm_possible=possible,
                           confirm_contended=contended, link_transaction_id=link, match_planned_id=planned_id,
                           accept_differences=differences)


class PlanTestCase(CommitTestCase):
    def plan(self, product_id: str, amount: int, *, day: str, matched_to: str | None = None) -> str:
        """Test-only SQL: an Income/Expense planned item (signed `amount`), optionally already matched."""
        planned_id = secrets.token_hex(16)
        statements = [("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at,"
                       " updated_at) VALUES (?, ?, ?, ?, ?, 'Plan', ?, ?)",
                       (planned_id, product_id, day, "income" if amount > 0 else "expense", amount, OLD_TIME, OLD_TIME))]
        if matched_to is not None:
            statements.append(("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
                               " VALUES (?, ?, ?, ?)", (planned_id, matched_to, product_id, OLD_TIME)))
        self.fixture(statements)
        return planned_id

    def planned_transfer(self, out_product: str, in_product: str, amount: int, *, day: str) -> tuple[str, str]:
        transfer_id, out_id, in_id = (secrets.token_hex(16) for _ in range(3))
        sql = ("INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
               " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
               " VALUES (?, ?, ?, 'transfer', ?, ?, ?, ?, ?, 'Planned move', ?, ?)")
        self.fixture([(sql, (out_id, out_product, day, -amount, transfer_id, "out", "in", amount, OLD_TIME, OLD_TIME)),
                      (sql, (in_id, in_product, day, amount, transfer_id, "in", "out", -amount, OLD_TIME, OLD_TIME))])
        return out_id, in_id

    def matches(self) -> list[tuple]:
        return self.db.execute("SELECT planned_id, transaction_id, product_id, matched_at FROM plan_matches"
                               " ORDER BY planned_id").fetchall()

    def planned_rows(self) -> list[tuple]:
        return self.db.execute("SELECT * FROM planned ORDER BY id").fetchall()


class SuccessfulMatches(PlanTestCase):
    def test_an_identical_planned_item(self) -> None:
        planned = self.plan(self.checking, -150, day="2026-11-21")
        before = self.planned_rows()
        result = self.commit(statement("21/11/2026;Caffè;-1,50"), [matched(2, planned, self.food)])
        movement, = self.batch_movements(result.batch_id)
        batch = self.batch_row(result.batch_id)
        self.assertEqual(self.matches(), [(planned, movement["id"], self.checking, batch["created_at"])])
        self.assertEqual(self.planned_rows(), before)  # the planned item is never changed
        self.assertEqual((movement["kind"], movement["amount_minor"], movement["date"], movement["category_id"],
                          movement["change_count"], movement["transfer_id"]),
                         ("expense", -150, "2026-11-21", self.food, 0, None))
        self.reopen()
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_equal_values_with_a_harmless_consent(self) -> None:
        planned = self.plan(self.checking, 5000, day="2026-11-21")
        self.commit(statement("21/11/2026;Stipendio;50,00"), [matched(2, planned, differences=True)])
        self.assertEqual(len(self.matches()), 1)

    def test_one_day_or_one_unit_needs_the_differences_consent(self) -> None:
        later = self.plan(self.checking, -150, day="2026-11-22")
        cheaper = self.plan(self.checking, -149, day="2026-11-21")
        data = statement("21/11/2026;Caffè;-1,50", "21/11/2026;Tè;-1,50")
        for choices in ([matched(2, later)], [matched(3, cheaper)]):
            with self.subTest(choices=choices):
                error = self.assertCommitRefused("plan.match_differences", data, choices)
                self.assertNotIn("Caffè", str(error))
        result = self.commit(data, [matched(2, later, differences=True), matched(3, cheaper, differences=True)])
        self.assertEqual([(m["date"], m["amount_minor"]) for m in self.batch_movements(result.batch_id)],
                         [("2026-11-21", -150), ("2026-11-21", -150)])  # the bank's values, not the plan's
        planned_now = {r[0]: (r[2], r[4]) for r in self.planned_rows()}  # id -> (date, amount_minor)
        self.assertEqual((planned_now[later], planned_now[cheaper]), (("2026-11-22", -150), ("2026-11-21", -149)))

    def test_a_manual_choice_outside_the_suggestion_window(self) -> None:
        far = self.plan(self.checking, -10000, day="2026-09-01")  # 81 days and about 66 times the amount
        data = statement("21/11/2026;Caffè;-1,50")
        preview = self.preview(data)
        self.assertEqual(preview.rows[0].plan_suggestions, ())  # the import suggestions do not propose it
        self.assertCommitRefused("plan.match_differences", data, [matched(2, far)], preview=preview)
        self.commit(data, [matched(2, far, differences=True)], preview=preview)
        self.assertEqual(len(self.matches()), 1)

    def test_expired_items_and_single_legs_of_a_planned_transfer(self) -> None:
        expired = self.plan(self.checking, -2000, day="2020-01-15")
        out_leg, in_leg = self.planned_transfer(self.checking, self.wallet, 3000, day="2026-11-18")
        result = self.commit(statement("21/11/2026;Bolletta;-20,00", "21/11/2026;Giroconto;-30,00"),
                             [matched(2, expired, differences=True), matched(3, out_leg, differences=True)])
        ids = [m["id"] for m in self.batch_movements(result.batch_id)]
        self.assertEqual(sorted(self.matches()), sorted([(expired, ids[0], self.checking, self.batch_row(
            result.batch_id)["created_at"]), (out_leg, ids[1], self.checking, self.batch_row(result.batch_id)["created_at"])]))
        self.assertEqual([m["kind"] for m in self.batch_movements(result.batch_id)], ["expense", "expense"])  # no transfer
        self.assertNotIn(in_leg, [m[0] for m in self.matches()])  # the other leg is not touched
        # The other leg is matched separately, by an import on its own product, on another day.
        self.commit(csv_file("Data;Descrizione;Importo", "25/11/2026;Arrivo;30,00"), [matched(2, in_leg, differences=True)],
                    file_name="wallet.csv", product_id=self.wallet)
        self.assertIn(in_leg, [m[0] for m in self.matches()])

    def test_mixed_batch_with_plain_linked_and_matched_rows(self) -> None:
        planned = self.plan(self.checking, -300, day="2026-11-21")
        other = self.manual(self.wallet, 700, date="2026-11-21", description="Entrata")
        rich = model(columns={"date": "Data", "amount": "Importo", "note": "Note", "category": "Categoria"})
        data = csv_file("Data;Descrizione;Importo;Note;Categoria", "21/11/2026;Spesa;-3,00;nota;Casa",
                        "21/11/2026;Giroconto;-7,00;;", "22/11/2026;Pane;-2,00;;Cibo")
        preview = self.preview(data, model=rich)
        result = self.commit(data, [matched(2, planned, self.food), ImportRowChoice(
            source_row=3, category_id=None, confirm_possible=False, confirm_contended=False, link_transaction_id=other),
            choice(4, self.salary)], preview=preview, model_=rich)
        self.assertEqual(result.created_count, 3)
        movements = self.batch_movements(result.batch_id)
        keys = {r.source_row: r.import_key for r in preview.rows}
        self.assertEqual([(m["source_row"], m["kind"], m["category_id"], m["note"], m["bank_category"], m["import_key"])
                          for m in movements],
                         [(2, "expense", self.food, "nota", "Casa", keys[2]), (3, "transfer", None, "", None, keys[3]),
                          (4, "expense", self.salary, "", "Cibo", keys[4])])
        self.assertEqual([m[1] for m in self.matches()], [movements[0]["id"]])
        self.assertEqual(self.row(other)["kind"], "transfer")

    def test_balances_count_the_imported_movement_once(self) -> None:
        planned = self.plan(self.checking, -2500, day="2026-11-21")
        before = dict(self.db.execute("SELECT product_id, sum(amount_minor) FROM transactions GROUP BY product_id"))
        self.commit(statement("21/11/2026;Affitto;-25,00"), [matched(2, planned)])
        after = dict(self.db.execute("SELECT product_id, sum(amount_minor) FROM transactions GROUP BY product_id"))
        self.assertEqual(after[self.checking], before[self.checking] - 2500)  # the movement, not the plan as well
        self.assertEqual(self.db.execute("SELECT count(*) FROM planned").fetchone()[0], 1)


class RefusedMatches(PlanTestCase):
    def test_malformed_unknown_and_reused_planned_ids(self) -> None:
        planned = self.plan(self.checking, -100, day="2026-11-21")
        data = statement("21/11/2026;Uno;-1,00", "21/11/2026;Due;-1,00")
        for value in (True, "", "ABC", planned.upper(), 7):
            with self.subTest(planned=value):
                self.assertCommitRefused("data.invalid", data, [matched(2, value)], "rows[0].match_planned_id")
        self.assertCommitRefused("data.invalid", data, [matched(2, secrets.token_hex(16))], "rows[0].match_planned_id")
        self.assertCommitRefused("data.invalid", data, [matched(2, planned), matched(3, planned)],
                                 "rows[1].match_planned_id")
        second = self.plan(self.checking, -100, day="2026-11-21")
        self.commit(data, [matched(2, planned), matched(3, second)])
        self.assertEqual(len(self.matches()), 2)

    def test_matched_other_product_or_opposite_sign(self) -> None:
        resolver = self.manual(self.checking, -100, date="2026-11-01", description="Già pagato")
        already = self.plan(self.checking, -100, day="2026-11-21", matched_to=resolver)
        elsewhere = self.plan(self.wallet, -100, day="2026-11-21")
        income = self.plan(self.checking, 100, day="2026-11-21")
        data = statement("21/11/2026;Uscita;-1,00")
        for planned, problem in ((already, "is already matched"), (elsewhere, "another product"),
                                 (income, "opposite sign")):
            with self.subTest(problem=problem):
                error = self.assertCommitRefused("data.invalid", data, [matched(2, planned, differences=True)],
                                                 "rows[0].match_planned_id")
                self.assertIn(problem, str(error))

    def test_consents_and_exclusions(self) -> None:
        planned = self.plan(self.checking, -150, day="2026-11-21")
        other = self.manual(self.wallet, 150, date="2026-11-21", description="Entrata")
        data = statement("21/11/2026;Caffè;-1,50")
        self.assertCommitRefused("data.invalid", data, [matched(2, planned, link=other)], "rows[0].match_planned_id")
        self.assertCommitRefused("data.invalid", data, [matched(2, None, differences=True)], "rows[0].accept_differences")
        self.assertCommitRefused("data.invalid", data, [matched(2, planned, differences=1)], "rows[0].accept_differences")
        self.assertCommitRefused("import.confirmation_required", data, [matched(2, planned)],
                                 confirm_missing_currency=False)
        self.assertEqual(self.matches(), [])

    def test_duplicate_consents_stay_required_with_a_plan(self) -> None:
        self.manual(self.checking, -150, date="2026-11-21", description="Caffè")  # row 2 becomes possible
        planned = self.plan(self.checking, -150, day="2026-11-21")
        data = statement("21/11/2026;Caffè;-1,50", "31/02/2026;Errata;-1,50")
        self.assertCommitRefused("import.confirmation_required", data, [matched(2, planned)])
        self.assertCommitRefused("data.invalid", data, [matched(3, planned)], "rows[0].source_row")  # invalid row
        self.commit(data, [matched(2, planned, possible=True)])
        self.assertCommitRefused("data.invalid", data, [matched(2, self.plan(self.checking, -150, day="2026-11-21"),
                                                                possible=True)], "rows[0].source_row")  # existing now

    def test_a_contended_row_needs_its_own_consent_with_a_plan(self) -> None:
        m = self.imported(self.batch(statement("old")), self.checking, -1000, date="2026-11-21", row=2,
                          description="Pranzo")
        self.edit(m, description="Cena")
        planned = self.plan(self.checking, -1000, day="2026-11-21")
        data = statement("21/11/2026;Pranzo;-10,00", "21/11/2026;Cena;-10,00")
        self.assertEqual([(r.classification, r.matching_contended) for r in self.preview(data).rows],
                         [(POSSIBLE, False), (NEW, True)])
        self.assertCommitRefused("import.confirmation_required", data, [matched(3, planned)])
        self.commit(data, [matched(3, planned, contended=True)])
        self.assertEqual(len(self.matches()), 1)


class AtomicMatches(PlanTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.first = self.plan(self.checking, -100, day="2026-11-21")
        self.second = self.plan(self.checking, -200, day="2026-11-20")
        self.other = self.manual(self.wallet, 500, date="2026-11-21", description="Entrata")
        self.data = statement("21/11/2026;Uno;-1,00", "21/11/2026;Giroconto;-5,00", "22/11/2026;Due;-2,00")
        self.choices = [matched(2, self.first), ImportRowChoice(source_row=3, category_id=None, confirm_possible=False,
                                                                confirm_contended=False, link_transaction_id=self.other),
                        matched(4, self.second, differences=True)]

    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str) -> None:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            self.commit(self.data, self.choices)
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)  # batches, movements, matches, the linked counterpart, the revision
        self.assertEqual((self.counts(), self.matches()), ((0, 2), []))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        result = self.commit(self.data, self.choices)  # a new attempt succeeds without manual repair
        self.assertEqual((result.created_count, len(self.matches()), self.row(self.other)["kind"]), (3, 2, "transfer"))

    def test_one_transaction_and_the_order_of_the_writes(self) -> None:
        statements: list[str] = []
        self.commit(self.data, self.choices, connection=RecordingAllStatements(self.db, statements))
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        writes = [" ".join(s.split()[:3]) for s in statements if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, ["INSERT INTO import_batches", "INSERT INTO transactions", "UPDATE transactions SET",
                                  "INSERT INTO plan_matches", "UPDATE meta SET"])
        self.assertEqual(statements[-1], "COMMIT")

    def test_an_import_without_plans_reads_and_writes_no_plan_table(self) -> None:
        statements: list[str] = []
        self.commit(self.data, [choice(2), choice(3), choice(4)], connection=RecordingAllStatements(self.db, statements))
        invariants = {query.strip() for query in storage.INVARIANT_QUERIES.values()}  # run by every storage.write
        self.assertEqual([s for s in statements if ("planned" in s or "plan_matches" in s) and s not in invariants], [])

    def test_failure_at_the_batch(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_batch BEFORE INSERT ON main.import_batches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_batch")

    def test_failure_while_writing_the_movements(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_rows BEFORE INSERT ON main.transactions"
                        " WHEN EXISTS (SELECT 1 FROM main.transactions WHERE import_batch_id = NEW.import_batch_id)"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_rows")

    def test_failure_before_the_first_plan_match(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_match BEFORE INSERT ON main.plan_matches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_match")

    def test_failure_between_the_plan_matches(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_second_match BEFORE INSERT ON main.plan_matches"
                        " WHEN EXISTS (SELECT 1 FROM main.plan_matches)"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_second_match")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_revision")

    def test_deferred_foreign_key_failing_at_commit(self) -> None:
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'orphan')
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed", "orphan")


class DeletingTheBatchLater(PlanTestCase):
    def test_the_planned_items_become_pending_or_expired_again(self) -> None:
        future = self.plan(self.checking, -100, day="2026-12-05")
        past = self.plan(self.checking, -200, day="2026-11-01")
        bystander_match = self.plan(self.checking, -50, day="2026-11-02",
                                    matched_to=self.manual(self.checking, -50, date="2026-11-02", description="Altro"))
        planned_before = self.planned_rows()
        result = self.commit(statement("21/11/2026;Uno;-1,00", "21/11/2026;Due;-2,00"),
                             [matched(2, future, differences=True), matched(3, past, differences=True)])
        preview = ledger.preview_delete_import_batch(self.db, batch_id=result.batch_id, today=TODAY)
        self.assertEqual(sorted((p.id, p.status) for p in preview.effects.affected_plans),
                         sorted([(future, "pending"), (past, "expired")]))
        ledger.confirm_delete_import_batch(self.db, preview.effects.revision, batch_id=result.batch_id,
                                           as_of_date=AS_OF, today=TODAY)
        self.assertEqual([m[0] for m in self.matches()], [bystander_match])  # only the unrelated match is left
        self.assertEqual(self.planned_rows(), planned_before)
        self.assertEqual(self.counts(), (0, 2))


class RealCrashWithAPlanMatch(unittest.TestCase):
    """The child process of `tests/test_import_commit.py` (role import-plan-crash) dies inside the commit, after the
    movements and the plan match are inserted, before COMMIT."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-import-plan-crash-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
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
                    (secrets.token_hex(16), checking, OLD_TIME, OLD_TIME)))
                self.planned_before = connection.execute("SELECT * FROM planned").fetchall()
            finally:
                connection.close()
        self.journal = self.data_dir / "profiles" / f"{self.profile.id}.db-journal"

    def test_a_crash_after_the_plan_match_leaves_nothing(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_import_commit", "child",
                                  "import-plan-crash", str(self.data_dir), self.profile.id],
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
                self.assertEqual(storage.read_revision(connection), 2)
                self.assertEqual(connection.execute("SELECT count(*) FROM plan_matches").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT count(*) FROM import_batches").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT count(*) FROM transactions").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT * FROM planned").fetchall(), self.planned_before)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
            finally:
                connection.close()


if __name__ == "__main__":
    unittest.main()
