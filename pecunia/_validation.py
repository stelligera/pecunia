"""Input checks shared by `ledger.py` and `settings.py`.

Only what both write operations really use lives here, so each rule exists once: the expected revision, the
identifier format, the calendar date rule, valid Unicode text, the largest amount in minor units and
the `data.invalid` error. A check used by one operation only stays in that operation's module. This is not a
general utility module: it never touches the database and holds no state.

The leading underscore marks the module as internal to the engine; its callers are `ledger` and `settings`.
"""

from __future__ import annotations

import re
from datetime import date as calendar_date

from pecunia.storage import StorageError

AMOUNT_MAX_MINOR = 10**13  # largest single amount in minor units, the same limit as the schema CHECK
FIRST_DATE = calendar_date(1900, 1, 1)
LAST_DATE = calendar_date(2199, 12, 31)
ID_FORMAT = re.compile(r"[0-9a-f]{32}")  # 32 lowercase hex characters, like the schema CHECK
DATE_FORMAT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")  # [0-9], not \d: \d also accepts other Unicode digits


def check_revision(value: object) -> None:
    # bool is a subclass of int: True would otherwise be taken as revision 1.
    if not is_integer(value) or value < 0:
        raise invalid("expected_revision", "must be a whole number from 0.")


def check_id(value: object, field: str) -> None:
    if not isinstance(value, str) or not ID_FORMAT.fullmatch(value):
        raise invalid(field, "must be an identifier of 32 lowercase hexadecimal characters.")


def check_date(value: object, field: str = "date") -> str:
    """Return a calendar date as `YYYY-MM-DD`, or raise `data.invalid`.

    1. exactly four, two and two ASCII digits with hyphens (no time, no spaces, no compact `20260105`);
    2. a real calendar day (`datetime.date` refuses 30 February, month 13, day 0);
    3. between 1900-01-01 and 2199-12-31.
    `date.fromisoformat()` alone is not used: it also accepts other ISO forms.
    This is the engine's single date check, used by `ledger` and `settings`.
    """
    if not isinstance(value, str) or not DATE_FORMAT.fullmatch(value):
        raise invalid(field, "must be a date written as YYYY-MM-DD.")
    try:
        parsed = calendar_date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        raise invalid(field, "is not a real calendar day.") from None
    if not FIRST_DATE <= parsed <= LAST_DATE:
        raise invalid(field, "must be between 1900-01-01 and 2199-12-31.")
    return parsed.isoformat()


def check_text(value: object, field: str) -> str:
    """Return `value` unchanged if it is a Python `str` holding valid Unicode text, or raise `data.invalid`.

    Every free text passes here first, before strip, NFC, JSON or SQL: names, rule patterns, bank headers and
    sheet names in `settings`, the description and the note of a movement in `ledger`. Each caller then applies
    its own rule (strip, NFC, length); this check never changes the text.

    Why: a `str` may hold a lone surrogate code point (U+D800-U+DFFF, for example from a broken JSON escape).
    It is not a character and cannot be written as UTF-8, so SQLite would refuse it with a UnicodeEncodeError
    instead of `data.invalid`. A strict UTF-8 encode finds exactly these code points, and the error never repeats
    the text (`from None` also drops the encoder's message, which quotes it).
    """
    if not isinstance(value, str):
        raise invalid(field, "must be text.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise invalid(field, "must be valid Unicode text: it contains a lone surrogate code point.") from None
    return value


def is_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def invalid(field: str, problem: str) -> StorageError:
    """Return a `data.invalid` error whose message names the field and the problem; `field` is also kept as data."""
    return StorageError("data.invalid", f"Invalid field '{field}': {problem}", field=field)
