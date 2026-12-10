"""Manual byte-preserving backup of one authenticated profile and read-only inspection of a backup
archive, and two-stage restore into a new profile.

Manual backup: the caller serializes engine operations and owns the connection. This context owns
only its read transaction and its private ZIP, which exists only inside the context.
File signatures (identity checks) serve the cooperative trust model; they do not protect against another program
that replaces a file SQLite already has open.

Inspection: `inspect_backup(lock, archive_path)` checks one `.pecunia` archive without a password, without extracting
anything and without SQLite: ZIP inventory, manifest v1, sizes, CRC, SHA-256, database header and optional avatar.
It returns the public metadata and a free profile name to suggest. It authenticates nothing: see its docstring.
"""

from __future__ import annotations

import base64
import errno
import calendar
import hashlib
import json
import os
import re
import secrets
import stat
import unicodedata
import zipfile
import zlib
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePath

import sqlcipher3

from pecunia import profiles, storage
from pecunia.avatar import AVATAR_MAX_BYTES, check_avatar_png
from pecunia.private_folder import require_private_folder
from pecunia.storage import StorageError

BLOCK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class BackupSettings:
    """Private profile configuration, not a schedule or a list of backup files."""

    auto_enabled: bool
    frequency: str
    copies: int
    folder: str | None
    last_attempt_at: str | None
    last_success_at: str | None
    last_error_code: str | None


def is_auto_backup_due(settings: BackupSettings, *, now: datetime) -> bool:
    """Decide from an explicit instant and the last automatic success, without any I/O.

    No caller can infer snapshot provenance here: malformed supplied fields are data.invalid,
    including an invalid success timestamp while disabled. Unused backup fields are not read.
    The automatic backup rechecks the current settings itself; True reserves or publishes nothing.
    """
    if not isinstance(settings, BackupSettings):
        raise StorageError("data.invalid", "A backup settings snapshot is required.")
    if type(settings.auto_enabled) is not bool or type(settings.frequency) is not str \
            or settings.frequency not in ("daily", "weekly", "monthly"):
        raise StorageError("data.invalid", "The automatic backup calculation settings are invalid.")
    utc_now = None
    if isinstance(now, datetime):
        try:
            if now.tzinfo is not None and now.utcoffset() is not None:
                utc_now = now.astimezone(UTC)
        except (ValueError, OverflowError, TypeError):
            utc_now = None
    if utc_now is None:
        raise StorageError("data.invalid", "now must be an aware datetime representable in UTC.")
    success = settings.last_success_at
    last = None
    if success is not None:
        if type(success) is not str or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", success):
            raise StorageError("data.invalid", "The automatic backup success timestamp is invalid.")
        try:
            # fromisoformat accepts 24:00 on this runtime; the canonical stored form must not normalize it.
            last = datetime(int(success[:4]), int(success[5:7]), int(success[8:10]),
                            int(success[11:13]), int(success[14:16]), int(success[17:19]), tzinfo=UTC)
        except ValueError:
            last = None
        # Outside the parser handler: neither the input nor its private cause is exposed.
        if last is None:
            raise StorageError("data.invalid", "The automatic backup success timestamp is invalid.")
    if not settings.auto_enabled:
        return False
    if last is None or last > utc_now:
        return True
    if settings.frequency == "daily":
        return utc_now - last >= timedelta(days=1)
    if settings.frequency == "weekly":
        return utc_now - last >= timedelta(days=7)
    # Calendar months are counted from the last success, which is the only anchor.
    # A deadline after datetime.max can never be reached by a valid current time, so it is never due.
    if last.year == 9999 and last.month == 12:
        return False
    year = last.year + (1 if last.month == 12 else 0)
    month = 1 if last.month == 12 else last.month + 1
    day = min(last.day, calendar.monthrange(year, month)[1])
    deadline = last.replace(year=year, month=month, day=day)
    return utc_now >= deadline


def _check_backup_choices(auto_enabled, frequency, copies, folder) -> None:
    if type(auto_enabled) is not bool:
        raise StorageError("data.invalid", "auto_enabled must be a boolean.")
    if type(frequency) is not str or frequency not in ("daily", "weekly", "monthly"):
        raise StorageError("data.invalid", "frequency must be daily, weekly or monthly.")
    if type(copies) is not int or not 1 <= copies <= 30:
        raise StorageError("data.invalid", "copies must be an integer from 1 to 30.")
    if folder is None:
        return
    valid = type(folder) is str and 1 <= len(folder) <= 1024 and bool(folder.strip())
    if valid:
        try:
            folder.encode("utf-8", errors="strict")
        except UnicodeError:
            valid = False
    if valid:
        valid = not any(unicodedata.category(c) == "Cc" for c in folder)
    if valid:
        # PurePath is lexical: never resolve, stat, expand or contact the destination.
        path = PurePath(folder)
        valid = path.is_absolute()
        if os.name == "nt":
            native = folder.replace("/", "\\")
            valid = valid and not native.startswith(("\\\\?\\", "\\\\.\\"))
            # Native lexical check rejects devices, wildcards, reserved characters and ambiguous suffixes.
            valid = valid and not os.path.isreserved(folder)
    if not valid:
        raise StorageError("data.invalid", "folder must be an ordinary absolute path or None.")


def _read_backup_settings_row(connection) -> BackupSettings:
    with storage._database_text(connection):
        row = connection.execute(
            "SELECT auto_enabled, frequency, copies, folder, last_attempt_at, last_success_at, last_error_code "
            "FROM backup_settings WHERE singleton=1").fetchone()
    if row is None or type(row[0]) is not int or row[0] not in (0, 1):
        raise StorageError("profile.damaged", "The backup settings row is missing or invalid.")
    invalid = False
    try:
        _check_backup_choices(bool(row[0]), row[1], row[2], row[3])
    except StorageError:
        invalid = True
    for value in row[4:6]:
        if value is not None and (type(value) is not str or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value)):
            invalid = True
    if row[6] is not None and (type(row[6]) is not str or len(row[6]) > 64):
        invalid = True
    if invalid:
        raise StorageError("profile.damaged", "The backup settings row is invalid.")
    return BackupSettings(bool(row[0]), *row[1:])


def read_backup_settings(connection: sqlcipher3.Connection) -> BackupSettings:
    """Read one coherent row without writes or access to its configured destination."""
    return _backup_settings_operation(connection, None)


def save_backup_settings(connection: sqlcipher3.Connection, *, auto_enabled: bool, frequency: str,
                         copies: int, folder: str | None) -> BackupSettings:
    """Commit all four choices atomically, without changing data_revision.

    A textually different destination revokes only the private copy register and resets outcomes.
    Neither old nor new destinations are accessed. The caller owns the validated connection and
    serializes engine operations; this function does not implement sessions or automatic backups.
    """
    _check_backup_choices(auto_enabled, frequency, copies, folder)
    return _backup_settings_operation(connection, (auto_enabled, frequency, copies, folder))


def save_profile_backup_settings(lock: profiles.InstanceLock, profile_id: str, connection: sqlcipher3.Connection,
                                 *, auto_enabled: bool, frequency: str, copies: int,
                                 folder: str | None) -> BackupSettings:
    """Session entry: like save_backup_settings, but first refuse an enabled destination whose
    backup file path cannot exist on this system (backup.destination_too_long).

    The refusal happens before any transaction, so the previous settings stay unchanged. The
    pre-check is lexical; neither the old nor the new destination is accessed.
    """
    _check_backup_choices(auto_enabled, frequency, copies, folder)
    if auto_enabled:
        _require_auto_destination_fits(lock, profile_id, folder)
    return save_backup_settings(connection, auto_enabled=auto_enabled, frequency=frequency,
                                copies=copies, folder=folder)


def _backup_settings_operation(connection, choices) -> BackupSettings:
    # Reading one row is already a consistent snapshot. Only a save opens a write transaction.
    owned_transaction = False
    failure = None
    try:
        if connection.in_transaction:
            raise StorageError("internal", "A transaction is already open on this connection.")
        if choices is not None:
            connection.execute("BEGIN IMMEDIATE")
            owned_transaction = True
        previous = _read_backup_settings_row(connection)
        result = previous
        if choices is not None:
            old_choices = (previous.auto_enabled, previous.frequency, previous.copies, previous.folder)
            if choices != old_choices:
                destination_changed = choices[3] != previous.folder
                if destination_changed:
                    connection.execute("DELETE FROM auto_backup_copies")
                outcomes = (None, None, None) if destination_changed else (
                    previous.last_attempt_at, previous.last_success_at, previous.last_error_code)
                connection.execute(
                    "UPDATE backup_settings SET auto_enabled=?, frequency=?, copies=?, folder=?, "
                    "last_attempt_at=?, last_success_at=?, last_error_code=? WHERE singleton=1",
                    (int(choices[0]), *choices[1:], *outcomes))
                result = _read_backup_settings_row(connection)
            connection.execute("COMMIT")
            owned_transaction = False
        return result
    except StorageError as error:
        failure = error
    except UnicodeError:
        failure = StorageError("profile.damaged", "The backup settings contain invalid text.")
    except sqlcipher3.Error as error:
        failure = storage._sqlite_failure(error)
    # Outside the raw driver's handler: no private context remains reachable from the public error.
    if owned_transaction:
        storage._rollback_after_error(connection, failure)
    raise failure


@dataclass(frozen=True)
class ProfileBackup:
    path: Path
    filename: str
    warnings: tuple[str, ...]


def _folders(lock: profiles.InstanceLock) -> None:
    profiles._require_lock(lock)
    for path in (lock.data_dir, lock.profiles_dir, lock.staging_dir):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise StorageError("storage.io", "A backup folder is not a regular private folder.")
        require_private_folder(path)


def _signature(path: Path) -> tuple:
    if profiles._path_kind(path) != "regular":
        raise StorageError("storage.io", "A backup file is missing or is not regular.")
    signature = profiles._single_name_identity(path)
    if signature is None:
        raise StorageError("storage.io", "A backup file is missing.")
    return signature


def _sidecars(database: Path) -> None:
    for suffix in profiles.SQLITE_SIDECAR_SUFFIXES:
        if profiles._path_kind(Path(str(database) + suffix)) != "missing":
            raise StorageError("storage.journal_present", "SQLite sidecar present; backup refused.")


def _connection(connection: sqlcipher3.Connection, database: Path) -> None:
    entries = connection.execute("PRAGMA database_list").fetchall()
    main = [entry for entry in entries if entry[1] == "main"]
    if len(main) != 1 or not main[0][2] or any(entry[1] not in {"main", "temp"} for entry in entries):
        raise StorageError("internal", "Backup needs only the authenticated main database.")
    if any(entry[1] == "temp" for entry in entries):
        if connection.execute("SELECT 1 FROM temp.sqlite_schema LIMIT 1").fetchone() is not None:
            raise StorageError("internal", "Temporary objects could shadow the authenticated database.")
    actual = Path(main[0][2])
    if actual.resolve() != database.resolve() or not actual.samefile(database):
        raise StorageError("internal", "Backup connection belongs to a different profile.")


def _suggested_name(name: str, instant: datetime) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(char for char in decomposed if not unicodedata.category(char).startswith("M"))
    slug = re.sub("[^a-z0-9]+", "_", plain.lower()).strip("_")[:60].rstrip("_") or "profilo"
    return f"backup_{slug}_{instant.astimezone():%Y%m%d_%H%M%S}.pecunia"


def _copy_database(archive: zipfile.ZipFile, database: Path, expected: tuple, encrypted: bool) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    member = zipfile.ZipInfo(database.name)
    member.compress_type = zipfile.ZIP_STORED if encrypted else zipfile.ZIP_DEFLATED
    with database.open("rb") as source, archive.open(member, "w", force_zip64=True) as target:
        opened = os.fstat(source.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != expected:
            raise StorageError("storage.io", "Backup source changed while opening.")
        while block := source.read(BLOCK_SIZE):
            target.write(block)
            digest.update(block)
            size += len(block)
    if size != expected[2] or size <= 0 or _signature(database) != expected:
        raise StorageError("storage.io", "Backup source changed or was read incompletely.")
    return size, digest.hexdigest()


def _verify_archive(path: Path, manifest: dict, avatar: bytes | None) -> None:
    """Recheck only our own output; this is not an external-archive importer."""
    expected = {manifest["database_file"], "manifest.json"}
    if avatar is not None:
        expected.add("avatar.png")
    with zipfile.ZipFile(path, "r") as archive:
        members = archive.infolist()
        if len(members) != len(expected) or {item.filename for item in members} != expected:
            raise StorageError("backup.verification_failed", "Backup inventory differs.")
        for member in members:
            method = zipfile.ZIP_DEFLATED
            if member.filename == manifest["database_file"] and manifest["protected"]:
                method = zipfile.ZIP_STORED
            if member.is_dir() or member.flag_bits & 1 or member.compress_type != method:
                raise StorageError("backup.verification_failed", "Backup member format differs.")
            if stat.S_IFMT(member.external_attr >> 16) not in {0, stat.S_IFREG}:
                raise StorageError("backup.verification_failed", "Backup member is not a regular file.")
        with archive.open("manifest.json") as source:
            content = source.read(len(json.dumps(manifest, ensure_ascii=False).encode("utf-8")) + 1)
        if content != json.dumps(manifest, ensure_ascii=False).encode("utf-8"):
            raise StorageError("backup.verification_failed", "Backup manifest differs.")
        digest = hashlib.sha256()
        size = 0
        with archive.open(manifest["database_file"]) as source:
            while block := source.read(BLOCK_SIZE):
                digest.update(block)
                size += len(block)
        if size != manifest["database_size"] or digest.hexdigest() != manifest["database_sha256"]:
            raise StorageError("backup.verification_failed", "Backup database digest differs.")
        if avatar is not None:
            with archive.open("avatar.png") as source:
                if source.read(len(avatar) + 1) != avatar:
                    raise StorageError("backup.verification_failed", "Backup avatar differs.")


@contextmanager
def create_profile_backup(lock: profiles.InstanceLock, profile_id: str, connection: sqlcipher3.Connection):
    """Yield a verified ZIP; remove only this context's file on exit, keeping the caller's connection."""
    path = None
    owned = None
    transaction = False
    delivered = False
    primary = None
    try:
        _folders(lock)
        profiles._require_profile_id(profile_id)
        database, public = profiles._profile_paths(lock, profile_id)
        public_signature = _signature(public) if profiles._path_kind(public) == "regular" else None
        metadata = profiles._read_metadata_strict(public, profile_id)
        _sidecars(database)  # Before any SQL that could initiate recovery.
        kind = profiles._path_kind(database)
        if kind == "missing":
            raise StorageError("profile.unavailable", "The profile database does not exist.")
        if kind != "regular":
            raise StorageError("profile.damaged", "The profile database is not a regular file.")
        original = _signature(database)
        if _signature(public) != public_signature:
            raise StorageError("storage.io", "Public profile changed while being read.")
        if connection.in_transaction:
            raise StorageError("internal", "Backup cannot use the caller's transaction.")
        _connection(connection, database)
        protection = storage.read_protection(database)
        if protection is None:
            raise StorageError("profile.damaged", "Backup source has an invalid header.")
        connection.execute("BEGIN")
        transaction = True
        # Read the catalog to acquire SHARED without assuming that the schema is already valid.
        # Missing/incompatible application tables are classified by the full validator below.
        connection.execute("SELECT name FROM main.sqlite_schema LIMIT 1").fetchone()
        storage._validate(connection, encrypted=protection, expected_currency=metadata["currency_code"],
                          full_integrity=True)
        avatar_path = profiles._avatar_path(lock, profile_id)
        avatar = None
        avatar_signature = None
        warnings = ()
        if metadata["avatar"]:
            try:
                info = avatar_path.lstat()
            except OSError:
                info = None  # Optional image only; public metadata and database errors stay fatal.
            if info is not None and profiles._is_plain_regular_file(info) and info.st_nlink == 1:
                avatar_signature = _signature(avatar_path)
                avatar = profiles._usable_avatar(avatar_path)
                if _signature(avatar_path) != avatar_signature:
                    raise StorageError("storage.io", "Avatar changed while being read.")
            if avatar is None:
                warnings = ("backup.avatar_omitted",)
                avatar_signature = None
        instant = datetime.now(UTC)

        def unchanged():
            _folders(lock)
            _sidecars(database)
            _connection(connection, database)
            if _signature(database) != original or _signature(public) != public_signature:
                raise StorageError("storage.io", "Backup profile changed during the snapshot.")
            if avatar_signature is not None and _signature(avatar_path) != avatar_signature:
                raise StorageError("storage.io", "Backup avatar changed during the snapshot.")

        unchanged()
        path = lock.staging_dir / f"pecunia-backup-{secrets.token_hex(16)}.pecunia"
        with path.open("xb") as output:
            opened = os.fstat(output.fileno())
            owned = opened.st_dev, opened.st_ino
            if _signature(path)[:2] != owned:
                raise StorageError("storage.io", "Reserved backup name was replaced.")
            with zipfile.ZipFile(output, "w", allowZip64=True, compression=zipfile.ZIP_DEFLATED) as archive:
                size, digest = _copy_database(archive, database, original, protection)
                manifest = dict(format="pecunia-backup", format_version=1, name=metadata["name"],
                                currency_code=metadata["currency_code"], protected=protection,
                                created_at=instant.strftime("%Y-%m-%dT%H:%M:%SZ"), database_file=database.name,
                                database_size=size, database_sha256=digest, avatar=avatar is not None)
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
                if avatar is not None:
                    archive.writestr("avatar.png", avatar)
            output.flush()
        signature = _signature(path)
        storage._fsync_file(path)
        if _signature(path) != signature:
            raise StorageError("storage.io", "Backup changed during flush.")
        _verify_archive(path, manifest, avatar)
        if _signature(path) != signature:
            raise StorageError("storage.io", "Backup changed during verification.")
        unchanged()
        connection.rollback()
        transaction = False
        delivered = True
        yield ProfileBackup(path, _suggested_name(metadata["name"], instant), warnings)
    except (OSError, sqlcipher3.Error, zipfile.BadZipFile, zlib.error) as error:
        if delivered:
            primary = error
            raise
        primary = StorageError("storage.io", "Backup could not be completed.")
    except BaseException as error:
        primary = error
        if not delivered and isinstance(error, StorageError):
            primary = StorageError(error.code, str(error))
            if getattr(error, "__notes__", ()):
                primary.add_note("Backup cleanup also failed; a private residue may remain.")
    finally:
        cleanup_error = None
        if transaction:
            try:
                connection.rollback()
            except sqlcipher3.Error as error:
                cleanup_error = error
        if owned is not None:
            try:
                _folders(lock)
                if _signature(path)[:2] != owned:
                    raise StorageError("storage.io", "Backup temporary identity changed; file retained.")
                path.unlink()
            except (OSError, StorageError) as error:
                cleanup_error = error
        if cleanup_error is not None:
            if primary is not None:
                primary.add_note("Backup cleanup failed; a private residue may remain.")
            else:
                raise StorageError("storage.io", "Backup was verified, but its temporary could not be removed.") from None
    if primary is not None:
        raise primary


# Read-only inspection of one backup archive, the first step of a restore

INVALID_ARCHIVE = "backup.invalid_archive"  # error code for an archive that is not a valid backup v1
MANIFEST_NAME = "manifest.json"
AVATAR_NAME = "avatar.png"
MANIFEST_MAX_BYTES = 16 * 1024  # limit of the uncompressed manifest; a backup writes a few hundred bytes
DATABASE_MEMBER = re.compile(r"[0-9a-f]{32}\.db")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
MANIFEST_KEYS = frozenset({"format", "format_version", "name", "currency_code", "protected", "created_at",
                           "database_file", "database_size", "database_sha256", "avatar"})
# General-purpose flag bits that `zipfile` handles natively and that carry no content: deflate options (1, 2), data
# descriptor (3), UTF-8 names (11). Encryption (0, 6), patched data (5), masked headers (13) and the others refused.
ALLOWED_FLAG_BITS = 0x0002 | 0x0004 | 0x0008 | 0x0800
DOS_DIRECTORY_OR_VOLUME = 0x10 | 0x08  # low byte of external_attr written by DOS/Windows tools


@dataclass(frozen=True)
class BackupInspection:
    """Public metadata of a checked archive. Nothing here is authenticated: `protected` only says that the
    manifest and the database header agree; the password is checked only by a restore."""

    name: str
    currency_code: str
    protected: bool
    created_at: str
    database_file: str
    database_size: int
    database_sha256: str
    has_avatar: bool
    suggested_name: str


def inspect_backup(lock: profiles.InstanceLock, archive_path: str | os.PathLike) -> BackupInspection:
    """Check the `.pecunia` archive at `archive_path` and return its public metadata. Reads only.

    No password, no profile, no SQLite, no extraction: the archive is opened once in "rb" mode and every member is
    read as a stream from that handle. Order of the checks (an error stops everything, no partial result):
    1. held lock and private data folders; the archive is a regular file (no link, no reparse point), and the handle
       opened is that same file (device, file number, size, modification time);
    2. inventory before any content: exactly `<id>.db` and `manifest.json`, plus `avatar.png` if any; no duplicate,
       other or altered name, only regular files, no encryption, only STORED/DEFLATED;
    3. manifest (at most 16 KiB): the ten keys written by a backup, each with its exact type and rule;
    4. database member read once in blocks of at most 1 MiB: byte count, SHA-256 and CRC equal to the declared
       values, first 18 bytes classified by `storage._database_kind` and equal to `protected`;
    5. avatar, if declared: at most 2 MiB, CRC, `check_avatar_png`; declared and present must agree;
    6. free profile name to suggest (`profiles` name rules), then lock, folders and archive checked once more.

    Errors: `backup.invalid_archive` (not a valid backup v1), `storage.io` (file missing, not regular, unreadable or
    changed while being read), `internal`/`storage.io` from the lock and folder checks. Messages never repeat
    names, values or paths taken from the archive.

    Limits: CRC and SHA-256 detect accidents, not forgery (the manifest is not signed); the header check does not
    prove that the database opens, nor that it is a Pecunia profile; streaming does not make a hostile archive cheap
    (central directory, decompression work). The suggested name reserves nothing: a restore must check the
    name chosen by the user again before publishing.
    """
    failure = None
    try:
        _folders(lock)
        if not isinstance(archive_path, (str, os.PathLike)):
            raise StorageError("internal", "The backup archive must be given as a local path.")
        path = Path(archive_path)
        admitted = _archive_signature(path)
        try:
            handle = path.open("rb")
        except OSError as error:
            raise StorageError("storage.io", "The backup archive cannot be opened.") from error
        try:
            if _opened_signature(handle) != admitted:
                raise StorageError("storage.io", "The backup archive changed while it was being opened.")
            manifest, _ = _check_archive(handle)
            if _opened_signature(handle) != admitted:
                raise StorageError("storage.io", "The backup archive changed while it was being read.")
        except BaseException as error:
            try:
                handle.close()
            except OSError:
                error.add_note("Closing the backup archive also failed.")
            raise
        try:
            handle.close()
        except OSError as error:
            raise StorageError("storage.io", "The backup archive could not be closed after reading.") from error

        taken = {profiles.name_key(entry.name) for entry in profiles.list_profiles(lock) if entry.name is not None}
        suggested_name = _free_profile_name(manifest["name"], taken)
        _folders(lock)
        if _archive_signature(path) != admitted:
            raise StorageError("storage.io", "The backup archive changed while it was being inspected.")
        return BackupInspection(manifest["name"], manifest["currency_code"], manifest["protected"], manifest["created_at"],
                                manifest["database_file"], manifest["database_size"], manifest["database_sha256"],
                                manifest["avatar"], suggested_name)
    except StorageError as error:
        # Archive/OS parsers may retain private input in their context, even with "from None".
        # Publish only our stable code/message, after the handler has ended.
        failure = StorageError(error.code, str(error))
        if getattr(error, "__notes__", ()):
            failure.add_note("Closing the backup archive also failed.")
    if failure is not None:
        raise failure


def _invalid(reason: str) -> StorageError:
    return StorageError(INVALID_ARCHIVE, f"The backup archive is not valid: {reason}.")


def _archive_signature(path: Path) -> tuple:
    """(device, file number, size, modification time) of the archive, seen with `lstat`: it must be a regular
    file that is not a link or a reparse point. A hard link is a regular file and is accepted: it proves nothing
    either way. The user's own folder needs no private access list (only Pecunia's folders do)."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise StorageError("storage.io", "The backup archive does not exist.") from None
    except OSError as error:
        raise StorageError("storage.io", "The backup archive cannot be inspected.") from error
    if not profiles._is_plain_regular_file(info):
        raise StorageError("storage.io", "The backup archive is not a regular file.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _opened_signature(handle) -> tuple:
    """The same four values for the file really opened (`fstat` on the handle)."""
    try:
        info = os.fstat(handle.fileno())
    except OSError as error:
        raise StorageError("storage.io", "The backup archive cannot be inspected.") from error
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@contextmanager
def _reading_zip():
    """Map the errors that `zipfile` and `zlib` raise for a malformed archive to `backup.invalid_archive`.

    Only around `zipfile` calls (opening the archive or a member, reading a member), not around this module's own
    checks, so a programming error is not hidden. A negative seek computed from a damaged directory arrives as
    OSError EINVAL on a real file: that is structure, not I/O. Every other OSError is a real I/O error, also when
    `zipfile` wraps it: while reading the end of the archive it turns any OSError into BadZipFile("File is not a
    zip file"), keeping the OSError as `__context__`; that is reported as I/O, not as a damaged archive."""
    try:
        yield
    except (zipfile.BadZipFile, zlib.error, EOFError, ValueError, NotImplementedError) as error:
        hidden = error.__context__
        if isinstance(error, zipfile.BadZipFile) and isinstance(hidden, OSError) and hidden.errno != errno.EINVAL:
            raise StorageError("storage.io", "The backup archive could not be read.") from error
        raise _invalid("its ZIP structure or a member's data is damaged") from error
    except OSError as error:
        if error.errno == errno.EINVAL:
            raise _invalid("its ZIP directory points outside the file") from error
        raise StorageError("storage.io", "The backup archive could not be read.") from error


def _check_archive(handle, *, database_sink=None) -> tuple[dict, bytes | None]:
    """Validate from one handle; return (manifest, validated avatar bytes or None).

    The optional `database_sink` (used by a restore) is created only after the inventory and the manifest are
    valid. Without it, as in an inspection, no file is ever written or extracted.
    """
    with _reading_zip():
        archive = zipfile.ZipFile(handle, "r")  # zipfile supports ZIP64 itself; the handle stays the caller's (not closed here)
    with archive:
        database, manifest_member, avatar = _check_members(archive.infolist())
        manifest = _parse_manifest(_read_small_member(archive, manifest_member, MANIFEST_MAX_BYTES))
        _check_manifest(manifest, database, avatar)
        # An inspection has no sink and stays read-only. A restore supplies a private file, created exclusively,
        # only once the checks above have passed.
        sink_context = nullcontext(None) if database_sink is None else database_sink(manifest)
        with sink_context as target:
            _check_database(archive, database, manifest, target=target)
        image = None
        if avatar is not None:
            image = _read_small_member(archive, avatar, AVATAR_MAX_BYTES)
            try:
                check_avatar_png(image)
            except StorageError as error:
                if error.code != "profile.avatar_invalid":
                    raise
                raise _invalid("the avatar is not an accepted PNG") from error
    return manifest, image


def _check_members(members: list[zipfile.ZipInfo]) -> tuple[zipfile.ZipInfo, zipfile.ZipInfo, zipfile.ZipInfo | None]:
    """The inventory, from the central directory only (no content read): (database, manifest, avatar or None)."""
    names = [member.filename for member in members]
    if len(names) != len(set(names)):
        raise _invalid("a member name appears more than once")
    for member in members:
        # `zipfile` cuts a name at NUL and turns "\" into "/" on Windows: the original must be the same name.
        if member.orig_filename != member.filename:
            raise _invalid("a member name is altered")
        if member.filename not in (MANIFEST_NAME, AVATAR_NAME) and not DATABASE_MEMBER.fullmatch(member.filename):
            raise _invalid("it contains an unexpected member")
        if member.flag_bits & ~ALLOWED_FLAG_BITS:
            raise _invalid("a member is encrypted or uses unsupported ZIP features")
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _invalid("a member uses an unsupported compression method")
        unix_type = stat.S_IFMT(member.external_attr >> 16)  # 0: no type recorded (normal Windows/Python ZIP)
        if member.external_attr & DOS_DIRECTORY_OR_VOLUME or unix_type not in (0, stat.S_IFREG):
            raise _invalid("a member is not a regular file")
    databases = [member for member in members if DATABASE_MEMBER.fullmatch(member.filename)]
    manifests = [member for member in members if member.filename == MANIFEST_NAME]
    avatars = [member for member in members if member.filename == AVATAR_NAME]
    if len(databases) != 1 or len(manifests) != 1:
        raise _invalid("it must contain exactly one database and one manifest")
    return databases[0], manifests[0], avatars[0] if avatars else None


def _read_small_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, limit: int) -> bytes:
    """A small member read to its end (so `zipfile` checks its CRC), refused above `limit` both by the declared
    size and by the bytes really obtained."""
    if not 0 < member.file_size <= limit:
        raise _invalid("a small member is empty or larger than allowed")
    parts, total = [], 0
    with _reading_zip(), archive.open(member, "r") as source:
        while block := source.read(limit + 1 - total):
            parts.append(block)
            total += len(block)
            if total > limit:
                raise _invalid("a small member is larger than allowed")
    if total != member.file_size:
        raise _invalid("a member's size differs from the directory")
    return b"".join(parts)


def _parse_manifest(content: bytes) -> object:
    """Strict UTF-8 JSON: duplicate keys, NaN/Infinity, invalid numbers and deep nesting are refused."""
    def no_duplicates(pairs: list) -> dict:
        keys = [key for key, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate key")
        return dict(pairs)

    def no_constants(constant: str) -> None:
        raise ValueError("non-standard constant")

    try:
        return json.loads(content.decode("utf-8"), object_pairs_hook=no_duplicates, parse_constant=no_constants)
    except (ValueError, RecursionError) as error:  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise _invalid("the manifest is not valid JSON") from error


def _check_manifest(manifest: object, database: zipfile.ZipInfo, avatar: zipfile.ZipInfo | None) -> None:
    """The ten keys of the backup manifest v1, each type checked before its value."""
    if type(manifest) is not dict or set(manifest) != MANIFEST_KEYS:
        raise _invalid("the manifest does not have the ten keys of version 1")
    if manifest["format"] != "pecunia-backup" or type(manifest["format_version"]) is not int \
            or manifest["format_version"] != 1:
        raise _invalid("the manifest is not a Pecunia backup of version 1")
    name = manifest["name"]
    if type(name) is not str or not _is_text(name):
        raise _invalid("the profile name in the manifest is not text")
    try:
        canonical = profiles.normalize_profile_name(name)
    except StorageError:
        canonical = None
    if canonical != name:
        raise _invalid("the profile name in the manifest is not a valid name")
    if type(manifest["currency_code"]) is not str or manifest["currency_code"] not in storage.CURRENCIES:
        raise _invalid("the currency in the manifest is not supported")
    if type(manifest["protected"]) is not bool or type(manifest["avatar"]) is not bool:
        raise _invalid("a flag in the manifest is not true or false")
    if not _is_utc_timestamp(manifest["created_at"]):
        raise _invalid("the creation time in the manifest is not a valid UTC time")
    if type(manifest["database_file"]) is not str or manifest["database_file"] != database.filename:
        raise _invalid("the manifest names another database member")
    size = manifest["database_size"]
    if type(size) is not int or size <= 0 or size != database.file_size:
        raise _invalid("the database size in the manifest differs from the archive")
    if type(manifest["database_sha256"]) is not str or not SHA256_HEX.fullmatch(manifest["database_sha256"]):
        raise _invalid("the database digest in the manifest is malformed")
    if manifest["avatar"] != (avatar is not None):
        raise _invalid("the avatar flag in the manifest does not match the archive")
    # The format rule: an encrypted database is STORED (it does not compress), a plain one DEFLATED. The
    # protection itself comes from the manifest and the header, never from the method.
    expected_method = zipfile.ZIP_STORED if manifest["protected"] else zipfile.ZIP_DEFLATED
    if database.compress_type != expected_method:
        raise _invalid("the database compression does not match its protection")


def _is_text(value: str) -> bool:
    """False for a string with lone surrogates (possible through JSON \\u escapes): not valid UTF-8 text."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_utc_timestamp(value: object) -> bool:
    """`YYYY-MM-DDTHH:MM:SSZ` as written by a backup, and a real calendar date and time (a future time is
    allowed).

    ASCII only: `strptime` can accept other Unicode digits (full-width "２"); keep the explicit guard."""
    if type(value) is not str or not value.isascii() or profiles.TIMESTAMP.fullmatch(value) is None:
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def _check_database(archive: zipfile.ZipFile, database: zipfile.ZipInfo, manifest: dict, *, target=None) -> None:
    """Read the database member once, in blocks of at most BLOCK_SIZE: count, SHA-256, first 18 bytes. Reading to
    EOF makes `zipfile` check the CRC. Nothing is kept but the digest and the header; nothing is written."""
    digest = hashlib.sha256()
    size = 0
    header = b""
    with _reading_zip(), archive.open(database, "r") as source:
        while block := source.read(BLOCK_SIZE):  # a short read is not EOF: only b"" ends the loop
            if target is not None and target.write(block) != len(block):
                raise StorageError("storage.io", "The private restore copy was written incompletely.")
            size += len(block)
            if size > database.file_size:
                raise _invalid("the database member is longer than declared")
            digest.update(block)
            if len(header) < 18:
                header += block[:18 - len(header)]
    if size != database.file_size or size != manifest["database_size"]:
        raise _invalid("the database member is shorter than declared")
    if digest.hexdigest() != manifest["database_sha256"]:
        raise _invalid("the database digest differs from the manifest")
    kind = storage._database_kind(size, header)  # the REKEY classifier: plain header and page size, or 4096 pages
    if kind is None or (kind == "encrypted") != manifest["protected"]:
        raise _invalid("the database header does not match the declared protection")


def _free_profile_name(name: str, taken: set[str]) -> str:
    """`name` if no profile uses it (compared as casefold(NFC)), else the first free "name (2)", "name (3)"...

    The name is shortened, if needed, so that name and suffix fit in 80 characters (trailing spaces of the shortened
    part removed); a suffix already in `name` is kept as text. `taken` is finite and every number gives a different
    key, so the loop ends. Nothing is reserved: the name may be taken by the time the user confirms it."""
    if profiles.name_key(name) not in taken:
        return name
    number = 2
    while True:
        suffix = f" ({number})"
        base = name[:profiles.NAME_MAX_LENGTH - len(suffix)].rstrip()
        candidate = profiles.normalize_profile_name(base + suffix)
        if profiles.name_key(candidate) not in taken:
            return candidate
        number += 1


# A restore never changes its source copy (S, extracted from the archive); it changes only the new database (N).
# The file identities recorded here are local to one call, not a persistent recovery protocol. A published
# database is never a cleanup candidate.
RESTORE_UNVERIFIED = "profile.restore_unverified"
RESTORE_DEFAULTS = (1, 0, "weekly", 3, None, None, None, None)


def _restore_name(lock, name, *, exclude_id=None):
    name = profiles.normalize_profile_name(name)
    if profiles.name_key(name) in {profiles.name_key(p.name) for p in profiles.list_profiles(lock)
                                  if p.name is not None and p.id != exclude_id}:
        raise StorageError("profile.name_conflict", "A profile with this name already exists.")
    return name


@contextmanager
def _restore_writer(lock, path, owned):
    _folders(lock)
    file = path.open("xb")
    owned[path] = _opened_signature(file)[:2]
    primary = None
    try:
        yield file
        file.flush()
    except BaseException as error:
        primary = error
        raise
    finally:
        try:
            file.close()
        except OSError:
            if primary is not None:
                primary.add_note("Closing a private restore file also failed.")
            else:
                raise
    signature = _signature(path)
    _folders(lock)
    if signature[:2] != owned[path]:
        raise StorageError("storage.io", "The private restore file was replaced before synchronization.")
    storage._fsync_file(path)
    if _signature(path) != signature:
        raise StorageError("storage.io", "A private restore file changed during synchronization.")


def _restore_file_matches(path, size, expected_hash, *, identity=None):
    _sidecars(path)
    before = _signature(path)
    if identity is not None and before[:2] != identity:
        raise StorageError("storage.io", "The private restore source was replaced.")
    digest = hashlib.sha256()
    count = 0
    with path.open("rb") as file:
        if _opened_signature(file) != before:
            raise StorageError("storage.io", "A private restore file changed while opening.")
        while block := file.read(BLOCK_SIZE):
            digest.update(block)
            count += len(block)
    if _signature(path) != before or count != size or digest.hexdigest() != expected_hash:
        raise StorageError("backup.verification", "The private restore copy differs from its verified source.")
    _sidecars(path)
    return before


@contextmanager
def _restore_archive(lock, path, sink):
    _folders(lock)
    admitted = _archive_signature(path)
    handle = path.open("rb")
    primary = None
    try:
        if _opened_signature(handle) != admitted:
            raise StorageError("storage.io", "The restore archive changed while opening.")
        manifest, avatar = _check_archive(handle, database_sink=sink)
        if _opened_signature(handle) != admitted or _archive_signature(path) != admitted:
            raise StorageError("storage.io", "The restore archive changed while reading.")
        yield manifest, avatar, admitted
        _folders(lock)
        if _opened_signature(handle) != admitted or _archive_signature(path) != admitted:
            raise StorageError("storage.io", "The restore archive changed during restoration.")
    except BaseException as error:
        primary = error
        raise
    finally:
        try:
            handle.close()
        except OSError:
            if primary is not None:
                primary.add_note("Closing the restore archive also failed.")
            else:
                raise


@contextmanager
def _restore_connection(path, password, mode, *, owner, identity=None):
    admitted = _signature(path)
    if identity is not None and admitted[:2] != identity:
        raise StorageError("storage.io", "The restore database was replaced before opening.")
    storage._inspect_file(path, password)
    connection = storage._connect(path, mode, password, owner=owner)
    primary = None
    try:
        # Opening authenticates with a read only. Recheck before any configuration or write on that handle.
        if _signature(path) != admitted:
            raise StorageError("storage.io", "The restore database changed while opening.")
        connection.execute("PRAGMA temp_store=MEMORY")
        if connection.execute("PRAGMA temp_store").fetchone() != (2,):
            raise StorageError("internal", "The restore connection cannot use private memory for temporary data.")
        if mode == "rw":
            storage._configure_session(connection)
        yield connection
    except BaseException as error:
        primary = error
    finally:
        cleanup = None
        try:
            if connection.in_transaction:
                connection.rollback()
        except sqlcipher3.Error as error:
            cleanup = error
        try:
            connection.close()
        except sqlcipher3.Error as error:
            cleanup = error
            if not getattr(connection, "_temporary_closed", False):
                owner.blocked = True
        if cleanup is not None:
            if primary is not None:
                primary.add_note("Closing or rolling back a restore connection also failed; its state is uncertain.")
            else:
                raise StorageError("storage.io", "The restore connection could not be closed safely.") from None
    if primary is not None:
        # Rethrow the same body error. The ordinary restore function translates it after leaving its handler;
        # creating a new error here would keep the private context active during contextlib.throw.
        raise primary


def _restore_digest(path, password, currency, *, owner, defaults=False, identity=None):
    with _restore_connection(path, password, "ro", identity=identity, owner=owner) as connection:
        connection.execute("BEGIN")
        storage._validate(connection, encrypted=password is not None, expected_currency=currency, full_integrity=True)
        digest = storage._content_digest(connection, "main", for_restore=True)
        if defaults:
            if (connection.execute("SELECT * FROM backup_settings").fetchall() != [RESTORE_DEFAULTS]
                    or connection.execute("SELECT 1 FROM auto_backup_copies LIMIT 1").fetchone() is not None):
                raise StorageError("backup.verification", "The restored automatic backup state is not reset.")
        connection.rollback()
        return digest


def _restore_reset(path, password, *, owner, identity=None):
    with _restore_connection(path, password, "rw", identity=identity, owner=owner) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("UPDATE backup_settings SET auto_enabled=0, frequency='weekly', copies=3, folder=NULL, "
                           "last_attempt_at=NULL, last_success_at=NULL, last_error_code=NULL WHERE singleton=1")
        connection.execute("DELETE FROM auto_backup_copies")
        connection.execute("COMMIT")


def _restore_public_file(lock, path, content, owned):
    # The same temporary-name-then-rename rule as for profile metadata, recording the file identity that the
    # cleanup after an uncertain outcome needs.
    temporary = path.with_name(path.name + ".tmp-" + secrets.token_hex(16))
    with _restore_writer(lock, temporary, owned) as file:
        if file.write(content) != len(content):
            raise StorageError("storage.io", "The new public profile file was written incompletely.")
    expected_hash = hashlib.sha256(content).hexdigest()
    _restore_file_matches(temporary, len(content), expected_hash, identity=owned[temporary])
    _folders(lock)
    if os.path.lexists(path):
        raise StorageError("storage.io", "A new public profile destination is already occupied.")
    identity = owned[temporary]
    try:
        os.replace(temporary, path)
    finally:
        if profiles._path_kind(path) == "regular" and _signature(path)[:2] == identity:
            owned[path] = identity
    if _signature(path)[:2] != identity:
        raise StorageError("storage.io", "The new public profile file changed during publication.")
    return _restore_file_matches(path, len(content), expected_hash, identity=identity)


def _restore_cleanup(lock, owned, preserve):
    _folders(lock)
    for path, identity in reversed(list(owned.items())):
        if path in preserve or not os.path.lexists(path):
            continue
        if _signature(path)[:2] != identity:
            raise StorageError("storage.io", "A restore temporary was replaced; the uncertain file was retained.")
        if path.parent == lock.staging_dir:
            # A failed or uncertain close, or another program, may leave a journal. Its name does not prove that this
            # call created it, so the pair is kept for the residue cleanup at the next start.
            for suffix in ("-wal", "-shm"):
                if os.path.lexists(Path(str(path) + suffix)):
                    raise StorageError("storage.io", "Unexpected restore sidecars were retained.")
            journal = Path(str(path) + "-journal")
            if os.path.lexists(journal):
                raise StorageError("storage.io", "An uncertain restore journal and its staging database were retained.")
        path.unlink()


def restore_profile(lock: profiles.InstanceLock, archive_path: str | os.PathLike, *,
                    name: str, password: str | None) -> profiles.ProfileEntry:
    """Restore one backup as a new profile, without opening a session.

    S is extracted, hashed and authenticated read-only. Only after that proof is N
    copied and modified in one SQLite transaction, without a revision increment.
    Full validation, preserved-data digest and independent defaults checks precede
    PNG/JSON/DB publication. A post-replace error never rolls back the new profile.
    The caller serializes engine operations and continues to own its archive.
    """
    _folders(lock)
    name = _restore_name(lock, name)
    password = storage.check_password_choice(password)
    if not isinstance(archive_path, (str, os.PathLike)):
        raise StorageError("internal", "The restore archive must be a local path.")
    try:
        archive_path = Path(archive_path)
    except (TypeError, ValueError):
        raise StorageError("internal", "The restore archive must be a valid local path.") from None
    if "\0" in str(archive_path) or not _is_text(str(archive_path)):
        raise StorageError("storage.io", "The restore archive path is not valid text.")
    owned = {}
    preserve = set()
    primary = None
    publication_attempted = False
    completed = False
    source = lock.staging_dir / ("pecunia-restore-src-" + secrets.token_hex(16) + ".db")
    new = lock.staging_dir / ("pecunia-restore-new-" + secrets.token_hex(16) + ".db")

    def sink(manifest):
        if manifest["protected"] != (password is not None):
            # The same error as a wrong protection choice when opening; backup.password is only for a wrong password.
            raise StorageError("profile.credentials", "The supplied password choice does not match the backup protection.")
        _sidecars(source)
        return _restore_writer(lock, source, owned)

    try:
        with _restore_archive(lock, archive_path, sink) as (manifest, avatar, archive_identity):
            size, expected_hash = manifest["database_size"], manifest["database_sha256"]
            _sidecars(source)
            _restore_file_matches(source, size, expected_hash, identity=owned[source])
            try:
                original_digest = _restore_digest(source, password, manifest["currency_code"], identity=owned[source], owner=lock.temporary_connections)
            except StorageError as error:
                if error.code == "profile.credentials":
                    raise StorageError("backup.password", "Wrong backup password, or the encrypted backup is damaged.") from None
                raise
            source_signature = _restore_file_matches(source, size, expected_hash, identity=owned[source])
            _sidecars(new)
            _folders(lock)
            with source.open("rb") as reader:
                # Bind the actual binary handle before creating N, not just its previously checked pathname.
                if _opened_signature(reader) != source_signature:
                    raise StorageError("storage.io", "The immutable restore source changed while opening for copying.")
                with _restore_writer(lock, new, owned) as writer:
                    while block := reader.read(BLOCK_SIZE):
                        if writer.write(block) != len(block):
                            raise StorageError("storage.io", "The new restore copy was written incompletely.")
            _restore_file_matches(new, size, expected_hash, identity=owned[new])
            _restore_file_matches(source, size, expected_hash, identity=owned[source])
            _folders(lock)
            _restore_reset(new, password, identity=owned[new], owner=lock.temporary_connections)
            if _restore_digest(new, password, manifest["currency_code"], defaults=True, identity=owned[new], owner=lock.temporary_connections) != original_digest:
                raise StorageError("backup.verification", "The preserved profile data changed while resetting backup state.")
            _sidecars(new)
            ready = _signature(new)
            if ready[:2] != owned[new]:
                raise StorageError("storage.io", "The adapted restore copy was replaced.")
            storage._fsync_file(new)
            if _signature(new) != ready:
                raise StorageError("storage.io", "The validated restore copy changed during synchronization.")
            _restore_file_matches(source, size, expected_hash, identity=owned[source])
            _folders(lock)
            _restore_name(lock, name)
            identifier = profiles.new_profile_id()
            if identifier + ".db" == manifest["database_file"]:
                raise StorageError("storage.io", "The new restore identifier is not distinct.")
            database, public = profiles._profile_paths(lock, identifier)
            image = profiles._avatar_path(lock, identifier)
            finals = {database, public, image}
            if any(os.path.lexists(p) for p in profiles._all_profile_files(database, public)):
                raise StorageError("storage.io", "The new restore identifier is already occupied.")
            entry = profiles.ProfileEntry(identifier, "available", name, manifest["currency_code"],
                                          profiles._utc_timestamp(), protected=password is not None,
                                          has_avatar=avatar is not None)
            public_signatures = {}
            if avatar is not None:
                public_signatures[image] = _restore_public_file(lock, image, avatar, owned)
            text = profiles._public_json_text(dict(format=profiles.PROFILE_JSON_FORMAT, format_version=1,
                id=identifier, name=name, currency_code=entry.currency_code, created_at=entry.created_at,
                avatar=entry.has_avatar)).encode("utf-8")
            public_signatures[public] = _restore_public_file(lock, public, text, owned)
            _folders(lock)
            _restore_name(lock, name, exclude_id=identifier)
            for p, signature in public_signatures.items():
                if _signature(p) != signature or signature[:2] != owned[p]:
                    raise StorageError("storage.io", "New restore metadata changed before publication.")
            if _signature(new) != ready or _archive_signature(archive_path) != archive_identity:
                raise StorageError("storage.io", "Restore inputs changed before publication.")
            _sidecars(new)
            _restore_file_matches(source, size, expected_hash, identity=owned[source])
            # From this point a raised exception alone cannot prove that replace did not happen.
            preserve = finals
            publication_attempted = True
            profiles._publish_database(new, database)
            if _signature(database) != ready:
                raise StorageError("storage.io", "The published restore database has an unexpected identity.")
            if _restore_digest(database, password, entry.currency_code, defaults=True, identity=owned[new], owner=lock.temporary_connections) != original_digest:
                raise StorageError("backup.verification", "The published restore profile differs from the validated copy.")
            for p, signature in public_signatures.items():
                if _signature(p) != signature:
                    raise StorageError("storage.io", "Published restore metadata changed.")
        completed = True

    except BaseException as error:
        primary = error
        if isinstance(error, StorageError):
            primary = StorageError(error.code, str(error))
            if getattr(error, "__notes__", ()):
                primary.add_note("Additional private cleanup failed; uncertain files were retained.")
        if publication_attempted:
            # A definite unperformed rename is safe to clean; any other outcome retains final files.
            try:
                not_published = (os.path.lexists(new) and _signature(new)[:2] == owned[new]
                                 and (not os.path.lexists(database)
                                      or _signature(database)[:2] != owned[new]))
            except (OSError, StorageError):
                not_published = False  # Cannot establish the outcome: retain final files and report uncertainty.
            if not_published:
                preserve = set()
            else:
                primary = StorageError(RESTORE_UNVERIFIED, "Restore publication occurred or is uncertain; refresh the profile list before retrying.")
        if not publication_attempted or not_published:
            if isinstance(error, (OSError, sqlcipher3.Error)):
                primary = (storage._sqlite_failure(error) if isinstance(error, sqlcipher3.Error)
                           else StorageError("storage.io", "The profile could not be restored."))
                if getattr(error, "__notes__", ()):
                    primary.add_note("Closing or rolling back a restore connection also failed; its state is uncertain.")
    finally:
        try:
            _restore_cleanup(lock, owned, preserve)
        except (OSError, StorageError):
            if primary is not None:
                primary.add_note("Private restore cleanup also failed; uncertain files were retained.")
            elif completed:
                primary = StorageError("storage.io", "The profile was restored, but private cleanup failed; refresh the profile list.")
            else:
                primary = StorageError("storage.io", "Private restore cleanup failed; uncertain files were retained.")
    if primary is not None:
        raise primary
    return entry


# Automatic backup: one backup when it is due. The caller serializes operations on the profile.
@dataclass(frozen=True)
class AutoBackupResult:
    """Stable local outcome; paths and driver exceptions never leave this boundary."""

    status: str
    error_code: str | None = None
    warnings: tuple[str, ...] = ()


def _auto_now() -> datetime:
    return datetime.now(UTC)


def _auto_admission(lock, profile_id, connection):
    profiles._require_lock(lock)
    # When nothing is due, staging is not touched. The backup itself checks staging only when it is due.
    for path in (lock.data_dir, lock.profiles_dir):
        _auto_directory(path)
        require_private_folder(path)
    profiles._require_profile_id(profile_id)
    if not callable(getattr(connection, "execute", None)) or not hasattr(connection, "in_transaction"):
        raise StorageError("internal", "An open profile connection is required.")
    database, public = profiles._profile_paths(lock, profile_id)
    metadata = profiles._read_metadata_strict(public, profile_id)
    _sidecars(database)
    identity = _signature(database)[:2]
    public_signature = _signature(public)
    if connection.in_transaction:
        raise StorageError("internal", "Automatic backup cannot use a caller transaction.")
    _connection(connection, database)
    return database, identity, public, public_signature, metadata


def _auto_directory(path):
    """Check every lexical ancestor before following any directory component."""
    path = Path(os.path.abspath(path))
    identities = []
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        flags = getattr(info, "st_file_attributes", 0)
        # Reparse points, offline files and recall placeholders are outside qualification.
        if not stat.S_ISDIR(info.st_mode) or flags & (0x400 | 0x1000 | 0x40000 | 0x400000):
            raise StorageError("backup.destination", "The backup destination is not an ordinary local directory.")
        identities.append((info.st_dev, info.st_ino))
    return tuple(identities)


def _auto_volume(path):
    """Check only the requested destination. Publishing is tested only on Windows, on a local NTFS drive."""
    if os.name != "nt":
        raise StorageError("backup.destination", "Automatic backup publication is not qualified on this platform.")
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    volume = ctypes.create_unicode_buffer(32768)
    get_path = kernel.GetVolumePathNameW
    get_path.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    get_path.restype = wintypes.BOOL
    drive_type = kernel.GetDriveTypeW
    drive_type.argtypes = [wintypes.LPCWSTR]
    drive_type.restype = wintypes.UINT
    get_info = kernel.GetVolumeInformationW
    get_info.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                         ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                         ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    filesystem = ctypes.create_unicode_buffer(32)
    if (not get_path(str(path), volume, len(volume)) or drive_type(volume.value) not in (2, 3)
            or not get_info(volume.value, None, 0, None, None, None, filesystem, len(filesystem))
            or filesystem.value != "NTFS"):
        raise StorageError("backup.destination", "The backup destination is not a qualified local NTFS volume.")


# The temporary of an automatic backup lives next to the final archive (same directory, same
# volume) so that publication is one rename. Its name is independent of the final name: ".tmp-"
# and 128 random bits in lowercase base32 (26 characters, safe on case-insensitive file systems).
# At 31 characters it is shorter than the shortest final name (32, a one-letter slug), so a folder
# that can hold the final archive can always hold its temporary. The name grants no ownership:
# cleanup removes only the file whose identity this run recorded when it created it.
_AUTO_TEMPORARY_PREFIX = ".tmp-"


def _auto_temporary_name() -> str:
    token = base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("=").lower()
    return _AUTO_TEMPORARY_PREFIX + token


# Classic Windows limit for a full path, in UTF-16 code units, terminating NUL included. It applies
# only when the process cannot use long paths (system policy LongPathsEnabled and the interpreter's
# manifest, reported together by RtlAreLongPathsEnabled). Other systems keep their own limits.
_WINDOWS_MAX_PATH = 260


def _windows_long_paths_enabled() -> bool:
    import ctypes

    try:
        query = ctypes.WinDLL("ntdll").RtlAreLongPathsEnabled
    except (AttributeError, OSError):
        return False  # Windows before 10 1607: only the classic limit exists
    query.argtypes = []
    query.restype = ctypes.c_ubyte  # BOOLEAN: only the low byte of the return register is defined
    return bool(query())


def _require_auto_path_fits(path: Path) -> None:
    """Refuse, with a specific code, a backup file path this system cannot create.

    Only the full-path limit is checked here. The file names Pecunia writes are ASCII and at most
    96 characters, far below the 255-unit component limit of NTFS, and every folder component
    already exists. Other failures (missing folder, access denied, replaced file) keep their codes.
    """
    if os.name != "nt" or _windows_long_paths_enabled():
        return
    if len(str(path).encode("utf-16-le")) // 2 >= _WINDOWS_MAX_PATH:
        raise StorageError("backup.destination_too_long",
                           "The automatic backup file path is too long for this system.")


def _require_auto_destination_fits(lock, profile_id, folder):
    """Configuration pre-check: can the next backup file of this profile exist in this folder?

    Lexical only. It reads the profile's public name to size the file name and never accesses the
    old or new destination. The run checks again on the resolved folder, which may differ (for
    example through a substituted drive) and may change after the settings are saved.
    """
    _, public = profiles._profile_paths(lock, profile_id)
    name = profiles._read_metadata_strict(public, profile_id)["name"]
    base = lock.data_dir / "backups" / profile_id if folder is None else Path(folder)
    _require_auto_path_fits(Path(os.path.abspath(base)) / _suggested_name(name, _auto_now()))


def _auto_destination(lock, profile_id, settings):
    default = lock.data_dir / "backups" / profile_id
    path = default if settings.folder is None else Path(settings.folder)
    path = Path(os.path.abspath(path))
    root = Path(os.path.abspath(lock.data_dir))
    if settings.folder is not None:
        _auto_directory(path)
        # Resolve only after refusing reparse points, including Windows short (8.3) name aliases.
        path = path.resolve(strict=True)
        root = root.resolve(strict=True)
    # A custom destination inside the private root can only be this profile's managed branch.
    if path.is_relative_to(root) and path != default:
        raise StorageError("backup.destination", "The requested folder is reserved for operational files.")
    if settings.folder is None:
        for directory in (root / "backups", default):
            _auto_directory(directory.parent)
            _auto_volume(directory.parent)
            if not os.path.lexists(directory):
                directory.mkdir(mode=0o700)
            _auto_directory(directory)
            require_private_folder(directory)
    signature = _auto_directory(path)
    _auto_volume(path)
    return path, signature, str(default) if settings.folder is None else settings.folder


def _auto_guard(lock, connection, admitted, settings, destination=None):
    _folders(lock)
    database, identity, public, public_signature, _ = admitted
    if _signature(database)[:2] != identity or _signature(public) != public_signature:
        raise StorageError("data.conflict", "The automatic backup profile changed.")
    _connection(connection, database)
    if _read_backup_settings_row(connection) != settings:
        raise StorageError("data.conflict", "The automatic backup configuration changed.")
    if destination is not None:
        path, signature, _ = destination
        if _auto_directory(path) != signature:
            raise StorageError("backup.destination", "The automatic backup directory changed.")
        _auto_volume(path)


def _auto_digest(path, *, expected=None):
    before = _signature(path)
    count = 0
    digest = hashlib.sha256()
    with path.open("rb") as source:
        if _opened_signature(source) != before:
            raise StorageError("backup.verification", "The automatic backup file changed while opening.")
        while block := source.read(BLOCK_SIZE):
            count += len(block)
            digest.update(block)
    value = count, digest.hexdigest()
    if _signature(path) != before or count != before[2] or count == 0 or expected is not None and value != expected:
        raise StorageError("backup.verification", "The automatic backup archive verification failed.")
    return before, value


def _auto_copy(source, temporary, owned, *, expected_source=None):
    before = _signature(source)
    if expected_source is not None and before != expected_source:
        raise StorageError("backup.verification", "The verified automatic backup source changed.")
    digest = hashlib.sha256()
    count = 0
    with source.open("rb") as reader:
        if _opened_signature(reader) != before:
            raise StorageError("backup.verification", "The automatic backup source changed.")
        with temporary.open("xb") as writer:
            owned.append(_opened_signature(writer)[:2])
            while block := reader.read(BLOCK_SIZE):
                if writer.write(block) != len(block):
                    raise StorageError("storage.io", "Automatic backup write was incomplete.")
                digest.update(block)
                count += len(block)
            writer.flush()
            os.fsync(writer.fileno())
    if _signature(source) != before or count != before[2]:
        raise StorageError("backup.verification", "The automatic backup source changed during copying.")
    signature, value = _auto_digest(temporary, expected=(count, digest.hexdigest()))
    if signature[:2] != owned[0]:
        raise StorageError("backup.verification", "The automatic backup temporary was replaced.")
    return signature, value


def _auto_record(lock, connection, admitted, settings, destination, started, *, published=None, error_code=None):
    """One SQLite transaction that records either a success or a certain failure before publication."""
    transaction = False
    commit_attempted = False
    failure = None
    try:
        _auto_guard(lock, connection, admitted, settings, destination)
        connection.execute("BEGIN IMMEDIATE")
        transaction = True
        _auto_guard(lock, connection, admitted, settings, destination)
        completed = None
        if published is not None:
            path, signature, value, created = published
            observed, _ = _auto_digest(path, expected=value)
            if observed != signature:
                raise StorageError("backup.verification", "The published automatic backup changed.")
            connection.execute("INSERT INTO auto_backup_copies(folder,file_name,size,sha256,created_at) VALUES (?,?,?,?,?)",
                               (destination[2], path.name, *value, created))
            completed = _auto_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        connection.execute("UPDATE backup_settings SET last_attempt_at=?, last_success_at=?, last_error_code=? WHERE singleton=1",
                           (started, completed if published is not None else settings.last_success_at, error_code))
        _auto_guard_after_write(lock, connection, admitted, destination)
        expected = BackupSettings(settings.auto_enabled, settings.frequency, settings.copies, settings.folder,
                                  started, completed if published is not None else settings.last_success_at, error_code)
        if _read_backup_settings_row(connection) != expected:
            raise StorageError("data.conflict", "Automatic backup settings changed during recording.")
        if published is not None:
            observed, _ = _auto_digest(path, expected=value)
            if observed != signature:
                raise StorageError("backup.verification", "The published backup changed before commit.")
        commit_attempted = True
        connection.execute("COMMIT")
        transaction = False
        return None
    except StorageError as error:
        failure = StorageError(error.code, "Automatic backup outcome could not be recorded.")
    except (OSError, sqlcipher3.Error, UnicodeError):
        failure = StorageError("storage.io", "Automatic backup outcome could not be recorded.")
    if transaction:
        try:
            storage._rollback_after_error(connection, failure)
        except sqlcipher3.Error:
            failure.add_note("The automatic backup connection is unavailable; do not reuse it.")
    # A COMMIT exception alone cannot establish whether SQLite committed.
    status = "unconfirmed" if commit_attempted else "published_unrecorded" if published is not None else "failed_unrecorded"
    return AutoBackupResult(status,
                            failure.code, tuple(getattr(failure, "__notes__", ())))


def _auto_guard_after_write(lock, connection, admitted, destination):
    _folders(lock)
    database, identity, public, signature, _ = admitted
    if _signature(database)[:2] != identity or _signature(public) != signature:
        raise StorageError("data.conflict", "The automatic backup profile changed during recording.")
    _connection(connection, database)
    if destination is not None and _auto_directory(destination[0]) != destination[1]:
        raise StorageError("backup.destination", "The automatic backup directory changed during recording.")


def _retention_stat(info):
    """Comparable path/handle evidence, including link and recall anomalies."""
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            stat.S_IFMT(info.st_mode), info.st_nlink,
            getattr(info, "st_file_attributes", 0) & (0x400 | 0x1000 | 0x40000 | 0x400000))


def _retention_observe(path):
    try:
        return _retention_stat(path.lstat())
    except FileNotFoundError:
        return None  # only a file that is certainly missing; the destination folder is checked separately


def _retention_verify(path, row):
    """Hash a registered archive once; an observation changing during the read is uncertain."""
    before = _retention_observe(path)
    if before is None or before[4] != stat.S_IFREG or before[5] != 1 or before[6] or before[2] != row[1]:
        if _retention_observe(path) != before:
            raise StorageError("data.conflict", "The retention candidate changed.")
        return False, before
    digest = hashlib.sha256()
    count = 0
    with path.open("rb") as source:
        if _retention_stat(os.fstat(source.fileno())) != before:
            raise StorageError("data.conflict", "The retention handle differs from the admitted file.")
        while block := source.read(BLOCK_SIZE):
            count += len(block)
            if count > row[1]:
                raise StorageError("data.conflict", "The retention archive changed while reading.")
            digest.update(block)
        if _retention_stat(os.fstat(source.fileno())) != before:
            raise StorageError("data.conflict", "The retention handle changed while reading.")
    if _retention_observe(path) != before or count != row[1]:
        raise StorageError("data.conflict", "The retention archive changed while reading.")
    return digest.hexdigest() == row[2], before


def _retention_read_row(connection, folder, name):
    with storage._database_text(connection):
        return connection.execute("SELECT file_name,size,sha256,created_at FROM auto_backup_copies "
                                  "WHERE folder=? AND file_name=?", (folder, name)).fetchone()


def _retention_guard(lock, connection, admitted, settings, destination, protected):
    _auto_guard(lock, connection, admitted, settings, destination)
    for row, signature in protected.values():
        if (_retention_read_row(connection, destination[2], row[0]) != row
                or _retention_observe(destination[0] / row[0]) != signature):
            raise StorageError("data.conflict", "A protected retention archive changed.")


def _retention_action(lock, connection, admitted, settings, destination, protected, row, signature, *, unlink):
    """One irreversible file action and its exact register row, under a short SQLite write lock.

    Expected failures become safe warnings after rollback of this function's own SQL.
    A physical unlink cannot be rolled back: no compensating file action or retry is attempted.
    """
    transaction = False
    commit_attempted = False
    failure = None
    try:
        if connection.in_transaction:
            raise StorageError("internal", "Retention cannot consume a caller transaction.")
        connection.execute("BEGIN IMMEDIATE")
        transaction = True
        _retention_guard(lock, connection, admitted, settings, destination, protected)
        if _retention_read_row(connection, destination[2], row[0]) != row:
            raise StorageError("data.conflict", "The retention register changed.")
        path = destination[0] / row[0]
        if _retention_observe(path) != signature:
            raise StorageError("data.conflict", "The retention candidate changed before its action.")
        if unlink:
            path.unlink()
        deleted = connection.execute("DELETE FROM auto_backup_copies WHERE folder=? AND file_name=? "
            "AND size=? AND sha256=? AND created_at=?", (destination[2], *row))
        if deleted.rowcount != 1:
            raise StorageError("data.conflict", "Retention did not remove exactly the admitted row.")
        commit_attempted = True
        connection.execute("COMMIT")
        transaction = False
        return ()
    except (StorageError, OSError, sqlcipher3.Error, UnicodeError):
        failure = StorageError("backup.retention_unconfirmed" if commit_attempted else "backup.retention_incomplete",
                               "Automatic backup retention did not finish safely.")
    if transaction:
        try:
            storage._rollback_after_error(connection, failure)
        except sqlcipher3.Error:
            failure.add_note("The retention connection is unavailable; do not reuse it.")
    return (failure.code, *getattr(failure, "__notes__", ()))


def _rotate_auto_backups(lock, connection, admitted, original_settings, destination, published, started):
    """Private post-COMMIT opportunity only. Preserve first, then delete individually; never sweep."""
    warnings = []
    try:
        settings = read_backup_settings(connection)
        if ((settings.auto_enabled, settings.frequency, settings.copies, settings.folder) !=
                (original_settings.auto_enabled, original_settings.frequency, original_settings.copies, original_settings.folder)
                or not settings.auto_enabled or settings.last_attempt_at != started
                or settings.last_success_at is None or settings.last_error_code is not None):
            raise StorageError("data.conflict", "Automatic backup authority changed before retention.")
        _auto_guard(lock, connection, admitted, settings, destination)
        with storage._database_text(connection):
            plan = connection.execute("SELECT file_name,size,sha256,created_at FROM auto_backup_copies "
                                      "WHERE folder=? ORDER BY created_at,file_name", (destination[2],)).fetchall()
        if len(plan) <= settings.copies:
            return ()  # No extra archive hashing or revocation below the limit.
        pattern = r"backup_([a-z0-9]+(?:_[a-z0-9]+)*)_([0-9]{8})_([0-9]{6})(?:_([0-9]+))?\.pecunia"
        for row in plan:
            name, size, digest, created = row
            match = re.fullmatch(pattern, name) if type(name) is str and len(name) <= 120 else None
            if (match is None or len(match[1]) > 60 or type(size) is not int or size <= 0
                    or type(digest) is not str or SHA256_HEX.fullmatch(digest) is None
                    or not _is_utc_timestamp(created)):
                raise StorageError("backup.retention_incomplete", "The retention register is invalid.")
            if match[4] is not None and (not 2 <= int(match[4]) <= 1000 or str(int(match[4])) != match[4]):
                raise StorageError("backup.retention_incomplete", "The retention filename is invalid.")
            date, clock = match[2], match[3]
            if not _is_utc_timestamp(f"{date[:4]}-{date[4:6]}-{date[6:]}T{clock[:2]}:{clock[2:4]}:{clock[4:]}Z"):
                raise StorageError("backup.retention_incomplete", "The retention filename date is invalid.")
        path, new_signature, value, created = published
        new_row = (path.name, *value, created)
        if new_row not in plan:
            raise StorageError("data.conflict", "The new automatic backup is not registered exactly.")
        valid, signature = _retention_verify(path, new_row)
        if not valid or signature[:4] != new_signature:
            raise StorageError("data.conflict", "The new automatic backup cannot be protected.")
        protected = {new_row[0]: (new_row, signature)}
        inspected = {}
        for row in reversed(plan):
            if len(protected) == settings.copies:
                break
            if row == new_row:
                continue
            _retention_guard(lock, connection, admitted, settings, destination, protected)
            valid, signature = _retention_verify(destination[0] / row[0], row)
            inspected[row[0]] = (valid, signature)
            if valid:
                protected[row[0]] = (row, signature)
        complete = len(protected) == settings.copies
        for row in plan:
            if row[0] in protected:
                continue
            _retention_guard(lock, connection, admitted, settings, destination, protected)
            if row[0] in inspected:
                valid, signature = inspected[row[0]]
            elif complete:
                valid, signature = _retention_verify(destination[0] / row[0], row)
            else:
                continue
            if valid and not complete:
                continue
            failure = _retention_action(lock, connection, admitted, settings, destination,
                                        protected, row, signature, unlink=valid)
            if failure:
                return tuple(warnings) + failure
            if not valid and "backup.retention_revoked" not in warnings:
                warnings.append("backup.retention_revoked")
        if not complete:
            warnings.append("backup.retention_incomplete")
    except (StorageError, OSError, sqlcipher3.Error, UnicodeError):
        warnings.append("backup.retention_incomplete")
    return tuple(warnings)


def run_auto_backup(lock: profiles.InstanceLock, profile_id: str, connection: sqlcipher3.Connection) -> AutoBackupResult:
    """Run one due backup on local Windows NTFS, with conservative post-success retention and no revision increment.

    disabled/not_due perform no destination I/O or writes. A completed result requires a
    verified published archive and confirmed COMMIT. Unconfirmed publication is preserved,
    never compensated or adopted by a later scan. The caller continues to own the connection.
    """
    admission_error = None
    try:
        admitted = _auto_admission(lock, profile_id, connection)
        settings = read_backup_settings(connection)
        now = _auto_now()
        due = is_auto_backup_due(settings, now=now)
    except StorageError as error:
        admission_error = StorageError(error.code, "The automatic backup request is not admitted.")
    except (OSError, sqlcipher3.Error, UnicodeError):
        admission_error = StorageError("storage.io", "The automatic backup request is not admitted.")
    if admission_error is not None:
        raise admission_error
    if not settings.auto_enabled:
        return AutoBackupResult("disabled")
    if not due:
        return AutoBackupResult("not_due")
    started = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    destination = None
    temporary = None
    owned = []
    publication_attempted = False
    completed = False
    result = None
    warnings = ()
    failure_code = None
    try:
        destination = _auto_destination(lock, profile_id, settings)
        folder = destination[0]
        with create_profile_backup(lock, profile_id, connection) as archive:
            source_signature = _signature(archive.path)
            warnings = archive.warnings
            # Checked before any file is created in the destination; the shorter temporary fits too.
            _require_auto_path_fits(folder / archive.filename)
            temporary = folder / _auto_temporary_name()
            _auto_guard(lock, connection, admitted, settings, destination)
            signature, value = _auto_copy(archive.path, temporary, owned, expected_source=source_signature)
            # Read the already verified manifest only for its creation timestamp.
            with zipfile.ZipFile(archive.path) as source:
                created = json.loads(source.read("manifest.json"))["created_at"]
            if _signature(archive.path) != source_signature:
                raise StorageError("backup.verification", "The verified backup source changed while reading its manifest.")
            for attempt in range(1, 1001):
                name = archive.filename if attempt == 1 else archive.filename[:-8] + f"_{attempt}.pecunia"
                final = folder / name
                _require_auto_path_fits(final)  # a collision suffix makes the name longer
                _auto_guard(lock, connection, admitted, settings, destination)
                if _signature(temporary) != signature:
                    raise StorageError("backup.verification", "The automatic backup temporary changed.")
                occupied = connection.execute("SELECT 1 FROM auto_backup_copies WHERE folder=? AND file_name=?",
                                              (destination[2], name)).fetchone()
                if occupied is not None or os.path.lexists(final):
                    continue
                publication_attempted = True
                try:
                    os.rename(temporary, final)
                except FileExistsError:
                    publication_attempted = False
                    continue
                observed, _ = _auto_digest(final, expected=value)
                if observed != signature:
                    raise StorageError("backup.verification", "The published automatic backup identity changed.")
                _auto_guard(lock, connection, admitted, settings, destination)
                result = _auto_record(lock, connection, admitted, settings, destination, started,
                                      published=(final, signature, value, created))
                if result is None:
                    completed = True
                    result = AutoBackupResult("completed", warnings=warnings)
                break
            else:
                raise StorageError("backup.collision", "All automatic backup names are occupied.")
    except StorageError as error:
        failure_code = error.code
    except (OSError, sqlcipher3.Error, UnicodeError, zipfile.BadZipFile, json.JSONDecodeError):
        failure_code = "storage.io"
    if failure_code is not None:
        if completed:
            result = AutoBackupResult("completed", warnings=warnings + ("backup.cleanup",))
        elif result is not None:
            result = AutoBackupResult(result.status, result.error_code, result.warnings + ("backup.cleanup",))
        elif publication_attempted:
            result = AutoBackupResult("unconfirmed", failure_code, warnings)
        elif failure_code in ("data.conflict", "data.invalid", "internal", "profile.damaged",
                              "profile.incompatible", "profile.unavailable", "profile.credentials",
                              "storage.journal_present"):
            result = AutoBackupResult("failed_unrecorded", failure_code, warnings)
        else:
            outcome = _auto_record(lock, connection, admitted, settings, None, started, error_code=failure_code)
            if outcome is None:
                result = AutoBackupResult("failed", failure_code, warnings)
            else:
                result = AutoBackupResult(outcome.status, failure_code,
                                          warnings + outcome.warnings + ("backup.outcome_unrecorded",))
    if temporary is not None and owned:
        try:
            _folders(lock)
            if _auto_directory(destination[0]) != destination[1]:
                raise StorageError("storage.io", "The automatic backup temporary directory changed.")
            if os.path.lexists(temporary):
                if _signature(temporary)[:2] != owned[0]:
                    raise StorageError("storage.io", "The automatic backup temporary changed; it was retained.")
                temporary.unlink()
        except (OSError, StorageError):
            result = AutoBackupResult(result.status, result.error_code, result.warnings + ("backup.cleanup",))
    if completed and result.status == "completed":
        retained = _rotate_auto_backups(lock, connection, admitted, settings, destination,
                                       (final, signature, value, created), started)
        result = AutoBackupResult("completed", warnings=result.warnings + retained)
    return result
