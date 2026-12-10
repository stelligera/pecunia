"""Inspection of a bank file before an import (the `import/inspect` step): read only, no database.

`inspect_import_file(file_bytes, file_name=..., delimiter="auto", sheet_name=None, header_row=None)` reads an
untrusted CSV or XLSX file given as
bytes and returns what the model and mapping step needs to know: format, SHA-256 of the original bytes, CSV
encoding and separator, XLSX sheet names, and for each table the number of rows read, the widest row and a small
sample with original row numbers. With an explicit header_row it retains that row and following rows of the
selected table; otherwise it samples the initial rows. It never detects a header or chooses financial columns,
and converts no value: that is the preview with a model. Every table is still scanned against the same limits.

How it stays safe with hostile files:
- Everything is checked against fixed limits: 15 MiB of input;
  50,000 rows in the whole file (all sheets together), 200 columns, 1,000 characters per cell; for XLSX at most
  1,000 ZIP entries and 100 MiB uncompressed.
- XLSX: the ZIP container is checked with `zipfile` before any parser (entry names, encryption, declared sizes,
  compression ratio, then every entry is streamed with a cap to catch sizes that lie), the XML parser must be the
  hardened one (`defusedxml`, used by openpyxl when installed), and the workbook is opened with
  `read_only=True, data_only=True, keep_links=False`: no macro, no formula evaluation (a formula gives its cached
  value, or an empty cell), no external link. `<dimension>` is never trusted (`reset_dimensions()`).
- Only small aggregates and the sample are kept in memory; nothing is written anywhere.

Errors are `StorageError` with these codes: `data.invalid` (bad arguments), `import.unreadable`
(not a readable CSV/XLSX, unsafe container), `import.limits` (a limit is exceeded). Messages never repeat file
content, cell values or paths. `internal` only if the XML parser of the environment is not the hardened one.
"""

from __future__ import annotations

import csv
import hashlib
import io
import zipfile
from dataclasses import dataclass

from pecunia._validation import check_text, invalid
from pecunia.settings import DELIMITERS, HEADER_ROW_MAX
from pecunia.storage import StorageError

MiB = 1024 * 1024
FILE_MAX_BYTES = 15 * MiB
ROWS_MAX = 50_000  # rows in the whole file, all sheets together
COLUMNS_MAX = 200
CELL_CHARS_MAX = 1_000
ZIP_ENTRIES_MAX = 1_000
ZIP_TOTAL_MAX = 100 * MiB
# Defensive limits against hostile ZIP containers; a real bank workbook stays far below them.
ZIP_ENTRY_MAX = 50 * MiB
ZIP_RATIO_MAX = 100  # uncompressed / compressed size of one entry
SAMPLE_ROWS_PER_TABLE = 10
SAMPLE_ROWS_MAX = 100  # all tables together; later sheets are still counted, without sample rows
DETECTION_RECORDS = 50  # non-empty CSV records looked at to recognise the separator
FILE_NAME_MAX = 255  # like import_batches.file_name

CSV_SEPARATORS = tuple(d for d in DELIMITERS if d != "auto")  # ";", ",", tab: the separators of the models
CSV_ENCODINGS = ("utf-8", "utf-8-sig", "windows-1252")


@dataclass(frozen=True)
class InspectedRow:
    """One sampled row. `row`: 1-based record number (CSV, empty records included) or sheet row number (XLSX).
    `line`: CSV only, the physical line where the record starts (a quoted cell may span lines); None for XLSX.
    `values`: the cells as read, trailing empty cells removed. CSV cells are `str`; XLSX cells keep the type
    openpyxl gives (str, int, float, bool, datetime/date/time/timedelta, or None for an empty cell)."""

    row: int
    line: int | None
    values: tuple


@dataclass(frozen=True)
class InspectedTable:
    """The CSV table, or one XLSX worksheet. Counts cover every row read, not only the sample."""

    name: str | None  # the sheet name; None for CSV
    row_count: int  # rows read, empty ones included
    empty_row_count: int
    max_columns: int  # widest row, trailing empty cells not counted
    sample: tuple[InspectedRow, ...]  # the first rows (at most SAMPLE_ROWS_PER_TABLE), in file order


@dataclass(frozen=True)
class ImportInspection:
    """Result of `inspect_import_file`.

    - `file_format`: "csv" or "xlsx"; `sha256` and `size`: of the original bytes.
    - CSV: `encoding` ("utf-8", "utf-8-sig" with BOM, or "windows-1252" as a declared fallback with a warning);
      `delimiter`: the separator used, or None if it could not be recognised without guessing; then
      `delimiter_candidates` lists the plausible ones and `tables` is empty: call again with `delimiter=`.
    - XLSX: `encoding` and `delimiter` are None; one table per worksheet, in workbook order.
    - `warnings`: stable codes (see docs/FINANCIAL-ENGINE.md), for information only.
    """

    file_name: str
    file_format: str
    sha256: str
    size: int
    encoding: str | None
    delimiter: str | None
    delimiter_candidates: tuple[str, ...]
    tables: tuple[InspectedTable, ...]
    warnings: tuple[str, ...]


def inspect_import_file(file_bytes: bytes, *, file_name: str, delimiter: str = "auto",
                        sheet_name: str | None = None, header_row: int | None = None) -> ImportInspection:
    """Inspect a CSV or XLSX bank file given as bytes; see the module docstring. Writes nothing."""
    if not isinstance(file_bytes, bytes):
        raise invalid("file_bytes", "must be bytes.")
    if not file_bytes:
        raise invalid("file_bytes", "must not be empty.")
    file_format = _check_file_name(file_name)
    if not isinstance(delimiter, str) or delimiter not in DELIMITERS:
        raise invalid("delimiter", "must be auto, ';', ',' or a tab character.")
    if len(file_bytes) > FILE_MAX_BYTES:
        raise StorageError("import.limits", "The file is larger than 15 MiB.")
    if header_row is not None and (type(header_row) is not int or not 1 <= header_row <= HEADER_ROW_MAX):
        raise invalid("header_row", "must be None or an integer from 1 to 10000.")
    if sheet_name is not None and (type(sheet_name) is not str or not sheet_name):
        raise invalid("sheet_name", "must be None or an exact nonempty sheet name.")
    if file_format == "csv" and sheet_name is not None:
        raise invalid("sheet_name", "applies to XLSX only.")
    digest = hashlib.sha256(file_bytes).hexdigest()  # of the original bytes, before any decoding
    if file_format == "csv":
        return _inspect_csv(file_bytes, file_name, digest, delimiter, header_row)
    if delimiter != "auto":
        raise invalid("delimiter", "applies to CSV files only.")
    return _inspect_xlsx(file_bytes, file_name, digest, sheet_name, header_row)


def _check_file_name(file_name: object) -> str:
    """The name is untrusted metadata: text, 1-255 characters, no path; its extension gives the format."""
    check_text(file_name, "file_name")
    if not 1 <= len(file_name) <= FILE_NAME_MAX or file_name != file_name.strip():
        raise invalid("file_name", "must have 1 to 255 characters, without outer spaces.")
    if any(char in file_name for char in "/\\\0") or any(ord(char) < 32 for char in file_name):
        raise invalid("file_name", "must be a plain file name, without path or control characters.")
    extension = file_name.rpartition(".")[2].casefold() if "." in file_name else ""
    if extension == "csv":
        return "csv"
    if extension == "xlsx":
        return "xlsx"
    # .xls, .xlsm, .ods, .zip, ... are not in the import perimeter: only real CSV and XLSX files.
    raise StorageError("import.unreadable", "Only .csv and .xlsx files can be imported.")


# CSV


def _inspect_csv(data: bytes, file_name: str, digest: str, delimiter: str, header_row: int | None = None) -> ImportInspection:
    text, encoding, warnings = _csv_text(data)
    candidates: tuple[str, ...] = ()
    if delimiter == "auto":
        candidates = _plausible_separators(text)
        if len(candidates) != 1:  # none or several: no silent choice
            warnings.append("csv.delimiter_not_recognised" if not candidates else "csv.delimiter_ambiguous")
            return ImportInspection(file_name, "csv", digest, len(data), encoding, None, candidates, (),
                                    tuple(warnings))
        delimiter = candidates[0]
    table = _read_csv_table(text, delimiter, header_row)
    return ImportInspection(file_name, "csv", digest, len(data), encoding, delimiter, candidates, (table,),
                            tuple(warnings))


def _csv_text(data: bytes) -> tuple[str, str, list[str]]:
    """The text of a CSV file with its encoding and warnings; ZIP bytes and NUL characters are refused."""
    if data.startswith(b"PK\x03\x04"):
        raise StorageError("import.unreadable", "The file is a ZIP archive, not a CSV file.")
    text, encoding, warnings = _decode(data)
    if "\0" in text:
        raise StorageError("import.unreadable", "The file contains NUL characters: it is not a text file.")
    return text, encoding, warnings


def _decode(data: bytes) -> tuple[str, str, list[str]]:
    """Strict UTF-8 first (a BOM is accepted); only if that fails, Windows-1252, declared with a warning: it is a
    fallback, not a detection. No replacement characters: undecodable bytes refuse the file."""
    try:
        if data.startswith(b"\xef\xbb\xbf"):
            return data.decode("utf-8-sig"), "utf-8-sig", []
        return data.decode("utf-8"), "utf-8", []
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("windows-1252"), "windows-1252", ["csv.encoding_fallback_windows_1252"]
    except UnicodeDecodeError:
        raise StorageError("import.unreadable", "The file is neither UTF-8 nor Windows-1252 text.") from None


def _plausible_separators(text: str) -> tuple[str, ...]:
    """Separators that split the first non-empty records into one same width of at least 2 columns for at least
    80% of them (lines above the headers, like a bank title, may differ). A heuristic: when it finds none or
    several, the caller reports it instead of choosing."""
    plausible = []
    for separator in CSV_SEPARATORS:
        widths = []
        try:
            for record in csv.reader(io.StringIO(text, newline=""), delimiter=separator, strict=True):
                if record:
                    widths.append(len(record))
                    if len(widths) == DETECTION_RECORDS:
                        break
        except csv.Error:
            continue  # this separator does not parse the file
        if widths:
            width = max(set(widths), key=widths.count)
            if width >= 2 and widths.count(width) >= 0.8 * len(widths):
                plausible.append(separator)
    return tuple(plausible)


def _read_csv_table(text: str, delimiter: str, header_row: int | None = None) -> InspectedTable:
    """Read every record once, keeping counts and the requested bounded sample; nothing else is stored."""
    row_count = empty_rows = max_columns = 0
    sample = []
    for row in _csv_rows(text, delimiter):
        row_count += 1
        max_columns = max(max_columns, len(row.values))
        if not row.values:
            empty_rows += 1
        if row.row >= (header_row or 1) and len(sample) < SAMPLE_ROWS_PER_TABLE:
            sample.append(row)
    if row_count == 0 or row_count == empty_rows:
        raise StorageError("import.unreadable", "The CSV file has no data.")
    table = InspectedTable(None, row_count, empty_rows, max_columns, tuple(sample))
    _check_selected_header(table, header_row)
    return table


def _csv_rows(text: str, delimiter: str):
    """Every CSV record as an `InspectedRow` (trailing empty cells removed), one at a time, with the row limits
    checked on each record. Shared by the inspection and the model application (import_mapping)."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    row_count = previous_line = 0
    try:
        for record in reader:
            row_count += 1
            if row_count > ROWS_MAX:
                raise StorageError("import.limits", "The file has more than 50,000 rows.")
            start_line, previous_line = previous_line + 1, reader.line_num
            values = _trim(record, "")
            _check_row(values)
            yield InspectedRow(row_count, start_line, tuple(values))
    except csv.Error as error:
        if str(error).startswith("field larger than field limit"):  # csv's own cap (131,072) is above ours
            raise StorageError("import.limits", "A cell has more than 1,000 characters.") from None
        raise StorageError("import.unreadable", "The CSV file is malformed (quotes or separators).") from None


# XLSX


def _inspect_xlsx(data: bytes, file_name: str, digest: str, sheet_name: str | None = None, header_row: int | None = None) -> ImportInspection:
    workbook = _open_workbook(data)
    tables = []
    warnings: list[str] = []
    rows_left = ROWS_MAX
    sample_left = SAMPLE_ROWS_MAX
    try:
        selected = sheet_name or workbook.worksheets[0].title
        if selected not in workbook.sheetnames:
            raise StorageError("import.sheet_not_found", "The selected sheet does not exist.")
        # Earlier sheets must not exhaust the sample budget reserved for the selected header.
        reserved = SAMPLE_ROWS_PER_TABLE if header_row is not None else 0
        for sheet in workbook.worksheets:
            targeted = sheet.title == selected
            budget = SAMPLE_ROWS_PER_TABLE if targeted and reserved else max(0, sample_left - reserved)
            table = _read_sheet(sheet, rows_left, budget, header_row if targeted else None)
            if targeted:
                reserved = 0
            rows_left -= table.row_count
            sample_left -= len(table.sample)
            tables.append(table)
        if sample_left == 0 and any(t.row_count and not t.sample for t in tables):
            warnings.append("xlsx.sample_limit_reached")
    except StorageError:
        raise
    except Exception:
        raise StorageError("import.unreadable", "The XLSX file cannot be read as a workbook.") from None
    finally:
        workbook.close()
    if not tables:
        raise StorageError("import.unreadable", "The workbook has no worksheet.")
    if header_row is not None:
        _check_selected_header(next(t for t in tables if t.name == selected), header_row)
    return ImportInspection(file_name, "xlsx", digest, len(data), None, None, (), tuple(tables), tuple(warnings))


def _open_workbook(data: bytes):
    """All the XLSX checks, then the workbook opened read-only; the caller must close it (also on error).
    Shared by the inspection and the model application (import_mapping)."""
    archive = _check_zip(data)
    try:
        _check_xlsx_parts(archive)
    finally:
        archive.close()
    import openpyxl  # imported here: CSV inspection does not need it
    import openpyxl.xml

    if openpyxl.xml.DEFUSEDXML is not True or openpyxl.xml.LXML:
        raise StorageError("internal", "The XML parser is not the hardened one; XLSX files are refused.")
    try:
        return openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    except Exception:  # any parser failure: the file is not a readable workbook (details may quote content)
        raise StorageError("import.unreadable", "The XLSX file cannot be read as a workbook.") from None


def _check_zip(data: bytes) -> zipfile.ZipFile:
    """The ZIP container checks, made before any parser sees the bytes."""
    if not data.startswith(b"PK\x03\x04"):  # also refuses bytes glued in front of a ZIP
        raise StorageError("import.unreadable", "The file is not an XLSX workbook.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, EOFError):
        raise StorageError("import.unreadable", "The file is not a valid ZIP container.") from None
    try:
        entries = archive.infolist()
        if len(entries) > ZIP_ENTRIES_MAX:
            raise StorageError("import.limits", "The workbook has more than 1,000 parts.")
        seen, total = set(), 0
        for entry in entries:
            name = entry.orig_filename
            if ("\\" in name or name.startswith("/") or (len(name) > 1 and name[1] == ":")
                    or ".." in name.split("/") or "\0" in name):
                raise StorageError("import.unreadable", "The workbook contains an unsafe part name.")
            if name.casefold() in seen:
                raise StorageError("import.unreadable", "The workbook contains two parts with the same name.")
            seen.add(name.casefold())
            if entry.flag_bits & 0x1:
                raise StorageError("import.unreadable", "The workbook contains an encrypted part.")
            if entry.file_size > ZIP_ENTRY_MAX:
                raise StorageError("import.limits", "A part of the workbook is larger than 50 MiB.")
            if entry.file_size and (entry.compress_size == 0 or entry.file_size > ZIP_RATIO_MAX * entry.compress_size):
                raise StorageError("import.limits", "A part of the workbook is compressed more than 100 to 1.")
            total += entry.file_size
        if total > ZIP_TOTAL_MAX:
            raise StorageError("import.limits", "The workbook is larger than 100 MiB uncompressed.")
        for entry in entries:  # declared sizes may lie: stream each part with a cap (zipfile also checks the CRC)
            read = 0
            try:
                with archive.open(entry) as stream:
                    while chunk := stream.read(64 * 1024):
                        read += len(chunk)
                        if read > entry.file_size:
                            raise StorageError("import.limits", "A part of the workbook is larger than declared.")
            except (zipfile.BadZipFile, EOFError, NotImplementedError, ValueError, RuntimeError, OSError):
                raise StorageError("import.unreadable", "A part of the workbook is damaged.") from None
            if read != entry.file_size:
                raise StorageError("import.unreadable", "A part of the workbook is damaged.")
        return archive
    except BaseException:
        archive.close()
        raise


def _check_xlsx_parts(archive: zipfile.ZipFile) -> None:
    """A real XLSX: the content types and the workbook part exist; no macro project (an .xlsm renamed)."""
    names = {entry.filename for entry in archive.infolist()}
    if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
        raise StorageError("import.unreadable", "The file is not an XLSX workbook.")
    content_types = archive.read("[Content_Types].xml")  # size already capped by the ZIP checks
    if "xl/vbaProject.bin" in names or b"macroEnabled" in content_types:
        raise StorageError("import.unreadable", "Macro-enabled workbooks are not supported.")


def _read_sheet(sheet, rows_left: int, sample_left: int, header_row: int | None = None) -> InspectedTable:
    """Stream one worksheet, keeping counts and the requested bounded sample."""
    row_count = empty_rows = max_columns = 0
    sample = []
    for row in _sheet_rows(sheet, rows_left):
        row_count += 1
        max_columns = max(max_columns, len(row.values))
        if not row.values:
            empty_rows += 1
        if row.row >= (header_row or 1) and len(sample) < min(SAMPLE_ROWS_PER_TABLE, sample_left):
            sample.append(row)
    return InspectedTable(sheet.title, row_count, empty_rows, max_columns, tuple(sample))


def _sheet_rows(sheet, rows_left: int):
    """Every row of one worksheet as an `InspectedRow` (trailing empty cells removed), one at a time, with the row
    limits checked. `<dimension>` may be false: it is reset so every stored row is read. Shared by the
    inspection and the model application (import_mapping)."""
    sheet.reset_dimensions()
    for row_number, cells in enumerate(sheet.iter_rows(values_only=True), start=1):
        if row_number > rows_left:
            raise StorageError("import.limits", "The file has more than 50,000 rows.")
        values = _trim(cells, None)
        _check_row(values)
        yield InspectedRow(row_number, None, tuple(values))


# Shared row checks


def _trim(cells, empty) -> list:
    """The row without its trailing empty cells (`empty`: "" for CSV, None for XLSX); inner cells unchanged."""
    values = list(cells)
    while values and values[-1] in (empty, None):
        values.pop()
    return values


def _check_row(values: list) -> None:
    if len(values) > COLUMNS_MAX:
        raise StorageError("import.limits", "A row has more than 200 columns.")
    for value in values:
        if isinstance(value, str) and len(value) > CELL_CHARS_MAX:
            raise StorageError("import.limits", "A cell has more than 1,000 characters.")


def _check_selected_header(table: InspectedTable, header_row: int | None) -> None:
    # Validate after the full scan; a completed sample never bypasses file limits.
    if header_row is not None and (not table.sample or table.sample[0].row != header_row
            or not any(isinstance(value, str) and value for value in table.sample[0].values)):
        raise StorageError("import.header_invalid", "The selected header row is missing or has no usable text.")
