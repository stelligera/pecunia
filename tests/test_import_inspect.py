"""Tests of the bank file inspection (`pecunia.import_inspect.inspect_import_file`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_import_inspect -v

Every file is synthetic and built in memory: CSV text, XLSX workbooks written with openpyxl, hostile ZIP containers
written with zipfile and, where a lie must be told, central-directory fields patched in the bytes. No real bank
statement, no database, no file on disk.
"""

from __future__ import annotations

import ast
import hashlib
import io
import re
import struct
import unittest
import warnings
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

import openpyxl

from pecunia import import_inspect
from pecunia.import_inspect import inspect_import_file
from pecunia.storage import StorageError

MiB = 1024 * 1024


def csv_bytes(text: str, encoding: str = "utf-8") -> bytes:
    return text.encode(encoding)


def workbook_bytes(sheets: dict[str, list[list]], *, write_only: bool = False) -> bytes:
    """An XLSX file with the given sheets (name -> rows), written by openpyxl in memory."""
    workbook = openpyxl.Workbook(write_only=write_only)
    if not write_only:
        workbook.remove(workbook.active)
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def rewrite_part(data: bytes, part: str, change) -> bytes:
    """A copy of the XLSX with one part's text changed by `change(text) -> text`."""
    source = zipfile.ZipFile(io.BytesIO(data))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for entry in source.infolist():
            content = source.read(entry)
            if entry.filename == part:
                content = change(content.decode("utf-8")).encode("utf-8")
            target.writestr(entry.filename, content)
    source.close()
    return buffer.getvalue()


def zip_bytes(entries: list[tuple[str, bytes]], compression=zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)  # zipfile warns about duplicate names, wanted in one test
        with zipfile.ZipFile(buffer, "w", compression) as archive:
            for name, content in entries:
                archive.writestr(zipfile.ZipInfo(name), content, compress_type=compression)
    return buffer.getvalue()


def patch_central_directory(data: bytes, name: str, *, flags: int | None = None, compressed: int | None = None,
                            uncompressed: int | None = None) -> bytes:
    """Patch fields of one central-directory record: what zipfile.infolist() reports (the lie of a hostile file)."""
    out = bytearray(data)
    position = out.find(b"PK\x01\x02")
    while position != -1:
        name_length = struct.unpack_from("<H", out, position + 28)[0]
        extra_length, comment_length = struct.unpack_from("<HH", out, position + 30)
        if bytes(out[position + 46:position + 46 + name_length]) == name.encode():
            if flags is not None:
                struct.pack_into("<H", out, position + 8, flags)
            if compressed is not None:
                struct.pack_into("<I", out, position + 20, compressed)
            if uncompressed is not None:
                struct.pack_into("<I", out, position + 24, uncompressed)
            return bytes(out)
        position = out.find(b"PK\x01\x02", position + 46 + name_length + extra_length + comment_length)
    raise AssertionError("entry not found")


def exact_size_csv(size: int) -> bytes:
    """A valid ten-column CSV of exactly `size` bytes, every cell at most 1,000 characters."""
    line = ";".join(["x" * 300] * 10) + "\n"  # 3,010 bytes
    full, rest = divmod(size, len(line))
    tail = ""
    if rest:
        cells, left = [], rest - 1  # minus the final newline
        while left > 0:
            cell = min(left, 900)
            cells.append("y" * cell)
            left -= cell + 1  # the separator after the cell
        tail = ";".join(cells)[: rest - 1] + "\n"
    data = (line * full + tail).encode("ascii")
    assert len(data) == size
    return data


class InspectTestCase(unittest.TestCase):
    def assertRefused(self, code: str, data, file_name: str = "statement.csv", field: str | None = None,
                      **arguments) -> StorageError:
        with self.assertRaises(StorageError) as caught:
            inspect_import_file(data, file_name=file_name, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        return caught.exception


class Arguments(InspectTestCase):
    def test_bad_arguments_are_refused(self) -> None:
        for data in (None, "a;b", bytearray(b"a;b"), 7, True):
            with self.subTest(data=type(data).__name__):
                self.assertRefused("data.invalid", data, field="file_bytes")
        self.assertRefused("data.invalid", b"", field="file_bytes")
        for name in (None, "", " statement.csv", "dir/statement.csv", "dir\\statement.csv", "bad\0.csv",
                     "bad\n.csv", "x" * 252 + ".csv", 7, "\ud800.csv"):
            with self.subTest(file_name=ascii(name)):
                self.assertRefused("data.invalid", b"a;b\n1;2\n", file_name=name, field="file_name")
        for delimiter in ("|", "", None, ";;", True):
            with self.subTest(delimiter=delimiter):
                self.assertRefused("data.invalid", b"a;b\n1;2\n", field="delimiter", delimiter=delimiter)
        xlsx = workbook_bytes({"S": [["a"]]})
        self.assertRefused("data.invalid", xlsx, "book.xlsx", "delimiter", delimiter=";")

    def test_only_csv_and_xlsx_extensions(self) -> None:
        xlsx = workbook_bytes({"S": [["a"]]})
        for name in ("statement.xls", "statement.xlsm", "statement.ods", "statement.zip", "statement", "csv"):
            with self.subTest(file_name=name):
                self.assertRefused("import.unreadable", xlsx, name)
        self.assertEqual(inspect_import_file(b"a;b\n1;2\n", file_name="STATEMENT.CSV").file_format, "csv")


class CsvInspection(InspectTestCase):
    def test_a_utf8_file_with_semicolons(self) -> None:
        data = csv_bytes("Data;Descrizione;Importo\n01/11/2026;Caffè;-1,50\n02/11/2026;Stipendio;1500,00\n")
        result = inspect_import_file(data, file_name="statement.csv")
        self.assertEqual((result.file_format, result.encoding, result.delimiter, result.warnings),
                         ("csv", "utf-8", ";", ()))
        self.assertEqual((result.sha256, result.size), (hashlib.sha256(data).hexdigest(), len(data)))
        (table,) = result.tables
        self.assertEqual((table.name, table.row_count, table.empty_row_count, table.max_columns), (None, 3, 0, 3))
        self.assertEqual(table.sample[1], import_inspect.InspectedRow(2, 2, ("01/11/2026", "Caffè", "-1,50")))
        self.assertEqual(inspect_import_file(data, file_name="statement.csv"), result)  # deterministic

    def test_bom_and_windows_1252_fallback(self) -> None:
        bom = b"\xef\xbb\xbf" + csv_bytes("Data;Importo\n01/11/2026;1\n")
        result = inspect_import_file(bom, file_name="a.csv")
        self.assertEqual((result.encoding, result.tables[0].sample[0].values[0]), ("utf-8-sig", "Data"))
        self.assertEqual(result.sha256, hashlib.sha256(bom).hexdigest())  # of the bytes, BOM included
        cp1252 = csv_bytes("Data;Descrizione\n01/11/2026;Caffè 5€\n", "windows-1252")
        with self.assertRaises(UnicodeDecodeError):
            cp1252.decode("utf-8")  # the fallback is used only because UTF-8 fails
        result = inspect_import_file(cp1252, file_name="a.csv")
        self.assertEqual((result.encoding, result.warnings), ("windows-1252", ("csv.encoding_fallback_windows_1252",)))
        self.assertEqual(result.tables[0].sample[1].values, ("01/11/2026", "Caffè 5€"))
        self.assertRefused("import.unreadable", b"a;b\n\xc3\x28;\x81\x8d\n")  # bad UTF-8, undefined in 1252

    def test_comma_and_tab_separators(self) -> None:
        for separator in (",", "\t"):
            with self.subTest(separator=ascii(separator)):
                text = separator.join(["Data", "Importo", "Note"]) + "\n" + separator.join(["1", "2", "3"]) + "\n"
                self.assertEqual(inspect_import_file(csv_bytes(text), file_name="a.csv").delimiter, separator)

    def test_quotes_multiline_cells_empty_rows_and_cells_keep_positions(self) -> None:
        text = 'Data;Descrizione;Importo\n01/11;"Rossi; Mario";-1\n02/11;"riga uno\nriga due";-2\n\n03/11;;\n'
        result = inspect_import_file(csv_bytes(text), file_name="a.csv")
        (table,) = result.tables
        self.assertEqual([(r.row, r.line, r.values) for r in table.sample], [
            (1, 1, ("Data", "Descrizione", "Importo")),
            (2, 2, ("01/11", "Rossi; Mario", "-1")),
            (3, 3, ("02/11", "riga uno\nriga due", "-2")),  # one record over lines 3-4
            (4, 5, ()),  # the empty line keeps its place
            (5, 6, ("03/11",)),  # trailing empty cells removed, inner ones kept
        ])
        self.assertEqual((table.row_count, table.empty_row_count, table.max_columns), (5, 1, 3))
        inner = inspect_import_file(csv_bytes("a;b;c\n1;;3\n"), file_name="a.csv").tables[0].sample[1]
        self.assertEqual(inner.values, ("1", "", "3"))

    def test_lines_above_the_headers_are_rows_like_the_others(self) -> None:
        text = "Banca Esempio - estratto conto\n\nData;Descrizione;Importo\n" + "01/11;Spesa;-1\n" * 6
        result = inspect_import_file(csv_bytes(text), file_name="a.csv")
        self.assertEqual(result.delimiter, ";")
        self.assertEqual(result.tables[0].sample[0], import_inspect.InspectedRow(1, 1, ("Banca Esempio - estratto conto",)))
        self.assertEqual(result.tables[0].sample[2].row, 3)  # no header row is chosen: the model will say

    def test_an_ambiguous_or_unrecognised_separator_is_not_chosen(self) -> None:
        ambiguous = csv_bytes("a;b,c\n1;2,3\n4;5,6\n")
        result = inspect_import_file(ambiguous, file_name="a.csv")
        self.assertEqual((result.delimiter, result.delimiter_candidates, result.tables, result.warnings),
                         (None, (";", ","), (), ("csv.delimiter_ambiguous",)))
        explicit = inspect_import_file(ambiguous, file_name="a.csv", delimiter=",")
        self.assertEqual((explicit.delimiter, explicit.tables[0].sample[0].values), (",", ("a;b", "c")))
        single = inspect_import_file(csv_bytes("one column\nvalue\n"), file_name="a.csv")
        self.assertEqual((single.delimiter, single.delimiter_candidates, single.warnings),
                         (None, (), ("csv.delimiter_not_recognised",)))

    def test_unreadable_csv_files(self) -> None:
        for name, data in (("no data", b"\n\n\r\n"), ("NUL", b"a;b\n1;\x00\n"), ("zip", zip_bytes([("a", b"x")])),
                           ("bad quote", b'a;b\n1;"x"y\n'), ("open quote", b'a;b\n1;"never closed\n')):
            with self.subTest(case=name):
                self.assertRefused("import.unreadable", data, delimiter=";")
        error = self.assertRefused("import.unreadable", b'IBAN;SECRET-VALUE\n1;"SECRET"x\n', delimiter=";")
        self.assertNotIn("SECRET", str(error))  # messages never repeat file content

    def test_limits(self) -> None:
        self.assertEqual(inspect_import_file(exact_size_csv(15 * MiB), file_name="a.csv").size, 15 * MiB)
        self.assertRefused("import.limits", b"a" * (15 * MiB + 1))
        wide = ";".join(f"c{n}" for n in range(200)) + "\n"
        self.assertEqual(inspect_import_file(csv_bytes(wide * 2), file_name="a.csv").tables[0].max_columns, 200)
        self.assertRefused("import.limits", csv_bytes((wide.rstrip("\n") + ";c200\n") * 2))
        self.assertEqual(inspect_import_file(csv_bytes("a;" + "x" * 1000 + "\n"), file_name="a.csv",
                                             delimiter=";").tables[0].max_columns, 2)
        self.assertRefused("import.limits", csv_bytes("a;" + "x" * 1001 + "\n"), delimiter=";")
        self.assertRefused("import.limits", csv_bytes('a;"' + "x" * 200_000 + '"\n'), delimiter=";")  # csv's own cap
        self.assertEqual(inspect_import_file(b"a;b\n" * 50_000, file_name="a.csv").tables[0].row_count, 50_000)
        self.assertRefused("import.limits", b"a;b\n" * 50_001)

    def test_the_sample_is_small(self) -> None:
        result = inspect_import_file(b"a;b\n" * 1000, file_name="a.csv")
        self.assertEqual((result.tables[0].row_count, len(result.tables[0].sample)), (1000, 10))


class XlsxInspection(InspectTestCase):
    def test_sheets_types_and_formulas(self) -> None:
        book = workbook_bytes({
            "Movimenti": [["Data", "Importo", "Testo", "Doppio"], [datetime(2026, 11, 1), -12.5, "Caffè", "=B2*2"],
                          [datetime(2026, 11, 2), 1500, None, "=B3*2"], []],
            "Note": [["solo testo"]],
        })
        # openpyxl writes formulas without a cached value; give the first one a cache, as Excel would.
        book = rewrite_part(book, "xl/worksheets/sheet1.xml",
                            lambda xml: re.sub(r"<f>B2\*2</f>(<v\s*/>|<v></v>)?", "<f>B2*2</f><v>-25</v>", xml))
        result = inspect_import_file(book, file_name="book.xlsx")
        self.assertEqual((result.file_format, result.encoding, result.delimiter, result.warnings),
                         ("xlsx", None, None, ()))
        self.assertEqual([t.name for t in result.tables], ["Movimenti", "Note"])
        first = result.tables[0]
        self.assertEqual((first.row_count, first.max_columns), (3, 4))
        self.assertEqual(first.sample[1].values, (datetime(2026, 11, 1), -12.5, "Caffè", -25))  # cached value
        self.assertEqual(first.sample[2].values, (datetime(2026, 11, 2), 1500))  # no cache: empty, never evaluated
        self.assertEqual([r.row for r in first.sample], [1, 2, 3])
        self.assertIsNone(first.sample[0].line)
        self.assertEqual(result.sha256, hashlib.sha256(book).hexdigest())

    def test_a_false_dimension_does_not_hide_rows(self) -> None:
        book = workbook_bytes({"S": [[f"r{r}c{c}" for c in range(3)] for r in range(10)]})
        book = rewrite_part(book, "xl/worksheets/sheet1.xml",
                            lambda xml: re.sub(r'<dimension ref="[^"]+"\s*/>', '<dimension ref="A1:A1"/>', xml))
        table = inspect_import_file(book, file_name="book.xlsx").tables[0]
        self.assertEqual((table.row_count, table.max_columns), (10, 3))

    def test_row_column_and_cell_limits(self) -> None:
        self.assertEqual(inspect_import_file(workbook_bytes({"S": [["c"] * 200]}), file_name="b.xlsx")
                         .tables[0].max_columns, 200)
        self.assertRefused("import.limits", workbook_bytes({"S": [["c"] * 201]}), "b.xlsx")
        self.assertEqual(inspect_import_file(workbook_bytes({"S": [["x" * 1000]]}), file_name="b.xlsx")
                         .tables[0].max_columns, 1)
        self.assertRefused("import.limits", workbook_bytes({"S": [["x" * 1001]]}), "b.xlsx")
        # 50,000 rows in the whole file: two sheets that pass alone but not together.
        exact = workbook_bytes({"A": [[1]] * 30_000, "B": [[2]] * 20_000}, write_only=True)
        self.assertEqual([t.row_count for t in inspect_import_file(exact, file_name="b.xlsx").tables], [30_000, 20_000])
        over = workbook_bytes({"A": [[1]] * 30_000, "B": [[2]] * 20_001}, write_only=True)
        self.assertRefused("import.limits", over, "b.xlsx")

    def test_the_sample_is_bounded_across_sheets(self) -> None:
        book = workbook_bytes({f"S{n}": [[n, r] for r in range(12)] for n in range(12)})
        result = inspect_import_file(book, file_name="b.xlsx")
        self.assertEqual([len(t.sample) for t in result.tables], [10] * 10 + [0, 0])
        self.assertEqual([t.row_count for t in result.tables], [12] * 12)  # still counted
        self.assertEqual(result.warnings, ("xlsx.sample_limit_reached",))

    def test_the_workbook_is_closed_after_success_and_after_an_error(self) -> None:
        opened = []
        original = openpyxl.load_workbook

        def spy(*args, **kwargs):
            opened.append(original(*args, **kwargs))
            return opened[-1]

        with mock.patch("openpyxl.load_workbook", side_effect=spy):
            inspect_import_file(workbook_bytes({"S": [["a"]]}), file_name="b.xlsx")
            self.assertRefused("import.limits", workbook_bytes({"S": [["c"] * 201]}), "b.xlsx")
        self.assertEqual(len(opened), 2)
        for workbook in opened:
            self.assertIsNone(workbook._archive.fp)  # read-only workbooks close their ZIP in close()


class HostileContainers(InspectTestCase):
    def test_not_an_xlsx(self) -> None:
        book = workbook_bytes({"S": [["a"]]})
        for name, data in (("text", b"a;b\n1;2\n"), ("prefix before the ZIP", b"junk" + book),
                           ("ZIP without workbook", zip_bytes([("readme.txt", b"hello")])),
                           ("truncated", book[: len(book) // 2])):
            with self.subTest(case=name):
                self.assertRefused("import.unreadable", data, "book.xlsx")
        macro = rewrite_part(book, "[Content_Types].xml", lambda xml: xml)  # same parts, plus a VBA project
        macro = zip_bytes([(e.filename, zipfile.ZipFile(io.BytesIO(macro)).read(e))
                           for e in zipfile.ZipFile(io.BytesIO(macro)).infolist()] + [("xl/vbaProject.bin", b"vba")])
        self.assertRefused("import.unreadable", macro, "book.xlsx")

    def test_unsafe_entry_names_and_encryption(self) -> None:
        base = [("[Content_Types].xml", b"<Types/>"), ("xl/workbook.xml", b"<workbook/>")]
        for name, entry in (("absolute", "/etc/passwd"), ("traversal", "xl/../../evil"), ("backslash", "xl\\evil"),
                            ("drive", "C:/evil")):
            with self.subTest(case=name):
                self.assertRefused("import.unreadable", zip_bytes(base + [(entry, b"x")]), "book.xlsx")
        self.assertRefused("import.unreadable", zip_bytes(base + [("xl/A.xml", b"1"), ("xl/a.xml", b"2")]),
                           "book.xlsx")  # duplicate names, letter case ignored
        encrypted = patch_central_directory(zip_bytes(base), "xl/workbook.xml", flags=0x1)
        self.assertRefused("import.unreadable", encrypted, "book.xlsx")

    def test_size_entry_count_and_ratio_limits(self) -> None:
        base = [("[Content_Types].xml", b"<Types/>"), ("xl/workbook.xml", b"<workbook/>")]
        self.assertRefused("import.limits", zip_bytes(base + [(f"x/{n}", b"") for n in range(999)]), "book.xlsx")
        self.assertRefused("import.limits", zip_bytes(base + [("xl/zeros.bin", b"\0" * (2 * MiB))]), "book.xlsx")
        stored = zip_bytes(base + [("xl/big.bin", b"z" * 1000)], zipfile.ZIP_STORED)
        self.assertRefused("import.limits", patch_central_directory(stored, "xl/big.bin", compressed=MiB,
                                                                    uncompressed=60 * MiB), "book.xlsx")
        three = zip_bytes(base + [(f"xl/p{n}.bin", b"z" * 1000) for n in range(3)], zipfile.ZIP_STORED)
        for n in range(3):  # 40 MiB each, ratio 40:1 each: only the total (120 MiB) is over
            three = patch_central_directory(three, f"xl/p{n}.bin", compressed=MiB, uncompressed=40 * MiB)
        self.assertRefused("import.limits", three, "book.xlsx")

    def test_a_part_that_lies_about_its_size(self) -> None:
        book = workbook_bytes({"S": [["x" * 500] for _ in range(20)]})
        part = "xl/worksheets/sheet1.xml"
        entry = next(e for e in zipfile.ZipFile(io.BytesIO(book)).infolist() if e.filename == part)
        lying = patch_central_directory(book, part, uncompressed=entry.file_size // 2)
        error = self.assertRefused("import.unreadable", lying, "book.xlsx")
        self.assertNotIn("x" * 20, str(error))

    def test_a_lying_part_that_openpyxl_never_reads_is_caught_by_the_streaming_check(self) -> None:
        # Only the ZIP streaming verification can see this one: the workbook itself would open fine.
        book = workbook_bytes({"S": [["a"]]})
        source = zipfile.ZipFile(io.BytesIO(book))
        extra = b"".join(b"line %06d of an image-like part\n" % n for n in range(2000))
        rebuilt = zip_bytes([(e.filename, source.read(e)) for e in source.infolist()] + [("xl/media/image1.bin", extra)])
        source.close()
        self.assertEqual(len(inspect_import_file(rebuilt, file_name="book.xlsx").tables), 1)  # honest: accepted
        lying = patch_central_directory(rebuilt, "xl/media/image1.bin", uncompressed=len(extra) // 2)
        self.assertRefused("import.unreadable", lying, "book.xlsx")


class Perimeter(unittest.TestCase):
    def test_the_module_has_no_database_or_file_writes(self) -> None:
        tree = ast.parse(Path(import_inspect.__file__).read_text(encoding="utf-8"))
        called = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        for forbidden in ("open", "storage.write", "sqlcipher3.connect", "Path", "tempfile.mkstemp",
                          "zipfile.ZipFile.extractall", "archive.extractall"):
            self.assertNotIn(forbidden, called)
        imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertLessEqual(imported, {"__future__", "csv", "hashlib", "io", "zipfile", "dataclasses", "openpyxl",
                                        "openpyxl.xml", "pecunia._validation", "pecunia.settings",
                                        "pecunia.storage"})


class TargetedInspection(unittest.TestCase):
    def test_header_rows_and_later_samples_keep_exact_row_numbers(self):
        for number in (1, 10, 11, 19, 10000):
            with self.subTest(number=number):
                data = workbook_bytes({'Statement': [['PF']] * (number-1) + [['Date', 'Amount'], ['2026-11-01', 30], ['2026-11-02', -2]]})
                result = inspect_import_file(data, file_name='synthetic.xlsx', sheet_name='Statement', header_row=number)
                self.assertEqual([r.row for r in result.tables[0].sample], [number, number+1, number+2])
                self.assertEqual(result.tables[0].sample[0].values, ('Date', 'Amount'))

    def test_target_sheet_has_priority_beyond_the_global_sample_budget(self):
        sheets = {f'Sheet {i}': [['A']] * 12 for i in range(12)}
        sheets['Last'] = [['PF']] * 18 + [['Date', 'Amount'], ['2026-11-01', 1]]
        result = inspect_import_file(workbook_bytes(sheets), file_name='many.xlsx', sheet_name='Last', header_row=19)
        self.assertEqual(result.tables[-1].sample[0].row, 19)
        self.assertEqual(len(result.tables), 13)
        self.assertLessEqual(sum(len(t.sample) for t in result.tables), 100)
        self.assertTrue(all(len(t.sample) <= 10 for t in result.tables))

    def test_invalid_selection_and_unusable_header_are_explicit(self):
        data = workbook_bytes({'Exact': [['PF'], [], [12, None], ['A', 'B']]})
        for arguments,code in [({'header_row':0},'data.invalid'),({'header_row':10001},'data.invalid'),
                               ({'header_row':True},'data.invalid'),({'header_row':'19'},'data.invalid'),
                               ({'sheet_name':'exact'},'import.sheet_not_found'),
                               ({'header_row':5},'import.header_invalid'),({'header_row':2},'import.header_invalid'),
                               ({'header_row':3},'import.header_invalid')]:
            with self.subTest(arguments=arguments),self.assertRaises(StorageError) as caught:
                inspect_import_file(data, file_name='test.xlsx', **arguments)
            self.assertEqual(caught.exception.code, code)

    def test_csv_record_number_differs_from_physical_line(self):
        data = b'"Preliminary\nrecord";x\nPF;y\nDate;Amount\n2026-11-01;30\n'
        result = inspect_import_file(data, file_name='test.csv', delimiter=';', header_row=3)
        self.assertEqual([(r.row,r.line) for r in result.tables[0].sample], [(3,4),(4,5)])
        self.assertEqual(result.tables[0].sample[0].values, ('Date','Amount'))
        with self.assertRaises(StorageError):
            inspect_import_file(data, file_name='test.csv', delimiter=';', sheet_name='Wrong', header_row=3)

    def test_unsampled_bad_cells_and_other_sheets_are_still_checked(self):
        for sheets in ({'A':[['Date']] + [['valid']] * 20 + [['x' * 1001]]}, {'A':[['Date']], 'B':[['x' * 1001]]}):
            with self.subTest(sheets=list(sheets)),self.assertRaises(StorageError) as caught:
                inspect_import_file(workbook_bytes(sheets), file_name='test.xlsx', sheet_name='A', header_row=1)
            self.assertEqual(caught.exception.code,'import.limits')

    def test_unselected_duplicate_or_empty_cells_do_not_reject_the_header(self):
        result = inspect_import_file(workbook_bytes({'A': [['Date',None,'Unused','Unused','Amount']]}), file_name='test.xlsx', header_row=1)
        self.assertEqual(result.tables[0].sample[0].values, ('Date',None,'Unused','Unused','Amount'))


if __name__ == "__main__":
    unittest.main()
