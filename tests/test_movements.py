"""Tests of `movements/save` (`pecunia.ledger.save_movement`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_movements -v

Every test creates a real encrypted profile with `pecunia.profiles` in its own temporary data folder and opens it
under the instance lock, exactly like the runtime. Products, categories, transfers, planned items and import
batches do not have engine operations yet: the tests insert them with plain SQL through `storage.write`
(fixtures only; the product code has no such shortcut). Passwords are random and never printed.
"""

from __future__ import annotations

import ast
import hashlib
import secrets
import shutil
import tempfile
import unicodedata
import unittest
from decimal import Decimal
from pathlib import Path

from pecunia import ledger, profiles, storage
from pecunia.storage import StorageError

LEDGER_FILE = Path(ledger.__file__)
TIMESTAMP = "2026-11-01T10:00:00Z"
MOVEMENT_COLUMNS = (
    "id, product_id, date, kind, amount_minor, category_id, category_before_transfer_id, transfer_id, transfer_leg,"
    " transfer_peer_leg, transfer_peer_amount_minor, description, note, bank_category, deduction_minor,"
    " import_batch_id, source_row, import_key, change_count, created_at, updated_at"
)


def new_id() -> str:
    return secrets.token_hex(16)


def fingerprint(folder: Path) -> dict[str, str]:
    """SHA-256 of every file below `folder` (sidecar journals included).

    `instance.lock` is skipped: its byte 0 is locked by the test itself, so it cannot be read, and it holds no data.
    """
    return {
        item.relative_to(folder).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
        for item in sorted(folder.rglob("*"))
        if item.is_file() and item.name != profiles.LOCK_FILE_NAME
    }


class MovementTestCase(unittest.TestCase):
    """One data folder, one open profile (`self.db`) with two products and one category."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-movements-test-"))
        self.addCleanup(shutil.rmtree, self.root)  # fails on Windows if a connection is still open
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        self.lock = profiles.acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock.release)
        self.profile = profiles.create_profile(self.lock, "Alba", self.password, "EUR")
        self.db = self.open()
        self.checking = self.add_product("Checking", "checking", 0)
        self.wallet = self.add_product("Wallet", "wallet", 1)
        self.food = self.add_category("Food")

    # Session

    def open(self):
        connection = profiles.open_profile(self.lock, self.profile.id, self.password)
        self.addCleanup(connection.close)
        return connection

    def reopen(self) -> None:
        """Close the session connection and open the encrypted file again, so reads come from disk."""
        self.db.close()
        self.db = self.open()

    @property
    def revision(self) -> int:
        return storage.read_revision(self.db)

    # Fixtures (plain SQL, tests only)

    def fixture(self, statements: list[tuple[str, tuple]]) -> None:
        def run(db) -> None:
            for sql, parameters in statements:
                db.execute(sql, parameters)

        storage.write(self.db, self.revision, run)

    def add_product(self, name: str, product_type: str, position: int) -> str:
        product_id = new_id()
        self.fixture([("INSERT INTO products (id, name, name_key, type, position) VALUES (?, ?, ?, ?, ?)",
                       (product_id, name, storage.name_key_for(name), product_type, position))])
        return product_id

    def add_category(self, name: str) -> str:
        category_id = new_id()
        self.fixture([("INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)",
                       (category_id, name, storage.name_key_for(name)))])
        return category_id

    def add_transfer(self, from_product: str, to_product: str, amount: int) -> tuple[str, str]:
        transfer_id, out_id, in_id = new_id(), new_id(), new_id()
        sql = ("INSERT INTO transactions (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
               " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
               " VALUES (?, ?, '2026-11-02', 'transfer', ?, ?, ?, ?, ?, 'Move', ?, ?)")
        self.fixture([
            (sql, (out_id, from_product, -amount, transfer_id, "out", "in", amount, TIMESTAMP, TIMESTAMP)),
            (sql, (in_id, to_product, amount, transfer_id, "in", "out", -amount, TIMESTAMP, TIMESTAMP)),
        ])
        return out_id, in_id

    def add_plan_match(self, movement_id: str) -> str:
        """A planned item on the movement's product with the same sign, matched to the movement."""
        product_id, amount = self.db.execute(
            "SELECT product_id, amount_minor FROM transactions WHERE id = ?", (movement_id,)).fetchone()
        planned_id = new_id()
        self.fixture([
            ("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at, updated_at)"
             " VALUES (?, ?, '2026-11-05', ?, ?, 'Planned', ?, ?)",
             (planned_id, product_id, "income" if amount > 0 else "expense", amount, TIMESTAMP, TIMESTAMP)),
            ("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at) VALUES (?, ?, ?, ?)",
             (planned_id, movement_id, product_id, TIMESTAMP)),
        ])
        return planned_id

    def add_imported_expense(self) -> str:
        batch_id, movement_id = new_id(), new_id()
        self.fixture([
            ("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name, created_count)"
             " VALUES (?, ?, 'bank.csv', ?, NULL, 1)", (batch_id, TIMESTAMP, "a" * 64)),
            ("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, note, bank_category,"
             " import_batch_id, source_row, import_key, created_at, updated_at)"
             " VALUES (?, ?, '2026-10-30', 'expense', -4200, 'POS SHOP', '', 'Retail', ?, 7, ?, ?, ?)",
             (movement_id, self.checking, batch_id, "b" * 64, TIMESTAMP, TIMESTAMP)),
        ])
        return movement_id

    # Helpers

    def save(self, **changes) -> ledger.SavedMovement:
        arguments = dict(product_id=self.checking, kind="expense", amount_minor=1250, date="2026-11-23",
                         description="Groceries")
        arguments.update(changes)
        expected = arguments.pop("expected_revision", self.revision)
        return ledger.save_movement(self.db, expected, **arguments)

    def row(self, movement_id: str) -> dict | None:
        cursor = self.db.execute(f"SELECT {MOVEMENT_COLUMNS} FROM transactions WHERE id = ?", (movement_id,))
        values = cursor.fetchone()
        return None if values is None else dict(zip([c[0] for c in cursor.description], values))

    def table(self, name: str) -> list[tuple]:
        return self.db.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()

    def snapshot(self) -> tuple:
        """Every row a movement save may touch, plus the revision."""
        return (self.revision, self.table("transactions"), self.table("plan_matches"), self.table("planned"))

    def balances(self) -> dict[str, int]:
        return dict(self.db.execute("SELECT product_id, SUM(amount_minor) FROM transactions GROUP BY product_id"))

    def assertRefused(self, code: str, **changes) -> StorageError:
        """The save must fail with `code`, change no row and no revision, and leave the database usable."""
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            self.save(**changes)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.snapshot(), before, "a refused save changed data")
        self.assertFalse(self.db.in_transaction, "a refused save left a transaction open")
        return caught.exception


class CreateMovement(MovementTestCase):
    def test_expense_is_stored_negative_and_read_back_from_the_encrypted_file(self) -> None:
        start = self.revision
        saved = self.save(category_id=self.food, note="weekly", deduction_minor=250)
        self.assertRegex(saved.id, r"^[0-9a-f]{32}$")
        self.assertEqual(saved.revision, start + 1)
        self.reopen()
        self.assertEqual(self.revision, saved.revision)
        row = self.row(saved.id)
        self.assertEqual(
            {k: row[k] for k in ("product_id", "date", "kind", "amount_minor", "category_id", "description", "note",
                                  "deduction_minor", "change_count")},
            {"product_id": self.checking, "date": "2026-11-23", "kind": "expense", "amount_minor": -1250,
             "category_id": self.food, "description": "Groceries", "note": "weekly", "deduction_minor": 250,
             "change_count": 0},
        )
        for column in ("category_before_transfer_id", "transfer_id", "transfer_leg", "transfer_peer_leg",
                       "transfer_peer_amount_minor", "bank_category", "import_batch_id", "source_row", "import_key"):
            self.assertIsNone(row[column], column)
        self.assertRegex(row["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(row["created_at"], row["updated_at"])

    def test_income_is_stored_positive_without_category(self) -> None:
        saved = self.save(kind="income", amount_minor=300000, product_id=self.wallet, description="Salary")
        row = self.row(saved.id)
        self.assertEqual((row["kind"], row["amount_minor"], row["category_id"], row["note"]),
                         ("income", 300000, None, ""))

    def test_each_save_raises_the_revision_by_one(self) -> None:
        first = self.save()
        second = self.save(description="Second")
        self.assertEqual(second.revision, first.revision + 1)
        self.assertNotEqual(first.id, second.id)

    def test_amount_limits(self) -> None:
        self.assertEqual(self.row(self.save(amount_minor=1).id)["amount_minor"], -1)
        self.assertEqual(self.row(self.save(amount_minor=10**13).id)["amount_minor"], -(10**13))
        for amount in (0, -5, 10**13 + 1, 12.5, 10.0, "1250", Decimal("12.50"), True, None):
            with self.subTest(amount=amount):
                self.assertRefused("data.invalid", amount_minor=amount)

    def test_kind_must_be_income_or_expense(self) -> None:
        for kind in ("transfer", "Expense", "", None, 1, ["expense"]):
            with self.subTest(kind=kind):
                self.assertRefused("data.invalid", kind=kind)

    def test_dates_follow_the_single_date_rule(self) -> None:
        for good in ("2024-02-29", "1900-01-01", "2199-12-31"):
            with self.subTest(date=good):
                self.assertEqual(self.row(self.save(date=good).id)["date"], good)
        for bad in ("2026-02-30", "2026-02-29", "2026-04-31", "20260105", "2026-1-5", "2026-13-01", "2026-00-10",
                    "2026-01-00", "1899-12-31", "2200-01-01", " 2026-01-05", "2026-01-05\n", "2026-01-05T10:00",
                    "２０２６-01-05", None, 20260105):
            with self.subTest(date=bad):
                self.assertRefused("data.invalid", date=bad)

    def test_deduction_only_on_expense_up_to_the_amount(self) -> None:
        self.assertEqual(self.row(self.save(deduction_minor=1250).id)["deduction_minor"], 1250)
        self.assertEqual(self.row(self.save(deduction_minor=1).id)["deduction_minor"], 1)
        for deduction in (0, -1, 1251, 2.5, "100", True):
            with self.subTest(deduction=deduction):
                self.assertRefused("data.invalid", deduction_minor=deduction)
        self.assertRefused("data.invalid", kind="income", deduction_minor=100)

    def test_references_must_exist(self) -> None:
        self.assertRefused("data.invalid", product_id=new_id())
        self.assertRefused("data.invalid", category_id=new_id())
        for bad in ("ABC", "g" * 32, self.checking.upper(), None, 7):
            with self.subTest(product_id=bad):
                self.assertRefused("data.invalid", product_id=bad)

    def test_drop_plan_match_must_be_a_boolean(self) -> None:
        self.assertRefused("data.invalid", drop_plan_match="yes")


class DescriptionAndNote(MovementTestCase):
    def test_description_rules(self) -> None:
        self.assertEqual(self.row(self.save(description="x").id)["description"], "x")
        self.assertEqual(self.row(self.save(description="d" * 500).id)["description"], "d" * 500)
        # Outer white space is removed (also around 500 characters); inner spaces and case are kept.
        self.assertEqual(self.row(self.save(description=" \t" + "d" * 500 + "\n ").id)["description"], "d" * 500)
        self.assertEqual(self.row(self.save(description="  Rent  of  May \n").id)["description"], "Rent  of  May")
        for bad in ("", "   ", "\n\t\u3000", "d" * 501, None, 42, b"bytes"):
            with self.subTest(length=len(bad) if isinstance(bad, (str, bytes)) else bad):
                self.assertRefused("data.invalid", description=bad)

    def test_description_is_stored_in_nfc_and_counted_in_characters(self) -> None:
        decomposed = "e\u0301" * 500  # 1000 code points in NFD, 500 characters "é" in NFC
        stored = self.row(self.save(description=decomposed).id)["description"]
        self.assertEqual(stored, "\u00e9" * 500)
        self.assertEqual(self.row(self.save(description="€" * 500).id)["description"], "€" * 500)  # 1500 bytes
        self.assertRefused("data.invalid", description="€" * 501)

    def test_note_rules(self) -> None:
        self.assertEqual(self.row(self.save(note="").id)["note"], "")
        self.assertEqual(self.row(self.save(note="n" * 2000).id)["note"], "n" * 2000)
        self.assertEqual(self.row(self.save(note="€" * 2000).id)["note"], "€" * 2000)  # 6000 bytes
        self.assertEqual(self.row(self.save(note="  first line\nsecond  \n").id)["note"], "  first line\nsecond  \n")
        self.assertEqual(self.row(self.save(note="Cafe\u0301").id)["note"], unicodedata.normalize("NFC", "Cafe\u0301"))
        for bad in ("n" * 2001, "€" * 2001, None, 3):
            with self.subTest(note=bad if not isinstance(bad, str) else len(bad)):
                self.assertRefused("data.invalid", note=bad)

    def test_error_messages_do_not_repeat_the_text(self) -> None:
        secret = "SECRET-MARKER-" + "z" * 500
        error = self.assertRefused("data.invalid", description=secret)
        self.assertIn("'description'", str(error))
        self.assertNotIn("SECRET-MARKER", str(error))


# Lone surrogates in the description and the note

# Built with chr(): an escape literal of a surrogate pair can be turned into the real emoji by editors.
LONE_SURROGATES = {
    "U+D800": chr(0xD800),
    "U+DFFF": chr(0xDFFF),
    "U+D83D U+DE00 (a UTF-16 pair, not one code point)": chr(0xD83D) + chr(0xDE00),
}
VALID_TEXTS = {"description": "Groceries", "note": "Valid note"}


class LoneSurrogates(MovementTestCase):
    """A Python `str` may hold surrogate code points (U+D800-U+DFFF) that are not characters and cannot be stored
    as UTF-8. The description and the note must refuse them with `data.invalid` naming the field (shared check
    `_validation.check_text`), never with a UnicodeEncodeError, and never repeat the text."""

    def assertSurrogateRefused(self, field: str, **changes) -> None:
        error = self.assertRefused("data.invalid", **changes)
        message = str(error)
        # Field name and "lone surrogate" together: the error comes from the text check of THIS field,
        # not from another field or another rule (type, length).
        self.assertIn(f"'{field}'", message)
        self.assertIn("lone surrogate", message)
        for bad in LONE_SURROGATES.values():
            self.assertNotIn(bad, message)
        self.assertIsNone(error.__cause__)
        self.assertTrue(error.__suppress_context__, "the encoder's message (which quotes the text) is exposed")

    def test_a_bad_field_with_the_other_field_valid_is_refused_naming_it(self) -> None:
        existing = self.save(**VALID_TEXTS).id
        for field in ("description", "note"):
            for mode, target in (("create", {}), ("edit", {"movement_id": existing})):
                for label, bad in LONE_SURROGATES.items():
                    with self.subTest(field=field, mode=mode, text=label):
                        self.assertSurrogateRefused(field, **target, **{**VALID_TEXTS, field: "x" + bad + "y"})
                # Control: the same call with a valid text in the field is accepted.
                with self.subTest(field=field, mode=mode, text="valid control"):
                    self.save(**target, **{**VALID_TEXTS, field: "x" + chr(0x1F600) + "y"})

    def test_both_fields_bad_is_refused_naming_the_description(self) -> None:
        # The description is checked before the note, so the error names it; nothing is written either way.
        existing = self.save(**VALID_TEXTS).id
        for mode, target in (("create", {}), ("edit", {"movement_id": existing})):
            for label, bad in LONE_SURROGATES.items():
                with self.subTest(mode=mode, text=label):
                    self.assertSurrogateRefused("description", **target, description="d" + bad, note="n" + bad)

    def test_valid_texts_keep_their_contract_after_reopen(self) -> None:
        # Notes: kept exactly (only NFC, which leaves these texts unchanged). Description: NFC and strip, as before.
        notes = [
            "  outer spaces kept  ",
            "line 1\n\nline 3\n",
            "\n",
            "q" + chr(0x0307) + " and a" + chr(0x0332),  # combining marks without a precomposed form: NFC keeps them
            "emoji " + chr(0x1F600) + " outside the BMP",
            "Punctuation ?!;:, and MiXeD case",
        ]
        for note in notes:
            self.assertTrue(unicodedata.is_normalized("NFC", note))
        descriptions = {
            "  Caf" + chr(0x00E9) + " " + chr(0x1F600) + "  ": "Caf" + chr(0x00E9) + " " + chr(0x1F600),
            "Cafe" + chr(0x0301): "Caf" + chr(0x00E9),  # NFC, as before
        }
        saved_notes = {self.save(note=note).id: note for note in notes}
        saved_descriptions = {self.save(description=given).id: stored for given, stored in descriptions.items()}
        edited = self.save(movement_id=next(iter(saved_notes)), note=notes[1]).id  # the edit keeps it as well
        saved_notes[edited] = notes[1]
        self.reopen()
        for movement_id, note in saved_notes.items():
            self.assertEqual(self.row(movement_id)["note"], note)
        for movement_id, description in saved_descriptions.items():
            self.assertEqual(self.row(movement_id)["description"], description)

    def test_a_refused_text_changes_nothing_and_the_session_stays_usable(self) -> None:
        existing = self.save(description="Rent", note="before").id
        planned = self.add_plan_match(existing)
        before = self.snapshot()
        files = fingerprint(self.data_dir)
        bad = "x" + chr(0xD800)
        self.assertSurrogateRefused("note", amount_minor=999, note=bad)  # a valid new movement with a bad note
        self.assertSurrogateRefused("note", movement_id=existing, amount_minor=999, description="Other", note=bad)
        self.assertSurrogateRefused("description", movement_id=existing, product_id=self.wallet,
                                    drop_plan_match=True, description=bad)  # would also remove the match
        self.assertEqual(fingerprint(self.data_dir), files, "a refused save wrote to the files")
        self.reopen()
        self.assertEqual(self.snapshot(), before, "the reopened file differs")
        self.assertEqual(self.row(existing)["change_count"], 0)
        self.assertEqual(self.db.execute("SELECT planned_id FROM plan_matches").fetchall(), [(planned,)])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        # The session goes on: a valid edit of the same movement is saved normally.
        saved = self.save(movement_id=existing, description="Rent", note="after")
        self.assertEqual(saved.revision, before[0] + 1)
        self.assertEqual(self.row(existing)["note"], "after")
        self.assertEqual(self.row(existing)["change_count"], 1)


class EditMovement(MovementTestCase):
    def test_edit_replaces_editable_fields_and_keeps_the_import_origin(self) -> None:
        movement_id = self.add_imported_expense()
        before = self.row(movement_id)
        saved = self.save(movement_id=movement_id, product_id=self.wallet, kind="income", amount_minor=4200,
                          date="2026-10-31", description="Refund", note="from shop", category_id=self.food)
        self.assertEqual(saved.id, movement_id)
        self.reopen()
        after = self.row(movement_id)
        self.assertEqual(
            {k: after[k] for k in ("product_id", "kind", "amount_minor", "date", "description", "note",
                                    "category_id", "deduction_minor")},
            {"product_id": self.wallet, "kind": "income", "amount_minor": 4200, "date": "2026-10-31",
             "description": "Refund", "note": "from shop", "category_id": self.food, "deduction_minor": None},
        )
        for column in ("import_batch_id", "source_row", "import_key", "bank_category", "created_at"):
            self.assertEqual(after[column], before[column], column)
        self.assertEqual(after["change_count"], 1)  # "modified after the import"
        self.assertEqual(self.revision, saved.revision)

    def test_omitted_optional_fields_are_replaced_not_kept(self) -> None:
        created = self.save(category_id=self.food, note="keep?", deduction_minor=100)
        self.save(movement_id=created.id)
        row = self.row(created.id)
        self.assertEqual((row["category_id"], row["note"], row["deduction_minor"]), (None, "", None))
        self.assertEqual(row["change_count"], 1)

    def test_two_edits_count_two_changes(self) -> None:
        created = self.save()
        self.save(movement_id=created.id, description="One")
        self.save(movement_id=created.id, description="Two")
        self.assertEqual(self.row(created.id)["change_count"], 2)

    def test_unknown_movement_is_refused(self) -> None:
        error = self.assertRefused("data.invalid", movement_id=new_id())
        self.assertIn("'id'", str(error))

    def test_a_transfer_side_is_refused_without_touching_either_side(self) -> None:
        out_id, in_id = self.add_transfer(self.checking, self.wallet, 5000)
        balances = self.balances()
        for side in (out_id, in_id):
            for kind in ("income", "expense"):
                with self.subTest(side=side, kind=kind):
                    error = self.assertRefused("data.invalid", movement_id=side, kind=kind, amount_minor=5000,
                                               product_id=self.checking)
                    self.assertIn("'id'", str(error))
        self.assertEqual(self.balances(), balances)
        self.assertEqual((self.row(out_id)["change_count"], self.row(in_id)["change_count"]), (0, 0))


class PlanMatch(MovementTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.movement_id = self.save(kind="expense", amount_minor=8000, description="Electricity").id
        self.planned_id = self.add_plan_match(self.movement_id)

    def matches(self) -> list[tuple]:
        return self.db.execute("SELECT planned_id, transaction_id FROM plan_matches").fetchall()

    def test_product_change_without_consent_is_refused(self) -> None:
        self.assertRefused("movement.plan_match_conflict", movement_id=self.movement_id, product_id=self.wallet,
                           amount_minor=8000)

    def test_sign_change_without_consent_is_refused(self) -> None:
        self.assertRefused("movement.plan_match_conflict", movement_id=self.movement_id, kind="income",
                           amount_minor=8000)

    def test_product_change_with_consent_removes_only_the_match(self) -> None:
        saved = self.save(movement_id=self.movement_id, product_id=self.wallet, amount_minor=8000,
                          drop_plan_match=True)
        self.reopen()
        self.assertEqual(self.matches(), [])
        self.assertIsNotNone(self.db.execute("SELECT 1 FROM planned WHERE id = ?", (self.planned_id,)).fetchone())
        self.assertEqual(self.row(self.movement_id)["product_id"], self.wallet)
        self.assertEqual(self.revision, saved.revision)

    def test_sign_change_with_consent_removes_the_match(self) -> None:
        self.save(movement_id=self.movement_id, kind="income", amount_minor=8000, drop_plan_match=True)
        self.assertEqual(self.matches(), [])
        self.assertEqual(self.row(self.movement_id)["amount_minor"], 8000)

    def test_other_changes_keep_the_match(self) -> None:
        for consent in (False, True):  # the flag never removes a match the edit does not require to remove
            with self.subTest(drop_plan_match=consent):
                self.save(movement_id=self.movement_id, amount_minor=8100, date="2026-11-06",
                          description="Electricity bill", drop_plan_match=consent)
                self.assertEqual(self.matches(), [(self.planned_id, self.movement_id)])

    def test_failure_after_the_match_was_removed_restores_it(self) -> None:
        # Test-only TEMP trigger (not part of the schema): the UPDATE fails after the DELETE of the match.
        self.db.execute("CREATE TEMP TRIGGER fail_update BEFORE UPDATE ON main.transactions"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        before = self.snapshot()
        with self.assertRaisesRegex(Exception, "injected failure"):
            self.save(movement_id=self.movement_id, product_id=self.wallet, amount_minor=8000, drop_plan_match=True)
        self.db.execute("DROP TRIGGER temp.fail_update")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.matches(), [(self.planned_id, self.movement_id)])


class RevisionAndRollback(MovementTestCase):
    def test_stale_revision_is_refused(self) -> None:
        created = self.save()
        self.assertRefused("data.conflict", expected_revision=created.revision - 1, description="Late")
        self.assertRefused("data.conflict", movement_id=created.id, expected_revision=created.revision - 1)
        self.assertEqual(self.row(created.id)["description"], "Groceries")

    def test_revision_must_be_a_whole_number(self) -> None:
        for revision in (True, -1, 1.0, "3", None):
            with self.subTest(revision=revision):
                self.assertRefused("data.invalid", expected_revision=revision)

    def test_failure_after_the_insert_leaves_nothing(self) -> None:
        # Test-only TEMP trigger: the revision update at the end of storage.write fails after our INSERT.
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        before = self.snapshot()
        with self.assertRaisesRegex(Exception, "injected failure"):
            self.save()
        self.db.execute("DROP TRIGGER temp.fail_revision")
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.save().revision, before[0] + 1)  # the session goes on normally

    def test_refused_save_leaves_the_files_unchanged(self) -> None:
        created = self.save()
        before = fingerprint(self.data_dir)
        for changes in ({"description": ""}, {"product_id": new_id()}, {"expected_revision": 0},
                        {"movement_id": created.id, "category_id": new_id()}):
            with self.subTest(changes=list(changes)):
                with self.assertRaises(StorageError):
                    self.save(**changes)
        self.assertEqual(fingerprint(self.data_dir), before)


class Isolation(MovementTestCase):
    def test_other_profile_and_public_files_are_untouched(self) -> None:
        other = profiles.create_profile(self.lock, "Bruno", self.password, "CHF")
        before = fingerprint(self.data_dir)
        changed = {f"profiles/{self.profile.id}.db"}  # the only file a save may change
        self.save()
        after = fingerprint(self.data_dir)
        self.assertEqual({k: v for k, v in after.items() if k not in changed},
                         {k: v for k, v in before.items() if k not in changed})
        self.assertFalse((self.data_dir / "instance.json").exists())
        other_connection = profiles.open_profile(self.lock, other.id, self.password)
        try:
            self.assertEqual(other_connection.execute("SELECT count(*) FROM transactions").fetchone()[0], 0)
            self.assertEqual(storage.read_revision(other_connection), 0)
        finally:
            other_connection.close()

    def test_write_modules_import_no_server_or_profile_files(self) -> None:
        # ledger.py, settings.py and their shared checks only work through storage: no server, no profile files.
        for path in (LEDGER_FILE, LEDGER_FILE.with_name("settings.py"), LEDGER_FILE.with_name("_validation.py")):
            with self.subTest(module=path.name):
                imported = set()
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    if isinstance(node, ast.Import):
                        imported.update(alias.name for alias in node.names)
                    elif isinstance(node, ast.ImportFrom):
                        imported.add(node.module + "".join(f".{alias.name}" for alias in node.names
                                                           if node.module == "pecunia"))
                self.assertLessEqual(imported, {"__future__", "re", "secrets", "unicodedata", "dataclasses", "json",
                                                "datetime", "sqlcipher3", "pecunia.storage", "pecunia._validation"}
                                     | ({"pecunia.ledger"} if path.name == "settings.py" else set()))


if __name__ == "__main__":
    unittest.main()
