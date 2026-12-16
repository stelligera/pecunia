"""Export of chosen real movements as one XLSX workbook built in memory.

The caller passes the session connection of the open profile (the `/api/export` route does so through the
SessionManager).

    export = export_movements_xlsx(connection, ids=movement_ids, expected_revision=7, language="it-IT")
    export.file_name    # "movimenti_20261126_093015.xlsx": catalogue prefix, local time of this computer
    export.file_bytes   # the complete .xlsx document; nothing was written to disk

The caller (the interface) sends every id of the set the user sees: all movements, or all the filtered ones on
every page. This module never interprets filters, pages or checkboxes and never uses names or amounts sent by a
client: it reads everything again from the profile.

How it stays safe:
- inputs are checked first; then ONE read transaction (BEGIN, only SELECT, ROLLBACK), as in the ledger readers:
  the revision must be the expected one, and currency, movements and CURRENT names come from that same snapshot;
- the transaction is closed before the workbook is built, so no SQLite lock is held while XlsxWriter compresses;
  the document shows the snapshot that was read, even if someone writes right after;
- amounts stay exact integers until the cell: `Decimal(minor).scaleb(-2)` gives the exact value in units, which is
  then handed to the library as the nearest binary number (two decimals are always recovered exactly);
- dates are real Excel dates (`write_datetime` with a `datetime.date`), never text or a serial made by hand;
- every text goes through `write_string`, so `=1+1`, `+123`, `@SUM` or a URL stay literal text; the automatic
  conversions of the generic `write()` are also switched off;
- `in_memory=True`: XlsxWriter keeps every XML part in memory instead of temporary files, so no plain financial
  file is created on disk by the exporter or the library (a test watches every file opened during the export).
  The returned bytes are NOT encrypted: whoever saves them must keep the file somewhere safe.

Errors (`StorageError`): `data.invalid` (bad argument, id malformed, repeated or unknown, also the id of a planned
item), `data.conflict` (the revision changed), `internal` (a transaction already open on the connection, or the
library failed), `profile.damaged` (a missing product, group or category, an unknown type or currency),
`export.limits` (more rows than one Excel sheet holds), `export.unrepresentable` (a stored text that the library
cannot write faithfully, see `_check_representable`). Nothing partial is ever returned; error messages never repeat
a stored text or an id.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date as calendar_date, datetime
from decimal import Decimal

import sqlcipher3
import xlsxwriter
from xlsxwriter.exceptions import XlsxWriterException

from pecunia import languages, storage
from pecunia._validation import check_date, check_id, check_revision, invalid, is_integer
from pecunia.ledger import LISTED_KINDS
from pecunia.settings import PRODUCT_TYPES
from pecunia.storage import StorageError

# Export texts come from the catalogue of the requested language (web/locales/<tag>.json, read with
# pecunia.languages) and its date format from the registry: no table per language lives in Python. Below is only the
# static concept -> catalogue key map. The ten columns A-J, in their fixed order.
HEADER_KEYS = ("exports.xlsx.headers.date", "exports.xlsx.headers.group", "exports.xlsx.headers.product_type",
               "exports.xlsx.headers.product", "exports.xlsx.headers.kind", "exports.xlsx.headers.category",
               "exports.xlsx.headers.description", "exports.xlsx.headers.amount", "exports.xlsx.headers.deduction",
               "exports.xlsx.headers.notes")
SHEET_NAME_KEY = "exports.xlsx.sheet_name"
FILE_NAME_PREFIX_KEY = "exports.xlsx.file_name_prefix"
# Labels of the schema domains. The product type texts are the GUI's (same meaning and wording); the kinds have
# export wording ("Transfer", while the GUI says "Internal transfer"). Validity of stored values never depends on
# a label: rows are checked against PRODUCT_TYPES and LISTED_KINDS, the schema CHECK domains.
PRODUCT_TYPE_KEYS = {"checking": "products.types.checking", "prepaid_card": "products.types.prepaid_card",
                     "wallet": "products.types.wallet", "cash": "products.types.cash"}
KIND_KEYS = {"income": "exports.xlsx.kinds.income", "expense": "exports.xlsx.kinds.expense",
             "transfer": "exports.xlsx.kinds.transfer"}
COLUMN_WIDTHS = (12, 20, 20, 24, 15, 20, 40, 20, 18, 40)  # in characters; only for readability

SHEET_ROWS_MAX = 1_048_576  # rows of one Excel worksheet
DATA_ROWS_MAX = SHEET_ROWS_MAX - 1  # the first row holds the headers
# Ids per SELECT. SQLite refuses a statement with more host parameters than its limit (999 in old builds, 32,766
# since 3.32); 500 stays well below both and keeps the number of statements small (50,000 ids: 100 SELECTs).
IDS_PER_SELECT = 500

# Options of xlsxwriter.Workbook. `in_memory` keeps the XML parts in memory (no temporary files); the three
# conversions only affect the generic write(), which this module never uses: they are off as a second guard.
# `constant_memory` is not used: it streams rows through a temporary file on disk.
WORKBOOK_OPTIONS = {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
                    "strings_to_numbers": False}

# XlsxWriter 3.3.4 cannot write two rare kinds of text faithfully (see _check_representable).
_RICH_STRING_START, _RICH_STRING_END = "<r>", "</r>"
_BROKEN_ESCAPE = re.compile(r"_x[0-9A-Fa-f]{4}(?=_x[0-9A-Fa-f]{4}_|[\x00-\x08\x0b-\x1f￾￿])")


@dataclass(frozen=True)
class MovementExport:
    """Result of `export_movements_xlsx`: the suggested file name and the complete document. `file_bytes` is left
    out of repr() so the financial content never ends up in a log or a traceback by accident."""

    file_name: str
    file_bytes: bytes = field(repr=False)


@dataclass(frozen=True)
class _ExportRow:
    """One movement as read in the snapshot, with the CURRENT names; only what the file and the order need."""

    id: str
    date: calendar_date
    group_name: str | None
    product_type: str
    product_name: str
    kind: str
    category_name: str | None
    description: str
    amount_minor: int
    deduction_minor: int | None
    note: str


@dataclass(frozen=True)
class MovementPrint:
    """One read-only print snapshot. Rows are excluded from diagnostic representations."""

    revision: int
    currency_code: str
    rows: tuple[_ExportRow, ...] = field(repr=False)
    money_in_minor: int
    money_out_minor: int
    deduction_minor: int


def read_movement_print(connection: sqlcipher3.Connection, *, ids: list[str], expected_revision: int) -> MovementPrint:
    """Read the complete chosen set in Excel order, with the movement list's inflow/outflow summary.

    Transfer sides count as money in or out, never as ordinary income or expense. No peer is added implicitly.
    Totals stay Python integers; the HTTP boundary sends them as decimal strings to preserve large aggregates.
    """
    selection = _check_ids(ids)
    check_revision(expected_revision)
    currency, rows = _read_snapshot(connection, selection, expected_revision)
    incoming = sum(row.amount_minor for row in rows if row.kind == "income"
                   or row.kind == "transfer" and row.amount_minor > 0)
    outgoing = sum(-row.amount_minor for row in rows if row.kind == "expense"
                   or row.kind == "transfer" and row.amount_minor < 0)
    deduction = sum(row.deduction_minor or 0 for row in rows if row.kind == "expense")
    return MovementPrint(expected_revision, currency, tuple(rows), incoming, outgoing, deduction)


def _read_snapshot(connection, selection, expected_revision):
    """Share the existing export read transaction; document preparation never holds its database lock."""
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_rows(connection, selection, expected_revision)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def export_movements_xlsx(
    connection: sqlcipher3.Connection,
    *,
    ids: list[str] | tuple[str, ...],
    expected_revision: int,
    language: str,
) -> MovementExport:
    """Return an XLSX document with exactly the real movements `ids`, as stored at `expected_revision`.

    - `ids`: a list or tuple of distinct movement ids, in any order; `[]` gives a sheet with the headers only. Each
      id must name a stored movement (a planned item is not one). A transfer side gives one row; its other side is
      added only if its id is in `ids` too. Planned items and plan matches never add rows.
    - `expected_revision`: the revision of the data the user is looking at; any other gives `data.conflict`.
    - `language`: a registered interface language (`languages.CODES`, a tag such as "it-IT") whose catalogue holds
      complete export texts (headers, labels, sheet name, file name prefix); the date format comes from its registry
      entry. Nothing falls back to another language. The currency is the profile's.

    One sheet, row 1 the headers, then one row per movement ordered by date, then id, both descending (as
    `ledger.list_movements`). Columns A-J: Date, Group, Product type, Product, Type, Category, Description, Amount,
    Tax deduction, Notes. A missing group or category and an empty note give an empty cell; a missing deduction
    gives an empty cell, never 0. No formula, total, link, comment or hidden data; no id, bank category or import
    origin.
    """
    # 1. Check the input. Nothing is read yet.
    selection = _check_ids(ids)
    check_revision(expected_revision)
    if not isinstance(language, str) or language not in languages.CODES:
        raise invalid("language", "must be a registered interface language.")
    texts, problems = _read_export_texts(language)  # the catalogue is read once for the whole export
    if problems:
        raise invalid("language", "has no complete export texts.")
    if len(selection) > DATA_ROWS_MAX:  # Excel's own limit; nothing is split over sheets or cut
        raise StorageError("export.limits", "One Excel sheet holds at most 1,048,575 movements; nothing was exported.")
    now = _local_now()  # read once: the file name and the document date come from the same instant

    # 2. Read everything in one snapshot. A read transaction holds SQLite's shared lock until ROLLBACK, so no other
    # connection can commit between the revision and the last row.
    currency_code, rows = _read_snapshot(connection, selection, expected_revision)

    # 3. Build the workbook from the rows already read; the database is no longer touched.
    file_bytes = _build_workbook(rows, currency_code, texts, now)
    # The translated prefix is joined to a timestamp made here, never used as a strftime format.
    return MovementExport(texts.file_name_prefix + now.strftime("_%Y%m%d_%H%M%S.xlsx"), file_bytes)


@dataclass(frozen=True)
class _ExportTexts:
    """The texts of one export, all read from one catalogue and the registry at the start of the export."""

    headers: tuple[str, ...]
    sheet_name: str
    file_name_prefix: str
    date_format: str
    product_types: dict[str, str]
    kinds: dict[str, str]


_SHEET_NAME_FORBIDDEN = re.compile(r"[\[\]:*?/\\]")  # characters Excel refuses in a sheet name
# The file name prefix is a plain word: letters and digits (any script), with "-" or "_" inside. No separator,
# dot, space, control or format character, so it can never name another folder, hide an extension or break a
# header; Content-Disposition carries it percent-encoded (RFC 5987, pecunia/api.py).
_FILE_NAME_PREFIX = re.compile(r"[^\W_]([\w-]*[^\W_])?")
_FILE_NAME_PREFIX_MAX = 64  # characters; the whole name stays far below the 255 of NTFS, ext4 and APFS
_TEXT_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f-\x9f<>{}]")  # controls; no markup or placeholder in a cell text


def _valid_text(value: object) -> bool:
    """A plain, non-empty, trimmed text that is valid Unicode (a lone surrogate from a JSON escape is refused)."""
    if not isinstance(value, str) or not value or value != value.strip() or _TEXT_FORBIDDEN.search(value):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _read_export_texts(language: str) -> tuple[_ExportTexts | None, list[str]]:
    """Read the export texts of a registered `language`: (texts, []) when complete, else (None, problems).

    One read of one catalogue; a problem never leads to another file or another language. The labels must cover
    exactly the schema domains (PRODUCT_TYPES, LISTED_KINDS) so that every valid row can be labelled.
    """
    try:
        catalog = languages.read_catalog(language)
    except (OSError, ValueError):
        return None, ["catalogue"]
    problems = []
    headers = tuple(catalog.get(key) for key in HEADER_KEYS)
    if not all(map(_valid_text, headers)):
        problems.append("headers")
    sheet_name = catalog.get(SHEET_NAME_KEY)
    if (not _valid_text(sheet_name) or len(sheet_name) > 31 or _SHEET_NAME_FORBIDDEN.search(sheet_name)
            or sheet_name.startswith("'") or sheet_name.endswith("'") or sheet_name.casefold() == "history"):
        problems.append("sheet name")  # Excel's rules; "History" is reserved by Excel
    prefix = catalog.get(FILE_NAME_PREFIX_KEY)
    if (not _valid_text(prefix) or len(prefix) > _FILE_NAME_PREFIX_MAX
            or not _FILE_NAME_PREFIX.fullmatch(prefix)):
        problems.append("file name prefix")
    labels = {}
    for name, keys, domain in (("product types", PRODUCT_TYPE_KEYS, PRODUCT_TYPES), ("kinds", KIND_KEYS, LISTED_KINDS)):
        labels[name] = {value: catalog.get(key) for value, key in keys.items()}
        if set(keys) != set(domain) or not all(map(_valid_text, labels[name].values())):
            problems.append(name)
    if problems:
        return None, problems
    date_format = languages.REGISTRY.language(language).xlsx_date_format  # validated with the registry
    return _ExportTexts(headers, sheet_name, prefix, date_format, labels["product types"], labels["kinds"]), []


def export_text_problems(language: str) -> list[str]:
    """What is missing or wrong in the export texts of a registered `language`; empty when they are complete.
    Used by `scripts/check_repository.py` for every registered language and by the export itself."""
    return _read_export_texts(language)[1]


def _check_ids(ids: object) -> list[str]:
    """A list or tuple of distinct, well-formed ids (`ids[i]` names the first bad one). Never a single string, a
    set (no order, so no stable error position), a mapping or an open iterator; never "all" or None."""
    if not isinstance(ids, (list, tuple)):
        raise invalid("ids", "must be a list of movement identifiers.")
    seen: set[str] = set()
    for index, movement_id in enumerate(ids):
        check_id(movement_id, f"ids[{index}]")
        if movement_id in seen:
            raise invalid(f"ids[{index}]", "appears twice in the selection.")
        seen.add(movement_id)
    return list(ids)


def _local_now() -> datetime:
    """The local date and time of this computer, with its UTC offset (tests replace this function)."""
    return datetime.now().astimezone()


def _read_rows(db: sqlcipher3.Connection, ids: list[str], expected_revision: int) -> tuple[str, list[_ExportRow]]:
    """The reads of `export_movements_xlsx`, inside its read transaction: currency and rows, in file order."""
    if storage.read_revision(db) != expected_revision:  # also for an empty selection
        raise StorageError("data.conflict", "The data changed after it was shown; nothing was exported.")
    currency = db.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()
    if currency is None or currency[0] not in storage.CURRENCIES:
        raise StorageError("profile.damaged", "The profile currency is missing or unknown; nothing was exported.")

    found: dict[str, _ExportRow] = {}
    for start in range(0, len(ids), IDS_PER_SELECT):
        found.update(_read_chunk(db, ids[start:start + IDS_PER_SELECT]))
    for index, movement_id in enumerate(ids):  # all or nothing: never a file with a movement left out
        if movement_id not in found:
            raise invalid(f"ids[{index}]", "no movement has this identifier.")
    rows = sorted(found.values(), key=lambda row: (row.date, row.id), reverse=True)  # date DESC, id DESC
    return currency[0], rows


def _read_chunk(db: sqlcipher3.Connection, ids: list[str]) -> dict[str, _ExportRow]:
    """One SELECT for up to IDS_PER_SELECT ids. Only placeholders are added to the SQL text; the ids are bound.

    LEFT JOINs on primary keys add at most one row each and never drop a movement: a reference whose row is
    missing comes back as NULL and is refused as damage below, instead of silently losing the movement."""
    placeholders = ", ".join("?" * len(ids))
    rows = db.execute(f"""
        SELECT t.id, t.date, t.kind, t.amount_minor, t.deduction_minor, t.description, t.note,
               p.id, p.type, p.name, p.group_id, g.id, g.name, t.category_id, c.id, c.name
          FROM transactions AS t
          LEFT JOIN products AS p ON p.id = t.product_id
          LEFT JOIN product_groups AS g ON g.id = p.group_id
          LEFT JOIN categories AS c ON c.id = t.category_id
         WHERE t.id IN ({placeholders})""", ids).fetchall()
    result = {}
    for (movement_id, day, kind, amount, deduction, description, note, product_id, product_type, product_name,
         group_ref, group_id, group_name, category_ref, category_id, category_name) in rows:
        if product_id is None or (group_ref is not None and group_id is None) or (
                category_ref is not None and category_id is None):
            raise StorageError("profile.damaged", "A movement names a product, group or category that does not"
                               " exist; nothing was exported.")
        if product_type not in PRODUCT_TYPES or kind not in LISTED_KINDS or not is_integer(amount) or not (
                deduction is None or is_integer(deduction)) or not _is_stored_date(day):
            raise StorageError("profile.damaged", "A movement has a stored value Pecunia does not know; nothing was"
                               " exported.")
        result[movement_id] = _ExportRow(movement_id, calendar_date.fromisoformat(day), group_name, product_type, product_name, kind,
                                         category_name, description, amount, deduction, note)
    return result


def _is_stored_date(value: object) -> bool:
    """The date rule of every stored day (`check_date`); anything else is damage, never guessed."""
    try:
        check_date(value)
    except StorageError:
        return False
    return True


def _build_workbook(rows: list[_ExportRow], currency_code: str, texts: _ExportTexts, now: datetime) -> bytes:
    """The whole .xlsx document, built in memory; bytes only after `close()` has finished the ZIP container."""
    buffer = io.BytesIO()
    try:
        workbook = xlsxwriter.Workbook(buffer, WORKBOOK_OPTIONS)
        workbook.set_properties({"created": now})  # also the modified date; author and title stay empty
        sheet = workbook.add_worksheet(texts.sheet_name)
        header = workbook.add_format({"bold": True})
        day_format = workbook.add_format({"num_format": texts.date_format})
        # Two decimals and the ISO code, so EUR, USD, GBP and CHF amounts can never be confused. The code is one of
        # storage.CURRENCIES (checked when read): three letters, safe inside the quotes of a number format.
        money = workbook.add_format({"num_format": f'#,##0.00 "{currency_code}"'})
        for column, (title, width) in enumerate(zip(texts.headers, COLUMN_WIDTHS)):
            _write_text(sheet, 0, column, title, header)
            sheet.set_column(column, column, width)
        sheet.freeze_panes(1, 0)  # the headers stay visible while scrolling
        type_labels, kind_labels = texts.product_types, texts.kinds
        for number, row in enumerate(rows, start=1):
            _checked(sheet.write_datetime(number, 0, row.date, day_format))  # a date: no time, no time zone
            _write_text(sheet, number, 1, row.group_name, None)
            _write_text(sheet, number, 2, type_labels[row.product_type], None)
            _write_text(sheet, number, 3, row.product_name, None)
            _write_text(sheet, number, 4, kind_labels[row.kind], None)
            _write_text(sheet, number, 5, row.category_name, None)
            _write_text(sheet, number, 6, row.description, None)
            _checked(sheet.write_number(number, 7, _units(row.amount_minor), money))
            if row.deduction_minor is not None:
                _checked(sheet.write_number(number, 8, _units(row.deduction_minor), money))
            _write_text(sheet, number, 9, row.note, None)
        workbook.close()  # writes every part and the ZIP container into `buffer`
        return buffer.getvalue()
    except (XlsxWriterException, MemoryError) as error:
        # The library's message is not repeated: only its class, which names no data. No retry, no disk fallback.
        raise StorageError("internal", f"The workbook could not be built ({type(error).__name__}); nothing was"
                           " exported.") from None
    finally:
        buffer.close()


def _write_text(sheet, row: int, column: int, text: str | None, cell_format) -> None:
    """A literal text cell; None or "" leaves the cell empty (an empty text means "nothing")."""
    if text is None or text == "":
        return
    _check_representable(text)
    _checked(sheet.write_string(row, column, text, cell_format))


def _check_representable(text: str) -> None:
    """Refuse a text that XlsxWriter 3.3.4 would not write as written (`export.unrepresentable`).

    XlsxWriter escapes what XML cannot hold in the standard OOXML way: a control character becomes `_xHHHH_`
    (for example CR is `_x000D_`), and a literal `_xHHHH_` gets its underscore escaped (`_x005F_xHHHH_`). Excel
    decodes these back, so such texts are exported faithfully. Two rare cases are not:
    1. a text that starts with `<r>` and ends with `</r>`: the library takes it for its own rich-text XML and writes
       it unescaped, so it would show something else (or damage the file);
    2. `_xHHHH` directly followed by a second `_xHHHH_` or by a character the library escapes (a control
       character, U+FFFE, U+FFFF): only one escape is made, and a reader decodes the remaining `_xHHHH_` into a
       different character.
    The whole export is refused rather than changing the text; the message never repeats the text.
    """
    if (text.startswith(_RICH_STRING_START) and text.endswith(_RICH_STRING_END)) or _BROKEN_ESCAPE.search(text):
        raise StorageError("export.unrepresentable", "A stored text cannot be written faithfully to an Excel cell;"
                           " nothing was exported.")


def _checked(result: int) -> None:
    """XlsxWriter reports cell problems by return code, not by exception; none may pass silently."""
    if result == 0:
        return
    if result == -1:  # row or column outside the worksheet
        raise StorageError("export.limits", "A cell falls outside the Excel sheet; nothing was exported.")
    if result == -2:  # text cut to the 32,767 characters of an Excel cell
        raise StorageError("export.unrepresentable", "A stored text is longer than an Excel cell holds; nothing was"
                           " exported.")
    raise StorageError("internal", f"The workbook library refused a cell (code {result}); nothing was exported.")


def _units(minor: int) -> float:
    """Minor units as the number of the cell: 2,100.00 for 210000. Decimal makes the exact value; float() takes
    the nearest binary number, whose 16 significant digits written by XlsxWriter round back to the same cent
    (amounts are at most 10^13 minor units, 100,000,000,000.00)."""
    return float(Decimal(minor).scaleb(-2))
