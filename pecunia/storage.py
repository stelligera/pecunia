"""Storage of one Pecunia profile: one SQLite database file, opened through the SQLCipher 4 driver.

A profile is either PROTECTED (a password: SQLCipher encrypts the whole file) or UNPROTECTED (`password=None`:
a real plain SQLite file, readable by anyone who can read the file). Only `None` means "no password"; there is
no empty or implicit key. Both kinds use the same driver, schema, transactions, validation and recovery.

Main path (everything else in this module supports these four calls):

    owner = TemporaryConnections()           # keep it for the whole operation, also if a close fails
    create_database(path, password, "EUR", owner=owner)      # new file with schema v1 (password: str, or None), validated, closed
    connection = open_database(path, password, owner=owner)  # validated read-only first, then opened for the session
    try:
        revision = read_revision(connection)
        revision = write(connection, revision, add_something)   # one atomic transaction
    finally:
        connection.close()

Design rules:

- Encryption is done only by SQLCipher 4 with its built-in key derivation; the password reaches it through
  `PRAGMA key`. Nothing here encrypts, hashes or stores the password. An unprotected database gets no
  `PRAGMA key` at all. The kind of a file is never switched: a password never opens a plain file, `None` never
  opens an encrypted one (`profile.credentials`), and nothing is retried the other way.
- `SCHEMA_VERSION` and `PRAGMA user_version` are 1; the schema changes only by a designed, authorised and qualified
  change. A database whose header, schema or content does not match is refused **without writing to it**: it is
  first opened read-only.
- Atomicity and crash recovery come from SQLite itself (`BEGIN IMMEDIATE ... COMMIT`, rollback journal,
  `synchronous=FULL`). There is no application journal and no WAL.
- A hot journal left by a crash is recovered only through `open_database(..., recovery_dir=...)`, which
  `pecunia.profiles` calls while holding the instance lock: SQLite rolls back a private copy first, the copy is
  validated, and only then does SQLite roll back the original. Without `recovery_dir`, a
  journal is refused with `storage.journal_present` as before.
- Protecting an existing plain database: `encrypt_plain_database` writes and proves an encrypted copy in
  staging, then `replace_with_encrypted_copy` swaps it in with one `os.replace`; `pecunia.profiles.protect_profile`
  calls both under the instance lock. Changing the password: `reencrypt_database` does the same from an
  encrypted source authenticated with the current password; `pecunia.profiles.change_password` calls it.
  Not implemented: removing a protection. Backup, inspection and restore live in `pecunia.backup`.
  Profile files and folders live in `pecunia.profiles`.

Errors are reported as `StorageError` with a stable `code`. Messages never contain the password.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import sys
import stat
import unicodedata
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

import sqlcipher3

SCHEMA_VERSION = 1
APPLICATION_ID = 1346588225  # 0x50434E41, "PCNA": marks a Pecunia profile database
CURRENCIES = ("EUR", "USD", "GBP", "CHF")
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 64
# ZWNJ and ZWJ are format characters (Cf) that some scripts need to be written correctly: the only Cf allowed.
PASSWORD_ALLOWED_FORMAT_CHARACTERS = (chr(0x200C), chr(0x200D))
# Emoji are refused in passwords. Refused: every code point with the Unicode property
# Emoji=Yes (Unicode 17.0) except the ASCII keycap bases 0-9 # * (ordinary password characters), plus the emoji
# components VS16 U+FE0F and keycap U+20E3, also alone (so "1" + U+FE0F + U+20E3 is refused as well).
# Why frozen ranges: Python's `unicodedata` has no Emoji property, and a browser may use another Unicode version.
# Source: `\p{Emoji}` of Node 26.13.0 (ICU 78.3, Unicode 17.0), the pinned toolchain. The same list is in
# web/profiles.js; tests/test_gui_profiles.cjs checks that both equal that property.
# Frozen on purpose: an update of Node, Python, a browser or Unicode never changes the allowed passwords by itself.
# Changing the list needs an explicit review: compare the old and new sets, a maintainer decision if the rule
# changes, then the same list in both files and the equivalence test passing.
PASSWORD_EMOJI_RANGES = (
    (0x00A9, 0x00A9), (0x00AE, 0x00AE), (0x203C, 0x203C), (0x2049, 0x2049), (0x2122, 0x2122),
    (0x2139, 0x2139), (0x2194, 0x2199), (0x21A9, 0x21AA), (0x231A, 0x231B), (0x2328, 0x2328),
    (0x23CF, 0x23CF), (0x23E9, 0x23F3), (0x23F8, 0x23FA), (0x24C2, 0x24C2), (0x25AA, 0x25AB),
    (0x25B6, 0x25B6), (0x25C0, 0x25C0), (0x25FB, 0x25FE), (0x2600, 0x2604), (0x260E, 0x260E),
    (0x2611, 0x2611), (0x2614, 0x2615), (0x2618, 0x2618), (0x261D, 0x261D), (0x2620, 0x2620),
    (0x2622, 0x2623), (0x2626, 0x2626), (0x262A, 0x262A), (0x262E, 0x262F), (0x2638, 0x263A),
    (0x2640, 0x2640), (0x2642, 0x2642), (0x2648, 0x2653), (0x265F, 0x2660), (0x2663, 0x2663),
    (0x2665, 0x2666), (0x2668, 0x2668), (0x267B, 0x267B), (0x267E, 0x267F), (0x2692, 0x2697),
    (0x2699, 0x2699), (0x269B, 0x269C), (0x26A0, 0x26A1), (0x26A7, 0x26A7), (0x26AA, 0x26AB),
    (0x26B0, 0x26B1), (0x26BD, 0x26BE), (0x26C4, 0x26C5), (0x26C8, 0x26C8), (0x26CE, 0x26CF),
    (0x26D1, 0x26D1), (0x26D3, 0x26D4), (0x26E9, 0x26EA), (0x26F0, 0x26F5), (0x26F7, 0x26FA),
    (0x26FD, 0x26FD), (0x2702, 0x2702), (0x2705, 0x2705), (0x2708, 0x270D), (0x270F, 0x270F),
    (0x2712, 0x2712), (0x2714, 0x2714), (0x2716, 0x2716), (0x271D, 0x271D), (0x2721, 0x2721),
    (0x2728, 0x2728), (0x2733, 0x2734), (0x2744, 0x2744), (0x2747, 0x2747), (0x274C, 0x274C),
    (0x274E, 0x274E), (0x2753, 0x2755), (0x2757, 0x2757), (0x2763, 0x2764), (0x2795, 0x2797),
    (0x27A1, 0x27A1), (0x27B0, 0x27B0), (0x27BF, 0x27BF), (0x2934, 0x2935), (0x2B05, 0x2B07),
    (0x2B1B, 0x2B1C), (0x2B50, 0x2B50), (0x2B55, 0x2B55), (0x3030, 0x3030), (0x303D, 0x303D),
    (0x3297, 0x3297), (0x3299, 0x3299), (0x1F004, 0x1F004), (0x1F0CF, 0x1F0CF), (0x1F170, 0x1F171),
    (0x1F17E, 0x1F17F), (0x1F18E, 0x1F18E), (0x1F191, 0x1F19A), (0x1F1E6, 0x1F1FF), (0x1F201, 0x1F202),
    (0x1F21A, 0x1F21A), (0x1F22F, 0x1F22F), (0x1F232, 0x1F23A), (0x1F250, 0x1F251), (0x1F300, 0x1F321),
    (0x1F324, 0x1F393), (0x1F396, 0x1F397), (0x1F399, 0x1F39B), (0x1F39E, 0x1F3F0), (0x1F3F3, 0x1F3F5),
    (0x1F3F7, 0x1F4FD), (0x1F4FF, 0x1F53D), (0x1F549, 0x1F54E), (0x1F550, 0x1F567), (0x1F56F, 0x1F570),
    (0x1F573, 0x1F57A), (0x1F587, 0x1F587), (0x1F58A, 0x1F58D), (0x1F590, 0x1F590), (0x1F595, 0x1F596),
    (0x1F5A4, 0x1F5A5), (0x1F5A8, 0x1F5A8), (0x1F5B1, 0x1F5B2), (0x1F5BC, 0x1F5BC), (0x1F5C2, 0x1F5C4),
    (0x1F5D1, 0x1F5D3), (0x1F5DC, 0x1F5DE), (0x1F5E1, 0x1F5E1), (0x1F5E3, 0x1F5E3), (0x1F5E8, 0x1F5E8),
    (0x1F5EF, 0x1F5EF), (0x1F5F3, 0x1F5F3), (0x1F5FA, 0x1F64F), (0x1F680, 0x1F6C5), (0x1F6CB, 0x1F6D2),
    (0x1F6D5, 0x1F6D8), (0x1F6DC, 0x1F6E5), (0x1F6E9, 0x1F6E9), (0x1F6EB, 0x1F6EC), (0x1F6F0, 0x1F6F0),
    (0x1F6F3, 0x1F6FC), (0x1F7E0, 0x1F7EB), (0x1F7F0, 0x1F7F0), (0x1F90C, 0x1F93A), (0x1F93C, 0x1F945),
    (0x1F947, 0x1F9FF), (0x1FA70, 0x1FA7C), (0x1FA80, 0x1FA8A), (0x1FA8E, 0x1FAC6), (0x1FAC8, 0x1FAC8),
    (0x1FACD, 0x1FADC), (0x1FADF, 0x1FAEA), (0x1FAEF, 0x1FAF8),
)
PASSWORD_EMOJI_COMPONENTS = (0xFE0F, 0x20E3)
PAGE_SIZE = 4096  # SQLCipher 4 default page size; an encrypted file is a whole number of pages
PLAIN_SQLITE_HEADER = b"SQLite format 3\x00"
SCHEMA_FILE = Path(__file__).with_name("schema.sql")

# SQLite result codes used to recognise expected failures (https://sqlite.org/rescode.html).
SQLITE_BUSY = 5
SQLITE_READONLY = 8
SQLITE_CORRUPT = 11
SQLITE_CANTOPEN = 14
SQLITE_NOTADB = 26

# Tables whose `name_key` must equal casefold(NFC(name)) (invariant I4, see docs/DATABASE.md).
NAMED_TABLES = ("product_groups", "products", "categories", "import_models")

# Invariants checked after an operation and during database validation.
# I1 also verifies the actual peer rows: SQLite CHECK accepts UNKNOWN and a
# composite FK containing NULL does not require a peer. IS / IS NOT comparisons
# below are null-safe, including on deliberately damaged data. A transient lone
# side is allowed inside an operation; these queries run only once it has ended.
# Each query returns a row only when violated.
INVARIANT_QUERIES = {
    "I1 transactions": """
        SELECT a.id FROM transactions a
        LEFT JOIN transactions b ON b.transfer_id = a.transfer_id AND b.transfer_leg = a.transfer_peer_leg
        WHERE (a.kind = 'transfer' OR a.transfer_id IS NOT NULL OR a.transfer_leg IS NOT NULL
               OR a.transfer_peer_leg IS NOT NULL OR a.transfer_peer_amount_minor IS NOT NULL)
          AND (a.kind IS NOT 'transfer' OR a.transfer_id IS NULL OR a.transfer_leg IS NULL
               OR a.transfer_peer_leg IS NULL OR a.transfer_peer_amount_minor IS NULL
               OR a.transfer_leg IS NOT CASE WHEN a.amount_minor < 0 THEN 'out'
                                             WHEN a.amount_minor > 0 THEN 'in' END
               OR a.transfer_peer_leg IS NOT CASE a.transfer_leg WHEN 'out' THEN 'in' WHEN 'in' THEN 'out' END
               OR b.id IS NULL OR b.kind IS NOT 'transfer' OR a.product_id IS b.product_id
               OR a.amount_minor IS NOT -b.amount_minor
               OR a.transfer_peer_amount_minor IS NOT b.amount_minor
               OR b.transfer_peer_leg IS NOT a.transfer_leg
               OR b.transfer_peer_amount_minor IS NOT a.amount_minor) LIMIT 1""",
    "I1 planned": """
        SELECT a.id FROM planned a
        LEFT JOIN planned b ON b.transfer_id = a.transfer_id AND b.transfer_leg = a.transfer_peer_leg
        WHERE (a.kind = 'transfer' OR a.transfer_id IS NOT NULL OR a.transfer_leg IS NOT NULL
               OR a.transfer_peer_leg IS NOT NULL OR a.transfer_peer_amount_minor IS NOT NULL)
          AND (a.kind IS NOT 'transfer' OR a.transfer_id IS NULL OR a.transfer_leg IS NULL
               OR a.transfer_peer_leg IS NULL OR a.transfer_peer_amount_minor IS NULL
               OR a.transfer_leg IS NOT CASE WHEN a.amount_minor < 0 THEN 'out'
                                             WHEN a.amount_minor > 0 THEN 'in' END
               OR a.transfer_peer_leg IS NOT CASE a.transfer_leg WHEN 'out' THEN 'in' WHEN 'in' THEN 'out' END
               OR b.id IS NULL OR b.kind IS NOT 'transfer' OR a.product_id IS b.product_id
               OR a.amount_minor IS NOT -b.amount_minor
               OR a.transfer_peer_amount_minor IS NOT b.amount_minor
               OR b.transfer_peer_leg IS NOT a.transfer_leg
               OR b.transfer_peer_amount_minor IS NOT a.amount_minor) LIMIT 1""",
    "I2": """
        SELECT m.planned_id FROM plan_matches m
        JOIN planned p ON p.id = m.planned_id JOIN transactions t ON t.id = m.transaction_id
        WHERE (p.amount_minor > 0) <> (t.amount_minor > 0) LIMIT 1""",
    "I3": """
        SELECT 1 WHERE (SELECT count(*) FROM meta) <> 1 OR (SELECT count(*) FROM backup_settings) <> 1""",
}


class StorageError(Exception):
    """A controlled storage failure.

    `code` is one of: profile.unavailable, profile.damaged, profile.incompatible, profile.credentials,
    password.policy, data.conflict, data.invalid, storage.io, storage.journal_present, internal.
    `field` names the invalid input of a `data.invalid` error, as `invalid()` records it; it is internal; the API
    sends it to the interface only for the few inputs it allows.
    """

    def __init__(self, code: str, message: str, *, operation_state: str | None = None,
                 field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.operation_state = operation_state
        self.field = field


# Public API


class TemporaryConnections:
    """Owner of the short-lived connections that one operation opens one after another.

    It also keeps a connection whose close failed, so the instance lock is never released while it may be open. A
    blocked owner never becomes usable again. finish() releases the resources once; it neither retries the operation
    nor deletes files that were kept.
    """

    def __init__(self):
        self._connection = None
        self.blocked = False
        self._finished = False

    def require_available(self):
        if self.blocked or self._finished:
            raise StorageError("storage.io", "Temporary database resources are unavailable; restart is required.")

    def factory(self, *args, **kwargs):
        self.require_available()
        if self._connection is not None:
            raise StorageError("internal", "A temporary database connection is still owned.")
        connection = _TemporaryConnection(*args, **kwargs)
        connection._temporary_owner = self
        self._connection = connection
        return connection

    def handoff(self):
        """Hand over the final connection to the caller; only a fully configured connection may leave this owner."""
        self.require_available()
        if self._connection is not None:
            connection, self._connection = self._connection, None
            connection._temporary_owner = None

    @property
    def can_release(self):
        return self._connection is None

    def finish(self):
        """Release everything for good; no new connection is accepted afterwards, even if the release succeeded."""
        if self._finished:
            return
        self._finished = True
        failure = None
        if self._connection is not None:
            connection = self._connection
            try:
                connection.close()
            except sqlcipher3.Error:
                failure = StorageError("storage.io", "Temporary database resources could not be released safely.")
        if failure is not None:
            raise failure


class _TemporaryConnection(sqlcipher3.Connection):
    """Native close observations also cover closes performed by the unchanged rollback helper."""
    _temporary_owner = None
    _temporary_close_attempted = False
    _temporary_closed = False

    def _native_close(self):
        return super().close()

    def close(self):
        self._temporary_close_attempted = True
        try:
            self._native_close()
        except BaseException:
            if self._temporary_owner is not None:
                self._temporary_owner.blocked = True
            raise
        self._temporary_closed = True
        if self._temporary_owner is not None:
            self._temporary_owner._connection = None


def check_password(password: str) -> str:
    """Return the password in Unicode NFC form, or raise `StorageError("password.policy")`.

    Rule shared with the interface (`passwordProblem` in web/profiles.js), checked for every password
    the engine receives, at creation and at opening: valid Unicode text; 8-64 code points after NFC; no
    White_Space character, no control character (Cc, NUL included), no format character (Cf) except ZWNJ/ZWJ,
    no emoji. NFC makes the same typed text produce the same key on every system. Nothing is removed or
    replaced: a password that breaks a rule is refused, never changed.
    """
    if not isinstance(password, str):
        raise StorageError("password.policy", "The password must be text.")
    normalized = unicodedata.normalize("NFC", password)
    if not PASSWORD_MIN_LENGTH <= len(normalized) <= PASSWORD_MAX_LENGTH:
        raise StorageError("password.policy", "The password must have 8 to 64 characters.")
    for character in normalized:
        category = unicodedata.category(character)
        if category == "Cs":
            # A lone surrogate is not a character: it cannot be encoded as UTF-8 for PRAGMA key.
            raise StorageError("password.policy", "The password must be valid Unicode text.")
        # str.isspace() covers every Unicode White_Space character; category Cc covers NUL and other controls.
        if character.isspace() or category == "Cc":
            raise StorageError("password.policy", "The password must not contain spaces or control characters.")
        if category == "Cf" and character not in PASSWORD_ALLOWED_FORMAT_CHARACTERS:
            raise StorageError("password.policy", "The password must not contain invisible format characters.")
        if _is_password_emoji(character):
            raise StorageError("password.policy", "The password must not contain emoji.")
    return normalized


def _is_password_emoji(character: str) -> bool:
    """True for a character refused as emoji by `check_password` (see PASSWORD_EMOJI_RANGES)."""
    code_point = ord(character)
    if code_point in PASSWORD_EMOJI_COMPONENTS:
        return True
    return any(first <= code_point <= last for first, last in PASSWORD_EMOJI_RANGES)


def check_password_choice(password: object) -> str | None:
    """The protection chosen for a profile: None = explicitly NO password (a plain, unencrypted database);
    anything else must be a password that passes `check_password`, returned in NFC.

    Only `password is None` means "no password". An empty or blank text, False, 0 or bytes are not a choice of
    no protection: `check_password` refuses them like any other bad password (`password.policy`).
    """
    if password is None:
        return None
    return check_password(password)


def read_protection(path: Path) -> bool | None:
    """Whether the database file at `path` looks protected (True), plain (False), or cannot be told (None).

    A hint for the profile list only: it reads at most 18 bytes, never opens SQLite and proves neither integrity
    nor authenticity (random bytes of a whole number of pages also look "protected"). None for a missing file, a
    link or other non-regular file, a file that cannot be read, or a size or header that fits neither kind.
    """
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            return None
        kind = _database_kind(info.st_size, _read_header(path))
    except OSError:
        return None
    return None if kind is None else kind == "encrypted"


def create_database(path: Path, password: str | None, currency_code: str, *, owner: TemporaryConnections) -> None:
    """Create a NEW database with schema v1 at `path`, validate it and close it: encrypted with `password`, or
    plain when `password` is None (an explicit choice, never a default).

    `path` must not exist: an existing file is never overwritten. The file is first created empty with an
    exclusive create (so two creations cannot race), then the schema and the two singleton rows are written in
    ONE transaction, and finally the file is validated exactly as `open_database` would.

    If this function fails after creating the file, the file may remain: it is not a valid profile and must
    not be published. The caller creates it in its own staging folder.
    """
    owner.require_available()
    password = check_password_choice(password)
    if currency_code not in CURRENCIES:
        raise StorageError("data.invalid", "Unsupported currency.")
    path = Path(path).absolute()
    _refuse_sidecar_files(path)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise StorageError("storage.io", "The target file already exists; it was left unchanged.") from None
    except OSError as error:
        raise StorageError("storage.io", "The database file cannot be created.") from error
    os.close(descriptor)

    connection = _connect(path, "rw", password, owner=owner)
    try:
        _configure_session(connection)
        # executescript() would COMMIT a transaction opened before it, so BEGIN is part of the script itself:
        # the schema, the header PRAGMAs and the singleton rows are committed together or not at all.
        connection.executescript("BEGIN IMMEDIATE;\n" + _schema_sql())
        connection.execute(
            "INSERT INTO meta (singleton, currency_code, data_revision, ungrouped_position, created_at)"
            " VALUES (1, ?, 0, 0, ?)",
            (currency_code, _utc_timestamp()),
        )
        connection.execute("INSERT INTO backup_settings (singleton) VALUES (1)")
        connection.execute("COMMIT")
    except BaseException as error:
        _rollback_after_error(connection, error)
        raise
    finally:
        _close_connection(connection, sys.exception())

    # The new file must be exactly the kind that was asked for: a plain SQLite header without a password, never
    # with one. A mismatch is a defect: the file is not published and nothing is retried the other way.
    is_plain = _read_header(path)[:len(PLAIN_SQLITE_HEADER)] == PLAIN_SQLITE_HEADER
    if is_plain != (password is None):
        raise StorageError("internal", "The new database does not have the protection that was asked for.")
    _validate_read_only(path, password, owner=owner)


def open_database(
    path: Path,
    password: str | None,
    *,
    owner: TemporaryConnections,
    recovery_dir: Path | None = None,
    expected_currency: str | None = None,
    _session_factory: Callable | None = None,
) -> sqlcipher3.Connection:
    """Open an existing database for a session and return its connection (`password` str, or None for plain).

    The file is first inspected without SQLite and validated through a read-only connection, so a wrong
    password or an incompatible or damaged file is refused without any write. Only then is it reopened in
    read-write mode (`mode=rw` never creates a file). The caller must close the returned connection.
    A password for a plain file, or None for an encrypted one, is refused (`profile.credentials`) before SQLite
    opens the file at all.

    A `-journal` next to the database is refused with `storage.journal_present` unless `recovery_dir` is given.
    Only `pecunia.profiles`, while it holds the instance lock, passes its staging folder there: then a journal
    that SQLite reports as hot is recovered on a private copy first (`_recover_through_private_copy`).

    `expected_currency` (given by `pecunia.profiles`: the currency of the public JSON) must equal `meta`'s
    currency, otherwise `profile.damaged`. It is checked in the read-only validation of the private copy and of
    the original, so a mismatch is refused BEFORE SQLite may roll back the original journal or open it for writing.
    `_session_factory` is used only by the SessionManager, for its own session connection. That owner must
    serialize every access, including close, and keep ownership if opening fails.
    """
    owner.require_available()
    password = check_password_choice(password)
    path = Path(path).absolute()
    journal_allowed = recovery_dir is not None
    _inspect_file(path, password, journal_allowed=journal_allowed)
    if journal_allowed and os.path.lexists(_journal_of(path)) and _journal_is_hot(path, password, owner=owner):
        _recover_through_private_copy(path, password, Path(recovery_dir), expected_currency, owner=owner)
    _validate_read_only(path, password, journal_allowed=journal_allowed, expected_currency=expected_currency, owner=owner)
    options = {} if _session_factory is None else {"_session_factory": _session_factory}
    connection = _connect(path, "rw", password, **options, owner=owner)
    try:
        _configure_session(connection)
    except BaseException:
        _close_connection(connection, sys.exception())
        raise
    if _session_factory is None:
        owner.handoff()
    return connection


def read_revision(connection: sqlcipher3.Connection) -> int:
    """Return the data revision: it grows by exactly 1 at every committed `write`."""
    return connection.execute("SELECT data_revision FROM meta WHERE singleton = 1").fetchone()[0]


def write(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    operation: Callable[[sqlcipher3.Connection], object],
) -> int:
    """Run `operation(connection)` in one atomic transaction and return the new data revision.

    Sequence: BEGIN IMMEDIATE -> the revision must still be `expected_revision`, otherwise
    `data.conflict` -> operation -> invariants I1-I4 -> revision + 1 -> COMMIT. Any exception, including a
    deferred foreign key failing at COMMIT, rolls everything back and is raised unchanged.

    `operation` only executes statements: it must not BEGIN, COMMIT, ROLLBACK or call executescript().
    """
    connection.execute("BEGIN IMMEDIATE")
    try:
        current_revision = read_revision(connection)
        if current_revision != expected_revision:
            raise StorageError("data.conflict", "The data changed after it was read; nothing was written.")
        operation(connection)
        if not connection.in_transaction:
            raise StorageError("internal", "The operation ended the transaction itself.")
        violation = _find_invariant_violation(connection)
        if violation:
            raise StorageError("data.invalid", f"Invariant {violation} is violated; nothing was written.")
        connection.execute("UPDATE meta SET data_revision = data_revision + 1 WHERE singleton = 1")
        connection.execute("COMMIT")
    except BaseException as error:
        _rollback_after_error(connection, error)
        raise
    return current_revision + 1


# Opening and validation


def _validate_read_only(path: Path, password: str | None, *, owner: TemporaryConnections, journal_allowed: bool = False,
                        expected_currency: str | None = None) -> None:
    """Inspect the file, then validate it through a read-only connection that is always closed."""
    owner.require_available()
    _inspect_file(path, password, journal_allowed=journal_allowed)
    with _closing_connection(_connect(path, "ro", password, owner=owner)) as connection:
        _validate(connection, encrypted=password is not None, expected_currency=expected_currency)


def _inspect_file(path: Path, password: str | None, *, journal_allowed: bool = False) -> None:
    """Checks that need neither SQLite nor the password itself. Reads at most 18 bytes.

    The header tells the two kinds apart: a plain file starts with "SQLite format 3"; an encrypted one has no
    readable header (its first bytes are a random salt). The protection asked for must match the file BEFORE any
    SQLite connection, so a mismatch never reaches a read-write opening or a recovery.
    """
    failure = None
    try:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            raise StorageError("profile.unavailable", "The database file does not exist.") from None
        except OSError as error:
            raise StorageError("storage.io", "The database file cannot be inspected.") from error
        if not stat.S_ISREG(info.st_mode):
            raise StorageError("profile.damaged", "The database path is not a regular file.")
        _refuse_sidecar_files(path, journal_allowed=journal_allowed)
        try:
            kind = _database_kind(info.st_size, _read_header(path))
        except OSError as error:
            raise StorageError("storage.io", "The database file cannot be read.") from error
        if kind is None:
            raise StorageError("profile.damaged", "The database file is empty, incomplete or not a whole number of pages.")
        if kind == "plain" and password is not None:
            raise StorageError("profile.credentials", "This profile has no password: it opens only without one.")
        if kind == "encrypted" and password is None:
            raise StorageError("profile.credentials", "This profile is protected: its password is required.")
    except StorageError as error:
        # The stable message is ours; the filesystem cause may contain a user's private path.
        failure = StorageError(error.code, str(error))
    except OSError:
        failure = StorageError("storage.io", "The database file could not be accessed safely.")
    if failure is not None:
        raise failure


def _database_kind(size: int, header: bytes) -> str | None:
    """"plain" or "encrypted" from the first 18 bytes and the size, or None if they fit neither.

    Both kinds need a non-empty file and exactly 18 header bytes: an empty file or a short read is no kind at all
    (without this rule, a short header with a whole number of pages would look "encrypted", and an empty file with
    a plain header would look "plain"). Plain: the SQLite header and a legal page size (bytes 16-17, big endian, 1 means
    65536); the size must be a whole number of those pages (SQLite writes and truncates whole pages, also during a
    crash, and Pecunia never changes the page size). An SQLite header with an illegal page size is None, never
    "encrypted". Encrypted: no SQLite header and SQLCipher 4 pages of 4096 bytes. Only a hint of the kind: the
    content is validated (and the password authenticated) by SQLite afterwards.
    """
    if size <= 0 or len(header) != 18:
        return None
    if header[:len(PLAIN_SQLITE_HEADER)] == PLAIN_SQLITE_HEADER:
        stored = int.from_bytes(header[16:18], "big")
        page_size = 65536 if stored == 1 else stored
        legal = 512 <= page_size <= 65536 and page_size & (page_size - 1) == 0
        return "plain" if legal and size % page_size == 0 else None
    return "encrypted" if size % PAGE_SIZE == 0 else None


def _refuse_sidecar_files(path: Path, *, journal_allowed: bool = False) -> None:
    """Refuse to work next to journal, WAL or shared-memory files, which Pecunia never deletes or edits.

    A rollback journal may hold data needed to recover the database (hot journal). It is accepted only when the
    caller can recover it safely (`journal_allowed`, see `open_database`); SQLite alone decides what it contains.
    WAL files are never produced by Pecunia and are always refused.
    """
    if not journal_allowed and os.path.lexists(_journal_of(path)):
        raise StorageError("storage.journal_present", "A journal file exists next to the database; nothing was changed.")
    for suffix in ("-wal", "-shm"):
        if os.path.lexists(f"{path}{suffix}"):
            raise StorageError("profile.damaged", "A WAL file exists next to the database; nothing was changed.")


# Hot-journal recovery, only reached through open_database(..., recovery_dir=...)


def _journal_is_hot(path: Path, password: str | None, *, owner: TemporaryConnections) -> bool:
    """Ask SQLite whether the journal next to `path` must be rolled back. Writes nothing.

    With a hot journal a read-only first read fails with SQLITE_READONLY (the extended code 776 is not exposed by
    this driver), whatever the password: SQLite would need to write to roll back. A journal that is not hot
    (empty, zeroed header, or owned by a live writer with a RESERVED lock) does not stop the read.
    """
    owner.require_available()
    try:
        with _closing_connection(_connect(path, "ro", password, owner=owner)):
            pass
    except StorageError as error:
        if error.code == "storage.journal_present":
            return True
        raise
    return False


def _recover_through_private_copy(path: Path, password: str | None, recovery_dir: Path,
                                  expected_currency: str | None = None, *, owner: TemporaryConnections) -> None:
    """Recover a hot journal: first on a private copy, then, only if the copy is valid, on the original.

    1. Copy the database and its journal into `recovery_dir` (read-only on the originals, new unique names).
    2. Let SQLite roll back the COPY, then validate the copy completely, including `expected_currency`. A wrong
       password, another schema, a different currency or a damaged file is refused here: the original and its
       journal have not been opened for writing.
    3. Remove the copy, check that the original pair did not change meanwhile, and let SQLite roll back the
       ORIGINAL with the same, now proven, password (or without a key for a plain profile).

    The copy is a byte copy: encrypted for a protected profile (never decrypted on disk), plain for a plain one.

    Trust model: the caller holds the instance lock, so no other Pecunia uses the
    folder. The checks of the original pair detect observable changes; they cannot stop a program outside the
    model that replaces files deliberately between the last check and the rollback.
    """
    owner.require_available()
    if not stat.S_ISDIR(_lstat_or_none(recovery_dir)) or recovery_dir.resolve() == path.parent.resolve():
        raise StorageError("storage.io", "The recovery folder is missing or not a private folder.")
    original_pair = _pair_signature(path)
    copy_path = recovery_dir / f"pecunia-recover-copy-{secrets.token_hex(16)}.db"
    own_files: list[Path] = []
    try:
        _copy_to_new_file(path, copy_path, own_files)
        _copy_to_new_file(_journal_of(path), _journal_of(copy_path), own_files)
        if _pair_signature(path) != original_pair:
            raise StorageError("storage.io", "The database changed while it was copied; nothing was recovered.")
        with _closing_connection(_connect(copy_path, "rw", password, owner=owner)):
            pass  # The first read already made SQLite roll back the private copy.
        if os.path.lexists(_journal_of(copy_path)):
            raise StorageError("profile.damaged", "SQLite did not complete the recovery of the copy.")
        _validate_read_only(copy_path, password, expected_currency=expected_currency, owner=owner)
    except BaseException as error:
        _remove_own_files(own_files, error, owner=owner)
        raise
    _remove_own_files(own_files, None, owner=owner)  # raises before the original is touched if the copy cannot be removed

    if _pair_signature(path) != original_pair:
        raise StorageError("storage.io", "The database changed during the recovery check; nothing was recovered.")
    # The password and schema are proven on an identical copy: SQLite now rolls back the original itself.
    with _closing_connection(_connect(path, "rw", password, owner=owner)):
        pass


def _copy_to_new_file(source: Path, target: Path, own_files: list[Path]) -> None:
    """Byte copy of `source` into a NEW file `target` (exclusive create); `source` is only read."""
    try:
        with open(source, "rb") as reader, open(target, "xb") as writer:
            own_files.append(target)
            shutil.copyfileobj(reader, writer)
    except FileExistsError:
        raise StorageError("storage.io", "The recovery file name is already in use; nothing was recovered.") from None
    except OSError as error:
        raise StorageError("storage.io", "The database could not be copied for recovery.") from error


def _remove_own_files(paths: list[Path], error: BaseException | None, *, owner: TemporaryConnections) -> None:
    """Remove the private copies of this recovery (all connections to them are already closed).

    If removal fails while another error is being raised, that error stays the visible one and gets a note.
    Without another error, the failure is raised so that the original is not touched.
    """
    if owner.blocked:
        if error is not None:
            error.add_note("Temporary database resources are uncertain; private files were retained.")
        return
    for path in reversed(paths):
        failure = None
        try:
            path.unlink(missing_ok=True)
        except OSError as cleanup_error:
            if error is not None:
                error.add_note("Could not remove a private temporary copy; the residue was retained.")
            else:
                failure = StorageError("storage.io", "The recovery copy could not be removed; nothing was recovered.")
        if failure is not None:
            raise failure


def _pair_signature(path: Path) -> tuple:
    """Identity, size and modification time of the database and its journal (None for a missing file)."""
    signature = []
    for file in (path, _journal_of(path)):
        try:
            info = os.stat(file)
            signature.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
        except FileNotFoundError:
            signature.append(None)
    return tuple(signature)


def _lstat_or_none(path: Path) -> int:
    """st_mode of `path` without following links, or 0 if it does not exist."""
    try:
        return os.lstat(path).st_mode
    except FileNotFoundError:
        return 0


def _journal_of(path: Path) -> Path:
    return Path(f"{path}-journal")


# Protecting a plain database: an encrypted copy in staging, validated, then one os.replace

# Every table of schema v1 with its primary key: the content digest reads each table in this key order, so the
# result never depends on the physical order of pages or rowids. A test checks this list against schema.sql.
DIGEST_TABLES = {
    "meta": ("singleton",),
    "product_groups": ("id",),
    "products": ("id",),
    "categories": ("id",),
    "rules": ("id",),
    "import_models": ("id",),
    "import_batches": ("id",),
    "transactions": ("id",),
    "planned": ("id",),
    "plan_matches": ("planned_id",),
    "backup_settings": ("singleton",),
    "auto_backup_copies": ("folder", "file_name"),
}
PROTECTION_UNVERIFIED = "profile.protection_unverified"  # error codes AFTER the replace: see replace_with_encrypted_copy
PASSWORD_CHANGE_UNVERIFIED = "profile.password_change_unverified"


@dataclass(frozen=True)
class EncryptedCopy:
    """A validated encrypted copy of a database, ready to replace it (result of `encrypt_plain_database` or
    `reencrypt_database`).

    `path` is the staging file; `digest` the content digest shared by the source and the copy; the two signatures
    (identity, size, modification time of each file and its journal) are those observed when the copy was proven
    equal, so `replace_with_encrypted_copy` can refuse if either file changed afterwards. `source_protected` is
    False for a protection (plain source) and True for a password change (encrypted source)."""

    path: Path
    digest: str
    source_signature: tuple
    copy_signature: tuple
    source_protected: bool


def encrypt_plain_database(path: Path, new_password: str, staging_dir: Path, *,
                           expected_currency: str, owner: TemporaryConnections) -> EncryptedCopy:
    """Write and prove an encrypted copy of the plain database `path`; `path` itself is never written.

    1. `new_password` must pass `check_password` (None is not a password). The source must be a plain file
       without journal, WAL or SHM (no recovery here), fully valid (also `integrity_check`) with the public
       currency `expected_currency`. An already encrypted file is refused (`profile.already_protected`).
    2. A NEW file `<staging_dir>/pecunia-rekey-<32 hex>.db` (exclusive create, same volume as `path`) is opened
       with the new key BEFORE anything is written. The source is attached read-only (`mode=ro`, `KEY ''` = plain):
       SQLite refuses any write to it. In ONE transaction the content digest of the source is computed and
       `sqlcipher_export` copies schema, data, indexes and triggers; `user_version` and `application_id`, which
       sqlcipher_export does not copy, are set explicitly. Temporary data stays in memory (`temp_store`).
    3. After closing, the copy is reopened read-only with the new password and validated like any profile
       (schema, integrity_check, cipher_integrity_check, references, invariants, currency); its digest must equal
       the source's, and the source must still be the file validated at step 1. Then the copy is flushed (fsync).
    Any failure removes the files created here and leaves `path` untouched. On success the caller owns the copy.
    No plain copy is written: the only plain file is the source; the staging file and its journal are encrypted.
    """
    owner.require_available()
    password = check_password(new_password)
    path, staging_dir = Path(path).absolute(), Path(staging_dir).absolute()
    if read_protection(path) is True:
        raise StorageError("profile.already_protected", "The profile is already protected (or is not a plain"
                           " database); nothing was changed.")
    _inspect_file(path, None)  # plain, regular, no journal (refused, not recovered), no WAL/SHM
    source_signature = _pair_signature(path)
    source_digest = _validated_digest(path, None, expected_currency, owner=owner)
    return _write_encrypted_copy(path, None, password, staging_dir, source_signature, source_digest,
                                 expected_currency, owner=owner)


def reencrypt_database(path: Path, current_password: str, new_password: str, staging_dir: Path, *,
                       expected_currency: str, owner: TemporaryConnections) -> EncryptedCopy:
    """Write and prove a copy of the encrypted database `path` under `new_password`; `path` is never written.

    The same steps as `encrypt_plain_database`, from an ENCRYPTED source:
    1. both passwords must pass `check_password` (NFC; None is not a password). A plain file is refused
       (`profile.not_protected`: protecting it is `encrypt_plain_database`). The source must have no journal, WAL
       or SHM (no recovery here) and is authenticated and fully validated read-only with the CURRENT password
       (a wrong one is `profile.credentials`, from SQLCipher's HMAC check); only then a new password equal to the
       current one after NFC is refused (`password.policy`), before any staging file exists.
    2-3. as in `encrypt_plain_database`: the source is attached read-only with the current key, the copy gets the
       new key before anything is written (fresh salt and key derivation by SQLCipher), digest and export share one
       snapshot, and the copy is reopened with the new password, validated, compared and flushed.
    The data never exist in plain on disk: source, copy and the copy's journal are all encrypted.
    """
    owner.require_available()
    current, password = check_password(current_password), check_password(new_password)
    path, staging_dir = Path(path).absolute(), Path(staging_dir).absolute()
    if read_protection(path) is False:
        raise StorageError("profile.not_protected", "The profile has no password: protect it instead; nothing was"
                           " changed.")
    _inspect_file(path, current)  # encrypted, regular, no journal (refused, not recovered), no WAL/SHM
    source_signature = _pair_signature(path)
    source_digest = _validated_digest(path, current, expected_currency, owner=owner)  # authenticates the current password
    if password == current:  # both are NFC: equal texts give the same key, a "change" would change nothing
        raise StorageError("password.policy", "The new password must differ from the current one; nothing was"
                           " changed.")
    return _write_encrypted_copy(path, current, password, staging_dir, source_signature, source_digest,
                                 expected_currency, owner=owner)


def _write_encrypted_copy(path: Path, source_password: str | None, password: str, staging_dir: Path,
                          source_signature: tuple, source_digest: str, expected_currency: str, *, owner: TemporaryConnections) -> EncryptedCopy:
    """Steps 2-3 shared by the protection (plain source, `source_password=None`) and the password change: the
    encrypted copy in staging, written, compared with the validated source, reopened, validated and flushed."""
    owner.require_available()
    if not stat.S_ISDIR(_lstat_or_none(staging_dir)) or staging_dir.resolve() == path.parent.resolve():
        raise StorageError("storage.io", "The staging folder is missing or not a private folder.")
    if os.stat(staging_dir).st_dev != os.stat(path).st_dev:  # os.replace is atomic only within one volume
        raise StorageError("storage.io", "The staging folder is not on the same drive as the profile.")

    copy_path = staging_dir / f"pecunia-rekey-{secrets.token_hex(16)}.db"
    own_files: list[Path] = []
    try:
        _reserve_new_file(copy_path, own_files)
        own_files.append(_journal_of(copy_path))  # SQLite's own journal of this copy, if it leaves one
        export_digest = _export_encrypted(path, source_password, copy_path, password, owner=owner)
        if export_digest != source_digest or _pair_signature(path) != source_signature:
            raise StorageError("storage.io", "The database changed during the operation; nothing was changed.")
        if read_protection(copy_path) is not True:
            raise StorageError("internal", "The new copy is not encrypted; nothing was changed.")
        _refuse_sidecar_files(copy_path)  # the export transaction is complete: no journal may remain
        if _validated_digest(copy_path, password, expected_currency, owner=owner) != source_digest:
            raise StorageError("internal", "The encrypted copy differs from the database; nothing was changed.")
        # The flush must leave the validated copy exactly as it was. Its signature (identity, size, time, journal)
        # is taken BEFORE the flush and is the one kept: a copy that the flush step changed (for example a cut
        # last byte, STORAGE-REKEY-INTERMITTENT-IO) is refused here, never adopted with a new signature. The
        # signature is a cheap check of metadata, not a hash of the bytes.
        try:
            copy_signature = _pair_signature(copy_path)
        except OSError as error:
            raise StorageError("storage.io", "The encrypted copy cannot be checked; nothing was changed.") from error
        _fsync_file(copy_path)
        try:
            flushed_signature = _pair_signature(copy_path)
        except OSError as error:
            raise StorageError("storage.io", "The encrypted copy cannot be checked; nothing was changed.") from error
        if flushed_signature != copy_signature:
            raise StorageError("storage.io", "The encrypted copy changed while being flushed; the original was not"
                                             " replaced.")
    except BaseException as error:
        _remove_own_files(own_files, error, owner=owner)
        raise
    return EncryptedCopy(copy_path, source_digest, source_signature, copy_signature, source_password is not None)


def replace_with_encrypted_copy(path: Path, copy: EncryptedCopy, new_password: str, *, expected_currency: str, owner: TemporaryConnections) -> None:
    """Replace the database `path` (plain for a protection, encrypted with the current password for a password
    change) with its proven encrypted `copy`: the ONLY step that changes `path`.

    Right before: `path` and the copy must still be the files proven by `encrypt_plain_database`, without any
    journal, WAL or SHM, and the copy must still look encrypted. Then ONE `os.replace`: atomic on one NTFS volume,
    no delete or rename of the original first, no retry, no other method. Windows refuses it while any handle is
    open on either file (another program, or a Pecunia connection the caller forgot): `storage.io`, original
    unchanged; a new attempt is only an explicit new call.

    After a successful replace the new file IS the profile: there is no way back to the previous file or password.
    The file is reopened read-only with the new password and validated, and its digest must be unchanged. If that
    fails, the error is `profile.protection_unverified` or, for a password change,
    `profile.password_change_unverified` ("replaced, but the final check failed"), never "nothing changed", and
    the previous password is never tried.
    """
    owner.require_available()
    password = check_password(new_password)
    path = Path(path).absolute()
    if _pair_signature(path) != copy.source_signature or _pair_signature(copy.path) != copy.copy_signature:
        raise StorageError("storage.io", "The database or its encrypted copy changed; nothing was replaced.")
    _refuse_sidecar_files(path)
    _refuse_sidecar_files(copy.path)
    try:  # read here, not through read_protection: an I/O error must stay visible as such
        copy_kind = _database_kind(os.lstat(copy.path).st_size, _read_header(copy.path))
    except OSError as error:  # for example another program (antivirus, indexer) holding the new file right now
        raise StorageError("storage.io", "The encrypted copy cannot be read right now; nothing was replaced.") from error
    if copy_kind != "encrypted":
        raise StorageError("internal", "The encrypted copy is no longer usable; nothing was replaced.")
    try:
        os.replace(copy.path, path)
    except OSError as error:
        if _pair_signature(path) != copy.source_signature:  # never assume blindly that a failed call changed nothing
            raise StorageError("storage.io", "Replacing the database failed and its state is uncertain: check the"
                               " profile before going on.", operation_state="unverified") from error
        raise StorageError("storage.io", "The database could not be replaced (another program may have it open);"
                           " the original is unchanged.") from error
    # From here on the encrypted file is the profile's database.
    try:
        if read_protection(path) is not True or _validated_digest(path, password, expected_currency, owner=owner) != copy.digest:
            raise StorageError("profile.damaged", "The replaced database does not match the encrypted copy.")
    except Exception as error:
        code = PASSWORD_CHANGE_UNVERIFIED if copy.source_protected else PROTECTION_UNVERIFIED
        raise StorageError(code, "The database was replaced by its encrypted copy, but the final check failed:"
                           " check the profile with the NEW password before going on.") from error


def _export_encrypted(source: Path, source_password: str | None, copy_path: Path, password: str, *, owner: TemporaryConnections) -> str:
    """Fill the empty `copy_path` with an encrypted export of `source` (plain if `source_password` is None);
    return the source digest of the same snapshot. The source is attached read-only, so this connection can never
    write or recover it."""
    owner.require_available()
    failure = None
    try:
        connection = sqlcipher3.connect(f"{copy_path.as_uri()}?mode=rw", uri=True, isolation_level=None, factory=owner.factory)
    except sqlcipher3.Error as error:
        failure = _sqlite_failure(error)
    if failure is not None:
        raise failure
    with _closing_connection(connection):
        try:
            _apply_key(connection, password)  # the key comes first: no page of the copy is ever written in plain
            connection.execute("PRAGMA temp_store = MEMORY")  # sorting and temporary tables never reach a plain file
            connection.execute("PRAGMA synchronous = FULL")
            journal_mode = connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
            if (connection.execute("PRAGMA temp_store").fetchone()[0], journal_mode) != (2, "delete"):
                raise StorageError("internal", "The settings of the encrypted copy could not be applied.")
            # The path and the current key are bound parameters, never part of the SQL text; the alias is a constant.
            if source_password is None:  # KEY '' means "this attached file is plain"
                connection.execute("ATTACH DATABASE ? AS source KEY ''", (f"{source.as_uri()}?mode=ro",))
            else:
                connection.execute("ATTACH DATABASE ? AS source KEY ?", (f"{source.as_uri()}?mode=ro", source_password))
            # One read snapshot of the source for the digest and the export. A deferred BEGIN: IMMEDIATE would ask
            # for a write lock on every attached file, the read-only source included.
            connection.execute("BEGIN")
            try:
                digest = _content_digest(connection, "source")
                connection.execute("SELECT sqlcipher_export('main', 'source')")
                connection.execute("PRAGMA main.user_version = 1")
                connection.execute(f"PRAGMA main.application_id = {APPLICATION_ID}")  # an integer constant
                connection.execute("COMMIT")
            except BaseException as error:
                _rollback_after_error(connection, error)
                raise
            connection.execute("DETACH DATABASE source")
            return digest
        except sqlcipher3.Error as error:
            failure = StorageError("storage.io", "The encrypted copy could not be written; the original is unchanged.")
            if getattr(error, "__notes__", ()):
                failure.add_note("Rollback or connection cleanup also failed.")
        if failure is not None:
            raise failure


def verify_database(path: Path, password: str | None, *, expected_currency: str, owner: TemporaryConnections) -> None:
    """Prove, read-only, that `path` is a valid Pecunia database opened by `password` (None = plain) whose currency
    is `expected_currency`, with the FULL integrity check (used before deleting a profile).

    The same validation as before a protection or a password change (`_validated_digest`): the kind must match
    the password (`profile.credentials`), the password is really checked by SQLCipher, then schema, version,
    journal mode, integrity_check, cipher_integrity_check (encrypted), references, invariants and currency. It never
    writes and never recovers: a journal is refused (`storage.journal_present`), a WAL or SHM is damage; only
    `mode=ro` connections are opened, and they are always closed.
    """
    owner.require_available()
    _validated_digest(Path(path).absolute(), check_password_choice(password), expected_currency, owner=owner)


def _validated_digest(path: Path, password: str | None, expected_currency: str, *, owner: TemporaryConnections) -> str:
    """Validate path read-only (with the full integrity_check) and return its content digest, same connection."""
    owner.require_available()
    _inspect_file(path, password)
    with _closing_connection(_connect(path, "ro", password, owner=owner)) as connection:
        _validate(connection, encrypted=password is not None, expected_currency=expected_currency,
                  full_integrity=True)
        return _content_digest(connection, "main")


def _content_digest(connection: sqlcipher3.Connection, database: str, *, for_restore: bool = False) -> str:
    """SHA-256 of every row of every table of `database` ("main" or "source"), with values and types.

    Each name and value is fed as a one-byte tag, an 8-byte length and the bytes, so the encoding is unambiguous:
    NULL, "", 0 and "0" all differ, and ("ab", "c") never equals ("a", "bc"). Texts are hashed exactly as stored
    (UTF-8, no normalization). Schema v1 is STRICT with INTEGER and TEXT columns only: any other value is refused.
    The rows stream from ordered cursors into the hash: nothing is collected in memory or written anywhere.
    Only a restore requests `for_restore=True`: exclude exactly backup_settings and auto_backup_copies, which it
    resets and verifies separately. The default remains every table for protection, password changes and deletion.
    """
    if database not in ("main", "source"):  # the schema name is part of the SQL text: constants only
        raise StorageError("internal", "Unknown database name for the content digest.")
    failure = None
    try:
        with _database_text(connection):
            digest = hashlib.sha256()
            for table, key in DIGEST_TABLES.items():  # constant names, not input
                # A restore resets only these operational tables. Protection and password changes compare every table.
                included = not (for_restore and table in {"backup_settings", "auto_backup_copies"})
                cursor = connection.execute(f"SELECT * FROM {database}.{table} ORDER BY {', '.join(key)}")
                if included:
                    _feed(digest, b"T", table.encode("ascii"))
                    for column in cursor.description:
                        _feed(digest, b"C", column[0].encode("ascii"))
                for row in cursor:
                    # Decode every table, including the two reset by restore. Exclusion is from equality, not validity.
                    if not included:
                        continue
                    digest.update(b"R")
                    for value in row:
                        if value is None:
                            digest.update(b"N")
                        elif type(value) is int:
                            _feed(digest, b"I", str(value).encode("ascii"))
                        elif type(value) is str:
                            _feed(digest, b"S", value.encode("utf-8"))
                        else:
                            raise StorageError("internal", "Unexpected value type in the database; nothing was changed.")
            return digest.hexdigest()
    except UnicodeDecodeError:
        failure = StorageError("profile.damaged", "The database contains invalid UTF-8 text.")
    except sqlcipher3.Error as error:
        failure = _sqlite_failure(error)
    if failure is not None:
        raise failure


def _feed(digest, tag: bytes, data: bytes) -> None:
    digest.update(tag + len(data).to_bytes(8, "big") + data)


def _reserve_new_file(path: Path, own_files: list[Path]) -> None:
    """Create `path` empty with an exclusive create; a file, link or sidecar already there is never adopted."""
    _refuse_sidecar_files(path)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise StorageError("storage.io", "The staging file name is already in use; nothing was changed.") from None
    except OSError as error:
        raise StorageError("storage.io", "The staging file cannot be created; nothing was changed.") from error
    own_files.append(path)
    os.close(descriptor)


def _fsync_file(path: Path) -> None:
    """Ask the operating system to write the closed file to disk; the handle is closed again before any replace."""
    failure = None
    try:
        try:
            # Write access: Windows needs it to flush a file. O_BINARY (Windows only, hence the getattr): without it
            # the C runtime opens the file in TEXT mode, and a read-write text-mode open REMOVES a final CTRL+Z byte
            # (0x1A) of an existing file. An encrypted copy may end with that byte (its last bytes are an HMAC): it was
            # cut after its validation (STORAGE-REKEY-INTERMITTENT-IO).
            descriptor = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
        except OSError as error:
            raise StorageError("storage.io", "The encrypted copy cannot be flushed; nothing was changed.") from error
        try:
            os.fsync(descriptor)
        except OSError as error:
            raise StorageError("storage.io", "The encrypted copy cannot be flushed; nothing was changed.") from error
        finally:
            os.close(descriptor)
    except StorageError as error:
        # The stable message is ours; the filesystem cause may contain a user's private path.
        failure = StorageError(error.code, str(error))
    except OSError:
        failure = StorageError("storage.io", "The database file could not be accessed safely.")
    if failure is not None:
        raise failure


def _sqlite_failure(error: sqlcipher3.Error, *, authenticating: bool = False,
                    protected: bool = False) -> StorageError:
    """Classify a driver error by its SQLite result code only; the driver's message is never inspected."""
    code = getattr(error, "sqlite_errorcode", None)
    base = code & 0xff if type(code) is int else None
    if base == SQLITE_CORRUPT:
        return StorageError("profile.damaged", "The database file is damaged.")
    if base == SQLITE_NOTADB:
        if authenticating and protected:
            # SQLCipher cannot tell a wrong password from a damaged first page.
            return StorageError("profile.credentials", "Wrong password, or the database file is damaged.")
        # No password is involved after authentication: never suggest trying one.
        return StorageError("profile.damaged", "The database file is not a readable SQLite database.")
    if authenticating and base == SQLITE_READONLY:
        # A read-only first access can require SQLite's hot-journal recovery; only the recovery caller allows it.
        return StorageError("storage.journal_present", "The database requires journal recovery.")
    if base in (SQLITE_BUSY, sqlcipher3.SQLITE_LOCKED, SQLITE_READONLY, sqlcipher3.SQLITE_IOERR,
                sqlcipher3.SQLITE_FULL, SQLITE_CANTOPEN):
        return StorageError("storage.io", "The database could not be accessed.")
    # No code does not prove corruption, authentication failure or an operating-system I/O error.
    return StorageError("internal", "The database operation could not be completed safely.")


@contextmanager
def _database_text(connection: sqlcipher3.Connection):
    """Use strict UTF-8 only for validation/digest reads, restoring the caller's exact factory.

    The default driver factory wraps invalid text in OperationalError containing its contents. bytes.decode
    exposes UnicodeDecodeError without repairs. Error translation belongs to the enclosing ordinary function:
    a generator resumed by contextlib.throw still has the original exception active even after its handler.
    """
    original = connection.text_factory
    connection.text_factory = bytes.decode
    try:
        yield
    finally:
        connection.text_factory = original


def _close_connection(connection: sqlcipher3.Connection, primary: BaseException | None) -> None:
    """Always try closing our connection; never replace a primary error with a private close message."""
    if getattr(connection, "_temporary_closed", False):
        return
    failure = None
    try:
        if getattr(connection, "_temporary_close_attempted", False):
            raise sqlcipher3.OperationalError("Temporary close was not confirmed.")
        connection.close()
    except sqlcipher3.Error:
        owner = getattr(connection, "_temporary_owner", None)
        if owner is not None and not getattr(connection, "_temporary_closed", False):
            owner.blocked = True
        if primary is not None:
            primary.add_note("Closing the database connection also failed.")
        else:
            failure = StorageError("storage.io", "The database connection could not be closed safely.")
    if failure is not None:
        raise failure


@contextmanager
def _closing_connection(connection: sqlcipher3.Connection):
    """Own only this connection's lifetime, preserving the primary error if close also fails."""
    primary = None
    try:
        yield connection
    except BaseException as error:
        primary = error
        raise
    finally:
        _close_connection(connection, primary)


def _connect(path: Path, mode: str, password: str | None, *,
             owner: TemporaryConnections, _session_factory: Callable | None = None) -> sqlcipher3.Connection:
    """Open path with URI mode ro or rw (neither creates a file), apply the key and prove it.
    With password=None no key of any kind is set: the file is read as plain SQLite.

    Autocommit (isolation_level=None): transactions are started explicitly with BEGIN IMMEDIATE.
    """
    owner.require_available()
    failure = None
    try:
        options = {"factory": owner.factory} if _session_factory is None else {
            "factory": _session_factory, "check_same_thread": False,
        }
        connection = sqlcipher3.connect(f"{path.as_uri()}?mode={mode}", uri=True, isolation_level=None, **options)
    except sqlcipher3.Error as error:
        failure = _sqlite_failure(error)
    # Raise outside the driver handler: from None alone would retain its private __context__.
    if failure is not None:
        raise failure
    try:
        if password is not None:
            _apply_key(connection, password)
        # The first read decrypts page 1: SQLCipher verifies its HMAC here, not in PRAGMA key.
        connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()
    except sqlcipher3.Error as error:
        failure = _sqlite_failure(error, authenticating=True, protected=password is not None)
    except BaseException as error:
        _close_connection(connection, error)
        raise
    if failure is not None:
        _close_connection(connection, failure)
        raise failure
    return connection


def _apply_key(connection: sqlcipher3.Connection, password: str) -> None:
    """Give the password to SQLCipher, which derives the key with its built-in KDF.

    PRAGMA key cannot take a bound parameter, so this is the only SQL built from a value: the password becomes a
    string literal with single quotes doubled. `check_password` has already refused NUL, control characters and
    lone surrogates.
    """
    connection.execute("PRAGMA key = '" + password.replace("'", "''") + "'")


def _configure_session(connection: sqlcipher3.Connection) -> None:
    """Settings every connection needs (see docs/DATABASE.md), set and then verified."""
    connection.execute("PRAGMA foreign_keys = ON")  # off by default on this build
    connection.execute("PRAGMA recursive_triggers = OFF")  # the change_count trigger relies on it
    connection.execute("PRAGMA synchronous = FULL")
    journal_mode = connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
    settings = (
        connection.execute("PRAGMA foreign_keys").fetchone()[0],
        connection.execute("PRAGMA recursive_triggers").fetchone()[0],
        connection.execute("PRAGMA synchronous").fetchone()[0],
        journal_mode,
    )
    if settings != (1, 0, 2, "delete"):
        raise StorageError("internal", "The connection settings could not be applied.")


def _validate(connection: sqlcipher3.Connection, *, encrypted: bool, expected_currency: str | None = None,
              full_integrity: bool = False) -> None:
    """Full validation on a read-only connection, the same for both kinds. Raises on the first
    problem. `cipher_integrity_check` (HMAC of every page) runs only on an encrypted file: on a plain file it
    returns nothing, which would prove nothing. `full_integrity` (asked for before irreversible changes) runs the complete
    `integrity_check` instead of the faster `quick_check` of an ordinary opening."""
    failure = None
    try:
        with _database_text(connection):
            application_id = connection.execute("PRAGMA application_id").fetchone()[0]
            user_version = connection.execute("PRAGMA user_version").fetchone()[0]
            if application_id != APPLICATION_ID or user_version != SCHEMA_VERSION:
                raise StorageError("profile.incompatible", "The database is not a Pecunia schema v1 database.")
            if _schema_of(connection) != _expected_schema():
                raise StorageError("profile.incompatible", "The database schema differs from schema v1.")
            if connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise StorageError("profile.incompatible", "The database does not use the rollback journal.")
            integrity_check = "PRAGMA integrity_check" if full_integrity else "PRAGMA quick_check"
            if connection.execute(integrity_check).fetchall() != [("ok",)]:
                raise StorageError("profile.damaged", "The database failed the SQLite integrity check.")
            if encrypted and connection.execute("PRAGMA cipher_integrity_check").fetchall():
                raise StorageError("profile.damaged", "The database failed the SQLCipher integrity check.")
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                raise StorageError("profile.damaged", "The database contains broken references.")
            violation = _find_invariant_violation(connection)
            if violation:
                raise StorageError("profile.damaged", f"The database violates invariant {violation}.")
            if expected_currency is not None:  # meta has exactly one row here (invariant I3)
                (currency_code,) = connection.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()
                if currency_code != expected_currency:
                    raise StorageError("profile.damaged", "The currency in the public file differs from the database.")
    except UnicodeDecodeError:
        failure = StorageError("profile.damaged", "The database contains invalid UTF-8 text.")
    except sqlcipher3.Error as error:
        failure = _sqlite_failure(error)
    if failure is not None:
        raise failure


def _find_invariant_violation(connection: sqlcipher3.Connection) -> str | None:
    """Return the label of the first violated invariant (I1-I4), or None. Never returns row contents."""
    for label, query in INVARIANT_QUERIES.items():
        if connection.execute(query).fetchone() is not None:
            return label
    for table in NAMED_TABLES:  # constant table names, not input
        for name, name_key in connection.execute(f"SELECT name, name_key FROM {table}"):
            if name_key != name_key_for(name):
                return f"I4 {table}"
    return None


def name_key_for(name: str) -> str:
    """Comparison key of a user-visible name: casefold(NFC(name))."""
    return unicodedata.normalize("NFC", name).casefold()


def _schema_of(connection: sqlcipher3.Connection) -> list[tuple]:
    """Every schema object with its exact SQL text, in a stable order."""
    return connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
    ).fetchall()


@cache
def _expected_schema() -> list[tuple]:
    """The schema v1 objects, obtained by running schema.sql on an empty in-memory database."""
    reference = sqlcipher3.connect(":memory:", isolation_level=None)
    try:
        reference.executescript(_schema_sql())
        return _schema_of(reference)
    finally:
        reference.close()


@cache
def _schema_sql() -> str:
    """schema.sql is the single source of the DDL; its explanations are in docs/DATABASE.md."""
    return SCHEMA_FILE.read_text(encoding="utf-8")


# Small helpers


def _rollback_after_error(connection: sqlcipher3.Connection, error: BaseException) -> None:
    """Undo the open transaction after `error`. A connection whose state is unknown is closed, not reused."""
    if not connection.in_transaction:
        return  # nothing open, or SQLite already rolled back by itself
    try:
        connection.execute("ROLLBACK")
    except sqlcipher3.Error:
        # Distinguish close's actual outcome without exposing either secondary driver error.
        try:
            connection.close()
        except sqlcipher3.Error:
            error.add_note("ROLLBACK failed; closing the connection also failed.")
        else:
            error.add_note("ROLLBACK failed; the connection was closed.")


def _read_header(path: Path) -> bytes:
    """The first 18 bytes: the 16-byte SQLite magic text and, for a plain file, its page size."""
    with open(path, "rb") as file:
        return file.read(18)


def _utc_timestamp() -> str:
    """Technical timestamp in the format required by the schema CHECK constraints: YYYY-MM-DDTHH:MM:SSZ."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
