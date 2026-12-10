"""Tests of the model application (`pecunia.import_mapping.apply_import_model`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_import_mapping -v

Every file is synthetic and built in memory (CSV text, XLSX written with openpyxl); the models are
`settings.ImportModelInput` values, never saved. No database, no file on disk.
"""

from __future__ import annotations

import ast
import io
import re
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import openpyxl
from openpyxl.utils.datetime import CALENDAR_MAC_1904

from pecunia import import_mapping
from pecunia.import_mapping import MovementCandidate, RowIssue, apply_import_model
from pecunia.settings import ImportModelInput
from pecunia.storage import StorageError
from tests.test_import_inspect import rewrite_part, workbook_bytes


def model(**changes) -> ImportModelInput:
    fields = {"name": "Bank", "columns": {"date": "Data", "amount": "Importo"}, "description_headers": ["Descrizione"],
              "currency_headers": [], "sheet_names": [], "header_row": None, "amount_mode": "signed",
              "delimiter": "auto", "decimal": "auto", "date_format": "dmy"}
    fields.update(changes)
    return ImportModelInput(**fields)


def csv_file(*lines: str, encoding: str = "utf-8") -> bytes:
    return ("\n".join(lines) + "\n").encode(encoding)


class MappingTestCase(unittest.TestCase):
    def apply(self, data: bytes, file_name: str = "statement.csv", profile_currency: str = "EUR", **arguments):
        arguments.setdefault("model", model())
        return apply_import_model(data, file_name=file_name, profile_currency=profile_currency, **arguments)

    def assertRefused(self, code: str, data, field: str | None = None, **arguments) -> StorageError:
        with self.assertRaises(StorageError) as caught:
            self.apply(data, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        return caught.exception

    def issues(self, result) -> list[tuple[int, str, str]]:
        return [(i.source_row, i.field, i.problem) for i in result.row_issues]


class ArgumentsAndModel(MappingTestCase):
    def test_bad_arguments_and_models_are_refused(self) -> None:
        good = csv_file("Data;Descrizione;Importo", "01/11/2026;Spesa;-1")
        for data in (None, "x", bytearray(good), b""):
            with self.subTest(data=type(data).__name__):
                self.assertRefused("data.invalid", data, "file_bytes")
        self.assertRefused("data.invalid", good, "file_name", file_name="dir/statement.csv")
        self.assertRefused("import.unreadable", good, file_name="statement.xls")
        self.assertRefused("data.invalid", good, "model", model={"columns": {}})
        for changes, field in (({"columns": {"amount": "Importo"}}, "model.columns.date"),
                               ({"amount_mode": "both"}, "model.amount_mode"), ({"delimiter": "|"}, "model.delimiter"),
                               ({"description_headers": []}, "model.description_headers"),
                               ({"header_row": True}, "model.header_row")):
            with self.subTest(field=field):
                self.assertRefused("data.invalid", good, field, model=model(**changes))
        for currency in ("eur", "JPY", None, ""):
            with self.subTest(profile_currency=currency):
                self.assertRefused("data.invalid", good, "profile_currency", profile_currency=currency)
        self.assertRefused("data.invalid", good, "sheet_name", sheet_name="Sheet1")


class HeadersSeparatorsAndRows(MappingTestCase):
    def test_a_simple_csv_gives_candidates_with_original_rows(self) -> None:
        data = csv_file("Data;Descrizione;Importo", "01/11/2026;Caffè;-1,50", "02/11/2026;Stipendio;1500,00")
        result = self.apply(data)
        self.assertEqual((result.file_format, result.delimiter, result.encoding, result.header_row, result.decimal,
                          result.date_format), ("csv", ";", "utf-8", 1, "comma", "dmy"))
        self.assertEqual(result.columns, (("date", "Data", 0), ("amount", "Importo", 2), ("description", "Descrizione", 1)))
        self.assertEqual(result.candidates, (
            MovementCandidate(2, "2026-11-01", "expense", 150, "Caffè", "", None, None),
            MovementCandidate(3, "2026-11-02", "income", 150000, "Stipendio", "", None, None)))
        self.assertEqual((result.row_issues, result.warnings), ((), ("currency.column_missing",)))
        self.assertEqual(self.apply(data), result)  # deterministic

    def test_headers_after_a_title_found_or_given(self) -> None:
        data = csv_file("Banca Esempio - estratto", "", "Data;Descrizione;Importo", "01/11/2026;Spesa;-1", "",
                        "02/11/2026;Spesa;-2")
        found = self.apply(data, model=model(delimiter=";"))
        self.assertEqual((found.header_row, [c.source_row for c in found.candidates], found.empty_row_count),
                         (3, [4, 6], 1))
        self.assertEqual(self.apply(data, model=model(delimiter=";", header_row=3)).candidates, found.candidates)
        self.assertRefused("data.invalid", data, "model.header_row", model=model(delimiter=";", header_row=1))

    def test_headers_match_exactly_and_once(self) -> None:
        self.assertRefused("data.invalid", csv_file(" Data;Descrizione;Importo", "01/11/2026;S;-1"), "model")
        self.assertRefused("data.invalid", csv_file("data;Descrizione;Importo", "01/11/2026;S;-1"), "model")
        self.assertRefused("data.invalid", csv_file("Data;Descrizione;Importo;Importo", "01/11/2026;S;-1;-1"), "model")
        two_headers = csv_file("Data;Descrizione;Importo", "01/11/2026;S;-1", "Data;Descrizione;Importo")
        self.assertRefused("data.invalid", two_headers, "model.header_row")
        explicit = self.apply(two_headers, model=model(header_row=1))  # the repeated header is a bad data row
        self.assertEqual(self.issues(explicit)[0], (3, "date", "date.invalid"))

    def test_separators_explicit_auto_and_never_inferred_against_the_model(self) -> None:
        for separator in (",", "\t"):
            with self.subTest(separator=ascii(separator)):
                data = csv_file(separator.join(["Data", "Descrizione", "Importo"]),
                                separator.join(["01/11/2026", "Spesa", "-1"]))
                self.assertEqual(len(self.apply(data, model=model(delimiter=separator)).candidates), 1)
        ambiguous = csv_file("Data;Descrizione,Importo", "01/11/2026;Spesa,-1", "02/11/2026;Spesa,-2")
        self.assertRefused("data.invalid", ambiguous, "model.delimiter")
        commas = csv_file("Data,Descrizione,Importo", "01/11/2026,Spesa,-1")
        self.assertRefused("data.invalid", commas, "model", model=model(delimiter=";"))

    def test_encodings_quotes_and_every_row_beyond_the_sample(self) -> None:
        bom = b"\xef\xbb\xbf" + csv_file("Data;Descrizione;Importo", "01/11/2026;Spesa;-1")
        self.assertEqual(self.apply(bom).encoding, "utf-8-sig")
        cp1252 = csv_file("Data;Descrizione;Importo", "01/11/2026;Caffè;-1", encoding="windows-1252")
        result = self.apply(cp1252)
        self.assertEqual((result.encoding, result.candidates[0].description), ("windows-1252", "Caffè"))
        self.assertIn("csv.encoding_fallback_windows_1252", result.warnings)
        quoted = csv_file("Data;Descrizione;Importo", '01/11/2026;"Rossi; Mario";-1', '02/11/2026;"riga\nnuova";-2',
                          *[f"{n:02d}/11/2026;Spesa {n};-{n}" for n in range(3, 18)])
        result = self.apply(quoted)
        self.assertEqual([c.source_row for c in result.candidates], list(range(2, 19)))  # record numbers, not lines
        self.assertEqual(result.candidates[0].description, "Rossi; Mario")
        self.assertEqual(result.candidates[1].description, "riga\nnuova")
        self.assertEqual(result.candidates[-1].amount_minor, 1700)  # the 17th data row, far beyond the sample


class AmountsAndDates(MappingTestCase):
    def rows(self, *rows: str, header: str = "Data;Descrizione;Importo") -> bytes:
        return csv_file(header, *rows)

    def test_signed_amounts(self) -> None:
        result = self.apply(self.rows("01/11/2026;A;12,50", "01/11/2026;B;-7", "01/11/2026;C;0", "01/11/2026;D;",
                                      "01/11/2026;E;abc", "01/11/2026;F;100000000000,01"), model=model(decimal="comma"))
        self.assertEqual([(c.source_row, c.kind, c.amount_minor) for c in result.candidates],
                         [(2, "income", 1250), (3, "expense", 700)])
        self.assertEqual(self.issues(result), [(4, "amount", "amount.zero"), (5, "amount", "amount.missing"),
                                               (6, "amount", "amount.invalid"), (7, "amount", "amount.out_of_range")])

    def test_split_amounts(self) -> None:
        split = model(columns={"date": "Data", "income": "Entrate", "expense": "Uscite"}, amount_mode="split",
                      decimal="comma")
        data = self.rows("01/11/2026;A;10,00;", "01/11/2026;B;;5,00", "01/11/2026;C;10;5", "01/11/2026;D;;",
                         "01/11/2026;E;0;3", "01/11/2026;F;-4;", header="Data;Descrizione;Entrate;Uscite")
        result = self.apply(data, model=split)
        self.assertEqual([(c.source_row, c.kind, c.amount_minor) for c in result.candidates],
                         [(2, "income", 1000), (3, "expense", 500), (6, "expense", 300)])
        self.assertEqual(self.issues(result), [(4, "amount", "amount.both_split_columns"),
                                               (5, "amount", "amount.missing"), (7, "income", "amount.negative_in_split")])

    def test_decimal_separators(self) -> None:
        dot = self.apply(self.rows("01/11/2026;A;1,234.56", "01/11/2026;B;-0.5"), model=model(decimal="dot"))
        self.assertEqual([c.amount_minor for c in dot.candidates], [123456, 50])
        comma = self.apply(self.rows("01/11/2026;A;1.234,56", "01/11/2026;B;1,234"), model=model(decimal="comma"))
        self.assertEqual(([c.amount_minor for c in comma.candidates], self.issues(comma)),
                         ([123456], [(3, "amount", "amount.too_many_decimals")]))
        auto = self.apply(self.rows("01/11/2026;A;1.234,56", "01/11/2026;B;-3,5", "01/11/2026;C;7"))
        self.assertEqual((auto.decimal, [c.amount_minor for c in auto.candidates]), ("comma", [123456, 350, 700]))
        self.assertRefused("data.invalid", self.rows("01/11/2026;A;1.234"), "model.decimal")
        self.assertRefused("data.invalid", self.rows("01/11/2026;A;1,50", "01/11/2026;B;2.50"), "model.decimal")
        self.assertEqual(self.apply(self.rows("01/11/2026;A;-12")).decimal, None)  # whole numbers need no separator

    def test_text_dates(self) -> None:
        for date_format, text in (("dmy", "13/11/2026"), ("mdy", "11/13/2026"), ("ymd", "2026-11-13")):
            with self.subTest(date_format=date_format):
                result = self.apply(self.rows(f"{text};A;-1"), model=model(date_format=date_format))
                self.assertEqual(result.candidates[0].date, "2026-11-13")
        bad = self.apply(self.rows("01/11/26;A;-1", "31/02/2026;B;-1", "01/01/1899;C;-1", "01/11/2026 10:00;D;-1",
                                   "01/11-2026;E;-1", ";F;-1"), model=model(date_format="dmy"))
        self.assertEqual(self.issues(bad), [(2, "date", "date.invalid"), (3, "date", "date.invalid"),
                                            (4, "date", "date.invalid"), (5, "date", "date.invalid"),
                                            (6, "date", "date.invalid"), (7, "date", "date.missing")])
        auto = model(date_format="auto")
        self.assertRefused("data.invalid", self.rows("01/11/2026;A;-1", "02/03/2026;B;-1"), "model.date_format",
                           model=auto)
        decided = self.apply(self.rows("01/11/2026;A;-1", "13/03/2026;B;-1"), model=auto)  # one row decides
        self.assertEqual((decided.date_format, [c.date for c in decided.candidates]), ("dmy", ["2026-11-01", "2026-03-13"]))
        same = self.apply(self.rows("05/05/2026;A;-1"), model=auto)
        self.assertEqual(same.candidates[0].date, "2026-05-05")

    def test_xlsx_numbers_dates_and_formula_text(self) -> None:
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(["Data", "Descrizione", "Importo"])
        rows = [[datetime(2026, 11, 1), "Int", -12], [datetime(2026, 11, 2), "Float", 0.30000000000000004],
                [datetime(2026, 11, 3), "Thousandth", 0.123], [datetime(2026, 11, 4), "Bool", True],
                [datetime(2026, 11, 5), "Formula", "=1+1"],  # written as a formula without cached value: empty
                [datetime(2026, 11, 6, 10, 30), "Time", -1],
                [60, "Serial 60", -1], [45000, "Plain number", -1], [datetime(1900, 3, 1), "First safe day", -1]]
        for row in rows:
            sheet.append(row)
        for row_number in (8, 10):  # 60 with a date format: openpyxl gives 1900-02-28, like serial 59
            sheet.cell(row=row_number, column=1).number_format = "yyyy-mm-dd"
        buffer = io.BytesIO()
        book.save(buffer)
        result = self.apply(buffer.getvalue(), file_name="book.xlsx")
        self.assertEqual([(c.source_row, c.amount_minor, c.kind) for c in result.candidates],
                         [(2, 1200, "expense"), (3, 30, "income"), (10, 100, "expense")])
        self.assertEqual(self.issues(result), [(4, "amount", "amount.too_many_decimals"), (5, "amount", "amount.invalid"),
                                               (6, "amount", "amount.missing"), (7, "date", "date.has_time"),
                                               (8, "date", "date.ambiguous_excel_serial"), (9, "date", "date.not_a_date")])

    def test_float_artefacts_only_within_the_tolerance(self) -> None:
        # openpyxl writes 0.30000000000000004 back as 0.3, so the artefact is checked on the cell reader itself.
        for value, expected in ((0.30000000000000004, ("0.30", None)), (2.675, (None, "amount.too_many_decimals")),
                                (0.123, (None, "amount.too_many_decimals")), (1e-10, ("0.00", None))):
            with self.subTest(value=value):
                amount, problem = import_mapping._amount(value, None)
                self.assertEqual((None if amount is None else str(amount), problem), expected)

    def test_float_cells_too_large_or_not_finite_are_row_problems(self) -> None:
        # Not finite: invalid. Finite past the limit, even beyond the 28 digits of the decimal context (1e26 and
        # more cannot be quantized to cents): out of range, like an integer or a text of the same size. NaN cannot
        # come from a cell (openpyxl refuses `<v>NaN</v>`), so the rule is checked on the reader directly.
        for value, problem in ((float("inf"), "amount.invalid"), (float("-inf"), "amount.invalid"),
                               (float("nan"), "amount.invalid"), (1e300, "amount.out_of_range"),
                               (-1e30, "amount.out_of_range"), (1e26, "amount.out_of_range"),
                               (1e25, "amount.out_of_range"), (100000000000.01, "amount.out_of_range")):
            with self.subTest(value=value):
                issues = []
                self.assertEqual(import_mapping._parse_amounts("signed", (value,), None, 2, issues), (None, None))
                self.assertEqual([(i.source_row, i.field, i.problem) for i in issues], [(2, "amount", problem)])
        for value, expected in ((1e11, ("income", 10**13)), (-1e11, ("expense", 10**13)), (-0.5, ("expense", 50))):
            with self.subTest(value=value):  # the exact limit and ordinary values are unchanged
                issues = []
                self.assertEqual(import_mapping._parse_amounts("signed", (value,), None, 2, issues), expected)
                self.assertEqual(issues, [])

    def test_xlsx_number_cells_too_large_or_not_finite_keep_the_other_rows(self) -> None:
        # openpyxl cannot write these numbers, so placeholder numbers are replaced in the sheet XML: the cells stay
        # number cells (no t="s" or inline string), read as float by openpyxl, never as text.
        cells = {"9001": "1E+300", "9002": "1E+999", "9003": "-1E+30", "9004": "-1E+999",
                 "9005": "1E+11", "9006": "100000000000.01", "9007": "-0.5", "9008": "0.0"}
        rows = [["Data", "Descrizione", "Importo"], [datetime(2026, 11, 1), "Valid", 12.5]]
        rows += [[datetime(2026, 11, 2), "Cell " + marker, int(marker)] for marker in cells]

        def numbers(text: str) -> str:
            for marker, number in cells.items():
                self.assertEqual(text.count(f"<v>{marker}</v>"), 1, marker)
                text = text.replace(f"<v>{marker}</v>", f"<v>{number}</v>")
            return text

        data = rewrite_part(workbook_bytes({"Conto": rows}), "xl/worksheets/sheet1.xml", numbers)
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
        try:
            read = [row[2] for row in book["Conto"].iter_rows(min_row=3, values_only=True)]
        finally:
            book.close()
        self.assertTrue(all(type(value) is float for value in read), read)
        result = self.apply(data, file_name="book.xlsx")
        self.assertEqual([(c.source_row, c.kind, c.amount_minor) for c in result.candidates],
                         [(2, "income", 1250), (7, "income", 10**13), (9, "expense", 50)])
        self.assertEqual(self.issues(result), [(3, "amount", "amount.out_of_range"), (4, "amount", "amount.invalid"),
                                               (5, "amount", "amount.out_of_range"), (6, "amount", "amount.invalid"),
                                               (8, "amount", "amount.out_of_range"), (10, "amount", "amount.zero")])

    def test_xlsx_1904_epoch(self) -> None:
        book = openpyxl.Workbook()
        book.epoch = CALENDAR_MAC_1904
        book.active.append(["Data", "Descrizione", "Importo"])
        book.active.append([datetime(2026, 11, 1), "Mac", -5])
        buffer = io.BytesIO()
        book.save(buffer)
        self.assertEqual(self.apply(buffer.getvalue(), file_name="b.xlsx").candidates[0].date, "2026-11-01")


class CurrencyAndTexts(MappingTestCase):
    def test_currency(self) -> None:
        with_currency = model(currency_headers=["Divisa"])
        header = "Data;Descrizione;Importo;Divisa"
        result = self.apply(csv_file(header, "01/11/2026;A;-1;EUR", "01/11/2026;B;-1; eur ", "01/11/2026;C;-1;",
                                     "01/11/2026;D;-1;Euro"), model=with_currency)
        self.assertEqual([(c.source_row, c.currency) for c in result.candidates], [(2, "EUR"), (3, "EUR")])
        self.assertEqual(self.issues(result), [(4, "currency", "currency.empty"), (5, "currency", "currency.unrecognised")])
        self.assertNotIn("currency.column_missing", result.warnings)
        self.assertRefused("import.currency_mismatch", csv_file(header, "01/11/2026;A;-1;EUR", "01/11/2026;B;-1;USD"),
                           model=with_currency)
        self.assertRefused("import.currency_column_dates", csv_file(header, "01/11/2026;A;-1;02/11/2026"),
                           model=with_currency)
        valuta = model(columns={"date": "Valuta", "amount": "Importo"})
        result = self.apply(csv_file("Valuta;Descrizione;Importo", "01/11/2026;A;-1"), model=valuta)
        self.assertIn("date.header_looks_like_value_date", result.warnings)

    def test_description_note_and_bank_category(self) -> None:
        rich = model(columns={"date": "Data", "amount": "Importo", "note": "Note", "category": "Categoria"},
                     description_headers=["Causale", "Dettaglio"])
        header = "Data;Causale;Dettaglio;Importo;Note;Categoria"
        long_text = "x" * 501
        result = self.apply(csv_file(header, "01/11/2026;Bonifico;Mario;-1;  nota  ;Spesa",
                                     "01/11/2026;Pagamento;;-1;;", "01/11/2026;;;-1;;",
                                     f"01/11/2026;{long_text};;-1;;", "01/11/2026;A;;-1;;" + "c" * 201), model=rich)
        self.assertEqual(result.candidates[0], MovementCandidate(2, "2026-11-01", "expense", 100, "Bonifico · Mario",
                                                                 "  nota  ", "Spesa", None))
        self.assertEqual((result.candidates[1].description, result.candidates[1].bank_category), ("Pagamento", None))
        self.assertEqual(self.issues(result), [(4, "description", "description.invalid"),
                                               (5, "description", "description.invalid"),
                                               (6, "category", "category.too_long")])


class SheetsAndSafety(MappingTestCase):
    def book(self) -> bytes:
        rows = [["Data", "Descrizione", "Importo"], ["01/11/2026", "Spesa", -1]]
        return workbook_bytes({"Conto": rows, "Carta": rows, "Note": [["solo testo"]]})

    def test_sheet_selection(self) -> None:
        book = self.book()
        self.assertRefused("data.invalid", book, "sheet_name", file_name="b.xlsx")  # three sheets, no choice
        chosen = self.apply(book, file_name="b.xlsx", model=model(sheet_names=["Carta"]))
        self.assertEqual((chosen.sheet_name, len(chosen.candidates)), ("Carta", 1))
        self.assertEqual(self.apply(book, file_name="b.xlsx", sheet_name="Conto").sheet_name, "Conto")
        self.assertRefused("data.invalid", book, "sheet_name", file_name="b.xlsx", sheet_name="conto")  # exact
        self.assertRefused("data.invalid", book, "sheet_name", file_name="b.xlsx", sheet_name="Conto",
                           model=model(sheet_names=["Carta"]))
        self.assertRefused("data.invalid", book, "sheet_name", file_name="b.xlsx",
                           model=model(sheet_names=["Conto", "Carta"]))
        self.assertRefused("data.invalid", book, "sheet_name", file_name="b.xlsx", model=model(sheet_names=["Carta "]))

    def test_file_inspection_protections_cannot_be_bypassed(self) -> None:
        book = self.book()
        self.assertRefused("import.unreadable", b"junk" + book, file_name="b.xlsx", sheet_name="Conto")
        self.assertRefused("import.unreadable", csv_file("Data;Descrizione;Importo", "01/11/2026;S\x00;-1"))
        self.assertRefused("import.limits", b"Data;Descrizione;Importo\n" + b"01/11/2026;S;-1\n" * 50_000)
        tall = workbook_bytes({"S": [["Data", "Descrizione", "Importo"]] + [["01/11/2026", f"r{n}", -1] for n in range(12)]})
        lying = rewrite_part(tall, "xl/worksheets/sheet1.xml",
                             lambda xml: re.sub(r'<dimension ref="[^"]+"\s*/>', '<dimension ref="A1:A1"/>', xml))
        self.assertEqual(len(self.apply(lying, file_name="b.xlsx").candidates), 12)  # <dimension> not trusted

    def test_the_workbook_is_closed_after_success_and_after_an_error(self) -> None:
        opened = []
        original = openpyxl.load_workbook

        def spy(*args, **kwargs):
            opened.append(original(*args, **kwargs))
            return opened[-1]

        with mock.patch("openpyxl.load_workbook", side_effect=spy):
            self.apply(self.book(), file_name="b.xlsx", sheet_name="Conto")
            self.assertRefused("data.invalid", self.book(), file_name="b.xlsx", sheet_name="Missing")
        self.assertEqual([w._archive.fp for w in opened], [None, None])

    def test_no_database_no_file_and_no_bank_data_in_errors(self) -> None:
        tree = ast.parse(Path(import_mapping.__file__).read_text(encoding="utf-8"))
        called = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        for forbidden in ("open", "storage.write", "sqlcipher3.connect", "Path", "ledger.save_movement",
                          "settings.save_settings"):
            self.assertNotIn(forbidden, called)
        error = self.assertRefused("import.currency_mismatch",
                                   csv_file("Data;Descrizione;Importo;Divisa", "01/11/2026;SECRET-IBAN;-1;USD"),
                                   model=model(currency_headers=["Divisa"]))
        self.assertNotIn("SECRET", str(error))
        self.assertIsInstance(RowIssue(1, "date", "date.invalid"), RowIssue)


class HistoricDatesAndDateHeaders(MappingTestCase):
    """Only the Excel serial 1900-02-28 of the 1900 date system is ambiguous; the value-date header warning."""

    def serial_book(self, cells: list, *, iso_dates: bool = False, epoch=None) -> bytes:
        book = openpyxl.Workbook(iso_dates=iso_dates)
        if epoch is not None:
            book.epoch = epoch
        sheet = book.active
        sheet.append(["Data", "Descrizione", "Importo"])
        for number, cell in enumerate(cells, start=2):
            sheet.append([cell, f"Row {number}", -1])
            if not isinstance(cell, str):
                sheet.cell(row=number, column=1).number_format = "yyyy-mm-dd"
        buffer = io.BytesIO()
        book.save(buffer)
        return buffer.getvalue()

    def test_excel_1900_serials_only_59_and_60_are_refused(self) -> None:
        # Serials 1, 58, 59, 60, 61 = 1900-01-01, 1900-02-27, 1900-02-28, the non-existent 1900-02-29 (openpyxl
        # gives 1900-02-28 for both 59 and 60), 1900-03-01; then a text cell and native dates written by openpyxl.
        data = self.serial_book([1, 58, 59, 60, 61, "1900-02-28", datetime(1900, 1, 1), datetime(1900, 2, 28)])
        result = self.apply(data, file_name="b.xlsx", model=model(date_format="ymd"))
        self.assertEqual([(c.source_row, c.date) for c in result.candidates],
                         [(2, "1900-01-01"), (3, "1900-02-27"), (6, "1900-03-01"), (7, "1900-02-28"), (8, "1900-01-01")])
        self.assertEqual(self.issues(result), [(4, "date", "date.ambiguous_excel_serial"),
                                               (5, "date", "date.ambiguous_excel_serial"),
                                               (9, "date", "date.ambiguous_excel_serial")])

    def test_iso_date_cells_are_native_too_and_the_1904_system_is_unchanged(self) -> None:
        # A t="d" cell is returned by openpyxl exactly like a serial date: 1900-02-28 is refused there as well.
        iso = self.apply(self.serial_book([datetime(1900, 2, 27), datetime(1900, 2, 28)], iso_dates=True),
                         file_name="b.xlsx")
        self.assertEqual(([c.date for c in iso.candidates], self.issues(iso)),
                         (["1900-02-27"], [(3, "date", "date.ambiguous_excel_serial")]))
        # 1904 system: no 1900-02-29 problem. Serial 0 (1904-01-01) comes back from openpyxl as a time of day, so it
        # is refused as not a date: an explicit row issue, never a guessed day.
        mac = self.apply(self.serial_book([datetime(1904, 1, 2), datetime(2026, 2, 28), datetime(1904, 2, 28),
                                           datetime(1904, 1, 1)], epoch=CALENDAR_MAC_1904), file_name="b.xlsx")
        self.assertEqual(([c.date for c in mac.candidates], self.issues(mac)),
                         (["1904-01-02", "2026-02-28", "1904-02-28"], [(5, "date", "date.not_a_date")]))

    def test_text_dates_keep_their_rules(self) -> None:
        data = csv_file("Data;Descrizione;Importo", "28/02/1900;A;-1", "01/01/1900;B;-1", "31/12/1899;C;-1",
                        "28/02/00;D;-1", "29/02/1900;E;-1", "01/01/2200;F;-1")
        result = self.apply(data)
        self.assertEqual([c.date for c in result.candidates], ["1900-02-28", "1900-01-01"])
        self.assertEqual([problem for _, _, problem in self.issues(result)], ["date.invalid"] * 4)

    def test_value_date_headers_warn_without_changing_anything(self) -> None:
        body = ["01/11/2026;A;-1", "02/11/2026;B;5"]
        plain = self.apply(csv_file("Data;Descrizione;Importo", *body))
        for header in ("Valuta", "Data valuta", "Value date", "VALUE DATE", "data di valuta"):
            with self.subTest(header=header):
                result = self.apply(csv_file(f"{header};Descrizione;Importo", *body),
                                    model=model(columns={"date": header, "amount": "Importo"}))
                self.assertIn("date.header_looks_like_value_date", result.warnings)
                self.assertEqual(result.candidates, plain.candidates)  # same dates, kinds and amounts
        for header in ("Data", "Data operazione", "Data contabile", "Booking date"):
            with self.subTest(header=header):
                result = self.apply(csv_file(f"{header};Descrizione;Importo", *body),
                                    model=model(columns={"date": header, "amount": "Importo"}))
                self.assertNotIn("date.header_looks_like_value_date", result.warnings)
        # A currency column holding dates stays a blocking error, distinct from the warning.
        self.assertRefused("import.currency_column_dates",
                           csv_file("Data;Descrizione;Importo;Valuta", "01/11/2026;A;-1;02/11/2026"),
                           model=model(currency_headers=["Valuta"]))

    def test_mapping_choices_stay(self) -> None:
        split = model(columns={"date": "Data", "income": "Entrate", "expense": "Uscite"}, amount_mode="split",
                      description_headers=["Causale", "Dettaglio"], currency_headers=["Divisa"])
        result = self.apply(csv_file("Data;Causale;Dettaglio;Entrate;Uscite;Divisa", "01/11/2026;A;B;0;0;EUR",
                                     "01/11/2026;A;B;0;3;EUR", "01/11/2026;A;B;;3;EU"), model=split)
        self.assertEqual([(c.source_row, c.description, c.kind) for c in result.candidates], [(3, "A · B", "expense")])
        self.assertEqual(self.issues(result), [(2, "amount", "amount.missing"),
                                               (4, "currency", "currency.unrecognised")])


if __name__ == "__main__":
    unittest.main()
