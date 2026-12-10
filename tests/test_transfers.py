"""Tests of the creation of a manual transfer (`pecunia.ledger.save_transfer`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_transfers -v

Every test creates a real encrypted profile with `pecunia.profiles` in its own temporary data folder and opens it
under the instance lock, exactly like the runtime. Products and the category are created only with
`settings.save_settings`, the ordinary movement only with `ledger.save_movement`: no SQL fixture is needed. Faults are
injected with TEMP triggers, which live only on the test connection and are not part of the schema. Passwords are
random and never printed. Editing, linking, unlinking and deleting transfers are not implemented and not tested here.
"""

from __future__ import annotations

import secrets
import shutil
import tempfile
import unicodedata
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import ledger, profiles, settings, storage
from pecunia.settings import CategoryInput, ProductInput, ProductLayout
from pecunia.storage import StorageError
from tests.test_storage import install_deferred_fk_failure

ID_PATTERN = r"\A[0-9a-f]{32}\Z"
TIMESTAMP_PATTERN = r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z"
TABLES = ("meta", "product_groups", "products", "categories", "rules", "import_models", "transactions", "planned",
          "plan_matches", "import_batches")
OMIT = object()  # marks an argument left out of the call


class TransferTestCase(unittest.TestCase):
    """One open profile with three products (Checking, Wallet, Card), one category and one ordinary expense."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-transfers-test-"))
        self.addCleanup(shutil.rmtree, self.root)  # fails on Windows if a connection is still open
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        self.lock = profiles.acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock.release)
        self.profile = profiles.create_profile(self.lock, "Alba", self.password, "EUR")
        self.db = self.open()
        settings.save_settings(self.db, self.revision, product_layout=ProductLayout(
            groups=[], ungrouped_position=0, ungrouped_products=[
                ProductInput(name="Checking", type="checking", opening_date="2026-01-01",
                             opening_balance_minor=100_000),
                ProductInput(name="Wallet", type="wallet"),
                ProductInput(name="Card", type="prepaid_card"),
            ]), categories=[CategoryInput(name="Food")])
        self.checking, self.wallet, self.card = (self.id_of("products", name) for name in ("Checking", "Wallet", "Card"))
        self.food = self.id_of("categories", "Food")
        self.expense_id = ledger.save_movement(self.db, self.revision, product_id=self.checking, kind="expense",
                                               amount_minor=1250, date="2026-11-20", description="Groceries",
                                               category_id=self.food).id

    # Session and reads

    def open(self):
        connection = profiles.open_profile(self.lock, self.profile.id, self.password)
        self.addCleanup(connection.close)
        return connection

    def reopen(self) -> None:
        """Close the session connection and open the encrypted file again (schema and invariants checked)."""
        self.db.close()
        self.db = self.open()

    @property
    def revision(self) -> int:
        return storage.read_revision(self.db)

    def id_of(self, table: str, name: str) -> str:
        return self.db.execute(f"SELECT id FROM {table} WHERE name = ?", (name,)).fetchone()[0]

    def row(self, movement_id: str) -> dict:
        cursor = self.db.execute("SELECT * FROM transactions WHERE id = ?", (movement_id,))
        return dict(zip([c[0] for c in cursor.description], cursor.fetchone()))

    def snapshot(self) -> tuple:
        return tuple(self.db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() for table in TABLES)

    def balance(self, product_id: str) -> int:
        return self.db.execute("SELECT ifnull(sum(amount_minor), 0) FROM transactions WHERE product_id = ?",
                               (product_id,)).fetchone()[0]

    # The operation under test

    def transfer(self, **changes) -> ledger.SavedTransfer:
        arguments = {"expected_revision": self.revision, "from_product_id": self.checking,
                     "to_product_id": self.wallet, "amount_minor": 2500, "date": "2026-11-24",
                     "description": "To the wallet", "note": ""}
        arguments.update(changes)
        arguments = {key: value for key, value in arguments.items() if value is not OMIT}
        expected = arguments.pop("expected_revision")
        return ledger.save_transfer(self.db, expected, **arguments)

    def assertRefused(self, code: str, field: str | None = None, **changes) -> StorageError:
        """The call must fail with `code` (naming `field`), change nothing and leave no transaction open."""
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            self.transfer(**changes)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused transfer changed data")
        self.assertFalse(self.db.in_transaction, "a refused transfer left a transaction open")
        return caught.exception

    def assertFailsAndLeavesNothing(self, error_type: type[BaseException], message: str) -> BaseException:
        """For injected faults: the raw error comes out of storage.write unchanged and nothing is kept."""
        before = self.snapshot()
        with self.assertRaisesRegex(error_type, message) as caught:
            self.transfer()
        self.assertEqual(self.snapshot(), before, "a failed transfer left data behind")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def assertNoTransferSides(self) -> None:
        self.assertEqual(self.db.execute("SELECT count(*) FROM transactions WHERE kind = 'transfer'").fetchone()[0], 0)


class CreateTransfer(TransferTestCase):
    def test_the_pair_has_the_agreed_columns_and_survives_reopening(self) -> None:
        revision = self.revision
        saved = self.transfer(amount_minor=2500, date="2026-11-24", description="To the wallet", note="cash")
        self.assertIsInstance(saved, ledger.SavedTransfer)
        for identifier in (saved.transfer_id, saved.out_id, saved.in_id):
            self.assertRegex(identifier, ID_PATTERN)
        self.assertEqual(len({saved.transfer_id, saved.out_id, saved.in_id}), 3)
        self.assertEqual(saved.revision, revision + 1)

        self.reopen()  # reads come from the encrypted file; open_profile checks schema v1 and invariants I1-I4
        self.assertEqual(self.revision, saved.revision)
        out_side, in_side = self.row(saved.out_id), self.row(saved.in_id)
        common = {"date": "2026-11-24", "kind": "transfer", "category_id": None, "category_before_transfer_id": None,
                  "transfer_id": saved.transfer_id, "description": "To the wallet", "note": "cash",
                  "bank_category": None, "deduction_minor": None, "import_batch_id": None, "source_row": None,
                  "import_key": None, "change_count": 0}
        self.assertEqual({key: out_side[key] for key in common}, common)
        self.assertEqual({key: in_side[key] for key in common}, common)
        self.assertEqual((out_side["product_id"], out_side["amount_minor"], out_side["transfer_leg"],
                          out_side["transfer_peer_leg"], out_side["transfer_peer_amount_minor"]),
                         (self.checking, -2500, "out", "in", 2500))
        self.assertEqual((in_side["product_id"], in_side["amount_minor"], in_side["transfer_leg"],
                          in_side["transfer_peer_leg"], in_side["transfer_peer_amount_minor"]),
                         (self.wallet, 2500, "in", "out", -2500))
        # One technical timestamp for both sides, created_at = updated_at.
        self.assertRegex(out_side["created_at"], TIMESTAMP_PATTERN)
        self.assertEqual({out_side["created_at"], out_side["updated_at"], in_side["created_at"],
                          in_side["updated_at"]}, {out_side["created_at"]})
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM plan_matches").fetchone()[0], 0)

    def test_only_two_rows_are_added_and_the_global_total_does_not_change(self) -> None:
        before = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        total = self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0]
        checking, wallet, card = self.balance(self.checking), self.balance(self.wallet), self.balance(self.card)
        saved = self.transfer(amount_minor=700)
        after = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        for table in TABLES:
            if table not in ("meta", "transactions"):
                self.assertEqual(after[table], before[table], table)
        new_rows = set(after["transactions"]) - set(before["transactions"])
        self.assertEqual({row[0] for row in new_rows}, {saved.out_id, saved.in_id})
        self.assertLessEqual(set(before["transactions"]), set(after["transactions"]))  # the expense is untouched
        self.assertEqual(self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0], total)
        self.assertEqual((self.balance(self.checking), self.balance(self.wallet), self.balance(self.card)),
                         (checking - 700, wallet + 700, card))
        self.assertEqual(self.row(self.expense_id)["change_count"], 0)

    def test_smallest_and_largest_amounts_and_several_pairs_in_a_row(self) -> None:
        revision = self.revision
        pairs = [self.transfer(amount_minor=1),
                 self.transfer(amount_minor=10**13, from_product_id=self.wallet, to_product_id=self.card),
                 self.transfer(amount_minor=3, from_product_id=self.card, to_product_id=self.checking)]
        self.assertEqual([saved.revision for saved in pairs], [revision + 1, revision + 2, revision + 3])
        self.assertEqual(len({saved.transfer_id for saved in pairs}), 3)
        self.reopen()
        self.assertEqual(self.row(pairs[1].out_id)["amount_minor"], -10**13)
        self.assertEqual(self.row(pairs[1].in_id)["amount_minor"], 10**13)
        self.assertEqual(self.db.execute("SELECT sum(amount_minor) FROM transactions WHERE kind = 'transfer'")
                         .fetchone()[0], 0)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_texts_follow_the_movement_rules_and_are_shared_by_both_sides(self) -> None:
        # Description: NFC, then outer spaces removed. Note: NFC only; outer spaces and line breaks kept.
        note = "  first line\n\n  Cafe\u0301 \n"
        saved = self.transfer(description="  Cafe\u0301   bar  ", note=note)
        self.reopen()
        for side in (saved.out_id, saved.in_id):
            self.assertEqual(self.row(side)["description"], "Caf\u00e9   bar")
            self.assertEqual(self.row(side)["note"], unicodedata.normalize("NFC", note))

    def test_the_note_is_optional_and_the_length_limits_count_after_nfc(self) -> None:
        saved = self.transfer(note=OMIT)
        self.assertEqual(self.row(saved.out_id)["note"], "")
        # 500 and 2000 characters after NFC: "e" + combining accent is two code points before, one after.
        saved = self.transfer(description="e\u0301" * 500, note="e\u0301" * 2000)
        self.assertEqual(self.row(saved.in_id)["description"], "\u00e9" * 500)
        self.assertEqual(self.row(saved.in_id)["note"], "\u00e9" * 2000)

    def test_save_movement_cannot_turn_a_side_into_an_ordinary_movement(self) -> None:
        saved = self.transfer()
        before = self.snapshot()
        for side in (saved.out_id, saved.in_id):
            with self.subTest(side=side), self.assertRaises(StorageError) as caught:
                ledger.save_movement(self.db, self.revision, movement_id=side, product_id=self.checking,
                                     kind="expense", amount_minor=2500, date="2026-11-24", description="Edit")
            self.assertEqual(caught.exception.code, "data.invalid")
            self.assertIn("'id'", str(caught.exception))
        self.assertEqual(self.snapshot(), before)


class RefusedTransfer(TransferTestCase):
    def test_same_product_is_refused(self) -> None:
        self.assertRefused("transfer.same_product", from_product_id=self.wallet, to_product_id=self.wallet)

    def test_identifiers_must_be_well_formed_and_known(self) -> None:
        for field in ("from_product_id", "to_product_id"):
            for value in ("", "ABC", self.wallet.upper(), self.wallet + "0", None, 7):
                with self.subTest(field=field, value=value):
                    self.assertRefused("data.invalid", field, **{field: value})
        self.assertRefused("data.invalid", "from_product_id", from_product_id=secrets.token_hex(16))
        self.assertRefused("data.invalid", "to_product_id", to_product_id=secrets.token_hex(16))

    def test_amount_must_be_an_exact_whole_number_from_1_to_10_13(self) -> None:
        for value in (0, -1, -2500, True, False, 1.0, 2500.0, Decimal("1"), "2500", None, 10**13 + 1):
            with self.subTest(value=value):
                self.assertRefused("data.invalid", "amount_minor", amount_minor=value)

    def test_dates_must_be_real_iso_days_in_range(self) -> None:
        for value in ("2026-02-30", "2026-13-01", "2026-00-10", "20261124", "2026-11-24T10:00:00", " 2026-11-24",
                      "24/11/2026", "1899-12-31", "2200-01-01", "\uff12\uff10\uff12\uff16-11-24", None, 20261124):
            with self.subTest(value=value):
                self.assertRefused("data.invalid", "date", date=value)

    def test_revision_must_be_a_whole_number_and_current(self) -> None:
        for value in (True, -1, 1.0, "3", None):
            with self.subTest(value=value):
                self.assertRefused("data.invalid", "expected_revision", expected_revision=value)
        self.assertRefused("data.conflict", expected_revision=self.revision - 1)
        self.assertRefused("data.conflict", expected_revision=self.revision + 1)

    def test_texts_outside_the_limits_are_refused(self) -> None:
        for value in ("", "   ", "\n\t ", "x" * 501, None, 5):
            with self.subTest(description=value):
                self.assertRefused("data.invalid", "description", description=value)
        for value in ("x" * 2001, None, 5):
            with self.subTest(note=value):
                self.assertRefused("data.invalid", "note", note=value)

    def test_lone_surrogates_are_refused_by_the_right_field(self) -> None:
        # A surrogate pair written as two code points is two lone surrogates, not the emoji it would encode.
        for bad in ("\ud800", "x\udfff", chr(0xD83D) + chr(0xDE00)):
            with self.subTest(field="description", text=ascii(bad)):
                error = self.assertRefused("data.invalid", "description", description=bad, note="valid")
                self.assertNotIsInstance(error, UnicodeError)
            with self.subTest(field="note", text=ascii(bad)):
                self.assertRefused("data.invalid", "note", description="valid", note=bad)


class AtomicTransfer(TransferTestCase):
    def assertSessionGoesOn(self) -> None:
        """After a failure (its TEMP trigger dropped): a valid transfer works and the reopened file holds only
        complete pairs."""
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_temp_master WHERE type = 'trigger'").fetchone())
        saved = self.transfer()
        self.reopen()
        self.assertEqual(self.revision, saved.revision)
        self.assertEqual(self.db.execute("SELECT count(*) FROM transactions WHERE kind = 'transfer'").fetchone()[0], 2)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_one_transaction_two_inserts_through_the_shared_ledger_helper(self) -> None:
        # The two sides come from ledger._insert_transfer_sides (shared with plans.confirm_transfer_plan), called
        # once inside this operation's only transaction, with the values checked and generated by save_transfer.
        # Imported here: tests.test_import_commit itself imports this module, so a top-level import would be circular.
        from tests.test_import_commit import RecordingAllStatements
        statements: list[str] = []
        recorder = RecordingAllStatements(self.db, statements)
        with mock.patch.object(ledger, "_insert_transfer_sides", wraps=ledger._insert_transfer_sides) as helper:
            saved = ledger.save_transfer(recorder, self.revision, from_product_id=self.checking,
                                         to_product_id=self.wallet, amount_minor=2500, date="2026-11-24",
                                         description="  To the wallet ", note="cash")
        helper.assert_called_once()
        self.assertEqual(len(helper.call_args.args), 1)
        self.assertIs(helper.call_args.args[0], recorder)  # the caller's connection, already in its transaction
        self.assertEqual(helper.call_args.kwargs, {
            "transfer_id": saved.transfer_id, "out_id": saved.out_id, "out_product_id": self.checking,
            "in_id": saved.in_id, "in_product_id": self.wallet, "amount": 2500, "date": "2026-11-24",
            "description": "To the wallet", "note": "cash", "now": self.row(saved.out_id)["created_at"]})
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        writes = [" ".join(s.split()[:3]) for s in statements if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, ["INSERT INTO transactions", "INSERT INTO transactions", "UPDATE meta SET"])
        self.assertEqual(statements[-1], "COMMIT")

    def test_failure_between_the_two_inserts_keeps_neither_side(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_in_side BEFORE INSERT ON main.transactions"
                        " WHEN NEW.transfer_leg = 'in' BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        error = self.assertFailsAndLeavesNothing(sqlcipher3.Error, "injected failure")
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.fail_in_side")
        self.assertNoTransferSides()
        self.assertSessionGoesOn()

    def test_deferred_foreign_key_failing_at_commit_keeps_neither_side(self) -> None:
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'drop_in_side')
        error = self.assertFailsAndLeavesNothing(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed")
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.drop_in_side")
        self.assertNoTransferSides()
        self.assertSessionGoesOn()

    def test_failure_at_the_revision_step_keeps_neither_side_nor_a_revision(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndLeavesNothing(sqlcipher3.Error, "injected failure")
        self.db.execute("DROP TRIGGER temp.fail_revision")
        self.assertSessionGoesOn()

    def test_invariant_i1_stops_a_pair_on_one_product_if_the_python_check_were_bypassed(self) -> None:
        # Probe: after the "in" INSERT the trigger moves that side onto the product of the "out" side, as if the
        # transfer.same_product check had been skipped. storage.write must refuse it with invariant I1.
        self.db.execute("CREATE TEMP TRIGGER same_product AFTER INSERT ON main.transactions"
                        " WHEN NEW.transfer_leg = 'in' BEGIN UPDATE transactions SET product_id = (SELECT product_id"
                        " FROM transactions WHERE transfer_id = NEW.transfer_id AND transfer_leg = 'out')"
                        " WHERE id = NEW.id; END")
        error = self.assertFailsAndLeavesNothing(StorageError, "Invariant I1 transactions")
        self.assertEqual(error.code, "data.invalid")
        self.db.execute("DROP TRIGGER temp.same_product")
        self.assertSessionGoesOn()

    def test_failed_rollback_closes_the_connection_and_the_file_keeps_nothing(self) -> None:
        # Test double around the real connection: only its ROLLBACK fails. The unknown product makes the operation
        # fail inside the transaction; storage.write must then close the connection instead of reusing it.
        before = self.snapshot()
        broken = RollbackFails(self.db)
        with self.assertRaises(StorageError) as caught:
            ledger.save_transfer(broken, self.revision, from_product_id=self.checking,
                                 to_product_id=secrets.token_hex(16), amount_minor=2500, date="2026-11-24",
                                 description="To nowhere")
        self.assertEqual(caught.exception.code, "data.invalid")
        self.assertIn("ROLLBACK failed; the connection was closed.", caught.exception.__notes__)
        self.assertTrue(broken.rollback_attempted)
        with self.assertRaises(sqlcipher3.ProgrammingError):
            self.db.execute("SELECT 1")  # closed: the session cannot reuse it
        self.db = self.open()  # closing an open transaction rolled it back; the file has nothing new
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


class LinkTestCase(TransferTestCase):
    """Adds a second category and helpers to link two existing movements (`ledger.link_transfer`)."""

    def setUp(self) -> None:
        super().setUp()
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food"),
                                                                    CategoryInput(name="Salary")])
        self.salary = self.id_of("categories", "Salary")

    def movement(self, product_id: str, kind: str, amount: int, *, date: str = "2026-11-20",
                 description: str = "Movement", note: str = "", category_id: str | None = None,
                 deduction_minor: int | None = None) -> str:
        return ledger.save_movement(self.db, self.revision, product_id=product_id, kind=kind, amount_minor=amount,
                                    date=date, description=description, note=note, category_id=category_id,
                                    deduction_minor=deduction_minor).id

    def pair(self, amount: int = 3000) -> tuple[str, str]:
        """An expense on Checking and an income on Wallet with the same amount: a compatible pair."""
        return self.movement(self.checking, "expense", amount), self.movement(self.wallet, "income", amount)

    def link(self, a_id: str, b_id: str, **changes) -> ledger.SavedTransfer:
        expected = changes.pop("expected_revision", self.revision)
        return ledger.link_transfer(self.db, expected, a_id=a_id, b_id=b_id, **changes)

    def fixture(self, statements: list[tuple[str, tuple]]) -> None:
        """Test-only SQL for fixtures (import batches, planned items, matches), independent of their operations."""
        def run(db) -> None:
            for sql, parameters in statements:
                db.execute(sql, parameters)

        storage.write(self.db, self.revision, run)

    def match_to_a_plan(self, movement_id: str) -> None:
        product_id, amount = self.db.execute("SELECT product_id, amount_minor FROM transactions WHERE id = ?",
                                             (movement_id,)).fetchone()
        planned_id = secrets.token_hex(16)
        self.fixture([
            ("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at, updated_at)"
             " VALUES (?, ?, '2026-11-20', ?, ?, 'Plan', '2026-11-01T10:00:00Z', '2026-11-01T10:00:00Z')",
             (planned_id, product_id, "expense" if amount < 0 else "income", amount)),
            ("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
             " VALUES (?, ?, ?, '2026-11-21T10:00:00Z')", (planned_id, movement_id, product_id)),
        ])

    def assertLinkRefused(self, code: str, a_id: str, b_id: str, field: str | None = None,
                          **changes) -> StorageError:
        """The link must fail with `code` (naming `field`), change nothing and leave no transaction open."""
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            self.link(a_id, b_id, **changes)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused link changed data")
        self.assertFalse(self.db.in_transaction, "a refused link left a transaction open")
        return caught.exception

    def assertLinkFailsAndLeavesNothing(self, a_id: str, b_id: str, error_type: type[BaseException],
                                        message: str) -> BaseException:
        before = self.snapshot()
        with self.assertRaisesRegex(error_type, message) as caught:
            self.link(a_id, b_id)
        self.assertEqual(self.snapshot(), before, "a failed link left data behind")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def assertStillOrdinaryAfterReopening(self, revision: int, *movement_ids: str) -> None:
        self.reopen()
        self.assertEqual(self.revision, revision)
        for movement_id in movement_ids:
            row = self.row(movement_id)
            self.assertIn(row["kind"], ("income", "expense"))
            self.assertIsNone(row["transfer_id"])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


class LinkTransfer(LinkTestCase):
    LINK_COLUMNS = ("kind", "category_id", "category_before_transfer_id", "transfer_id", "transfer_leg",
                    "transfer_peer_leg", "transfer_peer_amount_minor", "change_count", "updated_at")

    def test_two_movements_become_one_transfer_and_keep_their_own_data(self) -> None:
        expense_id = self.movement(self.checking, "expense", 3000, date="2026-11-20", description="ATM withdrawal",
                                   note="  first line\n", category_id=self.food)
        income_id = self.movement(self.wallet, "income", 3000, date="2026-11-22", description="Cash in",
                                  category_id=self.salary)
        before = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        rows_before = {movement_id: self.row(movement_id) for movement_id in (expense_id, income_id)}
        balances = (self.balance(self.checking), self.balance(self.wallet))
        revision = self.revision

        saved = self.link(expense_id, income_id)
        self.assertIsInstance(saved, ledger.SavedTransfer)
        self.assertEqual((saved.out_id, saved.in_id, saved.revision), (expense_id, income_id, revision + 1))
        self.assertRegex(saved.transfer_id, ID_PATTERN)
        self.assertNotIn(saved.transfer_id, (expense_id, income_id))

        self.reopen()  # reads come from the encrypted file; open_profile checks schema v1 and invariants I1-I4
        self.assertEqual(self.revision, revision + 1)
        after = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        for table in TABLES:
            if table not in ("meta", "transactions"):
                self.assertEqual(after[table], before[table], table)
        self.assertEqual(len(after["transactions"]), len(before["transactions"]))  # nothing created or deleted
        expected = {
            expense_id: {"transfer_leg": "out", "transfer_peer_leg": "in", "transfer_peer_amount_minor": 3000},
            income_id: {"transfer_leg": "in", "transfer_peer_leg": "out", "transfer_peer_amount_minor": -3000},
        }
        updated_at = set()
        for movement_id, old in rows_before.items():
            new = self.row(movement_id)
            # Every column outside the link columns is exactly as before: date, texts, product, amount, origin.
            self.assertEqual({k: v for k, v in new.items() if k not in self.LINK_COLUMNS},
                             {k: v for k, v in old.items() if k not in self.LINK_COLUMNS})
            self.assertEqual({k: new[k] for k in expected[movement_id]}, expected[movement_id])
            self.assertEqual((new["kind"], new["transfer_id"], new["category_id"]),
                             ("transfer", saved.transfer_id, None))
            self.assertEqual(new["category_before_transfer_id"], old["category_id"])  # remembered on its own row
            self.assertEqual(new["change_count"], old["change_count"] + 1)  # one UPDATE per side, by the trigger
            self.assertRegex(new["updated_at"], TIMESTAMP_PATTERN)
            updated_at.add(new["updated_at"])
        self.assertEqual(len(updated_at), 1, "one timestamp for the whole operation")
        self.assertEqual((self.row(expense_id)["date"], self.row(income_id)["date"]), ("2026-11-20", "2026-11-22"))
        self.assertEqual((self.row(expense_id)["note"], self.row(income_id)["note"]), ("  first line\n", ""))
        self.assertEqual((self.balance(self.checking), self.balance(self.wallet)), balances)
        self.assertEqual(self.db.execute("SELECT sum(amount_minor) FROM transactions WHERE transfer_id = ?",
                                         (saved.transfer_id,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_the_sign_decides_the_direction_not_the_argument_order(self) -> None:
        expense_id, income_id = self.pair()
        saved = self.link(income_id, expense_id)
        self.assertEqual((saved.out_id, saved.in_id), (expense_id, income_id))
        self.assertEqual((self.row(expense_id)["transfer_leg"], self.row(income_id)["transfer_leg"]), ("out", "in"))

    def test_movements_without_category_remember_no_category(self) -> None:
        expense_id, income_id = self.pair()
        saved = self.link(expense_id, income_id)
        for side in (saved.out_id, saved.in_id):
            self.assertEqual((self.row(side)["category_id"], self.row(side)["category_before_transfer_id"]),
                             (None, None))

    def test_import_origin_and_bank_category_are_kept(self) -> None:
        batch_id, income_id = secrets.token_hex(16), secrets.token_hex(16)
        import_key = "ab" * 32
        self.fixture([
            ("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name, created_count)"
             " VALUES (?, '2026-11-21T09:00:00Z', 'statement.csv', ?, NULL, 1)", (batch_id, "cd" * 32)),
            ("INSERT INTO transactions (id, product_id, date, kind, amount_minor, category_id, description,"
             " bank_category, import_batch_id, source_row, import_key, created_at, updated_at)"
             " VALUES (?, ?, '2026-11-21', 'income', 4500, ?, 'Bank transfer received', 'Transfers', ?, 7, ?,"
             " '2026-11-21T09:00:00Z', '2026-11-21T09:00:00Z')",
             (income_id, self.wallet, self.salary, batch_id, import_key)),
        ])
        expense_id = self.movement(self.checking, "expense", 4500)
        batches = self.db.execute("SELECT * FROM import_batches").fetchall()
        self.link(expense_id, income_id)
        self.reopen()
        row = self.row(income_id)
        self.assertEqual((row["import_batch_id"], row["source_row"], row["import_key"], row["bank_category"],
                          row["created_at"], row["category_before_transfer_id"]),
                         (batch_id, 7, import_key, "Transfers", "2026-11-21T09:00:00Z", self.salary))
        self.assertEqual(row["change_count"], 1)  # intentional: an imported movement changed after the import
        self.assertNotEqual(row["updated_at"], "2026-11-21T09:00:00Z")  # refreshed by the link, like an edit
        self.assertEqual(row["updated_at"], self.row(expense_id)["updated_at"])
        self.assertEqual(self.db.execute("SELECT * FROM import_batches").fetchall(), batches)

    def test_a_valid_link_works_after_refusals(self) -> None:
        with_deduction = self.movement(self.checking, "expense", 3000, deduction_minor=500)
        income_id = self.movement(self.wallet, "income", 3000)
        self.assertLinkRefused("transfer.has_deduction", with_deduction, income_id)
        self.assertEqual(self.row(with_deduction)["deduction_minor"], 500)  # never removed by the link
        expense_id = self.movement(self.card, "expense", 3000)
        saved = self.link(expense_id, income_id)
        self.assertEqual((saved.out_id, saved.in_id), (expense_id, income_id))


class RefusedLink(LinkTestCase):
    def test_revision_must_be_a_whole_number_and_current(self) -> None:
        expense_id, income_id = self.pair()
        for value in (True, -1, 1.0, "3", None):
            with self.subTest(value=value):
                self.assertLinkRefused("data.invalid", expense_id, income_id, "expected_revision",
                                       expected_revision=value)
        self.assertLinkRefused("data.conflict", expense_id, income_id, expected_revision=self.revision - 1)

    def test_identifiers_must_be_well_formed_known_and_different(self) -> None:
        expense_id, income_id = self.pair()
        for value in ("", "ABC", expense_id.upper(), expense_id + "0", None, 7):
            with self.subTest(field="a_id", value=value):
                self.assertLinkRefused("data.invalid", value, income_id, "a_id")
            with self.subTest(field="b_id", value=value):
                self.assertLinkRefused("data.invalid", expense_id, value, "b_id")
        self.assertLinkRefused("data.invalid", secrets.token_hex(16), income_id, "a_id")
        self.assertLinkRefused("data.invalid", expense_id, secrets.token_hex(16), "b_id")
        self.assertLinkRefused("data.invalid", expense_id, expense_id, "b_id")

    def test_same_product_is_refused(self) -> None:
        expense_id = self.movement(self.checking, "expense", 3000)
        income_id = self.movement(self.checking, "income", 3000)
        self.assertLinkRefused("transfer.same_product", expense_id, income_id)

    def test_amounts_must_be_exactly_opposite(self) -> None:
        expense_id = self.movement(self.checking, "expense", 3000)
        cases = {
            "two expenses": self.movement(self.wallet, "expense", 3000),
            "different amounts": self.movement(self.wallet, "income", 2999),
            "one minor unit more": self.movement(self.wallet, "income", 3001),
        }
        for case, other_id in cases.items():
            with self.subTest(case=case):
                self.assertLinkRefused("transfer.incompatible", expense_id, other_id)
        income_a, income_b = self.movement(self.checking, "income", 50), self.movement(self.wallet, "income", 50)
        self.assertLinkRefused("transfer.incompatible", income_a, income_b)
        # Zero amounts cannot exist: the schema refuses amount_minor = 0 (CHECK), so there is nothing to link.

    def test_a_transfer_side_cannot_be_linked(self) -> None:
        created = self.transfer(amount_minor=3000)  # out on Checking -3000, in on Wallet +3000
        income_id = self.movement(self.card, "income", 3000)
        expense_id = self.movement(self.card, "expense", 3000)
        self.assertLinkRefused("transfer.incompatible", created.out_id, income_id, "a_id")
        self.assertLinkRefused("transfer.incompatible", expense_id, created.in_id, "b_id")
        self.assertLinkRefused("transfer.incompatible", created.out_id, created.in_id)

    def test_the_same_pair_cannot_be_linked_twice(self) -> None:
        expense_id, income_id = self.pair()
        self.link(expense_id, income_id)
        self.assertLinkRefused("transfer.incompatible", expense_id, income_id)
        self.assertLinkRefused("transfer.incompatible", income_id, expense_id)

    def test_a_movement_matched_to_a_plan_is_refused_and_the_match_stays(self) -> None:
        for matched_side in ("a_id", "b_id"):
            with self.subTest(matched=matched_side):
                expense_id, income_id = self.pair()
                self.match_to_a_plan(expense_id if matched_side == "a_id" else income_id)
                matches = self.db.execute("SELECT * FROM plan_matches ORDER BY 1").fetchall()
                self.assertLinkRefused("transfer.incompatible", expense_id, income_id, matched_side)
                self.assertEqual(self.db.execute("SELECT * FROM plan_matches ORDER BY 1").fetchall(), matches)

    def test_a_movement_with_a_deduction_is_refused_and_keeps_it(self) -> None:
        expense_id = self.movement(self.checking, "expense", 3000, deduction_minor=3000)  # whole amount: valid
        income_id = self.movement(self.wallet, "income", 3000)
        self.assertLinkRefused("transfer.has_deduction", expense_id, income_id, "a_id")
        self.assertLinkRefused("transfer.has_deduction", income_id, expense_id, "b_id")
        self.assertEqual(self.row(expense_id)["deduction_minor"], 3000)

    def test_combined_problems_keep_the_order_and_the_messages(self) -> None:
        # Each movement on its own first (a_id then b_id: transfer side, plan match,
        # deduction), then the pair (product, amounts). The exact messages are part of the contract kept.
        created = self.transfer(amount_minor=3000)  # out on Checking -3000, in on Wallet +3000
        deducted = self.movement(self.checking, "expense", 500, deduction_minor=100)
        matched = self.movement(self.checking, "income", 700)
        self.match_to_a_plan(matched)
        same_product_income = self.movement(self.checking, "income", 999)
        cases = [  # (a_id, b_id, code, exact message)
            (created.in_id, deducted, "transfer.incompatible",
             "The movement 'a_id' is already one side of a transfer; nothing was written."),
            (deducted, created.in_id, "transfer.has_deduction",
             "The movement 'a_id' has a tax deduction; remove it with a separate edit first. Nothing was written."),
            (matched, deducted, "transfer.incompatible", "The movement 'a_id' resolves a planned item; nothing was written."),
            (same_product_income, deducted, "transfer.has_deduction",
             "The movement 'b_id' has a tax deduction; remove it with a separate edit first. Nothing was written."),
            (same_product_income, self.expense_id, "transfer.same_product",
             "A transfer needs two different products; nothing was written."),  # same product AND other amounts
            (self.movement(self.wallet, "income", 1249), self.expense_id, "transfer.incompatible",
             "The two amounts are not exactly opposite; nothing was written."),
        ]
        for a_id, b_id, code, message in cases:
            with self.subTest(code=code, message=message):
                error = self.assertLinkRefused(code, a_id, b_id)
                self.assertEqual(str(error), message)

    def test_refusals_leave_the_reopened_file_unchanged(self) -> None:
        expense_id = self.movement(self.checking, "expense", 3000)
        other_id = self.movement(self.wallet, "income", 2000)
        revision = self.revision
        self.assertLinkRefused("transfer.incompatible", expense_id, other_id)
        self.assertStillOrdinaryAfterReopening(revision, expense_id, other_id)


class AtomicLink(LinkTestCase):
    def assertLinkWorksAfterReopening(self, revision: int, expense_id: str, income_id: str) -> None:
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_temp_master WHERE type = 'trigger'").fetchone())
        self.assertStillOrdinaryAfterReopening(revision, expense_id, income_id)
        saved = self.link(expense_id, income_id)
        self.assertEqual(saved.revision, revision + 1)

    def test_failure_between_the_two_updates_keeps_both_movements_ordinary(self) -> None:
        expense_id, income_id = self.pair()
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER fail_in_side BEFORE UPDATE ON main.transactions"
                        " WHEN NEW.transfer_leg = 'in' AND OLD.kind <> 'transfer'"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        error = self.assertLinkFailsAndLeavesNothing(expense_id, income_id, sqlcipher3.Error, "injected failure")
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.fail_in_side")
        self.assertLinkWorksAfterReopening(revision, expense_id, income_id)

    def test_deferred_foreign_key_failing_at_commit_keeps_both_movements(self) -> None:
        # The injected orphan is added after I1 and the revision step. COMMIT
        # must still raise the raw SQLCipher error and roll back both movements.
        expense_id, income_id = self.pair()
        revision = self.revision
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'drop_in_side')
        error = self.assertLinkFailsAndLeavesNothing(expense_id, income_id, sqlcipher3.IntegrityError,
                                                     "FOREIGN KEY constraint failed")
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.drop_in_side")
        self.assertLinkWorksAfterReopening(revision, expense_id, income_id)

    def test_failure_at_the_revision_step_keeps_both_movements(self) -> None:
        expense_id, income_id = self.pair()
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertLinkFailsAndLeavesNothing(expense_id, income_id, sqlcipher3.Error, "injected failure")
        self.db.execute("DROP TRIGGER temp.fail_revision")
        self.assertLinkWorksAfterReopening(revision, expense_id, income_id)

    def test_invariant_i1_stops_a_link_onto_one_product(self) -> None:
        # Probe: after the "in" UPDATE the trigger moves the "out" side onto the product of the "in" side, as if
        # the transfer.same_product check had been skipped. storage.write must refuse it with invariant I1.
        # (It changes the other row: a second UPDATE of the row being updated would collide with the schema's
        # change_count trigger, which is a property of the probe, not of link_transfer.)
        expense_id, income_id = self.pair()
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER same_product AFTER UPDATE ON main.transactions"
                        " WHEN NEW.transfer_leg = 'in' AND OLD.kind <> 'transfer' BEGIN UPDATE transactions"
                        " SET product_id = NEW.product_id WHERE transfer_id = NEW.transfer_id AND transfer_leg = 'out';"
                        " END")
        error = self.assertLinkFailsAndLeavesNothing(expense_id, income_id, StorageError, "Invariant I1 transactions")
        self.assertEqual(error.code, "data.invalid")
        self.db.execute("DROP TRIGGER temp.same_product")
        self.assertLinkWorksAfterReopening(revision, expense_id, income_id)

    def test_failed_rollback_closes_the_connection_and_the_file_keeps_nothing(self) -> None:
        # Same test double as for the creation: only ROLLBACK fails. The incompatible pair is refused inside the
        # transaction; storage.write must then close the connection instead of reusing it.
        expense_id = self.movement(self.checking, "expense", 3000)
        other_id = self.movement(self.wallet, "income", 2000)
        before = self.snapshot()
        broken = RollbackFails(self.db)
        with self.assertRaises(StorageError) as caught:
            ledger.link_transfer(broken, self.revision, a_id=expense_id, b_id=other_id)
        self.assertEqual(caught.exception.code, "transfer.incompatible")
        self.assertIn("ROLLBACK failed; the connection was closed.", caught.exception.__notes__)
        self.assertTrue(broken.rollback_attempted)
        with self.assertRaises(sqlcipher3.ProgrammingError):
            self.db.execute("SELECT 1")
        self.db = self.open()
        self.assertEqual(self.snapshot(), before)


class UnlinkTestCase(LinkTestCase):
    """Helpers to unlink a transfer (`ledger.unlink_transfer`)."""

    UNLINK_COLUMNS = ("kind", "category_id", "category_before_transfer_id", "transfer_id", "transfer_leg",
                      "transfer_peer_leg", "transfer_peer_amount_minor", "change_count", "updated_at")

    def unlink(self, transfer_id: str, **changes) -> int:
        expected = changes.pop("expected_revision", self.revision)
        return ledger.unlink_transfer(self.db, expected, transfer_id=transfer_id, **changes)

    def linked_pair(self) -> tuple[str, str, ledger.SavedTransfer]:
        """Expense on Checking (Food) and income on Wallet (Salary), with different dates and texts, linked."""
        expense_id = self.movement(self.checking, "expense", 3000, date="2026-11-20", description="ATM withdrawal",
                                   note="  first line\n", category_id=self.food)
        income_id = self.movement(self.wallet, "income", 3000, date="2026-11-22", description="Cash in",
                                  category_id=self.salary)
        return expense_id, income_id, self.link(expense_id, income_id)

    def assertUnlinkRefused(self, code: str, transfer_id: object, field: str | None = None,
                            **changes) -> StorageError:
        """The unlink must fail with `code` (naming `field`), change nothing and leave no transaction open."""
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            self.unlink(transfer_id, **changes)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused unlink changed data")
        self.assertFalse(self.db.in_transaction, "a refused unlink left a transaction open")
        return caught.exception

    def assertUnlinkFailsAndLeavesNothing(self, transfer_id: str, error_type: type[BaseException],
                                          message: str) -> BaseException:
        before = self.snapshot()
        with self.assertRaisesRegex(error_type, message) as caught:
            self.unlink(transfer_id)
        self.assertEqual(self.snapshot(), before, "a failed unlink left data behind")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def assertStillLinkedAfterReopening(self, revision: int, transfer_id: str) -> None:
        self.reopen()
        self.assertEqual(self.revision, revision)
        legs = self.db.execute("SELECT transfer_leg, kind FROM transactions WHERE transfer_id = ? ORDER BY 1",
                               (transfer_id,)).fetchall()
        self.assertEqual(legs, [("in", "transfer"), ("out", "transfer")])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


class UnlinkTransfer(UnlinkTestCase):
    def assertOrdinaryNow(self, movement_id: str, old: dict, kind: str, category_id: str | None) -> dict:
        """The row is an ordinary movement with `kind` and `category_id`; every other column is as in `old`."""
        new = self.row(movement_id)
        self.assertEqual({k: v for k, v in new.items() if k not in self.UNLINK_COLUMNS},
                         {k: v for k, v in old.items() if k not in self.UNLINK_COLUMNS})
        self.assertEqual((new["kind"], new["category_id"], new["category_before_transfer_id"], new["transfer_id"],
                          new["transfer_leg"], new["transfer_peer_leg"], new["transfer_peer_amount_minor"]),
                         (kind, category_id, None, None, None, None, None))
        self.assertEqual(new["change_count"], old["change_count"] + 1)  # one UPDATE per side, by the trigger
        self.assertRegex(new["updated_at"], TIMESTAMP_PATTERN)
        return new

    def test_a_created_transfer_becomes_an_expense_and_an_income_to_classify(self) -> None:
        saved = self.transfer(amount_minor=2500, description="To the wallet", note="cash")
        before = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        rows_before = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
        balances = (self.balance(self.checking), self.balance(self.wallet))
        revision = self.revision

        self.assertEqual(self.unlink(saved.transfer_id), revision + 1)
        self.reopen()  # reads come from the encrypted file; open_profile checks schema v1 and invariants I1-I4
        self.assertEqual(self.revision, revision + 1)
        out_row = self.assertOrdinaryNow(saved.out_id, rows_before[saved.out_id], "expense", None)
        in_row = self.assertOrdinaryNow(saved.in_id, rows_before[saved.in_id], "income", None)
        self.assertEqual((out_row["amount_minor"], in_row["amount_minor"]), (-2500, 2500))
        self.assertEqual(out_row["updated_at"], in_row["updated_at"], "one timestamp for the whole operation")
        after = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        for table in TABLES:
            if table not in ("meta", "transactions"):
                self.assertEqual(after[table], before[table], table)
        self.assertEqual(len(after["transactions"]), len(before["transactions"]))  # nothing created or deleted
        self.assertEqual((self.balance(self.checking), self.balance(self.wallet)), balances)
        self.assertEqual(self.db.execute("SELECT count(*) FROM transactions WHERE transfer_id = ?",
                                         (saved.transfer_id,)).fetchone()[0], 0)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_a_linked_pair_gets_back_the_category_of_each_row(self) -> None:
        expense_id = self.movement(self.checking, "expense", 3000, date="2026-11-20", description="ATM withdrawal",
                                   note="  first line\n", category_id=self.food)
        income_id = self.movement(self.wallet, "income", 3000, date="2026-11-22", description="Cash in",
                                  category_id=self.salary)
        ordinary = {movement_id: self.row(movement_id) for movement_id in (expense_id, income_id)}
        saved = self.link(income_id, expense_id)  # argument order does not matter for the link either
        linked = {movement_id: self.row(movement_id) for movement_id in (expense_id, income_id)}
        self.unlink(saved.transfer_id)
        self.reopen()
        self.assertOrdinaryNow(expense_id, linked[expense_id], "expense", self.food)
        self.assertOrdinaryNow(income_id, linked[income_id], "income", self.salary)
        for movement_id, old in ordinary.items():  # back to the ordinary row, except the counter and updated_at
            new = self.row(movement_id)
            self.assertEqual({k: v for k, v in new.items() if k not in ("change_count", "updated_at")},
                             {k: v for k, v in old.items() if k not in ("change_count", "updated_at")})
            self.assertEqual(new["change_count"], old["change_count"] + 2)  # link + unlink

    def test_movements_linked_without_category_stay_to_classify(self) -> None:
        expense_id, income_id = self.pair()
        saved = self.link(expense_id, income_id)
        self.unlink(saved.transfer_id)
        self.assertEqual((self.row(expense_id)["category_id"], self.row(income_id)["category_id"]), (None, None))

    def test_a_category_deleted_after_linking_leaves_only_that_side_to_classify(self) -> None:
        expense_id, income_id, saved = self.linked_pair()
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food")])
        # The schema's ON DELETE SET NULL already cleared the memory of the deleted category.
        self.assertIsNone(self.row(income_id)["category_before_transfer_id"])
        self.assertEqual(self.row(expense_id)["category_before_transfer_id"], self.food)
        before = {movement_id: self.row(movement_id) for movement_id in (expense_id, income_id)}
        self.unlink(saved.transfer_id)
        self.reopen()
        self.assertOrdinaryNow(expense_id, before[expense_id], "expense", self.food)
        self.assertOrdinaryNow(income_id, before[income_id], "income", None)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_import_origin_is_kept_and_updated_at_is_refreshed(self) -> None:
        # A linked pair written by test-only SQL with fixed historical timestamps, so the refresh of updated_at can
        # be checked without depending on the clock's resolution. The "in" side comes from an import batch.
        batch_id, transfer_id, out_id, in_id = (secrets.token_hex(16) for _ in range(4))
        import_key, old_time = "ab" * 32, "2026-11-21T09:00:00Z"
        columns = ("INSERT INTO transactions (id, product_id, date, kind, amount_minor, category_before_transfer_id,"
                   " transfer_id, transfer_leg, transfer_peer_leg, transfer_peer_amount_minor, description, note,"
                   " bank_category, import_batch_id, source_row, import_key, created_at, updated_at)"
                   " VALUES (?, ?, ?, 'transfer', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
        self.fixture([
            ("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name, created_count)"
             " VALUES (?, ?, 'statement.csv', ?, NULL, 1)", (batch_id, old_time, "cd" * 32)),
            (columns, (out_id, self.checking, "2026-11-20", -4500, self.food, transfer_id, "out", "in", 4500,
                       "Sent to wallet", "", None, None, None, None, old_time, old_time)),
            (columns, (in_id, self.wallet, "2026-11-21", 4500, self.salary, transfer_id, "in", "out", -4500,
                       "Bank transfer received", "ref 7", "Transfers", batch_id, 7, import_key, old_time, old_time)),
        ])
        before = {movement_id: self.row(movement_id) for movement_id in (out_id, in_id)}
        batches = self.db.execute("SELECT * FROM import_batches").fetchall()
        self.unlink(transfer_id)
        self.reopen()
        self.assertOrdinaryNow(out_id, before[out_id], "expense", self.food)
        in_row = self.assertOrdinaryNow(in_id, before[in_id], "income", self.salary)
        self.assertEqual((in_row["import_batch_id"], in_row["source_row"], in_row["import_key"],
                          in_row["bank_category"], in_row["created_at"], in_row["change_count"]),
                         (batch_id, 7, import_key, "Transfers", old_time, 1))
        self.assertNotEqual(in_row["updated_at"], old_time)  # refreshed, like every edit in ledger.py
        self.assertEqual(in_row["updated_at"], self.row(out_id)["updated_at"])
        self.assertEqual(self.db.execute("SELECT * FROM import_batches").fetchall(), batches)

    def test_the_two_movements_can_be_linked_again_with_a_new_transfer_id(self) -> None:
        expense_id, income_id, first = self.linked_pair()
        self.unlink(first.transfer_id)
        counters = {movement_id: self.row(movement_id)["change_count"] for movement_id in (expense_id, income_id)}
        revision = self.revision
        second = self.link(expense_id, income_id)
        self.assertNotEqual(second.transfer_id, first.transfer_id)
        self.assertEqual((second.out_id, second.in_id, second.revision), (expense_id, income_id, revision + 1))
        self.assertEqual((self.row(expense_id)["category_before_transfer_id"],
                          self.row(income_id)["category_before_transfer_id"]), (self.food, self.salary))
        for movement_id, count in counters.items():
            self.assertEqual(self.row(movement_id)["change_count"], count + 1)


class RefusedUnlink(UnlinkTestCase):
    def test_revision_must_be_a_whole_number_and_current(self) -> None:
        saved = self.transfer()
        for value in (True, -1, 1.0, "3", None):
            with self.subTest(value=value):
                self.assertUnlinkRefused("data.invalid", saved.transfer_id, "expected_revision",
                                         expected_revision=value)
        self.assertUnlinkRefused("data.conflict", saved.transfer_id, expected_revision=self.revision - 1)

    def test_transfer_id_must_be_well_formed_and_known(self) -> None:
        saved = self.transfer()
        for value in ("", "ABC", saved.transfer_id.upper(), saved.transfer_id + "0", saved.transfer_id[:31], None,
                      7, ["x"]):
            with self.subTest(value=value):
                self.assertUnlinkRefused("data.invalid", value, "transfer_id")
        self.assertUnlinkRefused("data.invalid", secrets.token_hex(16), "transfer_id")
        self.assertUnlinkRefused("data.invalid", saved.out_id, "transfer_id")  # a movement id is not a transfer id
        self.assertUnlinkRefused("data.invalid", self.expense_id, "transfer_id")

    def test_a_second_unlink_of_the_same_transfer_is_refused(self) -> None:
        saved = self.transfer()
        self.unlink(saved.transfer_id)
        self.assertUnlinkRefused("data.invalid", saved.transfer_id, "transfer_id")

    def test_a_transfer_with_one_side_missing_is_reported_as_damage_and_not_touched(self) -> None:
        # A valid database cannot hold half a transfer (deferred foreign key, checked at every COMMIT). To build one,
        # the test connection alone switches foreign keys off for one DELETE and back on; schema and product code
        # are unchanged. unlink_transfer must not turn the remaining side into an ordinary movement: it reports
        # profile.damaged, the code that opening the profile also gives for broken references.
        saved = self.transfer()
        self.db.execute("PRAGMA foreign_keys = OFF")
        self.db.execute("DELETE FROM transactions WHERE id = ?", (saved.in_id,))
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertUnlinkRefused("profile.damaged", saved.transfer_id)
        self.assertEqual(self.row(saved.out_id)["kind"], "transfer")
        self.db.close()
        with self.assertRaises(StorageError) as caught:
            profiles.open_profile(self.lock, self.profile.id, self.password)
        self.assertEqual(caught.exception.code, "profile.damaged")

    def test_a_complete_but_inconsistent_pair_is_reported_as_damage_and_not_unlinked(self) -> None:
        # Both sides exist but the pair is broken: amounts -25000 / +24000, or both sides on one product. A valid
        # database cannot hold this (deferred foreign key and invariant I1 at every COMMIT); the test connection alone
        # switches foreign keys off for one UPDATE and back on. Unlinking must refuse it: turning both sides into
        # ordinary movements would silently erase the evidence of the damage.
        cases = {
            "amounts not opposite": ("UPDATE transactions SET amount_minor = 24000, transfer_peer_amount_minor = -24000"
                                     " WHERE id = ?", lambda saved: (saved.in_id,)),
            "one product": ("UPDATE transactions SET product_id = ? WHERE id = ?",
                            lambda saved: (self.checking, saved.in_id)),
        }
        # Create all valid controls before introducing damage: native writes now
        # refuse an already inconsistent database at the stronger I1 boundary.
        pairs = {case: self.transfer(amount_minor=25000) for case in cases}
        for case, (sql, parameters) in cases.items():
            with self.subTest(case=case):
                saved = pairs[case]
                self.db.execute("PRAGMA foreign_keys = OFF")
                self.db.execute(sql, parameters(saved))  # each row still passes its own CHECKs
                self.db.execute("PRAGMA foreign_keys = ON")
                self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                rows = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
                self.assertUnlinkRefused("profile.damaged", saved.transfer_id)  # snapshot of every table unchanged
                for side, old in rows.items():
                    self.assertEqual(self.row(side), old)  # still a transfer side: kind, amounts, counters, times
                    self.assertEqual(self.row(side)["kind"], "transfer")


class AtomicUnlink(UnlinkTestCase):
    def assertUnlinkWorksAfterReopening(self, revision: int, transfer_id: str) -> None:
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_temp_master WHERE type = 'trigger'").fetchone())
        self.assertStillLinkedAfterReopening(revision, transfer_id)
        self.assertEqual(self.unlink(transfer_id), revision + 1)

    def test_failure_between_the_two_updates_keeps_both_sides_linked(self) -> None:
        expense_id, income_id, saved = self.linked_pair()
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER fail_in_side BEFORE UPDATE ON main.transactions"
                        " WHEN OLD.transfer_leg = 'in' AND NEW.transfer_leg IS NULL"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        error = self.assertUnlinkFailsAndLeavesNothing(saved.transfer_id, sqlcipher3.Error, "injected failure")
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.fail_in_side")
        self.assertUnlinkWorksAfterReopening(revision, saved.transfer_id)
        self.assertEqual((self.row(expense_id)["category_id"], self.row(income_id)["category_id"]),
                         (self.food, self.salary))

    def test_deferred_foreign_key_failing_at_commit_keeps_both_sides_linked(self) -> None:
        # The orphan is injected after unlinking and I1. A failed native COMMIT
        # must restore both original sides and the revision.
        _, _, saved = self.linked_pair()
        revision = self.revision
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'orphan_side')
        error = self.assertUnlinkFailsAndLeavesNothing(saved.transfer_id, sqlcipher3.IntegrityError,
                                                       "FOREIGN KEY constraint failed")
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.orphan_side")
        self.assertUnlinkWorksAfterReopening(revision, saved.transfer_id)

    def test_failure_at_the_revision_step_keeps_both_sides_linked(self) -> None:
        _, _, saved = self.linked_pair()
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertUnlinkFailsAndLeavesNothing(saved.transfer_id, sqlcipher3.Error, "injected failure")
        self.db.execute("DROP TRIGGER temp.fail_revision")
        self.assertUnlinkWorksAfterReopening(revision, saved.transfer_id)

    def test_failed_rollback_closes_the_connection_and_the_file_keeps_nothing(self) -> None:
        # Same test double as for create and link: only ROLLBACK fails. The unknown transfer id is refused inside
        # the transaction; storage.write must then close the connection instead of reusing it.
        saved = self.transfer()
        before = self.snapshot()
        broken = RollbackFails(self.db)
        with self.assertRaises(StorageError) as caught:
            ledger.unlink_transfer(broken, self.revision, transfer_id=secrets.token_hex(16))
        self.assertEqual(caught.exception.code, "data.invalid")
        self.assertIn("ROLLBACK failed; the connection was closed.", caught.exception.__notes__)
        self.assertTrue(broken.rollback_attempted)
        with self.assertRaises(sqlcipher3.ProgrammingError):
            self.db.execute("SELECT 1")
        self.db = self.open()
        self.assertEqual(self.snapshot(), before)
        revision = self.revision
        self.assertEqual(self.unlink(saved.transfer_id), revision + 1)  # a healthy connection works normally


class UpdateTestCase(UnlinkTestCase):
    """Helpers to change an existing transfer without changing its structure (`ledger.update_transfer`)."""

    TEXT_FIELDS = ("out_date", "out_description", "out_note", "in_date", "in_description", "in_note")

    def update(self, transfer_id: str, **changes) -> int:
        expected = changes.pop("expected_revision", self.revision)
        return ledger.update_transfer(self.db, expected, transfer_id=transfer_id, **changes)

    def assertUpdateRefused(self, code: str, transfer_id: object, field: str | None = None,
                            **changes) -> StorageError:
        """The update must fail with `code` (naming `field`), change nothing and leave no transaction open."""
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            self.update(transfer_id, **changes)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused update changed data")
        self.assertFalse(self.db.in_transaction, "a refused update left a transaction open")
        return caught.exception

    def assertUpdateFailsAndLeavesNothing(self, transfer_id: str, error_type: type[BaseException], message: str,
                                          **changes) -> BaseException:
        before = self.snapshot()
        with self.assertRaisesRegex(error_type, message) as caught:
            self.update(transfer_id, **changes)
        self.assertEqual(self.snapshot(), before, "a failed update left data behind")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def historical_pair(self) -> tuple[str, str, str, str]:
        """A linked pair written by test-only SQL with fixed old timestamps (so a refreshed `updated_at` is visible
        without depending on the clock); the "in" side comes from an import batch. Returns ids and batch id."""
        batch_id, transfer_id, out_id, in_id = (secrets.token_hex(16) for _ in range(4))
        columns = ("INSERT INTO transactions (id, product_id, date, kind, amount_minor, category_before_transfer_id,"
                   " transfer_id, transfer_leg, transfer_peer_leg, transfer_peer_amount_minor, description, note,"
                   " bank_category, import_batch_id, source_row, import_key, created_at, updated_at)"
                   " VALUES (?, ?, ?, 'transfer', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
        self.fixture([
            ("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name, created_count)"
             " VALUES (?, ?, 'statement.csv', ?, NULL, 1)", (batch_id, self.OLD_TIME, "cd" * 32)),
            (columns, (out_id, self.checking, "2026-11-20", -4500, self.food, transfer_id, "out", "in", 4500,
                       "Sent to wallet", "", None, None, None, None, self.OLD_TIME, self.OLD_TIME)),
            (columns, (in_id, self.wallet, "2026-11-21", 4500, self.salary, transfer_id, "in", "out", -4500,
                       "Bank transfer received", "ref 7", "Transfers", batch_id, 7, "ab" * 32, self.OLD_TIME,
                       self.OLD_TIME)),
        ])
        return transfer_id, out_id, in_id, batch_id

    OLD_TIME = "2026-11-21T09:00:00Z"

    def assertPairUnchangedAfterReopening(self, revision: int, transfer_id: str, rows: dict) -> None:
        self.reopen()
        self.assertEqual(self.revision, revision)
        for movement_id, old in rows.items():
            self.assertEqual(self.row(movement_id), old)
        self.assertEqual(self.db.execute("SELECT count(*) FROM transactions WHERE transfer_id = ?",
                                         (transfer_id,)).fetchone()[0], 2)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


class CombinedTransferUpdate(UpdateTestCase):
    """One native transaction for details and an optional move of one side."""

    def test_imported_pair_preserves_identity_with_one_update_per_side(self):
        transfer_id, out_id, in_id, _ = self.historical_pair()
        before = {key: self.row(key) for key in (out_id, in_id)}
        revision = self.revision
        self.update(transfer_id, leg="in", new_product_id=self.card, amount_minor=6000,
                    out_note="Sent", in_note="Received", in_date="2026-11-22")
        self.assertEqual(self.revision, revision + 1)
        for key, amount in ((out_id, -6000), (in_id, 6000)):
            row = self.row(key)
            self.assertEqual(row["amount_minor"], amount)
            self.assertEqual(row["transfer_peer_amount_minor"], -amount)
            self.assertEqual(row["change_count"], before[key]["change_count"] + 1)
            for field in ("id", "transfer_id", "transfer_leg", "created_at", "import_batch_id",
                          "source_row", "import_key", "bank_category", "category_before_transfer_id"):
                self.assertEqual(row[field], before[key][field])
        self.assertEqual(self.row(in_id)["product_id"], self.card)
        self.assertEqual(self.balance(self.card), 6000)
        self.assertEqual(self.balance(self.wallet), 0)
        self.assertEqual(storage._find_invariant_violation(self.db), None)
        rows = {key: self.row(key) for key in (out_id, in_id)}
        self.assertPairUnchangedAfterReopening(revision + 1, transfer_id, rows)

    def test_out_move_and_note_leave_other_side_untouched(self):
        pair = self.transfer()
        other = self.row(pair.in_id)
        self.update(pair.transfer_id, leg="out", new_product_id=self.card, out_note="Moved")
        self.assertEqual(self.row(pair.in_id), other)
        self.assertEqual(self.row(pair.out_id)["product_id"], self.card)

    def test_invalid_combination_preserves_all_tables(self):
        pair = self.transfer()
        for code, changes in (
            ("transfer.same_product", dict(leg="out", new_product_id=self.wallet)),
            ("data.invalid", dict(leg="out", new_product_id="f" * 32)),
            ("data.invalid", dict(leg="bad", new_product_id=self.card)),
            ("data.invalid", dict(leg="out")),
            ("data.invalid", dict(leg="out", new_product_id=self.card, in_date="invalid")),
            ("data.conflict", dict(leg="out", new_product_id=self.card, expected_revision=self.revision-1)),
        ):
            with self.subTest(code=code, changes=changes):
                self.assertUpdateRefused(code, pair.transfer_id, out_note="Not saved", **changes)

    def test_failure_after_first_update_rolls_back_move_and_amount(self):
        pair = self.transfer()
        self.db.execute("CREATE TEMP TRIGGER fail_combination BEFORE UPDATE ON main.transactions "
                        "WHEN OLD.transfer_leg='in' BEGIN SELECT RAISE(ABORT,'combined failure'); END")
        self.assertUpdateFailsAndLeavesNothing(pair.transfer_id, sqlcipher3.IntegrityError,
                                              "combined failure", leg="out", new_product_id=self.card,
                                              amount_minor=7000)

    def test_match_blocks_only_an_actual_move_of_its_side(self):
        from pecunia import plans
        pair = self.transfer()
        planned = plans.save_plan(self.db, self.revision, product_id=self.wallet, kind="income",
                                  amount_minor=2500, date="2026-11-24", description="Expected")
        plans.match_plan(self.db, self.revision, planned_id=planned.id,
                         transaction_id=pair.in_id, accept_differences=False)
        matches = self.db.execute("SELECT * FROM plan_matches").fetchall()
        self.assertUpdateRefused("movement.plan_match_conflict", pair.transfer_id,
                                 leg="in", new_product_id=self.card, out_note="Not saved")
        self.update(pair.transfer_id, leg="in", new_product_id=self.wallet, in_note="Same product")
        self.update(pair.transfer_id, leg="out", new_product_id=self.card, out_note="Other side")
        self.assertEqual(self.db.execute("SELECT * FROM plan_matches").fetchall(), matches)


class UpdateTransfer(UpdateTestCase):
    def assertChanged(self, movement_id: str, old: dict, **expected) -> dict:
        """Only `expected` columns, `updated_at` and `change_count` (+1) differ from `old` on this row."""
        new = self.row(movement_id)
        ignored = set(expected) | {"updated_at", "change_count"}
        self.assertEqual({k: v for k, v in new.items() if k not in ignored},
                         {k: v for k, v in old.items() if k not in ignored})
        self.assertEqual({k: new[k] for k in expected}, expected)
        self.assertEqual(new["change_count"], old["change_count"] + 1)  # one UPDATE of this row, by the trigger
        self.assertRegex(new["updated_at"], TIMESTAMP_PATTERN)
        return new

    def test_one_field_of_one_side_changes_only_that_row(self) -> None:
        cases = {"out_date": ("date", "2026-11-30"), "out_description": ("description", "New text"),
                 "out_note": ("note", "changed"), "in_date": ("date", "2026-12-01"),
                 "in_description": ("description", "Other text"), "in_note": ("note", "")}
        for field, (column, value) in cases.items():
            with self.subTest(field=field):
                saved = self.transfer(note="cash")
                touched, untouched = ((saved.out_id, saved.in_id) if field.startswith("out_")
                                      else (saved.in_id, saved.out_id))
                old = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
                revision = self.revision
                self.assertEqual(self.update(saved.transfer_id, **{field: value}), revision + 1)
                self.assertChanged(touched, old[touched], **{column: value})
                self.assertEqual(self.row(untouched), old[untouched], "the other side was written")

    def test_both_sides_change_independently_in_one_update(self) -> None:
        saved = self.transfer(description="To the wallet", note="cash")
        old = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
        revision = self.revision
        self.update(saved.transfer_id, out_date="2026-11-25", out_description="Withdrawal", out_note="  a\n\nb  ",
                    in_date="2026-11-27", in_description="Cash", in_note="")
        self.reopen()
        self.assertEqual(self.revision, revision + 1)
        out_row = self.assertChanged(saved.out_id, old[saved.out_id], date="2026-11-25", description="Withdrawal",
                                     note="  a\n\nb  ")
        in_row = self.assertChanged(saved.in_id, old[saved.in_id], date="2026-11-27", description="Cash", note="")
        self.assertEqual(out_row["updated_at"], in_row["updated_at"], "one timestamp for the whole operation")
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_texts_are_normalized_like_movements_and_emoji_are_accepted(self) -> None:
        saved = self.transfer()
        decomposed = "Cafe" + chr(0x301)
        emoji = "Pizza " + chr(0x1F355)
        self.update(saved.transfer_id, out_description="  " + decomposed + "  bar  ", in_description=emoji,
                    in_note="  " + decomposed + "\n\n  " + emoji + " \n")
        self.assertEqual(self.row(saved.out_id)["description"], unicodedata.normalize("NFC", decomposed) + "  bar")
        self.assertEqual(self.row(saved.in_id)["description"], emoji)
        self.assertEqual(self.row(saved.in_id)["note"],
                         unicodedata.normalize("NFC", "  " + decomposed + "\n\n  " + emoji + " \n"))

    def test_the_amount_changes_for_the_pair_and_keeps_signs_and_peers(self) -> None:
        saved = self.transfer(amount_minor=2500, description="To the wallet", note="cash")
        old = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
        balances = (self.balance(self.checking), self.balance(self.wallet), self.balance(self.card))
        revision = self.revision
        self.assertEqual(self.update(saved.transfer_id, amount_minor=4000), revision + 1)
        self.reopen()
        self.assertChanged(saved.out_id, old[saved.out_id], amount_minor=-4000, transfer_peer_amount_minor=4000)
        self.assertChanged(saved.in_id, old[saved.in_id], amount_minor=4000, transfer_peer_amount_minor=-4000)
        self.assertEqual((self.balance(self.checking), self.balance(self.wallet), self.balance(self.card)),
                         (balances[0] - 1500, balances[1] + 1500, balances[2]))
        self.assertEqual(self.db.execute("SELECT sum(amount_minor) FROM transactions WHERE transfer_id = ?",
                                         (saved.transfer_id,)).fetchone()[0], 0)
        for amount in (1, 10**13):
            self.update(saved.transfer_id, amount_minor=amount)
            self.assertEqual((self.row(saved.out_id)["amount_minor"], self.row(saved.in_id)["amount_minor"]),
                             (-amount, amount))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_amount_and_texts_in_one_update_write_each_row_once(self) -> None:
        saved = self.transfer(amount_minor=2500)
        old = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
        self.update(saved.transfer_id, amount_minor=700, out_description="Smaller", in_date="2026-11-28")
        self.assertChanged(saved.out_id, old[saved.out_id], amount_minor=-700, transfer_peer_amount_minor=700,
                           description="Smaller")
        self.assertChanged(saved.in_id, old[saved.in_id], amount_minor=700, transfer_peer_amount_minor=-700,
                           date="2026-11-28")

    def test_a_value_equal_to_the_stored_one_is_still_an_update(self) -> None:
        saved = self.transfer(note="cash")
        old = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
        revision = self.revision
        self.assertEqual(self.update(saved.transfer_id, out_note="cash"), revision + 1)
        self.assertChanged(saved.out_id, old[saved.out_id])  # same values, one more UPDATE
        self.assertEqual(self.row(saved.in_id), old[saved.in_id])

    def test_import_origin_and_category_memories_are_kept(self) -> None:
        transfer_id, out_id, in_id, batch_id = self.historical_pair()
        # The Salary category is deleted: ON DELETE SET NULL empties the memory of the "in" side.
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food")])
        batches = self.db.execute("SELECT * FROM import_batches").fetchall()
        old = {side: self.row(side) for side in (out_id, in_id)}
        self.assertIsNone(old[in_id]["category_before_transfer_id"])

        self.update(transfer_id, out_note="checked")  # one side only: the other keeps its old updated_at
        out_row = self.assertChanged(out_id, old[out_id], note="checked")
        self.assertNotEqual(out_row["updated_at"], self.OLD_TIME)
        self.assertEqual(self.row(in_id), old[in_id])

        old = {side: self.row(side) for side in (out_id, in_id)}
        self.update(transfer_id, amount_minor=5000, in_description="Received")
        self.reopen()
        self.assertChanged(out_id, old[out_id], amount_minor=-5000, transfer_peer_amount_minor=5000)
        in_row = self.assertChanged(in_id, old[in_id], amount_minor=5000, transfer_peer_amount_minor=-5000,
                                    description="Received")
        self.assertEqual((in_row["import_batch_id"], in_row["source_row"], in_row["import_key"],
                          in_row["bank_category"], in_row["created_at"], in_row["category_before_transfer_id"]),
                         (batch_id, 7, "ab" * 32, "Transfers", self.OLD_TIME, None))
        self.assertNotEqual(in_row["updated_at"], self.OLD_TIME)
        self.assertEqual(self.row(out_id)["category_before_transfer_id"], self.food)
        self.assertEqual(self.db.execute("SELECT * FROM import_batches").fetchall(), batches)

    def test_a_side_matched_to_a_plan_keeps_its_match(self) -> None:
        saved = self.transfer(amount_minor=2500)
        self.match_to_a_plan(saved.out_id)  # test-only SQL: planned expense on the same product, same sign
        matches = self.db.execute("SELECT * FROM plan_matches").fetchall()
        self.update(saved.transfer_id, amount_minor=2600, out_date="2026-11-26")
        self.reopen()  # opening checks invariant I2 (a match keeps the sign of its planned item)
        self.assertEqual(self.db.execute("SELECT * FROM plan_matches").fetchall(), matches)
        self.assertEqual(self.row(saved.out_id)["amount_minor"], -2600)

    def test_existing_operations_still_work_after_an_update(self) -> None:
        saved = self.transfer(amount_minor=2500)
        self.update(saved.transfer_id, amount_minor=900, in_description="Coins")
        with self.assertRaises(StorageError) as caught:
            ledger.save_movement(self.db, self.revision, movement_id=saved.in_id, product_id=self.wallet,
                                 kind="income", amount_minor=900, date="2026-11-24", description="Edit")
        self.assertEqual(caught.exception.code, "data.invalid")
        self.unlink(saved.transfer_id)
        self.assertEqual((self.row(saved.out_id)["kind"], self.row(saved.out_id)["amount_minor"]), ("expense", -900))
        self.assertEqual((self.row(saved.in_id)["kind"], self.row(saved.in_id)["description"]), ("income", "Coins"))


class RefusedUpdate(UpdateTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.transfer(amount_minor=2500, note="cash")

    def test_revision_must_be_a_whole_number_and_current(self) -> None:
        for value in (True, -1, 1.0, "3", None):
            with self.subTest(value=value):
                self.assertUpdateRefused("data.invalid", self.saved.transfer_id, "expected_revision",
                                         expected_revision=value, out_note="x")
        self.assertUpdateRefused("data.conflict", self.saved.transfer_id, expected_revision=self.revision - 1,
                                 out_note="x")

    def test_transfer_id_must_be_well_formed_and_known(self) -> None:
        for value in ("", "ABC", self.saved.transfer_id.upper(), self.saved.transfer_id + "0", None, 7):
            with self.subTest(value=value):
                self.assertUpdateRefused("data.invalid", value, "transfer_id", out_note="x")
        for value in (secrets.token_hex(16), self.saved.out_id, self.expense_id):
            with self.subTest(value=value):
                self.assertUpdateRefused("data.invalid", value, "transfer_id", out_note="x")
        self.unlink(self.saved.transfer_id)
        self.assertUpdateRefused("data.invalid", self.saved.transfer_id, "transfer_id", out_note="x")

    def test_a_request_without_changes_is_refused(self) -> None:
        self.assertUpdateRefused("data.invalid", self.saved.transfer_id, "transfer")

    def test_fields_outside_the_contract_cannot_be_given(self) -> None:
        before = self.snapshot()
        for field, value in (("product_id", self.card), ("from_product_id", self.card), ("kind", "expense"),
                             ("category_id", self.food), ("transfer_leg", "in"), ("new_transfer_id", "0" * 32),
                             ("out_amount_minor", 10)):
            with self.subTest(field=field), self.assertRaises(TypeError):
                self.update(self.saved.transfer_id, **{field: value})
        self.assertEqual(self.snapshot(), before)

    def test_text_and_date_fields_must_have_the_right_type(self) -> None:
        for field in self.TEXT_FIELDS:
            for value in (None, 5, True, b"text", ["x"]):
                with self.subTest(field=field, value=value):
                    self.assertUpdateRefused("data.invalid", self.saved.transfer_id, field, **{field: value})

    def test_texts_and_dates_outside_the_rules_are_refused(self) -> None:
        for side in ("out", "in"):
            for value in ("", "   ", "x" * 501):
                with self.subTest(field=f"{side}_description", value=value[:5]):
                    self.assertUpdateRefused("data.invalid", self.saved.transfer_id, f"{side}_description",
                                             **{f"{side}_description": value})
            with self.subTest(field=f"{side}_note"):
                self.assertUpdateRefused("data.invalid", self.saved.transfer_id, f"{side}_note",
                                         **{f"{side}_note": "x" * 2001})
            for value in ("2026-02-30", "2026-13-01", "20261124", "2026-11-24T10:00:00", " 2026-11-24",
                          "1899-12-31", "2200-01-01"):
                with self.subTest(field=f"{side}_date", value=value):
                    self.assertUpdateRefused("data.invalid", self.saved.transfer_id, f"{side}_date",
                                             **{f"{side}_date": value})
        # 500 and 2000 characters count after NFC: two code points before, one after, so these are accepted.
        self.update(self.saved.transfer_id, out_description=("e" + chr(0x301)) * 500,
                    in_note=("e" + chr(0x301)) * 2000)

    def test_lone_surrogates_are_refused_by_the_right_field(self) -> None:
        for side in ("out", "in"):
            for bad in (chr(0xD800), "x" + chr(0xDFFF), chr(0xD83D) + chr(0xDE00)):
                for kind in ("description", "note"):
                    field = f"{side}_{kind}"
                    with self.subTest(field=field, text=ascii(bad)):
                        self.assertUpdateRefused("data.invalid", self.saved.transfer_id, field, **{field: bad})

    def test_amount_must_be_an_exact_whole_number_from_1_to_10_13(self) -> None:
        for value in (0, -1, -2500, True, False, 1.0, Decimal("1"), "2500", None, 10**13 + 1):
            with self.subTest(value=value):
                self.assertUpdateRefused("data.invalid", self.saved.transfer_id, "amount_minor", amount_minor=value)

    def test_a_damaged_pair_is_reported_and_never_repaired(self) -> None:
        # Damaged pairs cannot exist in a valid database; the test connection alone switches foreign keys off for
        # one statement to build them, then back on. Schema and product code are unchanged.
        mismatch = self.transfer(amount_minor=3000)
        self.db.execute("PRAGMA foreign_keys = OFF")
        self.db.execute("UPDATE transactions SET amount_minor = 2900, transfer_peer_amount_minor = -2900"
                        " WHERE id = ?", (mismatch.in_id,))  # each row passes its CHECKs; the pair does not
        self.db.execute("DELETE FROM transactions WHERE id = ?", (self.saved.in_id,))  # half a transfer
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        for transfer_id in (mismatch.transfer_id, self.saved.transfer_id):
            for changes in ({"amount_minor": 2900}, {"out_note": "x"}, {"in_date": "2026-11-30"}):
                with self.subTest(pair=transfer_id == mismatch.transfer_id, changes=list(changes)):
                    self.assertUpdateRefused("profile.damaged", transfer_id, **changes)


class AtomicUpdate(UpdateTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.transfer(amount_minor=2500, note="cash")
        self.rows = {side: self.row(side) for side in (self.saved.out_id, self.saved.in_id)}

    def assertUpdateWorksAfterReopening(self, revision: int) -> None:
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_temp_master WHERE type = 'trigger'").fetchone())
        self.assertPairUnchangedAfterReopening(revision, self.saved.transfer_id, self.rows)
        self.assertEqual(self.update(self.saved.transfer_id, amount_minor=3100), revision + 1)
        self.assertEqual(self.row(self.saved.in_id)["amount_minor"], 3100)

    def test_failure_between_the_two_updates_of_an_amount_change_keeps_both_rows(self) -> None:
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER fail_in_side BEFORE UPDATE ON main.transactions"
                        " WHEN OLD.transfer_leg = 'in' BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        error = self.assertUpdateFailsAndLeavesNothing(self.saved.transfer_id, sqlcipher3.Error, "injected failure",
                                                       amount_minor=4000, out_note="x", in_note="y")
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.fail_in_side")
        self.assertUpdateWorksAfterReopening(revision)

    def test_deferred_foreign_key_failing_at_commit_keeps_both_rows(self) -> None:
        # The injected orphan is added after I1 and the revision step. COMMIT
        # must still raise the raw SQLCipher error and roll back both movements.
        revision = self.revision
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'drop_in_side')
        error = self.assertUpdateFailsAndLeavesNothing(self.saved.transfer_id, sqlcipher3.IntegrityError,
                                                       "FOREIGN KEY constraint failed", amount_minor=4000)
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.drop_in_side")
        self.assertUpdateWorksAfterReopening(revision)

    def test_invariant_violation_keeps_both_rows(self) -> None:
        # Probe: after the "in" UPDATE the trigger moves the "out" side onto the product of the "in" side;
        # storage.write must refuse the pair with invariant I1 before COMMIT.
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER same_product AFTER UPDATE ON main.transactions"
                        " WHEN OLD.transfer_leg = 'in' BEGIN UPDATE transactions SET product_id = NEW.product_id"
                        " WHERE transfer_id = NEW.transfer_id AND transfer_leg = 'out'; END")
        error = self.assertUpdateFailsAndLeavesNothing(self.saved.transfer_id, StorageError,
                                                       "Invariant I1 transactions", amount_minor=4000)
        self.assertEqual(error.code, "data.invalid")
        self.db.execute("DROP TRIGGER temp.same_product")
        self.assertUpdateWorksAfterReopening(revision)

    def test_failure_at_the_revision_step_keeps_both_rows(self) -> None:
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertUpdateFailsAndLeavesNothing(self.saved.transfer_id, sqlcipher3.Error, "injected failure",
                                               amount_minor=4000, in_description="z")
        self.db.execute("DROP TRIGGER temp.fail_revision")
        self.assertUpdateWorksAfterReopening(revision)

    def test_failed_rollback_closes_the_connection_and_the_file_keeps_nothing(self) -> None:
        # Same test double as for the other operations: only ROLLBACK fails. The unknown transfer id is refused
        # inside the transaction; storage.write must then close the connection instead of reusing it.
        revision = self.revision
        broken = RollbackFails(self.db)
        with self.assertRaises(StorageError) as caught:
            ledger.update_transfer(broken, revision, transfer_id=secrets.token_hex(16), amount_minor=4000)
        self.assertEqual(caught.exception.code, "data.invalid")
        self.assertIn("ROLLBACK failed; the connection was closed.", caught.exception.__notes__)
        self.assertTrue(broken.rollback_attempted)
        with self.assertRaises(sqlcipher3.ProgrammingError):
            self.db.execute("SELECT 1")
        self.db = self.open()
        self.assertUpdateWorksAfterReopening(revision)


class ChangeProductTestCase(UpdateTestCase):
    """Helpers to move one side of a transfer to another product (`ledger.change_transfer_product`)."""

    def change(self, transfer_id: str, leg: object, new_product_id: object, **changes) -> int:
        expected = changes.pop("expected_revision", self.revision)
        return ledger.change_transfer_product(self.db, expected, transfer_id=transfer_id, leg=leg,
                                              new_product_id=new_product_id, **changes)

    def assertChangeRefused(self, code: str, transfer_id: object, leg: object, new_product_id: object,
                            field: str | None = None, **changes) -> StorageError:
        """The change must fail with `code` (naming `field`), change nothing and leave no transaction open."""
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            self.change(transfer_id, leg, new_product_id, **changes)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused change wrote data")
        self.assertFalse(self.db.in_transaction, "a refused change left a transaction open")
        return caught.exception

    def assertMoved(self, movement_id: str, old: dict, product_id: str) -> dict:
        """Only product_id, updated_at and change_count (+1, by the trigger) differ from `old` on this row."""
        new = self.row(movement_id)
        ignored = ("product_id", "updated_at", "change_count")
        self.assertEqual({k: v for k, v in new.items() if k not in ignored},
                         {k: v for k, v in old.items() if k not in ignored})
        self.assertEqual((new["product_id"], new["change_count"]), (product_id, old["change_count"] + 1))
        self.assertRegex(new["updated_at"], TIMESTAMP_PATTERN)
        return new


class ChangeTransferProduct(ChangeProductTestCase):
    def test_the_out_side_moves_to_another_product_and_nothing_else_changes(self) -> None:
        saved = self.transfer(amount_minor=2500, description="To the wallet", note="cash")  # out Checking, in Wallet
        before = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        old = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
        balances = {p: self.balance(p) for p in (self.checking, self.wallet, self.card)}
        total = self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0]
        revision = self.revision

        self.assertEqual(self.change(saved.transfer_id, "out", self.card), revision + 1)
        self.reopen()  # reads come from the encrypted file; open_profile checks schema v1 and invariants I1-I4
        self.assertEqual(self.revision, revision + 1)
        self.assertMoved(saved.out_id, old[saved.out_id], self.card)
        self.assertEqual(self.row(saved.in_id), old[saved.in_id], "the other side was written")
        after = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        for table in TABLES:
            if table not in ("meta", "transactions"):
                self.assertEqual(after[table], before[table], table)
        self.assertEqual(len(after["transactions"]), len(before["transactions"]))
        self.assertEqual({p: self.balance(p) for p in (self.checking, self.wallet, self.card)},
                         {self.checking: balances[self.checking] + 2500, self.wallet: balances[self.wallet],
                          self.card: balances[self.card] - 2500})
        self.assertEqual(self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0], total)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_the_in_side_of_a_linked_pair_moves_and_keeps_its_own_data(self) -> None:
        expense_id, income_id, saved = self.linked_pair()  # out Checking, in Wallet; different dates and texts
        old = {side: self.row(side) for side in (expense_id, income_id)}
        self.change(saved.transfer_id, "in", self.card)
        self.reopen()
        self.assertMoved(income_id, old[income_id], self.card)
        self.assertEqual(self.row(expense_id), old[expense_id])
        self.assertEqual(self.row(income_id)["category_before_transfer_id"], self.salary)

    def test_import_origin_and_an_emptied_category_memory_are_kept(self) -> None:
        transfer_id, out_id, in_id, batch_id = self.historical_pair()  # in side imported, old timestamps
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food")])
        old = {side: self.row(side) for side in (out_id, in_id)}
        self.assertIsNone(old[in_id]["category_before_transfer_id"])  # Salary deleted: ON DELETE SET NULL
        batches = self.db.execute("SELECT * FROM import_batches").fetchall()
        self.change(transfer_id, "in", self.card)
        in_row = self.assertMoved(in_id, old[in_id], self.card)
        self.assertEqual((in_row["import_batch_id"], in_row["source_row"], in_row["import_key"],
                          in_row["bank_category"], in_row["created_at"], in_row["category_before_transfer_id"]),
                         (batch_id, 7, "ab" * 32, "Transfers", self.OLD_TIME, None))
        self.assertNotEqual(in_row["updated_at"], self.OLD_TIME)  # refreshed on the moved side only
        self.assertEqual(self.row(out_id), old[out_id])  # still the old updated_at and change_count
        self.assertEqual(self.db.execute("SELECT * FROM import_batches").fetchall(), batches)

    def test_the_same_product_is_still_written_like_an_equal_value_in_update_transfer(self) -> None:
        saved = self.transfer()
        old = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
        revision = self.revision
        self.assertEqual(self.change(saved.transfer_id, "out", self.checking), revision + 1)
        self.assertMoved(saved.out_id, old[saved.out_id], self.checking)
        self.assertEqual(self.row(saved.in_id), old[saved.in_id])

    def test_a_match_on_the_other_side_stays(self) -> None:
        saved = self.transfer()
        self.match_to_a_plan(saved.in_id)  # test-only SQL: planned income on Wallet
        matches = self.db.execute("SELECT * FROM plan_matches").fetchall()
        self.change(saved.transfer_id, "out", self.card)
        self.reopen()  # opening checks foreign keys and invariant I2
        self.assertEqual(self.db.execute("SELECT * FROM plan_matches").fetchall(), matches)

    def test_a_matched_side_can_be_given_its_current_product(self) -> None:
        saved = self.transfer()
        self.match_to_a_plan(saved.out_id)
        matches = self.db.execute("SELECT * FROM plan_matches").fetchall()
        self.change(saved.transfer_id, "out", self.checking)  # no real move: no conflict with the match
        self.assertEqual(self.db.execute("SELECT * FROM plan_matches").fetchall(), matches)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


class RefusedChangeProduct(ChangeProductTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.transfer(amount_minor=2500)  # out Checking, in Wallet

    def test_revision_must_be_a_whole_number_and_current(self) -> None:
        for value in (True, -1, 1.0, "3", None):
            with self.subTest(value=value):
                self.assertChangeRefused("data.invalid", self.saved.transfer_id, "out", self.card,
                                         "expected_revision", expected_revision=value)
        self.assertChangeRefused("data.conflict", self.saved.transfer_id, "out", self.card,
                                 expected_revision=self.revision - 1)

    def test_transfer_id_must_be_well_formed_and_known(self) -> None:
        for value in ("", "ABC", self.saved.transfer_id.upper(), None, 7, secrets.token_hex(16), self.saved.out_id):
            with self.subTest(value=value):
                self.assertChangeRefused("data.invalid", value, "out", self.card, "transfer_id")

    def test_leg_must_be_out_or_in(self) -> None:
        for value in ("OUT", "In", "", "both", None, 1, True):
            with self.subTest(value=value):
                self.assertChangeRefused("data.invalid", self.saved.transfer_id, value, self.card, "leg")

    def test_new_product_must_be_well_formed_and_known(self) -> None:
        for value in ("", "ABC", self.card.upper(), None, 7, secrets.token_hex(16), self.food):
            with self.subTest(value=value):
                self.assertChangeRefused("data.invalid", self.saved.transfer_id, "out", value, "new_product_id")

    def test_the_product_of_the_other_side_is_refused(self) -> None:
        self.assertChangeRefused("transfer.same_product", self.saved.transfer_id, "out", self.wallet)
        self.assertChangeRefused("transfer.same_product", self.saved.transfer_id, "in", self.checking)

    def test_moving_a_side_matched_to_a_plan_is_refused_and_the_match_stays(self) -> None:
        self.match_to_a_plan(self.saved.out_id)
        matches = self.db.execute("SELECT * FROM plan_matches").fetchall()
        self.assertChangeRefused("movement.plan_match_conflict", self.saved.transfer_id, "out", self.card)
        self.assertEqual(self.db.execute("SELECT * FROM plan_matches").fetchall(), matches)

    def test_a_damaged_pair_is_reported_and_never_repaired(self) -> None:
        # Built on the test connection alone, with foreign keys off for one statement (as for update and unlink).
        mismatch = self.transfer(amount_minor=3000)
        self.db.execute("PRAGMA foreign_keys = OFF")
        self.db.execute("UPDATE transactions SET amount_minor = 2900, transfer_peer_amount_minor = -2900"
                        " WHERE id = ?", (mismatch.in_id,))
        self.db.execute("DELETE FROM transactions WHERE id = ?", (self.saved.in_id,))
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        for transfer_id in (mismatch.transfer_id, self.saved.transfer_id):
            with self.subTest(pair=transfer_id == mismatch.transfer_id):
                self.assertChangeRefused("profile.damaged", transfer_id, "out", self.card)


class AtomicChangeProduct(ChangeProductTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.transfer(amount_minor=2500)
        self.rows = {side: self.row(side) for side in (self.saved.out_id, self.saved.in_id)}

    def assertChangeWorksAfterReopening(self, revision: int) -> None:
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_temp_master WHERE type = 'trigger'").fetchone())
        self.assertPairUnchangedAfterReopening(revision, self.saved.transfer_id, self.rows)
        self.assertEqual(self.change(self.saved.transfer_id, "in", self.card), revision + 1)

    def test_failure_of_the_product_update_keeps_the_pair(self) -> None:
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER fail_move BEFORE UPDATE OF product_id ON main.transactions"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        before = self.snapshot()
        with self.assertRaisesRegex(sqlcipher3.Error, "injected failure") as caught:
            self.change(self.saved.transfer_id, "out", self.card)
        self.assertNotIsInstance(caught.exception, StorageError)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.db.in_transaction)
        self.db.execute("DROP TRIGGER temp.fail_move")
        self.assertChangeWorksAfterReopening(revision)

    def test_failure_at_the_revision_step_keeps_the_pair(self) -> None:
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        before = self.snapshot()
        with self.assertRaisesRegex(sqlcipher3.Error, "injected failure"):
            self.change(self.saved.transfer_id, "out", self.card)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.db.in_transaction)
        self.db.execute("DROP TRIGGER temp.fail_revision")
        self.assertChangeWorksAfterReopening(revision)


class ReverseTestCase(ChangeProductTestCase):
    """Helpers to reverse the direction of a transfer (`ledger.reverse_transfer`, new transfer id)."""

    REVERSED_COLUMNS = ("transfer_id", "transfer_leg", "amount_minor", "transfer_peer_leg",
                        "transfer_peer_amount_minor", "updated_at", "change_count")

    def reverse(self, transfer_id: object, **changes) -> ledger.SavedTransfer:
        expected = changes.pop("expected_revision", self.revision)
        return ledger.reverse_transfer(self.db, expected, transfer_id=transfer_id, **changes)

    def assertReverseRefused(self, code: str, transfer_id: object, field: str | None = None,
                             **changes) -> StorageError:
        """The reversal must fail with `code` (naming `field`), change nothing and leave no transaction open."""
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            self.reverse(transfer_id, **changes)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused reversal wrote data")
        self.assertFalse(self.db.in_transaction, "a refused reversal left a transaction open")
        return caught.exception

    def assertReversed(self, movement_id: str, old: dict, transfer_id: str) -> dict:
        """The row has the opposite leg and sign, the new transfer id and the matching peer columns; every other
        column is as in `old`; change_count went up by 1 (trigger)."""
        new = self.row(movement_id)
        self.assertEqual({k: v for k, v in new.items() if k not in self.REVERSED_COLUMNS},
                         {k: v for k, v in old.items() if k not in self.REVERSED_COLUMNS})
        leg = "in" if old["transfer_leg"] == "out" else "out"
        self.assertEqual((new["transfer_id"], new["transfer_leg"], new["amount_minor"], new["transfer_peer_leg"],
                          new["transfer_peer_amount_minor"]),
                         (transfer_id, leg, -old["amount_minor"], old["transfer_leg"], -old["transfer_peer_amount_minor"]))
        self.assertEqual(new["change_count"], old["change_count"] + 1)
        self.assertRegex(new["updated_at"], TIMESTAMP_PATTERN)
        return new

    def count_pair(self, transfer_id: str) -> int:
        return self.db.execute("SELECT count(*) FROM transactions WHERE transfer_id = ?", (transfer_id,)).fetchone()[0]


class ReverseTransfer(ReverseTestCase):
    def test_a_created_transfer_changes_direction_with_a_new_transfer_id(self) -> None:
        saved = self.transfer(amount_minor=2500, description="To the wallet", note="cash")  # out Checking, in Wallet
        before = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        old = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
        balances = {p: self.balance(p) for p in (self.checking, self.wallet, self.card)}
        total = self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0]
        revision = self.revision

        result = self.reverse(saved.transfer_id)
        self.assertIsInstance(result, ledger.SavedTransfer)
        self.assertRegex(result.transfer_id, ID_PATTERN)
        self.assertNotEqual(result.transfer_id, saved.transfer_id)
        self.assertEqual((result.out_id, result.in_id, result.revision), (saved.in_id, saved.out_id, revision + 1))

        self.reopen()  # reads come from the encrypted file; open_profile checks schema v1 and invariants I1-I4
        self.assertEqual(self.revision, revision + 1)
        new_out = self.assertReversed(saved.in_id, old[saved.in_id], result.transfer_id)  # was in, now out
        new_in = self.assertReversed(saved.out_id, old[saved.out_id], result.transfer_id)  # was out, now in
        self.assertEqual((new_out["product_id"], new_out["amount_minor"]), (self.wallet, -2500))
        self.assertEqual((new_in["product_id"], new_in["amount_minor"]), (self.checking, 2500))
        self.assertEqual(new_out["updated_at"], new_in["updated_at"], "one timestamp for the whole operation")
        self.assertEqual((self.count_pair(saved.transfer_id), self.count_pair(result.transfer_id)), (0, 2))
        after = {table: rows for table, rows in zip(TABLES, self.snapshot())}
        for table in TABLES:
            if table not in ("meta", "transactions"):
                self.assertEqual(after[table], before[table], table)
        self.assertEqual(len(after["transactions"]), len(before["transactions"]))
        self.assertEqual({p: self.balance(p) for p in (self.checking, self.wallet, self.card)},
                         {self.checking: balances[self.checking] + 5000, self.wallet: balances[self.wallet] - 5000,
                          self.card: balances[self.card]})
        self.assertEqual(self.db.execute("SELECT sum(amount_minor) FROM transactions").fetchone()[0], total)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_a_linked_pair_keeps_texts_dates_and_category_memories_of_each_row(self) -> None:
        expense_id, income_id, saved = self.linked_pair()  # Food on the expense, Salary on the income
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food")])
        old = {side: self.row(side) for side in (expense_id, income_id)}
        self.assertEqual((old[expense_id]["category_before_transfer_id"],
                          old[income_id]["category_before_transfer_id"]), (self.food, None))
        result = self.reverse(saved.transfer_id)
        self.reopen()
        self.assertReversed(expense_id, old[expense_id], result.transfer_id)  # memories, dates and texts kept
        self.assertReversed(income_id, old[income_id], result.transfer_id)
        self.assertEqual((result.out_id, result.in_id), (income_id, expense_id))

    def test_import_origin_is_kept_and_updated_at_is_refreshed(self) -> None:
        transfer_id, out_id, in_id, batch_id = self.historical_pair()  # in side imported, old timestamps
        old = {side: self.row(side) for side in (out_id, in_id)}
        batches = self.db.execute("SELECT * FROM import_batches").fetchall()
        result = self.reverse(transfer_id)
        for side in (out_id, in_id):
            new = self.assertReversed(side, old[side], result.transfer_id)
            self.assertNotEqual(new["updated_at"], self.OLD_TIME)
            self.assertEqual(new["change_count"], 1)
        row = self.row(in_id)
        self.assertEqual((row["import_batch_id"], row["source_row"], row["import_key"], row["bank_category"],
                          row["created_at"]), (batch_id, 7, "ab" * 32, "Transfers", self.OLD_TIME))
        self.assertEqual(self.db.execute("SELECT * FROM import_batches").fetchall(), batches)

    def test_reversing_twice_restores_the_direction_with_a_third_transfer_id(self) -> None:
        saved = self.transfer(amount_minor=2500)
        old = {side: self.row(side) for side in (saved.out_id, saved.in_id)}
        revision = self.revision
        first = self.reverse(saved.transfer_id)
        second = self.reverse(first.transfer_id)
        self.assertEqual(len({saved.transfer_id, first.transfer_id, second.transfer_id}), 3)
        self.assertEqual((second.out_id, second.in_id, second.revision), (saved.out_id, saved.in_id, revision + 2))
        for side, row in old.items():
            new = self.row(side)
            self.assertEqual({k: v for k, v in new.items() if k not in ("transfer_id", "updated_at", "change_count")},
                             {k: v for k, v in row.items() if k not in ("transfer_id", "updated_at", "change_count")})
            self.assertEqual((new["transfer_id"], new["change_count"]), (second.transfer_id, row["change_count"] + 2))

    def test_update_and_unlink_still_work_on_a_reversed_pair(self) -> None:
        saved = self.transfer(amount_minor=2500)
        result = self.reverse(saved.transfer_id)
        self.update(result.transfer_id, amount_minor=900, out_note="reversed")
        self.assertEqual((self.row(result.out_id)["amount_minor"], self.row(result.out_id)["note"]), (-900, "reversed"))
        self.unlink(result.transfer_id)
        self.assertEqual((self.row(saved.in_id)["kind"], self.row(saved.in_id)["amount_minor"]), ("expense", -900))
        self.assertEqual((self.row(saved.out_id)["kind"], self.row(saved.out_id)["amount_minor"]), ("income", 900))


class RefusedReverse(ReverseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.transfer(amount_minor=2500)

    def test_revision_must_be_a_whole_number_and_current(self) -> None:
        for value in (True, -1, 1.0, "3", None):
            with self.subTest(value=value):
                self.assertReverseRefused("data.invalid", self.saved.transfer_id, "expected_revision",
                                          expected_revision=value)
        self.assertReverseRefused("data.conflict", self.saved.transfer_id, expected_revision=self.revision - 1)

    def test_transfer_id_must_be_well_formed_known_and_current(self) -> None:
        for value in ("", "ABC", self.saved.transfer_id.upper(), None, 7, secrets.token_hex(16), self.saved.out_id,
                      self.expense_id):
            with self.subTest(value=value):
                self.assertReverseRefused("data.invalid", value, "transfer_id")
        self.reverse(self.saved.transfer_id)  # the old id no longer names the pair
        self.assertReverseRefused("data.invalid", self.saved.transfer_id, "transfer_id")

    def test_a_damaged_pair_is_reported_and_never_repaired(self) -> None:
        # Built on the test connection alone, with foreign keys off for one statement each (as in the other damaged-pair
        # tests of this module).
        mismatch, one_product = self.transfer(amount_minor=25000), self.transfer(amount_minor=25000)
        self.db.execute("PRAGMA foreign_keys = OFF")
        self.db.execute("UPDATE transactions SET amount_minor = 24000, transfer_peer_amount_minor = -24000"
                        " WHERE id = ?", (mismatch.in_id,))
        self.db.execute("UPDATE transactions SET product_id = ? WHERE id = ?", (self.checking, one_product.in_id))
        self.db.execute("DELETE FROM transactions WHERE id = ?", (self.saved.in_id,))
        self.db.execute("PRAGMA foreign_keys = ON")
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        for case, transfer_id in (("amounts", mismatch.transfer_id), ("one product", one_product.transfer_id),
                                  ("one side", self.saved.transfer_id)):
            with self.subTest(case=case):
                self.assertReverseRefused("profile.damaged", transfer_id)

    def test_a_pair_with_a_matched_side_is_refused_and_the_matches_stay(self) -> None:
        for matched in (("out",), ("in",), ("out", "in")):
            with self.subTest(matched=matched):
                saved = self.transfer(amount_minor=2500)
                for leg in matched:
                    self.match_to_a_plan(saved.out_id if leg == "out" else saved.in_id)
                matches = self.db.execute("SELECT * FROM plan_matches ORDER BY 1").fetchall()
                self.assertReverseRefused("movement.plan_match_conflict", saved.transfer_id)
                self.assertEqual(self.db.execute("SELECT * FROM plan_matches ORDER BY 1").fetchall(), matches)


class AtomicReverse(ReverseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved = self.transfer(amount_minor=2500)
        self.rows = {side: self.row(side) for side in (self.saved.out_id, self.saved.in_id)}

    def assertReverseFailsAndLeavesNothing(self, error_type: type[BaseException], message: str) -> BaseException:
        before = self.snapshot()
        with self.assertRaisesRegex(error_type, message) as caught:
            self.reverse(self.saved.transfer_id)
        self.assertEqual(self.snapshot(), before, "a failed reversal left data behind")
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def assertReverseWorksAfterReopening(self, revision: int) -> None:
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_temp_master WHERE type = 'trigger'").fetchone())
        self.assertPairUnchangedAfterReopening(revision, self.saved.transfer_id, self.rows)
        result = self.reverse(self.saved.transfer_id)
        self.assertEqual((result.out_id, result.revision), (self.saved.in_id, revision + 1))

    def test_failure_between_the_two_updates_keeps_the_original_direction(self) -> None:
        revision = self.revision
        # The second UPDATE turns the old "in" side into "out": the trigger aborts exactly there.
        self.db.execute("CREATE TEMP TRIGGER fail_second BEFORE UPDATE ON main.transactions"
                        " WHEN OLD.transfer_leg = 'in' AND NEW.transfer_leg = 'out'"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        error = self.assertReverseFailsAndLeavesNothing(sqlcipher3.Error, "injected failure")
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.fail_second")
        self.assertReverseWorksAfterReopening(revision)

    def test_deferred_foreign_key_failing_at_commit_keeps_the_original_direction(self) -> None:
        # After reversal and I1, inject an orphan. COMMIT must still fail with
        # the raw SQLCipher error and restore the entire original direction.
        revision = self.revision
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'drop_new_out')
        error = self.assertReverseFailsAndLeavesNothing(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed")
        self.assertNotIsInstance(error, StorageError)
        self.db.execute("DROP TRIGGER temp.drop_new_out")
        self.assertReverseWorksAfterReopening(revision)

    def test_failure_at_the_revision_step_keeps_the_original_direction(self) -> None:
        revision = self.revision
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertReverseFailsAndLeavesNothing(sqlcipher3.Error, "injected failure")
        self.db.execute("DROP TRIGGER temp.fail_revision")
        self.assertReverseWorksAfterReopening(revision)


class RollbackFails:
    """Test double, passed explicitly in one test and never used by the product code: wraps a real connection and
    forwards every call except ROLLBACK, which fails like a broken connection would."""

    def __init__(self, connection) -> None:
        self._connection = connection
        self.rollback_attempted = False

    def execute(self, sql: str, *parameters):
        if sql == "ROLLBACK":
            self.rollback_attempted = True
            raise sqlcipher3.OperationalError("injected rollback failure")
        return self._connection.execute(sql, *parameters)

    def __getattr__(self, name: str):
        return getattr(self._connection, name)


if __name__ == "__main__":
    unittest.main()
