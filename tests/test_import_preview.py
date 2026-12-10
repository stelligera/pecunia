"""Tests of the duplicate classification of an import (`pecunia.import_preview.preview_import_duplicates`).
 Read only: no movement, batch or revision is ever written.

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_import_preview -v

Real encrypted profiles come from `tests/test_transfers.py` (Checking, Wallet, Card; one manual expense "Groceries"
on Checking, 2026-11-20, -12.50 EUR). Import batches and imported movements are written with test-only SQL through
 `storage.write`, so these fixtures do not depend on the import confirmation. Bank files are synthetic CSV/XLSX built in
 memory.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
import unittest
from types import SimpleNamespace

from pecunia import import_preview, ledger, settings
from pecunia.settings import CategoryInput, ProductInput, ProductLayout, RuleInput
from pecunia.import_preview import EXISTING, NEW, POSSIBLE, import_key, normalize_description, preview_import_duplicates
from pecunia.storage import StorageError
from tests.test_delete_preview import RecordingConnection
from tests.test_import_inspect import workbook_bytes
from tests.test_import_mapping import csv_file, model as mapping_model
from tests.test_transfers import LinkTestCase

HEADER = "Data;Descrizione;Importo"
OLD_TIME = "2026-11-21T09:00:00Z"


class PendingKeyCounts(unittest.TestCase):
    def test_matches_previous_oracle_with_exclusions_and_shared_matches(self):
        for keys, pending, matches, available in (
            (["a", "b", "a", "c"], [0, 1, 2, 3], {0: None, 1: None}, {"a": {"x"}, "b": {"x"}}),
            (["a", "a", "b"], [1, 2], {}, {}),
            (["a", "b", "c"], [0, 1, 2], {0: None}, {"a": {"x"}, "c": {"y", "z"}}),
            ([], [], {}, {}),
        ):
            candidates = [SimpleNamespace(source_row=i+2) for i in range(len(keys))]
            expected = []
            for key in dict.fromkeys(keys[i] for i in pending):
                rows = [i for i in pending if keys[i] == key]
                count = len(available.get(key, set()))
                possible = sum(i in matches for i in rows)
                if len(rows) != count or possible != min(len(rows), count):
                    expected.append(import_preview.KeyCount(key, candidates[rows[0]].source_row,
                                                            len(rows), count, possible))
            self.assertEqual(import_preview._count_pending_keys(keys, pending, matches, available, candidates), expected)

    def test_distinct_keys_are_read_once_at_full_row_budget(self):
        class MeasuredKeys(list):
            reads = 0
            def __getitem__(self, index):
                self.reads += 1
                return super().__getitem__(index)
        count = 50_000
        keys = MeasuredKeys(str(i) for i in range(count))
        candidates = [SimpleNamespace(source_row=i+1) for i in range(count)]
        result = import_preview._count_pending_keys(keys, range(count), {}, {}, candidates)
        self.assertEqual(keys.reads, count)
        self.assertEqual(len(result), count)
        self.assertEqual([row.first_source_row for row in result], list(range(1, count+1)))


def model(**changes):
    """The mapping test model with the explicit ";" separator: with "auto", the mapping rightly refuses a file whose
    amounts
    use the decimal comma, because both ";" and "," look like separators."""
    changes.setdefault("delimiter", ";")
    return mapping_model(**changes)


def statement(*rows: str) -> bytes:
    """A synthetic CSV statement: rows are 'DD/MM/YYYY;description;amount' (comma decimals)."""
    return csv_file(HEADER, *rows)


class PreviewTestCase(LinkTestCase):
    # Test-only SQL, so the fixtures do not depend on the import confirmation

    def batch(self, data: bytes, *, sheet: str | None = None, file_name: str = "statement.csv") -> str:
        batch_id = secrets.token_hex(16)
        self.fixture([("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name, created_count)"
                       " VALUES (?, ?, ?, ?, ?, 1)", (batch_id, OLD_TIME, file_name, hashlib.sha256(data).hexdigest(),
                                                      sheet))])
        return batch_id

    def imported(self, batch_id: str, product_id: str, amount: int, *, date: str, row: int, description: str,
                 key: str | None = None) -> str:
        """An Income/Expense created by `batch_id` from `row` (signed `amount`); `key` defaults to the duplicate key."""
        movement_id = secrets.token_hex(16)
        key = key or import_key(product_id, date, amount, description)
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, import_batch_id,"
                       " source_row, import_key, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (movement_id, product_id, date, "income" if amount > 0 else "expense", amount, description,
                        batch_id, row, key, OLD_TIME, OLD_TIME))])
        return movement_id

    def manual(self, product_id: str, amount: int, *, date: str, description: str, note: str = "",
               category_id: str | None = None) -> str:
        return self.movement(product_id, "income" if amount > 0 else "expense", abs(amount), date=date,
                             description=description, note=note, category_id=category_id)

    def edit(self, movement_id: str, **changes) -> None:
        row = self.row(movement_id)
        values = {"product_id": row["product_id"], "kind": row["kind"], "amount_minor": abs(row["amount_minor"]),
                  "date": row["date"], "description": row["description"]}
        values.update(changes)
        ledger.save_movement(self.db, self.revision, movement_id=movement_id, **values)

    # The operation under test

    def preview(self, data: bytes, *, product_id: str | None = None, file_name: str = "statement.csv",
                **arguments) -> import_preview.ImportDuplicatePreview:
        """Run the preview; it must change nothing, leave no transaction open and keep every bank row visible."""
        arguments.setdefault("model", model())
        before = self.snapshot()
        result = preview_import_duplicates(self.db, data, file_name=file_name, product_id=product_id or self.checking,
                                           **arguments)
        self.assertEqual(self.snapshot(), before, "the preview changed data")
        self.assertFalse(self.db.in_transaction, "the preview left a transaction open")
        self.assertEqual(result.revision, self.revision)
        application = result.application
        self.assertEqual([r.source_row for r in result.rows], [c.source_row for c in application.candidates])
        self.assertEqual([r.candidate for r in result.rows], list(application.candidates))  # nothing reinterpreted
        self.assertEqual((result.existing_count, result.possible_count, result.new_count),
                         tuple(sum(r.classification == c for r in result.rows) for c in (EXISTING, POSSIBLE, NEW)))
        self.assertEqual(result.invalid_row_count, len({i.source_row for i in application.row_issues}))
        self.assertEqual(result.has_importable_rows, result.possible_count + result.new_count > 0)
        for row in result.rows:  # suggested selection: information only
            expected = {EXISTING: (False, False, False), POSSIBLE: (False, True, True), NEW: (True, True, False)}
            # Getattr keeps the comparison readable if the field is missing
            contended = getattr(row, "matching_contended", False)
            wanted = (False, True, True) if contended else expected[row.classification]
            self.assertEqual((row.selected, row.selectable, row.needs_confirmation), wanted)
            self.assertEqual(row.transaction_id is None, row.classification == NEW)
            if contended:
                self.assertEqual(row.classification, NEW)
        used = [r.transaction_id for r in result.rows if r.transaction_id]
        self.assertEqual(len(used), len(set(used)), "one movement justified two rows")
        return result

    def assertPreviewRefused(self, code: str, data, field: str | None = None, **arguments) -> StorageError:
        arguments.setdefault("model", model())
        arguments.setdefault("product_id", self.checking)
        arguments.setdefault("file_name", "statement.csv")
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            preview_import_duplicates(self.db, data, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused preview changed data")
        self.assertFalse(self.db.in_transaction, "a refused preview left a transaction open")
        return caught.exception

    @staticmethod
    def classes(result) -> list[tuple[int, str, str | None]]:
        return [(r.source_row, r.classification, r.transaction_id) for r in result.rows]


class TechnicalIdentity(PreviewTestCase):
    def test_the_same_row_of_the_same_file_and_product_is_existing(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50", "21/11/2026;Stipendio;1500,00", "22/11/2026;Pane;-2,00")
        batch = self.batch(data, file_name="first-name.csv")
        coffee = self.imported(batch, self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        salary = self.imported(batch, self.checking, 150000, date="2026-11-21", row=3, description="Stipendio")
        result = self.preview(data, file_name="another-name.csv")  # same bytes, other name: same identity
        self.assertEqual(self.classes(result), [(2, EXISTING, coffee), (3, EXISTING, salary), (4, NEW, None)])
        self.assertEqual([r.matched_by for r in result.rows], ["file_row", "file_row", None])
        self.assertEqual((result.application.sha256, result.product_id), (hashlib.sha256(data).hexdigest(), self.checking))
        # Edited after the import (description, amount, date): the technical identity still holds.
        self.edit(coffee, description="Caffè al bar", amount_minor=999, date="2026-10-01")
        self.assertEqual(self.classes(self.preview(data))[0], (2, EXISTING, coffee))

    def test_same_hash_but_other_sheet_row_or_product_is_not_existing(self) -> None:
        rows = [["Data", "Descrizione", "Importo"], ["21/11/2026", "Caffè", "-1,50"], ["22/11/2026", "Pane", "-2,00"]]
        book = workbook_bytes({"Conto": rows, "Carta": rows})
        batch = self.batch(book, sheet="Conto", file_name="b.xlsx")
        on_conto = self.imported(batch, self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        other_sheet = self.preview(book, file_name="b.xlsx", sheet_name="Carta")
        self.assertEqual(self.classes(other_sheet), [(2, POSSIBLE, on_conto), (3, NEW, None)])  # by key only
        same_sheet = self.preview(book, file_name="b.xlsx", sheet_name="Conto")
        self.assertEqual(self.classes(same_sheet), [(2, EXISTING, on_conto), (3, NEW, None)])
        self.assertEqual(self.classes(self.preview(book, file_name="b.xlsx", sheet_name="Conto", product_id=self.card)),
                         [(2, NEW, None), (3, NEW, None)])  # another product: neither identity nor key
        # The movement moved to Card: no longer this product's row; on Card it is existing again.
        self.edit(on_conto, product_id=self.card)
        self.assertEqual(self.classes(self.preview(book, file_name="b.xlsx", sheet_name="Conto"))[0], (2, NEW, None))
        self.assertEqual(self.classes(self.preview(book, file_name="b.xlsx", sheet_name="Conto",
                                                   product_id=self.card))[0], (2, EXISTING, on_conto))

    def test_csv_sheet_is_null_and_rows_must_match_exactly(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50", "22/11/2026;Pane;-2,00")
        named = self.batch(data, sheet="Nov")  # same hash with a sheet name: not the CSV import (NULL)
        shifted = self.imported(named, self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        result = self.preview(data)
        self.assertEqual(self.classes(result), [(2, POSSIBLE, shifted), (3, NEW, None)])
        real = self.batch(data)
        wrong_row = self.imported(real, self.checking, -200, date="2026-11-22", row=2, description="Pane")
        result = self.preview(data)  # row 2 of the batch is "Pane" now: row 2 is existing by position, not by text
        self.assertEqual(self.classes(result), [(2, EXISTING, wrong_row), (3, NEW, None)])

    def test_a_deleted_row_or_an_empty_batch_is_no_proof(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50")
        batch = self.batch(data)  # a batch without movements
        self.assertEqual(self.classes(self.preview(data)), [(2, NEW, None)])
        coffee = self.imported(batch, self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        twin = self.manual(self.checking, -150, date="2026-11-21", description="caffè")
        ledger.confirm_delete_movements(self.db, self.revision, ids=[coffee], as_of_date=_today())
        self.assertEqual(self.classes(self.preview(data)), [(2, POSSIBLE, twin)])

    def test_an_existing_movement_is_not_used_again_as_possible(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50", "21/11/2026;Caffè;-1,50")
        batch = self.batch(data)
        first = self.imported(batch, self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        result = self.preview(data)
        self.assertEqual(self.classes(result), [(2, EXISTING, first), (3, NEW, None)])
        # The existing movement is out of the counting: row 3 has 1 file row against 0 available movements.
        self.assertEqual([(k.first_source_row, k.file_count, k.database_count, k.possible_count)
                          for k in result.key_counts], [(3, 1, 0, 0)])
        result = self.preview(statement("21/11/2026;Caffè;-1,50"))  # another file: the same movement is possible
        self.assertEqual(self.classes(result), [(2, POSSIBLE, first)])


class OccurrenceCounting(PreviewTestCase):
    def test_overlapping_statements_count_each_occurrence_once(self) -> None:
        january = statement("15/01/2026;Affitto;-800,00", "10/02/2026;Affitto;-800,00", "21/11/2026;Stipendio;1500,00")
        batch = self.batch(january, file_name="jan-nov.csv")
        feb = self.imported(batch, self.checking, -80000, date="2026-02-10", row=3, description="Affitto")
        nov = self.imported(batch, self.checking, 150000, date="2026-11-21", row=4, description="Stipendio")
        february = statement("10/02/2026;AFFITTO;-800,00", "21/11/2026;Stipendio;1500,00", "21/11/2026;Bonus;200,00",
                             "21/11/2026;Stipendio  novembre;1500,00")
        result = self.preview(february, file_name="feb-nov.csv")
        self.assertEqual(self.classes(result), [(2, POSSIBLE, feb), (3, POSSIBLE, nov), (4, NEW, None), (5, NEW, None)])
        self.assertEqual([r.matched_by for r in result.rows], ["current_values", "current_values", None, None])
        self.assertEqual(result.existing_count, 0)  # another file: never existing by similarity

    def test_identical_rows_count_against_available_movements(self) -> None:
        coffee = "21/11/2026;Caffè;-1,50"
        first = self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        result = self.preview(statement(coffee, coffee))
        self.assertEqual(self.classes(result), [(2, POSSIBLE, first), (3, NEW, None)])
        key = import_key(self.checking, "2026-11-21", -150, "Caffè")
        self.assertEqual([(k.import_key, k.first_source_row, k.file_count, k.database_count, k.possible_count)
                          for k in result.key_counts], [(key, 2, 2, 1, 1)])
        second = self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        result = self.preview(statement(coffee, coffee))
        self.assertEqual(self.classes(result), [(2, POSSIBLE, min(first, second)), (3, POSSIBLE, max(first, second))])
        self.assertFalse(result.key_counts)  # n_file = n_db: nothing to show
        result = self.preview(statement(coffee, coffee, coffee))
        self.assertEqual([c for _, c, _ in self.classes(result)], [POSSIBLE, POSSIBLE, NEW])
        self.assertEqual([(k.file_count, k.database_count, k.possible_count) for k in result.key_counts], [(3, 2, 2)])

    def test_source_order_decides_even_when_rows_are_not_sorted(self) -> None:
        bread = self.manual(self.checking, -200, date="2026-11-20", description="Pane")
        coffee = self.manual(self.checking, -150, date="2026-11-22", description="Caffè")
        data = statement("22/11/2026;Caffè;-1,50", "20/11/2026;Pane;-2,00", "22/11/2026;Caffè;-1,50",
                         "20/11/2026;Pane;-2,00", "19/11/2026;Latte;-1,00")
        self.assertEqual(self.classes(self.preview(data)), [(2, POSSIBLE, coffee), (3, POSSIBLE, bread), (4, NEW, None),
                                                            (5, NEW, None), (6, NEW, None)])


class MatchingKey(PreviewTestCase):
    def test_normalisation_sign_date_and_product(self) -> None:
        fullwidth = "".join(chr(0xFF21 + ord(c) - ord("A")) for c in "POS")  # "ＰＯＳ"
        cases = [
            ("01/11/2026;" + fullwidth + " BAR;-3,00", self.manual(self.checking, -300, date="2026-11-01",
                                                                  description="pos bar")),
            ("02/11/2026;STRASSE;-4,00", self.manual(self.checking, -400, date="2026-11-02",
                                                     description="Stra" + chr(0xDF) + "e")),
            ("03/11/2026;  Rossi\t" + chr(0xA0) + " Mario ;-5,00", self.manual(self.checking, -500, date="2026-11-03",
                                                                               description="Rossi Mario")),
        ]
        self.manual(self.checking, 600, date="2026-11-04", description="Rimborso")  # +6: the sign differs
        self.manual(self.wallet, -700, date="2026-11-05", description="Cena")  # another product
        self.manual(self.checking, -800, date="2026-11-07", description="Cinema")  # another day
        data = statement(*[line for line, _ in cases], "04/11/2026;Rimborso;-6,00", "05/11/2026;Cena;-7,00",
                         "06/11/2026;Cinema;-8,00")
        result = self.preview(data, model=model(delimiter=";"))  # a tab inside a description: no auto guess
        self.assertEqual(self.classes(result), [(2, POSSIBLE, cases[0][1]), (3, POSSIBLE, cases[1][1]),
                                                (4, POSSIBLE, cases[2][1]), (5, NEW, None), (6, NEW, None), (7, NEW, None)])
        self.assertEqual(result.rows[0].candidate.description, fullwidth + " BAR")  # the original text is kept

    def test_categories_notes_manual_movements_and_transfer_sides(self) -> None:
        tagged = self.manual(self.checking, -900, date="2026-11-08", description="Spesa", note="nota",
                             category_id=self.food)
        saved = self.transfer(amount_minor=2500, date="2026-11-24", description="To the wallet")  # Checking -25.00
        data = statement("08/11/2026;Spesa;-9,00", "24/11/2026;to the  WALLET;-25,00", "24/11/2026;To the wallet;25,00",
                         "20/11/2026;Groceries;-12,50")
        self.assertEqual(self.classes(self.preview(data)), [(2, POSSIBLE, tagged), (3, POSSIBLE, saved.out_id),
                                                            (4, NEW, None), (5, POSSIBLE, self.expense_id)])

    def test_the_key_encoding_is_canonical_json_hashed_with_sha256(self) -> None:
        spaced = "  " + chr(0xFF21) + chr(0xFF22) + chr(0xA0) + " c	d  "  # full-width AB, no-break space, tab
        self.assertEqual(normalize_description(spaced), "ab c d")
        text = json.dumps(["a" * 32, "2026-11-21", -150, "caffè"], ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(text, '["' + "a" * 32 + '","2026-11-21",-150,"caff' + chr(0xE8) + '"]')
        expected = hashlib.sha256(text.encode("utf-8")).hexdigest()
        self.assertEqual(import_key("a" * 32, "2026-11-21", -150, "  CAFF" + chr(0xC8) + " "), expected)
        self.assertNotEqual(import_key("a" * 32, "2026-11-21", 150, "caffè"), expected)
        # No ambiguous concatenation: moving a separator between fields changes the key.
        self.assertNotEqual(import_key("a" * 32, "2026-11-21", -15, "0caffè"), import_key("a" * 32, "2026-11-21", -150,
                                                                                          "caffè"))
        for bad in (True, 1.5, "150"):
            with self.subTest(amount=bad), self.assertRaises(StorageError):
                import_key("a" * 32, "2026-11-21", bad, "caffè")


class HistoricImportKey(PreviewTestCase):
    def test_an_edited_imported_movement_is_found_by_its_import_key(self) -> None:
        old = statement("21/11/2026;Caffè;-1,50")
        moved = self.imported(self.batch(old), self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        self.edit(moved, description="Colazione con Anna")  # current values no longer match
        result = self.preview(statement("21/11/2026;CAFFÈ;-1,50", "21/11/2026;Caffè;-1,50"))  # another file
        self.assertEqual(self.classes(result), [(2, POSSIBLE, moved), (3, NEW, None)])
        self.assertEqual(result.rows[0].matched_by, "import_key")
        self.assertEqual([(k.file_count, k.database_count) for k in result.key_counts], [(2, 1)])

    def test_current_and_historic_key_equal_count_once(self) -> None:
        unchanged = self.imported(self.batch(statement("x")), self.checking, -150, date="2026-11-21", row=2,
                                  description="Caffè")
        result = self.preview(statement("21/11/2026;Caffè;-1,50", "21/11/2026;Caffè;-1,50"))
        self.assertEqual(self.classes(result), [(2, POSSIBLE, unchanged), (3, NEW, None)])
        self.assertEqual(result.rows[0].matched_by, "current_values")

    def test_competition_between_keys_never_uses_a_movement_twice(self) -> None:
        # M: current key A ("Cena") and historic key B ("Pranzo"). N: current key B. Rows: B first, then A.
        m = self.imported(self.batch(statement("y")), self.checking, -1000, date="2026-11-21", row=2,
                          description="Pranzo")
        self.edit(m, description="Cena")
        n = self.manual(self.checking, -1000, date="2026-11-21", description="Pranzo")
        result = self.preview(statement("21/11/2026;Pranzo;-10,00", "21/11/2026;Cena;-10,00"))
        self.assertEqual(self.classes(result), [(2, POSSIBLE, n), (3, POSSIBLE, m)])  # current values preferred
        # Without N, row 2 takes M by its import key (source order first) and row 3 finds nothing left.
        ledger.confirm_delete_movements(self.db, self.revision, ids=[n], as_of_date=_today())
        result = self.preview(statement("21/11/2026;Pranzo;-10,00", "21/11/2026;Cena;-10,00"))
        self.assertEqual(self.classes(result), [(2, POSSIBLE, m), (3, NEW, None)])
        self.assertEqual(result.rows[0].matched_by, "import_key")
        self.assertEqual(sorted((k.first_source_row, k.file_count, k.database_count, k.possible_count)
                                for k in result.key_counts), [(3, 1, 1, 0)])  # shown: the movement went to row 2


class RowsIssuesAndWarnings(PreviewTestCase):
    def test_invalid_rows_and_warnings_stay_visible(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50", "31/02/2026;Errata;-1,00", "21/11/2026;Zero;0",
                         '22/11/2026;"riga\nnuova";-2,00')
        manual = self.manual(self.checking, -200, date="2026-11-22", description="riga nuova")
        result = self.preview(data)
        self.assertEqual(self.classes(result), [(2, NEW, None), (5, POSSIBLE, manual)])
        self.assertEqual([(i.source_row, i.problem) for i in result.application.row_issues],
                         [(3, "date.invalid"), (4, "amount.zero")])
        self.assertEqual(result.invalid_row_count, 2)
        self.assertIn("currency.column_missing", result.application.warnings)
        legacy = ("Valuta;Descrizione;Importo\n21/11/2026;Caff" + chr(0xE8) + ";-1,50\n").encode("windows-1252")
        result = self.preview(legacy, model=model(columns={"date": "Valuta", "amount": "Importo"}))
        self.assertEqual(set(result.application.warnings) & {"csv.encoding_fallback_windows_1252",
                                                             "date.header_looks_like_value_date"},
                         {"csv.encoding_fallback_windows_1252", "date.header_looks_like_value_date"})

    def test_no_importable_rows_is_explicit(self) -> None:
        result = self.preview(statement("31/02/2026;Errata;-1,00"))
        self.assertEqual((result.rows, result.has_importable_rows, result.invalid_row_count), ((), False, 1))
        data = statement("21/11/2026;Caffè;-1,50")
        self.imported(self.batch(data), self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        result = self.preview(data)
        self.assertEqual((result.existing_count, result.has_importable_rows), (1, False))

    def test_file_and_model_errors_come_from_inspection_and_mapping(self) -> None:
        self.assertPreviewRefused("data.invalid", csv_file("Data;Descrizione,Importo", "01/11/2026;S,-1",
                                                           "02/11/2026;S,-2"), "model.delimiter",
                                  model=model(delimiter="auto"))
        self.assertPreviewRefused("import.unreadable", b"junk", file_name="b.xlsx")
        self.assertPreviewRefused("import.limits", (HEADER + "\n").encode() + b"01/11/2026;S;-1\n" * 50_000)
        self.assertPreviewRefused("data.invalid", b"", "file_bytes")
        self.assertPreviewRefused("data.invalid", True, "file_bytes")
        currency = model(currency_headers=["Divisa"])
        self.assertPreviewRefused("import.currency_mismatch", csv_file(HEADER + ";Divisa", "01/11/2026;S;-1;GBP"),
                                  model=currency)  # the profile is EUR: read from the profile itself
        self.assertEqual(self.preview(csv_file(HEADER + ";Divisa", "01/11/2026;S;-1;EUR"),
                                      model=currency).rows[0].candidate.currency, "EUR")


class InputsAndSnapshot(PreviewTestCase):
    def test_bad_products_and_an_open_transaction_are_refused(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50")
        for value in ("", "ABC", None, True, 7, self.checking.upper()):
            with self.subTest(product_id=value):
                self.assertPreviewRefused("data.invalid", data, "product_id", product_id=value)
        self.assertPreviewRefused("data.invalid", data, "product_id", product_id=secrets.token_hex(16))
        self.db.execute("BEGIN")
        try:
            with self.assertRaises(StorageError) as caught:
                preview_import_duplicates(self.db, data, file_name="s.csv", model=model(), product_id=self.checking)
            self.assertEqual(caught.exception.code, "internal")
        finally:
            self.db.execute("ROLLBACK")

    def test_only_select_statements_in_one_snapshot_whatever_the_size(self) -> None:
        for _ in range(3):
            self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        counts = []
        for rows in (1, 40):
            statements: list[str] = []
            data = statement(*["21/11/2026;Caffè;-1,50"] * rows)
            result = preview_import_duplicates(RecordingConnection(self.db, statements), data, file_name="s.csv",
                                               model=model(), product_id=self.checking)
            verbs = [sql.split()[0].upper() for sql in statements]
            self.assertEqual((verbs[0], verbs[-1]), ("BEGIN", "ROLLBACK"))
            self.assertEqual(set(verbs[1:-1]), {"SELECT"})
            self.assertEqual(result.revision, self.revision)
            counts.append(len(statements))
        self.assertEqual(counts[0], counts[1], "the number of queries grew with the rows")
        self.assertFalse(self.db.in_transaction)

    def test_the_encrypted_file_is_unchanged(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50", "31/02/2026;Errata;-1,00")
        self.imported(self.batch(data), self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        path = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.db.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.db = self.open()
        self.preview(data)
        self.assertPreviewRefused("data.invalid", data, "product_id", product_id=secrets.token_hex(16))
        self.db.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.db = self.open()

    def test_many_repeated_and_overlapping_rows(self) -> None:
        self.fixture([("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, created_at,"
                       " updated_at) VALUES (?, ?, ?, 'expense', -150, 'Caffè', ?, ?)",
                       (secrets.token_hex(16), self.checking, f"2026-11-{1 + n % 20:02d}", OLD_TIME, OLD_TIME))
                      for n in range(1000)])
        rows = [f"{1 + n % 25:02d}/11/2026;Caffè;-1,50" for n in range(3000)]
        started = time.perf_counter()
        result = self.preview(statement(*rows))
        elapsed = time.perf_counter() - started
        self.assertEqual((result.possible_count, result.new_count), (1000, 2000))
        self.assertEqual(len(result.key_counts), 25)  # 20 days with 50 movements and 120 rows, 5 days without
        print(f"\n[info] 3000 rows against 1000 movements: {elapsed:.2f} s", end=" ")


class ModelProductType(PreviewTestCase):
    """`model.product_type`, when set, must equal the CURRENT type of the selected product."""

    def set_checking_type(self, product_type: str) -> None:
        settings.save_settings(self.db, self.revision, product_layout=ProductLayout(
            groups=[], ungrouped_position=0, ungrouped_products=[
                ProductInput(id=self.checking, name="Checking", type=product_type, opening_date="2026-01-01",
                             opening_balance_minor=100_000),
                ProductInput(id=self.wallet, name="Wallet", type="wallet"),
                ProductInput(id=self.card, name="Card", type="prepaid_card")]))

    def test_universal_compatible_and_incompatible_models(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50")
        for product_id in (self.checking, self.wallet, self.card):  # None: any existing product
            with self.subTest(universal=product_id):
                self.assertEqual(len(self.preview(data, product_id=product_id, model=model(product_type=None)).rows), 1)
        self.assertEqual(len(self.preview(data, model=model(product_type="checking")).rows), 1)
        for product_id, product_type in ((self.wallet, "checking"), (self.checking, "wallet"),
                                         (self.card, "cash"), (self.checking, "prepaid_card")):
            with self.subTest(product=product_id, model_type=product_type):
                self.assertPreviewRefused("data.invalid", data, "model.product_type", product_id=product_id,
                                          model=model(product_type=product_type))
        self.assertPreviewRefused("data.invalid", data, "product_id", product_id=secrets.token_hex(16),
                                  model=model(product_type="checking"))
        self.assertPreviewRefused("data.invalid", data, "model.product_type", model=model(product_type="bank"))

    def test_the_current_type_decides_not_the_type_when_the_model_was_made(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50")
        self.set_checking_type("cash")
        self.assertPreviewRefused("data.invalid", data, "model.product_type", model=model(product_type="checking"))
        self.assertEqual(len(self.preview(data, model=model(product_type="cash")).rows), 1)


class ContendedMatches(PreviewTestCase):
    """A row left `new` because a movement matching its key was taken by a row of ANOTHER key is not
    preselected and says so; the ordinary surplus of one key (two coffees, one movement) is unchanged."""

    def contended_movement(self) -> str:
        """M: imported as "Pranzo" (historic key K_old), then edited to "Cena" (current key K_new)."""
        movement = self.imported(self.batch(statement("old file")), self.checking, -1000, date="2026-11-21", row=2,
                                 description="Pranzo")
        self.edit(movement, description="Cena")
        return movement

    def test_both_orders_leave_no_silently_preselected_row(self) -> None:
        m = self.contended_movement()
        for rows, expected in ((("Pranzo", "Cena"), [(2, POSSIBLE, m), (3, NEW, None)]),
                               (("Cena", "Pranzo"), [(2, POSSIBLE, m), (3, NEW, None)])):
            with self.subTest(order=rows):
                result = self.preview(statement(*[f"21/11/2026;{text};-10,00" for text in rows]))
                self.assertEqual(self.classes(result), expected)
                self.assertEqual([(r.selected, r.needs_confirmation) for r in result.rows], [(False, True), (False, True)])
                self.assertEqual([(r.matching_contended, r.contended_transaction_ids) for r in result.rows],
                                 [(False, ()), (True, (m,))])
                self.assertEqual((result.new_count, result.contended_row_count), (1, 1))

    def test_two_movements_resolving_both_keys_raise_nothing(self) -> None:
        m = self.contended_movement()
        n = self.manual(self.checking, -1000, date="2026-11-21", description="Pranzo")
        result = self.preview(statement("21/11/2026;Pranzo;-10,00", "21/11/2026;Cena;-10,00"))
        self.assertEqual(self.classes(result), [(2, POSSIBLE, n), (3, POSSIBLE, m)])
        self.assertEqual((result.contended_row_count, [r.matching_contended for r in result.rows]), (0, [False, False]))

    def test_the_two_coffees_surplus_is_not_a_contention(self) -> None:
        first = self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        result = self.preview(statement("21/11/2026;Caffè;-1,50", "21/11/2026;Caffè;-1,50"))
        self.assertEqual(self.classes(result), [(2, POSSIBLE, first), (3, NEW, None)])
        self.assertEqual([(r.selected, r.matching_contended) for r in result.rows], [(False, False), (True, False)])

    def test_a_same_key_row_after_a_contention_is_flagged_too(self) -> None:
        # Two "Cena" rows: the first takes N (current values); the second could have had M, taken by "Pranzo".
        m = self.contended_movement()
        n = self.manual(self.checking, -1000, date="2026-11-21", description="Cena")
        result = self.preview(statement("21/11/2026;Pranzo;-10,00", "21/11/2026;Cena;-10,00", "21/11/2026;Cena;-10,00"))
        self.assertEqual(self.classes(result), [(2, POSSIBLE, m), (3, POSSIBLE, n), (4, NEW, None)])
        self.assertEqual([r.contended_transaction_ids for r in result.rows], [(), (), (m,)])
        key = import_key(self.checking, "2026-11-21", -1000, "Cena")
        self.assertIn((key, 2, 2, 1), [(k.import_key, k.file_count, k.database_count, k.possible_count)
                                       for k in result.key_counts])  # M counted for both keys, used once

    def test_existing_identity_sheets_products_and_invalid_rows_raise_no_false_contention(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50", "21/11/2026;Tè;-1,50", "31/02/2026;Errata;-1,50")
        coffee = self.imported(self.batch(data), self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        self.edit(coffee, description="Tè")  # its current values now match row 3, but it is row 2's own movement
        self.manual(self.wallet, -150, date="2026-11-21", description="Tè")  # another product
        result = self.preview(data)
        self.assertEqual(self.classes(result), [(2, EXISTING, coffee), (3, NEW, None)])
        self.assertEqual([(r.selected, r.matching_contended) for r in result.rows], [(False, False), (True, False)])
        self.assertEqual(result.invalid_row_count, 1)

    def test_deterministic(self) -> None:
        self.contended_movement()
        data = statement("21/11/2026;Cena;-10,00", "21/11/2026;Pranzo;-10,00")
        self.assertEqual(self.preview(data), self.preview(data))


class SuggestedCategories(PreviewTestCase):
    """Category suggestion: the first rule (by position) whose normalized pattern is in the normalized description
    proposes a
    category. Proposal only: nothing is written, the bank category and the note are not used."""

    def setUp(self) -> None:
        super().setUp()
        settings.save_settings(self.db, self.revision, categories=[
            CategoryInput(id=self.food, name="Food"), CategoryInput(id=self.salary, name="Salary"),
            CategoryInput(name="Bar")])
        self.bar = self.id_of("categories", "Bar")

    def set_rules(self, *rules: tuple[str, str]) -> list[str]:
        settings.save_settings(self.db, self.revision, rules=[RuleInput(pattern=p, category_id=c) for p, c in rules])
        return [row[0] for row in self.db.execute("SELECT id FROM rules ORDER BY position")]

    @staticmethod
    def suggestions(result) -> list[tuple[int, str | None, str | None]]:
        return [(r.source_row, r.suggested_category_id, r.matched_rule_id) for r in result.rows]

    def test_first_rule_wins_and_order_matters(self) -> None:
        data = statement("21/11/2026;CAFFÈ al Bar;-1,50", "21/11/2026;Stipendio;1500,00")
        bar_rule, coffee_rule = self.set_rules(("bar", self.bar), ("caffe", self.food))
        self.assertEqual(self.suggestions(self.preview(data)), [(2, self.bar, bar_rule), (3, None, None)])
        coffee_rule, bar_rule = self.set_rules(("caffe", self.food), ("bar", self.bar))
        self.assertEqual(self.suggestions(self.preview(data)), [(2, self.food, coffee_rule), (3, None, None)])

    def test_unicode_case_and_accent_normalisation(self) -> None:
        cafe, street, wide = self.set_rules(("Café", self.bar), ("strasse", self.food), ("pos", self.salary))
        fullwidth = "".join(chr(0xFF21 + ord(c) - ord("A")) for c in "POS")
        data = statement("21/11/2026;CAFE" + chr(0x301) + " centrale;-1,00", "21/11/2026;Stra" + chr(0xDF) + "e 3;-2,00",
                         "21/11/2026;" + fullwidth + " 44;-3,00", "21/11/2026;Cafeteria;-4,00", "21/11/2026;Nulla;-5,00")
        self.assertEqual(self.suggestions(self.preview(data)), [(2, self.bar, cafe), (3, self.food, street),
                                                                (4, self.salary, wide), (5, self.bar, cafe),
                                                                (6, None, None)])

    def test_bank_category_and_note_are_not_used(self) -> None:
        self.set_rules(("food", self.food))
        rich = model(columns={"date": "Data", "amount": "Importo", "category": "Categoria", "note": "Note"})
        data = csv_file("Data;Descrizione;Importo;Categoria;Note", "21/11/2026;Pane;-1,00;Food;food")
        result = self.preview(data, model=rich)
        self.assertEqual((result.rows[0].candidate.bank_category, result.rows[0].suggested_category_id), ("Food", self.food))
        self.assertIsNone(result.rows[0].matched_rule_id)  # Name fallback is not a rule match on bank text or note.

    def test_deleted_category_removes_its_rules_and_the_next_rule_wins(self) -> None:
        bar_rule, coffee_rule = self.set_rules(("bar", self.bar), ("caffe", self.food))
        settings.save_settings(self.db, self.revision, categories=[CategoryInput(id=self.food, name="Food"),
                                                                    CategoryInput(id=self.salary, name="Salary")])
        result = self.preview(statement("21/11/2026;Caffe bar;-1,50"))
        self.assertEqual(self.suggestions(result), [(2, self.food, coffee_rule)])

    def test_a_rule_without_its_category_refuses_the_preview(self) -> None:
        # Only reachable with damaged data (the schema cascades the deletion): no invalid reference is proposed.
        self.db.execute("PRAGMA foreign_keys = OFF")
        try:
            self.fixture([("INSERT INTO rules (id, position, pattern, category_id) VALUES (?, 0, 'x', ?)",
                           (secrets.token_hex(16), secrets.token_hex(16)))])
        finally:
            self.db.execute("PRAGMA foreign_keys = ON")
        self.assertPreviewRefused("profile.damaged", statement("21/11/2026;Caffè;-1,50"))

    def test_a_pattern_empty_after_normalisation_matches_nothing(self) -> None:
        self.set_rules((chr(0x301), self.bar), ("caf", self.food))  # a lone combining accent: NFKD minus marks = ""
        rule_ids = [row[0] for row in self.db.execute("SELECT id FROM rules ORDER BY position")]
        self.assertEqual(self.suggestions(self.preview(statement("21/11/2026;Caffè;-1,50"))),
                         [(2, self.food, rule_ids[1])])

    def test_proposals_for_possible_and_new_only_never_for_existing(self) -> None:
        coffee_rule, = self.set_rules(("caff", self.food))
        data = statement("21/11/2026;Caffè;-1,50", "21/11/2026;Caffè;-1,50", "22/11/2026;Caffè;-1,50")
        first = self.imported(self.batch(data), self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        twin = self.manual(self.checking, -150, date="2026-11-21", description="caffè")
        result = self.preview(data)
        self.assertEqual(self.classes(result), [(2, EXISTING, first), (3, POSSIBLE, twin), (4, NEW, None)])
        self.assertEqual(self.suggestions(result), [(2, None, None), (3, self.food, coffee_rule),
                                                    (4, self.food, coffee_rule)])
        self.assertIsNone(self.row(twin)["category_id"])  # the existing movement keeps no category: nothing written


def _today() -> str:
    from datetime import date
    return date.today().isoformat()


if __name__ == "__main__":
    unittest.main()
