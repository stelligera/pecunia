"""Tests of the transfer links of the import confirmation (`ImportRowChoice.link_transaction_id`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_import_commit_links -v

The imported row is inserted directly as one side of a transfer and the existing movement the user chose becomes
the other side, in the one transaction of the import. Fixtures: real encrypted profiles of `tests/test_transfers.py`
(Checking with an opening balance, Wallet, Card; categories Food and Salary; the manual expense "Groceries" on
Checking); synthetic CSV/XLSX files. A real crash uses the child process of `tests/test_import_commit.py`.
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
from pecunia.settings import CategoryInput, ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_delete_preview import TODAY
from tests.test_import_commit import NEW_DIR, CommitTestCase, RecordingAllStatements, crash_statement, choice
from tests.test_import_inspect import workbook_bytes
from tests.test_import_preview import model, statement
from tests.test_storage_recovery import JOURNAL_MAGIC, finish
from tests.test_storage import install_deferred_fk_failure

AS_OF = TODAY.isoformat()


def linked(source_row, link_transaction_id, category_id=None, *, possible=False, contended=False) -> ImportRowChoice:
    return ImportRowChoice(source_row=source_row, category_id=category_id, confirm_possible=possible,
                           confirm_contended=contended, link_transaction_id=link_transaction_id)


class LinkTestCase(CommitTestCase):
    TRANSFER_FIELDS = ("kind", "category_id", "category_before_transfer_id", "transfer_id", "transfer_leg",
                       "transfer_peer_leg", "transfer_peer_amount_minor")

    def unchanged_fields(self, movement: dict) -> tuple:
        """Everything a link must keep on the existing movement."""
        return tuple(movement[k] for k in ("id", "product_id", "date", "amount_minor", "description", "note",
                                           "bank_category", "deduction_minor", "import_batch_id", "source_row",
                                           "import_key", "created_at"))

    def balances(self) -> dict[str, int]:
        """Sum of amounts per product (every movement of these tests is dated after the opening date and before
        today, so the balance counts all of them)."""
        return dict(self.db.execute("SELECT product_id, sum(amount_minor) FROM transactions GROUP BY product_id"))

    def totals(self) -> tuple[int, int]:
        """Global income and expenses, ordinary movements only (transfer sides are excluded)."""
        return self.db.execute("SELECT ifnull(sum(CASE WHEN kind = 'income' THEN amount_minor END), 0),"
                               " ifnull(sum(CASE WHEN kind = 'expense' THEN amount_minor END), 0)"
                               " FROM transactions").fetchone()


class SuccessfulLinks(LinkTestCase):
    def test_imported_out_side_linked_to_an_existing_in_side(self) -> None:
        other = self.manual(self.wallet, 2500, date="2026-11-10", description="Ricarica portafoglio", note="mia",
                            category_id=self.salary)  # 10 days apart and other texts: allowed for a manual choice
        before = self.row(other)
        balances, totals = self.balances(), self.totals()
        data = statement("20/11/2026;Giroconto;-25,00")
        preview = self.preview(data)
        self.assertEqual(preview.rows[0].transfer_suggestions, ())  # outside the ±3 days of the import suggestions
        result = self.commit(data, [linked(2, other, self.food)], preview=preview)
        self.assertEqual(result.created_count, 1)
        new, = self.batch_movements(result.batch_id)
        after = self.row(other)
        self.assertEqual(tuple(new[k] for k in self.TRANSFER_FIELDS),
                         ("transfer", None, self.food, after["transfer_id"], "out", "in", 2500))
        self.assertEqual(tuple(after[k] for k in self.TRANSFER_FIELDS),
                         ("transfer", None, self.salary, new["transfer_id"], "in", "out", -2500))
        self.assertRegex(new["transfer_id"], r"\A[0-9a-f]{32}\Z")
        self.assertEqual((new["amount_minor"], new["date"], new["description"], new["source_row"], new["import_key"],
                          new["change_count"], new["deduction_minor"]),
                         (-2500, "2026-11-20", "Giroconto", 2, preview.rows[0].import_key, 0, None))
        self.assertEqual(self.unchanged_fields(after), self.unchanged_fields(before))
        self.assertEqual(after["change_count"], before["change_count"] + 1)  # one UPDATE, counted by the trigger
        self.assertEqual(after["updated_at"], self.batch_row(result.batch_id)["created_at"])
        # Checking gets the new amount, Wallet keeps its balance, the salary leaves the global income.
        expected = dict(balances)
        expected[self.checking] -= 2500
        self.assertEqual(self.balances(), expected)
        self.assertEqual(self.totals(), (totals[0] - 2500, totals[1]))
        self.reopen()
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_imported_in_sides_from_xlsx_at_the_amount_limits(self) -> None:
        small = self.manual(self.card, -1, date="2026-11-01", description="Uno")
        large = self.manual(self.card, -10**13, date="2026-11-30", description="Massimo")
        header = ["Data", "Descrizione", "Importo"]
        book = workbook_bytes({"Altro": [header], "Carta": [header, ["21/11/2026", "Entrata minima", "0,01"],
                                                            ["21/11/2026", "Entrata massima", "100000000000,00"]]})
        result = self.commit(book, [linked(2, small), linked(3, large)], file_name="b.xlsx", sheet_name="Carta")
        new = self.batch_movements(result.batch_id)
        self.assertEqual([(m["amount_minor"], m["transfer_leg"], m["transfer_peer_amount_minor"]) for m in new],
                         [(1, "in", -1), (10**13, "in", -10**13)])
        self.assertEqual([self.row(i)["transfer_leg"] for i in (small, large)], ["out", "out"])
        self.assertEqual(len({m["transfer_id"] for m in new}), 2)

    def test_mixed_batch_counts_only_new_rows_and_touches_nothing_else(self) -> None:
        other = self.manual(self.wallet, 700, date="2026-11-21", description="Entrata")
        bystander = self.manual(self.wallet, 700, date="2026-11-21", description="Estranea")
        self.match_to_a_plan(self.manual(self.card, -500, date="2026-11-20", description="Con previsione"))
        plans_before = self.db.execute("SELECT * FROM planned ORDER BY id").fetchall(), \
            self.db.execute("SELECT * FROM plan_matches ORDER BY planned_id").fetchall()
        others_before = {r[0]: r for r in self.db.execute("SELECT * FROM transactions WHERE id <> ?", (other,))}
        data = statement("21/11/2026;Spesa;-3,00", "21/11/2026;Verso portafoglio;-7,00", "22/11/2026;Pane;-2,00")
        result = self.commit(data, [choice(2, self.food), linked(3, other), choice(4)])
        self.assertEqual(result.created_count, 3)
        self.assertEqual(self.db.execute("SELECT created_count FROM import_batches").fetchone()[0], 3)
        self.assertEqual([m["kind"] for m in self.batch_movements(result.batch_id)], ["expense", "transfer", "expense"])
        self.assertEqual((self.db.execute("SELECT * FROM planned ORDER BY id").fetchall(),
                          self.db.execute("SELECT * FROM plan_matches ORDER BY planned_id").fetchall()), plans_before)
        self.assertEqual({r[0]: r for r in self.db.execute("SELECT * FROM transactions WHERE id <> ?"
                                                           " AND import_batch_id IS NULL", (other,))},
                         others_before)
        self.assertEqual(self.row(bystander)["kind"], "income")

    def test_possible_and_contended_rows_can_be_linked_with_their_own_consent(self) -> None:
        self.manual(self.checking, -150, date="2026-11-21", description="Caffè")  # makes row 2 possible
        other = self.manual(self.card, 150, date="2026-11-21", description="Rimborso caffè")
        data = statement("21/11/2026;Caffè;-1,50")
        self.assertCommitRefused("import.confirmation_required", data, [linked(2, other)])
        result = self.commit(data, [linked(2, other, possible=True)])
        self.assertEqual(self.batch_movements(result.batch_id)[0]["kind"], "transfer")

    def test_two_distinct_counterparts_give_two_pairs(self) -> None:
        a = self.manual(self.wallet, 100, date="2026-11-21", description="A")
        b = self.manual(self.card, 100, date="2026-11-21", description="B")
        result = self.commit(statement("21/11/2026;Uno;-1,00", "21/11/2026;Due;-1,00"), [linked(2, a), linked(3, b)])
        new = self.batch_movements(result.batch_id)
        self.assertEqual([self.row(i)["transfer_id"] for i in (a, b)], [m["transfer_id"] for m in new])


class RefusedLinks(LinkTestCase):
    def test_malformed_unknown_and_reused_ids(self) -> None:
        other = self.manual(self.wallet, 100, date="2026-11-21", description="Entrata")
        data = statement("21/11/2026;Uno;-1,00", "21/11/2026;Due;-1,00")
        for value in (True, "", "ABC", other.upper(), 7):
            with self.subTest(link=value):
                self.assertCommitRefused("data.invalid", data, [linked(2, value)], "rows[0].link_transaction_id")
        self.assertCommitRefused("data.invalid", data, [linked(2, secrets.token_hex(16))], "rows[0].link_transaction_id")
        self.assertCommitRefused("data.invalid", data, [linked(2, other), linked(3, other)], "rows[1].link_transaction_id")
        self.assertEqual(self.row(other)["kind"], "income")

    def test_counterparts_ledger_link_transfer_would_refuse(self) -> None:
        data = statement("21/11/2026;Uscita;-25,00")
        same_product = self.manual(self.checking, 2500, date="2026-11-21", description="Stesso prodotto")
        one_more = self.manual(self.wallet, 2501, date="2026-11-21", description="Un centesimo in più")
        one_less = self.manual(self.wallet, 2499, date="2026-11-21", description="Un centesimo in meno")
        same_sign = self.manual(self.wallet, -2500, date="2026-11-21", description="Stesso segno")
        matched = self.manual(self.wallet, 2500, date="2026-11-21", description="Con previsione")
        self.match_to_a_plan(matched)
        side = self.transfer(from_product_id=self.card, to_product_id=self.wallet, amount_minor=2500,
                             date="2026-11-21").in_id
        for other, code in ((same_product, "transfer.same_product"), (one_more, "transfer.incompatible"),
                            (one_less, "transfer.incompatible"), (same_sign, "transfer.incompatible"),
                            (matched, "transfer.incompatible"), (side, "transfer.incompatible")):
            with self.subTest(other=self.row(other)["description"]):
                self.assertCommitRefused(code, data, [linked(2, other)])
        income = statement("21/11/2026;Entrata;25,00")  # a deduction exists only on an expense
        deducted = self.movement(self.card, "expense", 2500, date="2026-11-21", description="Detratta",
                                 deduction_minor=100)
        self.assertCommitRefused("transfer.has_deduction", income, [linked(2, deducted)])

    def test_combined_problems_keep_the_order_and_the_messages(self) -> None:
        # The chosen movement on its own first (transfer side, plan match, deduction), then
        # the pair (product, amounts), as in ledger.link_transfer. The exact messages are part of the contract kept.
        data = statement("21/11/2026;Uscita;-25,00")
        side = self.transfer(from_product_id=self.wallet, to_product_id=self.checking, amount_minor=999,
                             date="2026-11-21").in_id  # a transfer side on Checking with another amount
        deducted = self.movement(self.checking, "expense", 999, date="2026-11-21", description="Detratta",
                                 deduction_minor=100)  # deduction, same product, same sign, other amount
        matched = self.manual(self.checking, 999, date="2026-11-21", description="Con previsione")
        self.match_to_a_plan(matched)
        same_product = self.manual(self.checking, 999, date="2026-11-21", description="Stesso prodotto")
        other_amount = self.manual(self.wallet, 999, date="2026-11-21", description="Altro importo")
        who = "The movement chosen for row 2"
        cases = [
            (side, "transfer.incompatible", f"{who} is already one side of a transfer; nothing was written."),
            (matched, "transfer.incompatible", f"{who} resolves a planned item; nothing was written."),
            (deducted, "transfer.has_deduction",
             f"{who} has a tax deduction; remove it with a separate edit first. Nothing was written."),
            (same_product, "transfer.same_product", "A transfer needs two different products; nothing was written."),
            (other_amount, "transfer.incompatible",
             f"{who} does not have exactly the opposite amount; nothing was written."),
        ]
        for other, code, message in cases:
            with self.subTest(code=code, message=message):
                self.assertEqual(str(self.assertCommitRefused(code, data, [linked(2, other)])), message)

    def test_commit_refusals_are_not_bypassed_by_a_link(self) -> None:
        other = self.manual(self.wallet, 150, date="2026-11-21", description="Entrata")
        data = statement("21/11/2026;Caffè;-1,50", "31/02/2026;Errata;-1,50")
        self.commit(data, [choice(2)])  # row 2 is now existing
        self.assertCommitRefused("data.invalid", data, [linked(2, other)], "rows[0].source_row", file_name="statement.csv")
        self.assertCommitRefused("data.invalid", data, [linked(3, other)], "rows[0].source_row")  # mapping error
        fresh = statement("22/11/2026;Tè;-1,50")
        self.assertCommitRefused("import.confirmation_required", fresh, [linked(2, other)],
                                 confirm_missing_currency=False)
        self.assertCommitRefused("data.invalid", fresh, [linked(2, other, secrets.token_hex(16))],
                                 "rows[0].category_id")
        self.assertEqual(self.row(other)["kind"], "income")

    def test_changes_after_the_preview_conflict(self) -> None:
        other = self.manual(self.wallet, 100, date="2026-11-21", description="Entrata")
        data = statement("21/11/2026;Uscita;-1,00")
        preview = self.preview(data)
        partner = self.manual(self.card, -100, date="2026-11-21", description="Altro lato")
        ledger.link_transfer(self.db, self.revision, a_id=other, b_id=partner)  # linked elsewhere after the preview
        self.assertCommitRefused("data.conflict", data, [linked(2, other)], preview=preview)
        self.assertCommitRefused("transfer.incompatible", data, [linked(2, other)])  # a new preview: now refused

    def test_unknown_fields_and_links_between_file_rows_are_not_accepted(self) -> None:
        # match_planned_id and accept_differences are tested in tests/test_import_commit_plans.py; other fields stay
        # refused by the dataclass itself.
        with self.assertRaises(TypeError):
            ImportRowChoice(source_row=2, category_id=None, confirm_possible=False, confirm_contended=False,
                            link_transaction_id=None, link_both_rows=True)
        # A row of the file is not a movement yet: no id can name it, so linking two rows is impossible.
        data = statement("21/11/2026;Uscita;-1,00", "21/11/2026;Entrata;1,00")
        self.assertCommitRefused("data.invalid", data, [linked(2, secrets.token_hex(16)), choice(3)],
                                 "rows[0].link_transaction_id")


class AtomicLinks(LinkTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.first = self.manual(self.wallet, 100, date="2026-11-21", description="Primo", category_id=self.salary)
        self.second = self.manual(self.card, 200, date="2026-11-22", description="Secondo")
        self.data = statement("21/11/2026;Uno;-1,00", "21/11/2026;Ordinaria;-5,00", "22/11/2026;Due;-2,00")
        self.choices = [linked(2, self.first, self.food), choice(3), linked(4, self.second)]

    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str) -> None:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            self.commit(self.data, self.choices)
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)  # counterparts, categories, change_count, batches, revision
        self.assertEqual(self.counts(), (0, 3))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        result = self.commit(self.data, self.choices)  # a new attempt succeeds without manual repair
        self.assertEqual([self.row(i)["kind"] for i in (self.first, self.second)], ["transfer", "transfer"])
        self.assertEqual(result.created_count, 3)

    def test_one_transaction_with_the_inserts_before_the_updates(self) -> None:
        statements: list[str] = []
        self.commit(self.data, self.choices, connection=RecordingAllStatements(self.db, statements))
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        writes = [s.split()[0].upper() + (" meta" if "meta" in s else "") for s in statements
                  if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, ["INSERT", "INSERT", "UPDATE", "UPDATE meta"])  # batch, rows, counterparts, revision
        self.assertEqual(statements[-1], "COMMIT")

    def test_failure_after_the_batch(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_rows BEFORE INSERT ON main.transactions"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_rows")

    def test_failure_after_the_new_side_and_before_the_counterpart_update(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_update BEFORE UPDATE ON main.transactions"
                        " WHEN EXISTS (SELECT 1 FROM main.transactions WHERE kind = 'transfer')"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_update")

    def test_failure_after_the_first_counterpart_update(self) -> None:
        # Fires on the second UPDATE: one existing movement (no import batch) is already a transfer side.
        self.db.execute("CREATE TEMP TRIGGER fail_second_update BEFORE UPDATE OF kind ON main.transactions"
                        " WHEN EXISTS (SELECT 1 FROM main.transactions WHERE kind = 'transfer'"
                        " AND import_batch_id IS NULL)"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_second_update")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_revision")

    def test_deferred_foreign_key_failing_at_commit(self) -> None:
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'break_pair')
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed", "break_pair")


class DeletingTheBatchLater(LinkTestCase):
    def delete_batch(self, batch_id: str, *, confirm_modified: bool = False) -> None:
        preview = ledger.preview_delete_import_batch(self.db, batch_id=batch_id, today=TODAY)
        ledger.confirm_delete_import_batch(self.db, preview.effects.revision, batch_id=batch_id, as_of_date=AS_OF,
                                           confirm_modified=confirm_modified, today=TODAY)

    def test_the_existing_counterpart_survives_as_before(self) -> None:
        other = self.manual(self.wallet, 2500, date="2026-11-10", description="Ricarica", category_id=self.salary)
        before = self.row(other)
        result = self.commit(statement("20/11/2026;Giroconto;-25,00", "21/11/2026;Spesa;-3,00"),
                             [linked(2, other, self.food), choice(3)])
        preview = ledger.preview_delete_import_batch(self.db, batch_id=result.batch_id, today=TODAY)
        self.assertEqual([(c.id, c.becomes, c.category_id) for c in preview.effects.surviving_counterparts],
                         [(other, "income", self.salary)])
        # The counterpart outside the batch is not "the batch modified"
        self.assertEqual(preview.modified_movements, ())
        self.delete_batch(result.batch_id)
        after = self.row(other)
        self.assertEqual(self.unchanged_fields(after), self.unchanged_fields(before))
        self.assertEqual(tuple(after[k] for k in self.TRANSFER_FIELDS),
                         ("income", self.salary, None, None, None, None, None))
        self.assertEqual(after["change_count"], before["change_count"] + 2)  # linked, then unlinked
        self.assertEqual(self.counts(), (0, 2))

    def test_deleted_category_and_second_confirmation(self) -> None:
        other = self.manual(self.wallet, 2500, date="2026-11-10", description="Ricarica", category_id=self.salary)
        result = self.commit(statement("20/11/2026;Giroconto;-25,00", "21/11/2026;Spesa;-3,00"),
                             [linked(2, other), choice(3)])
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food")])
        ordinary = self.batch_movements(result.batch_id)[1]["id"]
        ledger.save_movement(self.db, self.revision, movement_id=ordinary, product_id=self.checking, kind="expense",
                             amount_minor=400, date="2026-11-21", description="Spesa corretta")
        preview = ledger.preview_delete_import_batch(self.db, batch_id=result.batch_id, today=TODAY)
        self.assertEqual([m.id for m in preview.modified_movements], [ordinary])
        with self.assertRaises(StorageError) as caught:
            self.delete_batch(result.batch_id)
        self.assertEqual(caught.exception.code, "import.confirmation_required")
        self.delete_batch(result.batch_id, confirm_modified=True)
        self.assertEqual((self.row(other)["kind"], self.row(other)["category_id"]), ("income", None))  # category gone

    def test_deleting_the_counterparts_own_batch_keeps_the_new_side(self) -> None:
        wallet_file = statement("10/11/2026;Ricarica;25,00")
        first = self.commit(wallet_file, [choice(2, self.salary)], file_name="wallet.csv", product_id=self.wallet)
        other = self.batch_movements(first.batch_id)[0]["id"]
        second = self.commit(statement("20/11/2026;Giroconto;-25,00"), [linked(2, other, self.food)])
        new_side = self.batch_movements(second.batch_id)[0]["id"]
        with self.assertRaises(StorageError) as caught:  # the wallet row changed after its import (the link)
            self.delete_batch(first.batch_id)
        self.assertEqual(caught.exception.code, "import.confirmation_required")
        self.delete_batch(first.batch_id, confirm_modified=True)
        survivor = self.row(new_side)
        self.assertEqual(tuple(survivor[k] for k in self.TRANSFER_FIELDS),
                         ("expense", self.food, None, None, None, None, None))
        self.assertEqual((survivor["import_batch_id"], survivor["source_row"]), (second.batch_id, 2))
        self.assertEqual(self.batch_row(second.batch_id)["created_count"], 1)
        again = self.preview(statement("20/11/2026;Giroconto;-25,00"))
        self.assertEqual(again.rows[0].classification, EXISTING)


class RealCrashWithALink(unittest.TestCase):
    """The child process of `tests/test_import_commit.py` (role import-link-crash) dies inside the commit, after the
    INSERTs and the counterpart UPDATE, before COMMIT."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-import-link-crash-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            self.profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                settings.save_settings(connection, storage.read_revision(connection), product_layout=ProductLayout(
                    groups=[], ungrouped_position=0, ungrouped_products=[ProductInput(name="Checking", type="checking"),
                                                                         ProductInput(name="Wallet", type="wallet")]))
                wallet = connection.execute("SELECT id FROM products WHERE name = 'Wallet'").fetchone()[0]
                self.other = ledger.save_movement(connection, storage.read_revision(connection), product_id=wallet,
                                                  kind="income", amount_minor=100, date="2026-11-01",
                                                  description="Entrata").id
                self.other_before = connection.execute("SELECT * FROM transactions WHERE id = ?",
                                                       (self.other,)).fetchone()
            finally:
                connection.close()
        self.journal = self.data_dir / "profiles" / f"{self.profile.id}.db-journal"

    def test_a_crash_after_the_counterpart_update_leaves_it_unchanged(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_import_commit", "child",
                                  "import-link-crash", str(self.data_dir), self.profile.id],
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
                self.assertEqual(connection.execute("SELECT * FROM transactions WHERE id = ?", (self.other,)).fetchone(),
                                 self.other_before)
                self.assertEqual(connection.execute("SELECT count(*) FROM import_batches").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT count(*) FROM transactions").fetchone()[0], 1)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
            finally:
                connection.close()


if __name__ == "__main__":
    unittest.main()
