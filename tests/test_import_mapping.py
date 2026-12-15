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


ITALIAN_MONTHS = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
                  "ottobre", "novembre", "dicembre")
ITALIAN_ABBREVIATIONS = ("gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic")
ENGLISH_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                  "November", "December")
ENGLISH_ABBREVIATIONS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class MonthNameDates(MappingTestCase):
    """Italian and English dates with the month in letters, read by the same backend rules as numeric dates."""

    def rows(self, *rows: str) -> bytes:
        # ";" is explicit in the model: dates such as "December 12, 2026" contain a comma.
        return csv_file("Data;Descrizione;Importo", *rows)

    def dates(self, texts, date_format: str = "dmy"):
        """Apply the model to one row per text; returns (candidate ISO dates by row, issues, resolved order)."""
        result = self.apply(self.rows(*[f"{text};Row;-1" for text in texts]),
                            model=model(delimiter=";", date_format=date_format))
        return {c.source_row: c.date for c in result.candidates}, self.issues(result), result.date_format

    def assertAllInvalid(self, texts) -> None:
        candidates, issues, _ = self.dates(texts)
        self.assertEqual(candidates, {})
        self.assertEqual(issues, [(row, "date", "date.invalid") for row in range(2, 2 + len(texts))])

    def test_every_month_in_both_languages_full_abbreviated_and_dotted(self) -> None:
        for number in range(1, 13):
            iso = f"2026-{number:02d}-07"
            italian, italian_short = ITALIAN_MONTHS[number - 1], ITALIAN_ABBREVIATIONS[number - 1]
            english, english_short = ENGLISH_MONTHS[number - 1], ENGLISH_ABBREVIATIONS[number - 1]
            texts = [f"7 {italian} 2026", f"07 {italian_short} 2026", f"7 {italian_short}. 2026",
                     f"7 {english} 2026", f"7 {english_short} 2026", f"7 {english_short}. 2026",
                     f"7th {english} 2026", f"{english} 7, 2026", f"{english} 7 2026", f"{english} 7th, 2026",
                     f"{english_short}. 7th, 2026", f"{english_short} 07, 2026"]
            for date_format in ("dmy", "mdy", "ymd", "auto"):
                with self.subTest(month=number, date_format=date_format):
                    candidates, issues, resolved = self.dates(texts, date_format)
                    self.assertEqual((candidates, issues), ({row: iso for row in range(2, 2 + len(texts))}, []))
                    # Named dates alone never choose a numeric order; an explicit order is kept as it is.
                    self.assertEqual(resolved, None if date_format == "auto" else date_format)
        self.assertEqual(self.dates(["7 Sept 2026", "7 sept. 2026", "Sept 7th, 2026"])[0],
                         {2: "2026-09-07", 3: "2026-09-07", 4: "2026-09-07"})

    def test_case_and_ordinary_spacing_are_accepted(self) -> None:
        texts = ["12 DICEMBRE 2026", "12 Dic. 2026", "12 dIc 2026", "  12   dicembre\t2026  ", "12\u00a0dic.\u00a02026",
                 "december 12TH, 2026", "DEC 12th,  2026", "12TH DECEMBER 2026", " December\t12,2026"]
        candidates, issues, _ = self.dates(texts)
        self.assertEqual(issues, [(10, "date", "date.invalid")])  # "December\t12,2026": no space after the comma
        self.assertEqual(set(candidates.values()), {"2026-12-12"})
        self.assertEqual(sorted(candidates), list(range(2, 10)))

    def test_english_ordinal_suffixes_must_be_the_correct_ones(self) -> None:
        good = {1: "st", 2: "nd", 3: "rd", 4: "th", 10: "th", 11: "th", 12: "th", 13: "th", 14: "th", 20: "th",
                21: "st", 22: "nd", 23: "rd", 24: "th", 30: "th", 31: "st"}
        texts = [f"{day}{suffix} January 2026" for day, suffix in good.items()]
        texts += [f"January {day}{suffix}, 2026" for day, suffix in good.items()]
        candidates, issues, _ = self.dates(texts)
        self.assertEqual(issues, [])
        self.assertEqual(list(candidates.values()), [f"2026-01-{day:02d}" for day in good] * 2)
        wrong = ["1th January 2026", "2st January 2026", "3nd January 2026", "4rd January 2026", "11st January 2026",
                 "12nd January 2026", "13rd January 2026", "21th January 2026", "22th January 2026",
                 "23th January 2026", "31th January 2026", "January 1th, 2026", "January 11st, 2026",
                 "01st January 2026", "12 th January 2026", "12xx January 2026", "12th, January 2026",
                 "12th dicembre 2026", "12th dic 2026", "dicembre 12, 2026", "dic 12 2026"]
        self.assertAllInvalid(wrong)

    def test_unknown_tokens_punctuation_trailing_text_and_times_are_row_errors(self) -> None:
        wrong = ["12 dicembre 26", "12 December", "dicembre 2026", "12 dicembr 2026", "12 decembre 2026",
                 "12 dice 2026", "12 dicem. 2026", "12 dicembre. 2026", "12 December. 2026", "12 dic.. 2026",
                 "12 dic . 2026", "12. dicembre 2026", "12, December 2026", "12 December, 2026", "December 12 , 2026",
                 "December 12,2026", "December, 12 2026", "December 12,, 2026", "12-dic-2026", "12/Dec/2026",
                 "12dicembre 2026", "12 dicembre2026", "12 December 2026 10:00", "12 December 2026T00:00",
                 "12 December 2026 x", "Monday 12 December 2026", "12 December 2026.", "+12 December 2026",
                 "123 December 2026", "12 December 02026", "\u0661\u0662 dicembre 2026",
                 "12 dicembre \uff12\uff10\uff12\uff16",
                 "12 \u212aan 2026", "12 Ja\u0144 2026", "1/2 dicembre 2026"]
        self.assertAllInvalid(wrong)

    def test_calendar_leap_days_and_year_bounds(self) -> None:
        valid = {"29 febbraio 2028": "2028-02-29", "February 29th, 2000": "2000-02-29", "1 gennaio 1900": "1900-01-01",
                 "December 31st, 2199": "2199-12-31", "28 Feb 1900": "1900-02-28", "30 aprile 2026": "2026-04-30"}
        candidates, issues, _ = self.dates(list(valid))
        self.assertEqual((list(candidates.values()), issues), (list(valid.values()), []))
        wrong = ["29 febbraio 2027", "29 Feb 1900", "February 29th, 2100", "31 aprile 2026", "31 Sept 2026",
                 "0 gennaio 2026", "January 0th, 2026", "32 January 2026", "31 dicembre 1899", "1st January 2200",
                 "1 gennaio 0000", "1 gennaio 9999"]
        self.assertAllInvalid(wrong)

    def test_the_cell_length_bound_still_applies(self) -> None:
        padded = "12" + " " * 30 + "dicembre 2026"  # 45 characters: refused before any parsing, as numeric text
        candidates, issues, _ = self.dates([padded, "12 dicembre 2026"])
        self.assertEqual((candidates, issues), ({3: "2026-12-12"}, [(2, "date", "date.invalid"),
                                                                    (2, "date", "date.missing")]))
        numeric = self.dates(["01/11/2026" + " " * 31])[1]  # the existing behaviour of an over-long cell
        self.assertEqual(numeric, [(2, "date", "date.invalid"), (2, "date", "date.missing")])

    def test_explicit_orders_keep_controlling_numeric_text_next_to_named_dates(self) -> None:
        texts = ["12 dicembre 2026", "December 12th, 2026", "03/04/2026", "2026-04-03", "13/14/2026", "not a date"]
        for date_format, numeric, iso_order in (("dmy", "2026-04-03", None), ("mdy", "2026-03-04", None),
                                                ("ymd", None, "2026-04-03")):
            with self.subTest(date_format=date_format):
                candidates, issues, resolved = self.dates(texts, date_format)
                expected = {2: "2026-12-12", 3: "2026-12-12"}
                expected.update({4: numeric} if numeric else {})
                expected.update({5: iso_order} if iso_order else {})
                self.assertEqual((candidates, resolved), (expected, date_format))
                self.assertEqual([row for row, _, _ in issues], [row for row in range(4, 8) if row not in expected])
                self.assertEqual({problem for _, _, problem in issues}, {"date.invalid"})

    def test_auto_resolves_only_numeric_text_and_named_dates_give_no_evidence(self) -> None:
        named = ["12 dicembre 2026", "December 1st, 2026", "1 Dec 2026"]
        # One unambiguous numeric date decides, the named ones are read in their own grammar.
        candidates, issues, resolved = self.dates(named + ["13/11/2026", "02/03/2026"], "auto")
        self.assertEqual((resolved, issues, candidates[5], candidates[6]), ("dmy", [], "2026-11-13", "2026-03-02"))
        candidates, _, resolved = self.dates(named + ["11/13/2026", "02/03/2026"], "auto")
        self.assertEqual((resolved, candidates[6]), ("mdy", "2026-02-03"))
        candidates, _, resolved = self.dates(named + ["2026-11-13"], "auto")
        self.assertEqual((resolved, candidates[5]), ("ymd", "2026-11-13"))
        # Equal day and month: both orders give the same days, as before.
        candidates, _, resolved = self.dates(named + ["05/05/2026"], "auto")
        self.assertEqual((resolved, candidates[5]), ("dmy", "2026-05-05"))
        # Ambiguous, conflicting or malformed numeric text stays a blocking model error next to valid named dates,
        # whatever the language or layout of those named dates (a month-first English date is no MDY evidence).
        for extra in (["01/11/2026", "02/03/2026"], ["13/11/2026", "11/13/2026"], ["01/11/2026", "garbage"],
                      ["31 aprile 2026"], ["12th dicembre 2026"], ["13/11/2026", "12 December 2026 10:00"]):
            with self.subTest(extra=extra):
                self.assertRefused("data.invalid", self.rows(*[f"{t};Row;-1" for t in named + extra]),
                                   "model.date_format", model=model(delimiter=";", date_format="auto"))

    def test_named_and_numeric_dates_give_the_same_iso_day_in_any_language(self) -> None:
        texts = ["12 dicembre 2026", "12 dic. 2026", "12 December 2026", "12 Dec 2026", "12th December 2026",
                 "December 12, 2026", "December 12th, 2026", "12/12/2026"]
        for date_format in ("dmy", "auto"):
            with self.subTest(date_format=date_format):
                candidates, issues, _ = self.dates(texts, date_format)
                self.assertEqual((set(candidates.values()), len(candidates), issues), ({"2026-12-12"}, 8, []))
        self.assertEqual(self.dates(["January 2nd, 2026"])[0], {2: "2026-01-02"})

    def test_currency_guard_recognises_named_dates_and_keeps_numeric_ones(self) -> None:
        for text in ("12 dic 2026", "12 dicembre 2026", "December 12th, 2026", "Dec. 12 2026", "31 aprile 2026",
                     "02/11/2026", "2026-11-02"):
            with self.subTest(currency=text):
                self.assertTrue(import_mapping._looks_like_date(text))
                self.assertRefused("import.currency_column_dates",
                                   csv_file("Data;Descrizione;Importo;Valuta", f"01/11/2026;A;-1;{text}"),
                                   model=model(delimiter=";", currency_headers=["Valuta"]))
        for text in ("EUR", "eur", "Dec", "12", "December", "12 EUR 2026", ""):
            with self.subTest(not_a_date=text):
                self.assertFalse(import_mapping._looks_like_date(text))
        # A valid named date in the date column does not hide a date in the currency column.
        self.assertRefused("import.currency_column_dates",
                           csv_file("Data;Descrizione;Importo;Valuta", "12 dicembre 2026;A;-1;02/11/2026"),
                           model=model(delimiter=";", currency_headers=["Valuta"]))
        accepted = self.apply(csv_file("Data;Descrizione;Importo;Valuta", "12 dicembre 2026;A;-1;EUR"),
                              model=model(delimiter=";", currency_headers=["Valuta"]))
        self.assertEqual([(c.date, c.currency) for c in accepted.candidates], [("2026-12-12", "EUR")])

    def book(self, cells: list, *, epoch=None) -> bytes:
        workbook = openpyxl.Workbook()
        if epoch is not None:
            workbook.epoch = epoch
        sheet = workbook.active
        sheet.append(["Data", "Descrizione", "Importo"])
        for number, cell in enumerate(cells, start=2):
            sheet.append([cell, f"Row {number}", -1])
            if not isinstance(cell, str):
                sheet.cell(row=number, column=1).number_format = "d mmmm yyyy"  # shown with the month in letters
        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()

    def test_xlsx_text_cells_and_native_cells_in_both_epochs(self) -> None:
        cells = ["12 dicembre 2026", "December 12th, 2026", datetime(2026, 12, 12), "13/11/2026",
                 datetime(2026, 12, 12, 9, 30), "31 aprile 2026", datetime(1900, 2, 28)]
        result = self.apply(self.book(cells), file_name="b.xlsx", model=model(date_format="dmy"))
        self.assertEqual([(c.source_row, c.date) for c in result.candidates],
                         [(2, "2026-12-12"), (3, "2026-12-12"), (4, "2026-12-12"), (5, "2026-11-13")])
        self.assertEqual(self.issues(result), [(6, "date", "date.has_time"), (7, "date", "date.invalid"),
                                               (8, "date", "date.ambiguous_excel_serial")])
        # Auto: native and named cells need no numeric order; numeric text still decides it alone.
        only_named = self.apply(self.book(cells[:3]), file_name="b.xlsx", model=model(date_format="auto"))
        self.assertEqual((only_named.date_format, [c.date for c in only_named.candidates]),
                         (None, ["2026-12-12"] * 3))
        decided = self.apply(self.book(cells[:4]), file_name="b.xlsx", model=model(date_format="auto"))
        self.assertEqual((decided.date_format, decided.candidates[3].date), ("dmy", "2026-11-13"))
        self.assertRefused("data.invalid", self.book(cells[:3] + ["01/11/2026", "02/03/2026"]), "model.date_format",
                           file_name="b.xlsx", model=model(date_format="auto"))
        mac = self.apply(self.book(["1 Jan 1904", datetime(1904, 1, 2), "February 28th, 1904", datetime(2026, 12, 12)],
                                   epoch=CALENDAR_MAC_1904), file_name="b.xlsx", model=model(date_format="auto"))
        self.assertEqual(([c.date for c in mac.candidates], self.issues(mac), mac.date_format),
                         (["1904-01-01", "1904-01-02", "1904-02-28", "2026-12-12"], [], None))


NEGATIVE_EXPENSES = "split_negative_expense"
SEPARATE_COLUMNS = {"date": "Data", "income": "Entrate", "expense": "Uscite"}


class SeparateIncomeAndNegativeExpenses(MappingTestCase):
    """The current-import amount mode: positive income in one column, negative expense in another."""

    def separate(self, **changes) -> ImportModelInput:
        changes.setdefault("columns", SEPARATE_COLUMNS)
        changes.setdefault("delimiter", ";")
        changes.setdefault("amount_mode", NEGATIVE_EXPENSES)
        return model(**changes)

    def outcome(self, result) -> list[tuple]:
        """Every data row in order: (row, kind, minor units) for a candidate, (row, field, problem) for a problem."""
        return sorted([(c.source_row, c.kind, c.amount_minor) for c in result.candidates] + self.issues(result))

    def test_one_positive_income_or_one_negative_expense_per_row(self) -> None:
        cases = (
            ("100,00", "", ("income", 10000)), ("100,00", "0", ("income", 10000)),
            ("100,00", "-0,00", ("income", 10000)), ("+100", "", ("income", 10000)),
            ("", "-50,00", ("expense", 5000)), ("0", "-50,00", ("expense", 5000)),
            ("0,00", "-0,01", ("expense", 1)), (" 1.234,56 ", "", ("income", 123456)),
            ("", "-1.234,56", ("expense", 123456)), ("", "-100.000.000.000,00", ("expense", 10**13)),
            ("100.000.000.000,00", "", ("income", 10**13)),
            ("-100,00", "", ("income", "amount.negative_in_split")),
            ("", "50,00", ("expense", "amount.expense_not_negative")),
            ("", "+50,00", ("expense", "amount.expense_not_negative")),
            ("-100,00", "-50,00", ("income", "amount.negative_in_split")),
            ("100,00", "50,00", ("expense", "amount.expense_not_negative")),
            ("100,00", "-50,00", ("amount", "amount.both_split_columns")),
            ("", "", ("amount", "amount.missing")), ("0", "-0", ("amount", "amount.missing")),
            ("abc", "", ("income", "amount.invalid")), ("", "-5O,00", ("expense", "amount.invalid")),
            ("", "--50", ("expense", "amount.invalid")), ("", "-1,234", ("expense", "amount.too_many_decimals")),
            ("", "-100.000.000.000,01", ("expense", "amount.out_of_range")),
            ("100.000.000.000,01", "", ("income", "amount.out_of_range")),
        )
        for income, expense, expected in cases:
            with self.subTest(income=income, expense=expense):
                data = csv_file("Data;Descrizione;Entrate;Uscite", f"01/11/2026;Row;{income};{expense}")
                result = self.apply(data, model=self.separate(decimal="comma"))
                self.assertEqual(self.outcome(result), [(2, *expected)])

    def test_numbers_beyond_the_limits_are_row_problems(self) -> None:
        for values, expected in (((None, -1e300), ("expense", "amount.out_of_range")),
                                 ((None, float("-inf")), ("expense", "amount.invalid")),
                                 ((float("nan"), None), ("income", "amount.invalid")),
                                 ((None, -1e11), None), ((1e11, 0.0), None)):
            with self.subTest(values=values):
                issues = []
                parsed = import_mapping._parse_amounts(NEGATIVE_EXPENSES, values, None, 2, issues)
                if expected is None:
                    self.assertEqual((parsed, issues), (("expense" if values[0] is None else "income", 10**13), []))
                else:
                    self.assertEqual((parsed, [(i.field, i.problem) for i in issues]), ((None, None), [expected]))

    def test_an_unmapped_optional_column_stays_absent(self) -> None:
        data = csv_file("Data;Descrizione;Entrate;Uscite", "01/11/2026;A;100;-5,00", "01/11/2026;B;;5,00",
                        "01/11/2026;C;-100;0", "01/11/2026;D;7;")
        only_expense = self.apply(data, model=self.separate(columns={"date": "Data", "expense": "Uscite"},
                                                            decimal="comma"))
        self.assertEqual(self.outcome(only_expense), [(2, "expense", 500),
                                                      (3, "expense", "amount.expense_not_negative"),
                                                      (4, "amount", "amount.missing"), (5, "amount", "amount.missing")])
        only_income = self.apply(data, model=self.separate(columns={"date": "Data", "income": "Entrate"},
                                                           decimal="comma"))
        self.assertEqual(self.outcome(only_income), [(2, "income", 10000), (3, "amount", "amount.missing"),
                                                     (4, "income", "amount.negative_in_split"), (5, "income", 700)])

    def test_decimal_separators(self) -> None:
        header = "Data;Descrizione;Entrate;Uscite"
        dot = self.apply(csv_file(header, "01/11/2026;A;1,234.56;", "01/11/2026;B;;-0.5", "01/11/2026;C;;-1,234"),
                         model=self.separate(decimal="dot"))
        self.assertEqual(self.outcome(dot), [(2, "income", 123456), (3, "expense", 50), (4, "expense", 123400)])
        auto = self.apply(csv_file(header, "01/11/2026;A;1.234,56;", "01/11/2026;B;;-3,5", "01/11/2026;C;0;-7"),
                          model=self.separate())
        self.assertEqual((auto.decimal, self.outcome(auto)),
                         ("comma", [(2, "income", 123456), (3, "expense", 350), (4, "expense", 700)]))
        self.assertRefused("data.invalid", csv_file(header, "01/11/2026;A;;-1.234"), "model.decimal",
                           model=self.separate())
        self.assertRefused("data.invalid", csv_file(header, "01/11/2026;A;1,50;", "01/11/2026;B;;-2.50"),
                           "model.decimal", model=self.separate())

    def test_xlsx_numbers_and_month_name_dates_in_one_sheet(self) -> None:
        rows = [["Data", "Descrizione", "Entrate", "Uscite"],
                [datetime(2026, 11, 1), "Native integer", 100, None],
                ["12 dicembre 2026", "Italian month", None, -50.5],
                ["December 13th, 2026", "English month", 0, -0.30000000000000004],
                ["14/12/2026", "Numeric date", 12.5, 0.0],
                [datetime(2026, 11, 2), "Wrong sign", None, 7],
                [datetime(2026, 11, 3), "Both", 1, -1],
                [datetime(2026, 11, 4), "Precision", None, -0.123],
                [datetime(2026, 11, 5), "Boolean", True, None],
                ["31 aprile 2026", "Impossible day", 1, None]]
        result = self.apply(workbook_bytes({"Conto": rows}), file_name="book.xlsx", model=self.separate())
        self.assertEqual([(c.source_row, c.date, c.kind, c.amount_minor) for c in result.candidates],
                         [(2, "2026-11-01", "income", 10000), (3, "2026-12-12", "expense", 5050),
                          (4, "2026-12-13", "expense", 30), (5, "2026-12-14", "income", 1250)])
        self.assertEqual(self.issues(result), [(6, "expense", "amount.expense_not_negative"),
                                               (7, "amount", "amount.both_split_columns"),
                                               (8, "expense", "amount.too_many_decimals"),
                                               (9, "income", "amount.invalid"), (10, "date", "date.invalid")])

    def test_the_two_existing_modes_keep_their_meaning_on_the_same_file(self) -> None:
        data = csv_file("Data;Descrizione;Entrate;Uscite;Importo", "01/11/2026;A;;-50,00;-50,00",
                        "01/11/2026;B;;50,00;50,00", "01/11/2026;C;-1;;-1")
        split = self.apply(data, model=self.separate(amount_mode="split", decimal="comma"))
        self.assertEqual(self.outcome(split), [(2, "expense", "amount.negative_in_split"), (3, "expense", 5000),
                                               (4, "income", "amount.negative_in_split")])
        signed = self.apply(data, model=model(columns={"date": "Data", "amount": "Importo"}, delimiter=";",
                                              decimal="comma"))
        self.assertEqual(self.outcome(signed), [(2, "expense", 5000), (3, "income", 5000), (4, "expense", 100)])
        separate = self.apply(data, model=self.separate(decimal="comma"))
        self.assertEqual(self.outcome(separate), [(2, "expense", 5000), (3, "expense", "amount.expense_not_negative"),
                                                  (4, "income", "amount.negative_in_split")])

    def test_the_mode_needs_an_income_or_expense_column(self) -> None:
        data = csv_file("Data;Descrizione;Importo", "01/11/2026;A;-1")
        self.assertRefused("data.invalid", data, "model.columns",
                           model=self.separate(columns={"date": "Data", "amount": "Importo"}))


if __name__ == "__main__":
    unittest.main()
