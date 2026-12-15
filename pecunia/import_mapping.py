"""Applying an import model to a bank file (the interpretation step of an import): read only, no database.

`apply_import_model(file_bytes, file_name=..., model=..., profile_currency=..., sheet_name=None)` reads the WHOLE
file through the safe readers of `import_inspect` (same limits, ZIP/CRC checks, hardened XML parser, read-only
workbook) and interprets each bank row with an explicit model saved by `settings/save`. The result
lists movement CANDIDATES (date, kind, positive amount in minor units, description, note, bank category, currency)
with their original row numbers, row errors and warnings. A candidate is not a movement: nothing is written, no
movement is read, no duplicate, transfer or plan match is looked for, no batch is created (`import_preview` and
`import_commit` do that).

Rules, chosen to never guess (the interface's model test, `import/model/test`, uses the same code):
- Headers: exact text equality with the model (no strip, NFC or case change). Every header of
  `columns`, `description_headers` and `currency_headers` must appear exactly once in the header row. With
  `header_row` None the header row is the only row holding all of them; two such rows → refused.
- Sheet (XLSX): `sheet_name` if given (it must exist, and be in `sheet_names` when the model lists some),
  otherwise the only worksheet allowed by `sheet_names` (or the only worksheet). Never the first by default.
- CSV separator: the model's one; with "auto" only if `import_inspect` recognises exactly one.
- Dates: text DD/MM/YYYY, MM/DD/YYYY or YYYY-MM-DD with one separator among "/", "-", "."; four-digit years only;
  real days from 1900-01-01 to 2199-12-31; "auto" only if a single order reads every numeric text date of the
  column. Text with the month in letters follows a fixed Italian and English grammar (`_month_name_date_parts`)
  in every order setting: it names the month, so it neither needs nor decides the numeric order.
  XLSX date cells come already converted by openpyxl with the workbook epoch. In the 1900 system openpyxl gives
  1900-02-28 both for serial 59 (that day) and for serial 60 (Excel's non-existent 1900-02-29), so a native
  1900-02-28 is refused as ambiguous (ISO `t="d"` cells come back the same way and are refused
  too); every other day from 1900-01-01 is accepted. A TEXT 1900-02-28 is a normal text date. A time other than
  midnight is refused instead of being cut.
- Amounts: `Decimal` from text, at most 2 decimals, no rounding; "comma"/"dot" accept thousands groups of 3.
  "auto" decides from the whole column: "12,50" or "1.234,56" show the decimal separator; comma and dot both shown
  → refused; a value like "1.234" or "1,234" (thousands or three decimals?) → refused.
  XLSX numbers: exact integers, or floats within 10^-9 of a multiple of 0.01 (to absorb binary artefacts).
  1 to 10^13 minor units. "signed": the sign gives the kind, 0 is an error. "split": exactly one of income and
  expense must hold a non-zero positive value. "split_negative_expense" (current import only, never saved): exactly
  one non-zero value, positive in income or negative in expense; a blank or zero other column is allowed and a
  wrong sign is a row problem, never corrected.
- Description: the `description_headers` cells joined with " · " in the model's order (empty ones left out),
  then checked like a movement description (NFC, outer spaces removed, 1-500 characters). Note like a movement
  note. Bank category: text up to 200 characters, kept as text.
- Currency: no `currency_headers` → warning, never an implicit currency. A currency cell that looks like a date →
  the whole file is refused (`import.currency_column_dates`); a three-letter code other than the profile's →
  the whole file is refused (`import.currency_mismatch`); an empty or unrecognised value → row error.

Errors: `data.invalid` (arguments, model, or a model that does not fit the file: headers, sheet, separator, date or
decimal format undecidable), `import.unreadable`, `import.limits`, `import.currency_mismatch`,
`import.currency_column_dates`. Row problems are `RowIssue` values in the result, not exceptions. No message
repeats bank data.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from datetime import date as calendar_date, datetime, time as day_time
from decimal import Decimal, InvalidOperation

from pecunia import import_inspect, ledger, settings
from pecunia._validation import AMOUNT_MAX_MINOR, check_date, check_text, invalid
from pecunia.import_inspect import InspectedRow
from pecunia.storage import StorageError

PROFILE_CURRENCIES = ("EUR", "USD", "GBP", "CHF")  # schema CHECK on meta.currency_code
BANK_CATEGORY_MAX_LENGTH = 200  # schema CHECK on transactions.bank_category
DESCRIPTION_JOIN = " · "  # as in the GUI preview of the model test
VALUE_DATE_HEADERS = ("valuta", "data valuta", "value date", "valuedate", "data di valuta")  # warning only
RAW_CELL_MAX = 40  # a date or amount text longer than this cannot be valid: refused at once, not kept
EXCEL_1900_AMBIGUOUS_DAY = calendar_date(1900, 2, 28)  # openpyxl's value for serials 59 AND 60
FLOAT_TOLERANCE = Decimal("1e-9")

_DMY_OR_MDY = re.compile(r"([0-9]{1,2})([/.-])([0-9]{1,2})\2([0-9]{4})")
_YMD = re.compile(r"([0-9]{4})([/.-])([0-9]{1,2})\2([0-9]{1,2})")
_AMOUNT_AUTO = re.compile(r"[+-]?[0-9]+(?:[.,][0-9]+)?")
_AMOUNT = {
    "comma": re.compile(r"[+-]?(?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+)(?:,[0-9]+)?"),
    "dot": re.compile(r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"),
}
_LOOKS_LIKE_GROUPED = re.compile(r"[+-]?[0-9]{1,3}[.,][0-9]{3}")  # "1.234" or "1,234": thousands or 3 decimals?
_CURRENCY_CODE = re.compile(r"[A-Z]{3}")

# Dates with the month in letters: a fixed Italian and English vocabulary, never the system locale or the interface
# language. The patterns take ASCII letters and digits only and match case-sensitively, so a look-alike character
# (such as the Kelvin sign) never becomes a month letter; the month token is lowered afterwards.
_ITALIAN_MONTHS = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
                   "ottobre", "novembre", "dicembre")
_ITALIAN_ABBREVIATIONS = ("gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic")
_ENGLISH_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                   "november", "december")
_ENGLISH_ABBREVIATIONS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH_NUMBERS = {name: number for names in (_ITALIAN_MONTHS, _ITALIAN_ABBREVIATIONS, _ENGLISH_MONTHS,
                                             _ENGLISH_ABBREVIATIONS) for number, name in enumerate(names, start=1)}
_MONTH_NUMBERS["sept"] = 9
_ABBREVIATIONS = frozenset(_ITALIAN_ABBREVIATIONS + _ENGLISH_ABBREVIATIONS + ("sept",))  # may end with a dot
_ENGLISH_MONTH_NAMES = frozenset(_ENGLISH_MONTHS + _ENGLISH_ABBREVIATIONS + ("sept",))  # may take ordinals, month first
_GAP = r"[ \t\u00a0]+"  # spaces, tabs and no-break spaces between the parts
# "12 dicembre 2026", "12th Dec. 2026": day, optional ordinal suffix, month, optional dot, four-digit year.
_DAY_MONTH_YEAR = re.compile(rf"([0-9]{{1,2}})([A-Za-z]{{2}})?{_GAP}([A-Za-z]+)(\.?){_GAP}([0-9]{{4}})")
# "December 12, 2026", "Dec. 12th 2026": month, optional dot, day, optional ordinal suffix, optional comma, year.
_MONTH_DAY_YEAR = re.compile(rf"([A-Za-z]+)(\.?){_GAP}([0-9]{{1,2}})([A-Za-z]{{2}})?,?{_GAP}([0-9]{{4}})")


@dataclass(frozen=True)
class MovementCandidate:
    """A bank row read as a possible Income/Expense. Not a movement: nothing is saved (import/commit, later)."""

    source_row: int  # CSV: record number; XLSX: sheet row
    date: str  # YYYY-MM-DD
    kind: str  # "income" or "expense"
    amount_minor: int  # positive; the kind gives the sign
    description: str
    note: str
    bank_category: str | None
    currency: str | None  # None when the model has no currency column


@dataclass(frozen=True)
class RowIssue:
    """Why one row gives no candidate: `field` (date, amount, income, expense, description, note, category,
    currency) and a stable `problem` code (see docs/FINANCIAL-ENGINE.md). Bank values are not repeated here."""

    source_row: int
    field: str
    problem: str


@dataclass(frozen=True)
class ModelApplication:
    """Result of `apply_import_model`. `columns`: (model field, header, 0-based column) in a fixed order;
    `date_format` and `decimal` are the ones actually used ("auto" resolved, or None if the column needed none).
    Every data row after the header gives either one candidate or at least one issue; empty rows are counted."""

    file_name: str
    file_format: str
    sha256: str
    sheet_name: str | None
    encoding: str | None
    delimiter: str | None
    header_row: int
    columns: tuple[tuple[str, str, int], ...]
    date_format: str | None
    decimal: str | None
    candidates: tuple[MovementCandidate, ...]
    row_issues: tuple[RowIssue, ...]
    empty_row_count: int
    warnings: tuple[str, ...]


def apply_import_model(
    file_bytes: bytes,
    *,
    file_name: str,
    model: settings.ImportModelInput,
    profile_currency: str,
    sheet_name: str | None = None,
) -> ModelApplication:
    """Interpret the whole bank file with `model`; see the module docstring. Writes nothing."""
    # 1. Arguments and model. The model check is the one of settings/save, without saving; the model is only applied
    # here, so the current-import amount modes are allowed.
    if not isinstance(file_bytes, bytes):
        raise invalid("file_bytes", "must be bytes.")
    if not file_bytes:
        raise invalid("file_bytes", "must not be empty.")
    file_format = import_inspect._check_file_name(file_name)
    if not isinstance(model, settings.ImportModelInput):
        raise invalid("model", "must be an ImportModelInput.")
    settings._model_definition(model, "model", current_import=True)
    if not isinstance(profile_currency, str) or profile_currency not in PROFILE_CURRENCIES:
        raise invalid("profile_currency", "must be EUR, USD, GBP or CHF.")
    if sheet_name is not None:
        check_text(sheet_name, "sheet_name")
        if file_format == "csv":
            raise invalid("sheet_name", "applies to XLSX files only.")
    if len(file_bytes) > import_inspect.FILE_MAX_BYTES:
        raise StorageError("import.limits", "The file is larger than 15 MiB.")
    digest = hashlib.sha256(file_bytes).hexdigest()

    # 2. Read every row once through the safe readers and keep only what the model needs.
    reader = _Reader(model, profile_currency)
    if file_format == "csv":
        text, encoding, warnings = import_inspect._csv_text(file_bytes)
        delimiter = model.delimiter
        if delimiter == "auto":
            candidates = import_inspect._plausible_separators(text)
            if len(candidates) != 1:
                raise invalid("model.delimiter", "is auto but the separator of this file cannot be recognised"
                                                 " without guessing; set it in the model.")
            delimiter = candidates[0]
        reader.read(import_inspect._csv_rows(text, delimiter), epoch_1900=False)
        chosen_sheet = None
    else:
        encoding, delimiter, warnings = None, None, []
        workbook = import_inspect._open_workbook(file_bytes)
        try:
            sheet = _choose_sheet(workbook, model, sheet_name)
            chosen_sheet = sheet.title
            from openpyxl.utils.datetime import CALENDAR_WINDOWS_1900
            reader.read(import_inspect._sheet_rows(sheet, import_inspect.ROWS_MAX),
                        epoch_1900=workbook.epoch == CALENDAR_WINDOWS_1900)
        except StorageError:
            raise
        except Exception:
            raise StorageError("import.unreadable", "The XLSX file cannot be read as a workbook.") from None
        finally:
            workbook.close()

    # 3. Decide what needs the whole column, then build the candidates.
    return reader.finish(file_name, file_format, digest, chosen_sheet, encoding, delimiter, warnings)


def _choose_sheet(workbook, model: settings.ImportModelInput, sheet_name: str | None):
    """The explicit sheet, or the only one the model allows; never the first by default."""
    sheets = list(workbook.worksheets)
    if sheet_name is not None:
        matches = [s for s in sheets if s.title == sheet_name]
        if not matches:
            raise invalid("sheet_name", "is not a worksheet of this file.")
        if model.sheet_names and sheet_name not in model.sheet_names:
            raise invalid("sheet_name", "is not one of the model's sheet names.")
        return matches[0]
    allowed = [s for s in sheets if s.title in model.sheet_names] if model.sheet_names else sheets
    if len(allowed) != 1:
        raise invalid("sheet_name", "is needed: none or several worksheets fit the model.")
    return allowed[0]


@dataclass
class _RawRow:
    """What one data row gives before the column-wide decisions: the parts already checked, the raw date and
    amounts (short texts or native XLSX values) and the issues found so far."""

    source_row: int
    date: object
    amounts: tuple  # (amount,) for signed, (income, expense) for split; None = column not mapped
    description: str | None
    note: str
    bank_category: str | None
    currency: str | None
    issues: list


class _Reader:
    """One pass over the rows: find the header row, then keep the minimum of each data row."""

    def __init__(self, model: settings.ImportModelInput, profile_currency: str) -> None:
        self.model = model
        self.profile_currency = profile_currency
        self.required = list(model.columns.values()) + list(model.description_headers) + list(model.currency_headers)
        self.index: dict[str, int] | None = None
        self.header_row = 0
        self.rows: list[_RawRow] = []
        self.empty_rows = 0
        self.currency_dates = self.currency_mismatch = False
        self.epoch_1900 = False

    def read(self, rows, *, epoch_1900: bool) -> None:
        self.epoch_1900 = epoch_1900
        for row in rows:
            if self.index is None:
                self._maybe_header(row)
            elif self.model.header_row is None and self._header_columns(row.values) is not None:
                raise invalid("model.header_row", "is not set and more than one row holds all the model's"
                                                  " headers; set it in the model.")
            elif not row.values:
                self.empty_rows += 1
            else:
                self.rows.append(self._raw(row))
        if self.index is None:
            if self.model.header_row is not None:
                raise invalid("model.header_row", "does not hold all the model's headers, each exactly once.")
            raise invalid("model", "headers were not found in the file, each exactly once in one row.")

    def _maybe_header(self, row: InspectedRow) -> None:
        if self.model.header_row is not None:
            if row.row == self.model.header_row:
                columns = self._header_columns(row.values)
                if columns is None:
                    raise invalid("model.header_row", "does not hold all the model's headers, each exactly once.")
                self.index, self.header_row = columns, row.row
            return
        columns = self._header_columns(row.values)
        if columns is not None:
            self.index, self.header_row = columns, row.row

    def _header_columns(self, values: tuple) -> dict[str, int] | None:
        """header -> column if every required header appears exactly once in `values` (exact text), else None."""
        positions: dict[str, list[int]] = {}
        for column, value in enumerate(values):
            if isinstance(value, str) and value in self.required:
                positions.setdefault(value, []).append(column)
        if all(len(positions.get(header, ())) == 1 for header in self.required):
            return {header: found[0] for header, found in positions.items()}
        return None

    def _cell(self, values: tuple, header: str):
        column = self.index[header]
        return values[column] if column < len(values) else None

    def _raw(self, row: InspectedRow) -> _RawRow:
        model, values, issues = self.model, row.values, []
        date_value = self._cell(values, model.columns["date"])
        if isinstance(date_value, str) and len(date_value) > RAW_CELL_MAX:
            issues.append(RowIssue(row.row, "date", "date.invalid"))
            date_value = None
        if model.amount_mode == "signed":
            names = ("amount",)
        else:
            names = ("income", "expense")
        amounts = []
        for name in names:
            value = self._cell(values, model.columns[name]) if name in model.columns else None
            if isinstance(value, str) and len(value) > RAW_CELL_MAX:
                issues.append(RowIssue(row.row, name, "amount.invalid"))
                value = None
            amounts.append(value)
        description = self._description(row.row, values, issues)
        note = self._text_field(row.row, values, "note", issues)
        category = self._category(row.row, values, issues)
        currency = self._currency(row.row, values, issues)
        return _RawRow(row.row, date_value, tuple(amounts), description, note, category, currency, issues)

    def _description(self, source_row: int, values: tuple, issues: list) -> str | None:
        parts = []
        for header in self.model.description_headers:
            value = self._cell(values, header)
            text = _as_text(value)
            if text is None:
                issues.append(RowIssue(source_row, "description", "description.not_text"))
                return None
            if text.strip():
                parts.append(text)
        try:
            return ledger._check_description(DESCRIPTION_JOIN.join(parts))  # NFC, strip, 1-500, no lone surrogate
        except StorageError:
            issues.append(RowIssue(source_row, "description", "description.invalid"))
            return None

    def _text_field(self, source_row: int, values: tuple, field: str, issues: list) -> str:
        if field not in self.model.columns:
            return ""
        text = _as_text(self._cell(values, self.model.columns[field]))
        if text is None:
            issues.append(RowIssue(source_row, field, f"{field}.not_text"))
            return ""
        try:
            return ledger._check_note(text)  # NFC, at most 2000 characters, spaces kept
        except StorageError:
            issues.append(RowIssue(source_row, field, f"{field}.invalid"))
            return ""

    def _category(self, source_row: int, values: tuple, issues: list) -> str | None:
        if "category" not in self.model.columns:
            return None
        text = _as_text(self._cell(values, self.model.columns["category"]))
        if text is None:
            issues.append(RowIssue(source_row, "category", "category.not_text"))
            return None
        if not text.strip():
            return None
        try:
            check_text(text, "category")
        except StorageError:
            issues.append(RowIssue(source_row, "category", "category.invalid"))
            return None
        if len(text) > BANK_CATEGORY_MAX_LENGTH:
            issues.append(RowIssue(source_row, "category", "category.too_long"))
            return None
        return text

    def _currency(self, source_row: int, values: tuple, issues: list) -> str | None:
        if not self.model.currency_headers:
            return None
        found = []
        for header in self.model.currency_headers:
            value = self._cell(values, header)
            if isinstance(value, (datetime, calendar_date)) or (isinstance(value, str) and _looks_like_date(value)):
                self.currency_dates = True  # the column holds dates (perhaps a value date whose header looks like a currency)
                return None
            text = value.strip().upper() if isinstance(value, str) else ""
            if not text:
                issues.append(RowIssue(source_row, "currency", "currency.empty"))
                return None
            if not _CURRENCY_CODE.fullmatch(text):
                issues.append(RowIssue(source_row, "currency", "currency.unrecognised"))
                return None
            found.append(text)
        if any(code != self.profile_currency for code in found):
            self.currency_mismatch = True
            return None
        return found[0]

    def finish(self, file_name, file_format, digest, sheet_name, encoding, delimiter, warnings) -> ModelApplication:
        model = self.model
        if self.currency_dates:
            raise StorageError("import.currency_column_dates", "The column chosen as currency contains dates.")
        if self.currency_mismatch:
            raise StorageError("import.currency_mismatch", "The file has a currency different from the profile's;"
                                                           " nothing can be imported from it.")
        warnings = list(warnings)
        if not model.currency_headers:
            warnings.append("currency.column_missing")
        if model.columns["date"].strip().casefold() in VALUE_DATE_HEADERS:
            warnings.append("date.header_looks_like_value_date")
        date_format = _resolve_date_format(model.date_format, [r.date for r in self.rows])
        decimal = _resolve_decimal(model.decimal, [value for r in self.rows for value in r.amounts])
        candidates, issues = [], []
        for raw in self.rows:
            row_issues = list(raw.issues)
            day = _parse_date(raw.date, date_format, self.epoch_1900, raw.source_row, row_issues)
            kind, amount = _parse_amounts(model.amount_mode, raw.amounts, decimal, raw.source_row, row_issues)
            if row_issues:
                issues.extend(row_issues)
            else:
                candidates.append(MovementCandidate(raw.source_row, day, kind, amount, raw.description, raw.note,
                                                    raw.bank_category, raw.currency))
        columns = tuple((field, header, self.index[header]) for field, header in model.columns.items())
        columns += tuple(("description", header, self.index[header]) for header in model.description_headers)
        columns += tuple(("currency", header, self.index[header]) for header in model.currency_headers)
        return ModelApplication(file_name, file_format, digest, sheet_name, encoding, delimiter, self.header_row,
                                columns, date_format, decimal, tuple(candidates), tuple(issues), self.empty_rows,
                                tuple(warnings))


def _as_text(value) -> str | None:
    """A cell as text for description, note or category: text as it is, a whole number in digits, empty = ""."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def _looks_like_date(text: str) -> bool:
    """True for the shape of any text date the import reads, valid day or not (the currency-column guard)."""
    text = text.strip()
    return bool(_DMY_OR_MDY.fullmatch(text) or _YMD.fullmatch(text)) or _month_name_date_parts(text) is not None


# Dates


def _ordinal_suffix(day: int) -> str:
    """The English ordinal suffix of a day: 1st, 2nd, 3rd, 4th, but 11th, 12th, 13th, then 21st, 22nd, 23rd."""
    if 11 <= day % 100 <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


def _month_name_date_parts(text: str) -> tuple[int, int, int] | None:
    """(year, month, day) of an Italian or English date with the month in letters, or None if the text does not
    follow the grammar exactly. The calendar (real day, year range) is checked later by `_iso_or_none`.

    Accepted: day month year in either language ("12 dicembre 2026", "12 Dec. 2026"); English only, month day year
    with an optional comma before the year ("December 12, 2026") and an English ordinal suffix on the day ("12th").
    The month names the month, so these dates never depend on, or decide, the order of numeric dates."""
    text = text.strip()
    found = _DAY_MONTH_YEAR.fullmatch(text)
    if found:
        day, suffix, month, dot, year = found.groups()
        month_first = False
    else:
        found = _MONTH_DAY_YEAR.fullmatch(text)
        if not found:
            return None
        month, dot, day, suffix, year = found.groups()
        month_first = True
    month = month.lower()
    if month not in _MONTH_NUMBERS or (dot and month not in _ABBREVIATIONS):
        return None
    if (month_first or suffix) and month not in _ENGLISH_MONTH_NAMES:
        return None  # Italian dates put the day first and take no ordinal suffix
    if suffix and (day.startswith("0") or suffix.lower() != _ordinal_suffix(int(day))):
        return None
    return int(year), _MONTH_NUMBERS[month], int(day)


def _date_parts(text: str, order: str) -> tuple[int, int, int] | None:
    """(year, month, day) of a text date in `order`, or None if the shape does not fit."""
    text = text.strip()
    if order == "ymd":
        found = _YMD.fullmatch(text)
        return (int(found[1]), int(found[3]), int(found[4])) if found else None
    found = _DMY_OR_MDY.fullmatch(text)
    if not found:
        return None
    first, second, year = int(found[1]), int(found[3]), int(found[4])
    return (year, second, first) if order == "dmy" else (year, first, second)


def _iso_or_none(parts: tuple[int, int, int] | None) -> str | None:
    if parts is None:
        return None
    try:
        return check_date(f"{parts[0]:04d}-{parts[1]:02d}-{parts[2]:02d}")  # real day, 1900-01-01..2199-12-31
    except StorageError:
        return None


def _resolve_date_format(date_format: str, values: list) -> str | None:
    """The order of the numeric text dates: the model's, or with "auto" the only one that reads all of them.

    A valid date with the month in letters gives no evidence about the order and is left out of the choice. Any
    other text, an invalid month-name date included, must still be read by the chosen order, so a malformed date
    keeps refusing "auto" instead of being dropped. None: no text needs an order (native and month-name dates)."""
    if date_format != "auto":
        return date_format
    texts = [value for value in values if isinstance(value, str) and value.strip()
             and _iso_or_none(_month_name_date_parts(value)) is None]
    if not texts:
        return None
    readable = [order for order in ("dmy", "mdy", "ymd")
                if all(_iso_or_none(_date_parts(text, order)) for text in texts)]
    if len(readable) == 1:
        return readable[0]
    if set(readable) == {"dmy", "mdy"} and all(_iso_or_none(_date_parts(t, "dmy")) == _iso_or_none(
            _date_parts(t, "mdy")) for t in texts):
        return "dmy"  # every date has day = month: both orders give the same days
    raise invalid("model.date_format", "is auto but the dates of this file can be read in no single order or in"
                                       " more than one; set dmy, mdy or ymd in the model.")


def _parse_date(value, date_format: str | None, epoch_1900: bool, source_row: int, issues: list) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        issues.append(RowIssue(source_row, "date", "date.missing"))
        return None
    if isinstance(value, datetime):
        if value.time() != day_time(0, 0):
            issues.append(RowIssue(source_row, "date", "date.has_time"))
            return None
        value = value.date()
    if isinstance(value, calendar_date):
        if epoch_1900 and value == EXCEL_1900_AMBIGUOUS_DAY:  # 59 or 60? Not knowable from openpyxl's value
            issues.append(RowIssue(source_row, "date", "date.ambiguous_excel_serial"))
            return None
        try:
            return check_date(value.isoformat())
        except StorageError:
            issues.append(RowIssue(source_row, "date", "date.out_of_range"))
            return None
    if not isinstance(value, str):
        issues.append(RowIssue(source_row, "date", "date.not_a_date"))
        return None
    parts = _month_name_date_parts(value)
    if parts is None and date_format:  # date_format None: auto found no numeric text to read
        parts = _date_parts(value, date_format)
    iso = _iso_or_none(parts)
    if iso is None:
        issues.append(RowIssue(source_row, "date", "date.invalid"))
    return iso


# Amounts


def _resolve_decimal(decimal: str, values: list) -> str | None:
    """The decimal separator of the text amounts: the model's, or with "auto" the one the column shows."""
    if decimal != "auto":
        return decimal
    separators = set()
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        text = value.strip()
        if _LOOKS_LIKE_GROUPED.fullmatch(text):
            raise invalid("model.decimal", "is auto but an amount like 1.234 or 1,234 could mean thousands or"
                                           " decimals; set comma or dot in the model.")
        if _AMOUNT_AUTO.fullmatch(text):
            separators.update(char for char in ".," if char in text)
        elif "." in text and "," in text:  # both: the last one is the decimal separator, e.g. 1.234,56
            for mode, char in (("comma", ","), ("dot", ".")):
                if _AMOUNT[mode].fullmatch(text) and text.rfind(char) > text.rfind("," if char == "." else "."):
                    separators.add(char)
    if len(separators) > 1:
        raise invalid("model.decimal", "is auto but the file uses both comma and dot as decimal separator; set"
                                       " comma or dot in the model.")
    return {".": "dot", ",": "comma"}.get(next(iter(separators), ""), None)


def _amount(value, decimal: str | None) -> tuple[Decimal | None, str | None]:
    """(exact amount, None) or (None, problem). Empty cells are (None, None)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None
    if isinstance(value, bool):
        return None, "amount.invalid"
    if isinstance(value, int):
        return Decimal(value), None
    if isinstance(value, float):
        if not math.isfinite(value):  # an XLSX number cell such as <v>1E+999</v> is read as infinity
            return None, "amount.invalid"
        exact = Decimal(repr(value))  # the shortest text of the float, e.g. 0.30000000000000004
        try:
            cents = exact.quantize(Decimal("0.01"))
        except InvalidOperation:
            # Cents of 1e26 and more exceed the 28 digits of the default decimal context: far past
            # AMOUNT_MAX_MINOR, so the same problem as an integer or a text of that size. Every value
            # that quantize accepts keeps the checks below unchanged.
            return None, "amount.out_of_range"
        if abs(exact - cents) >= FLOAT_TOLERANCE:
            return None, "amount.too_many_decimals"
        return cents, None
    if not isinstance(value, str):
        return None, "amount.invalid"
    text = value.strip()
    pattern = _AMOUNT.get(decimal, _AMOUNT_AUTO) if decimal else _AMOUNT_AUTO
    if not pattern.fullmatch(text):
        return None, "amount.invalid"
    if decimal == "comma":
        text = text.replace(".", "").replace(",", ".")
    elif decimal == "dot":
        text = text.replace(",", "")
    # decimal None: no separator in the column, so the text is a whole number.
    if "." in text and len(text.split(".")[1]) > 2:
        return None, "amount.too_many_decimals"
    try:
        return Decimal(text), None
    except InvalidOperation:
        return None, "amount.invalid"


def _minor(amount: Decimal) -> int | None:
    minor = amount * 100
    if minor != minor.to_integral_value() or not abs(minor) <= AMOUNT_MAX_MINOR:
        return None
    return int(minor)


def _parse_amounts(mode: str, values: tuple, decimal: str | None, source_row: int,
                   issues: list) -> tuple[str | None, int | None]:
    names = ("amount",) if mode == "signed" else ("income", "expense")
    parsed = {}
    for name, value in zip(names, values):
        amount, problem = _amount(value, decimal)
        if problem:
            issues.append(RowIssue(source_row, name, problem))
            return None, None
        if amount is not None:
            minor = _minor(amount)
            if minor is None:
                issues.append(RowIssue(source_row, name, "amount.out_of_range"))
                return None, None
            parsed[name] = minor
    if mode == "signed":
        if "amount" not in parsed:
            issues.append(RowIssue(source_row, "amount", "amount.missing"))
            return None, None
        if parsed["amount"] == 0:
            issues.append(RowIssue(source_row, "amount", "amount.zero"))
            return None, None
        return ("income" if parsed["amount"] > 0 else "expense"), abs(parsed["amount"])
    filled = {name: minor for name, minor in parsed.items() if minor != 0}
    # The sign each column must have: "split" only positive values; "split_negative_expense" a positive income and a
    # negative expense. A wrong sign is refused, never repaired with abs(), so a misread column cannot become money.
    negative_expense = mode == "split_negative_expense"
    for name, minor in filled.items():
        if name == "expense" and negative_expense and minor > 0:
            issues.append(RowIssue(source_row, name, "amount.expense_not_negative"))
            return None, None
        if minor < 0 and not (name == "expense" and negative_expense):
            issues.append(RowIssue(source_row, name, "amount.negative_in_split"))
            return None, None
    if len(filled) == 2:
        issues.append(RowIssue(source_row, "amount", "amount.both_split_columns"))
        return None, None
    if not filled:
        issues.append(RowIssue(source_row, "amount", "amount.missing"))
        return None, None
    (name, minor), = filled.items()
    # The only sign change: a validated negative expense becomes the positive amount of an expense candidate.
    return name, -minor if negative_expense and name == "expense" else minor
