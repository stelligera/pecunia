"""Profiles of one data directory, protected by a cooperative single-instance lock.

Main path (every profile function needs the lock object, so it cannot be called without holding the lock):

    with acquire_instance_lock(data_dir) as lock:          # second Pecunia on the same folder -> instance.locked
        remove_creation_residues(lock)                      # own leftovers of interrupted creations only
        profile = create_profile(lock, "Alba", password, "EUR")   # password: str, or None for no protection
        for entry in list_profiles(lock): ...               # available / unavailable / damaged
        connection = open_profile(lock, profile.id, password)
        try: ...                                            # storage.read_revision / storage.write
        finally: connection.close()
        protect_profile(lock, plain_profile.id, password)   # only with no connection open to that profile
        change_password(lock, protected_id, password, new_password)  # the same precondition
        rename_profile(lock, profile.id, "Alba R.")         # public metadata only: the database is not opened
        set_profile_avatar(lock, profile.id, png_bytes)     # remove_profile_avatar / read_profile_avatar
        remove_missing_profile_reference(lock, unavailable_id)  # only when the database is really missing
        delete_profile(lock, profile.id, password=password, confirmation_name="Alba R.", consent=True)
    # leaving the "with" block releases the lock, also after an error

Data directory layout:

    <data>/instance.lock          locked by the operating system while an instance runs; the file itself is never deleted
    <data>/profiles/<id>.db       database (pecunia.storage): encrypted with a password, or plain without one
    <data>/profiles/<id>.json     public metadata: name, currency, creation time, avatar flag (no secrets, no money)
    <data>/profiles/<id>.png      optional public avatar (pecunia.avatar); shown only while the JSON flag is true
    <data>/staging/               private temporary files, never a source of truth

Trust model: the lock is COOPERATIVE. It stops a second Pecunia process from using the same
data directory; it does not stop other programs that ignore it, nor direct calls to `pecunia.storage`. The checks
on files (regular file, no link or reparse point) are repeated right before each publication, but another program
could still change a file between that check and the rename (time-of-check/time-of-use): not prevented here.

Metadata changes touch only `<id>.json` and `<id>.png`, each replaced on its own with a temporary file and one
`os.replace`. Two files are never changed atomically together: the order of each operation is chosen so that an
interruption between the two steps leaves a usable profile, and an error after a visible step says what changed.

Deleting a profile removes `<id>.db` (the irreversible point), then `<id>.png`, then `<id>.json`: an
interruption leaves an "unavailable" reference, removed on request with `remove_missing_profile_reference`.

Not in this module: instance.json and the second launch (`app`), backups (`backup`). Removing a password is not
supported. Hot-journal recovery is done by `pecunia.storage`, which receives this folder's staging directory
only from open_profile, under the lock.
"""

from __future__ import annotations

import errno
import json
import os
import re
import secrets
import stat
import sys
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import sqlcipher3

from pecunia import storage
from pecunia.avatar import AVATAR_MAX_BYTES, check_avatar_png
from pecunia.private_folder import require_private_folder
from pecunia.storage import StorageError

LOCK_FILE_NAME = "instance.lock"
PROFILE_ID = re.compile(r"[0-9a-f]{32}")  # 32 lowercase hex characters
NAME_MAX_LENGTH = 80
PROFILE_JSON_FORMAT = "pecunia-profile"
PROFILE_JSON_VERSION = 1
PROFILE_JSON_KEYS = {"format", "format_version", "id", "name", "currency_code", "created_at", "avatar"}
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
# Own temporary files that remove_creation_residues() may delete: nothing else is ever deleted.
# "create": interrupted profile creation; "recover-copy": interrupted hot-journal recovery (private byte copy:
# encrypted for a protected profile, plain for a plain one).
STAGING_RESIDUE_FILE = re.compile(r"pecunia-(create|recover-copy)-[0-9a-f]{32}\.db(-journal)?")
# "rekey": interrupted protection or password change, an encrypted copy that was never published. Its journal is removed only
# together with it: a lone or doubtful journal stays, because SQLite may need it.
REKEY_RESIDUE_FILE = re.compile(r"pecunia-rekey-[0-9a-f]{32}\.db")
JSON_TEMPORARY_FILE = re.compile(r"[0-9a-f]{32}\.json\.tmp-[0-9a-f]{32}")
PNG_TEMPORARY_FILE = re.compile(r"[0-9a-f]{32}\.png\.tmp-[0-9a-f]{32}")  # avatar written before its replace
BACKUP_RESIDUE_FILE = re.compile(r"pecunia-backup-[0-9a-f]{32}\.pecunia")
# A received backup (file_backups.new_upload). Pecunia 1.0.0 named it with tempfile.mkstemp: 8 characters of
# "a-z0-9_". It holds a copy of a profile (plain for a plain profile) and is never needed again after a restart.
UPLOAD_RESIDUE_FILE = re.compile(r"pecunia-upload-(?:[0-9a-f]{32}|[a-z0-9_]{8})\.pecunia")
RESTORE_RESIDUE_FILE = re.compile(r"pecunia-restore-(src|new)-[0-9a-f]{32}\.db")
SQLITE_SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")
DELETION_INCOMPLETE = "profile.deletion_incomplete"  # the database was deleted, not all of its public files


# Instance lock


class InstanceLock:
    """An exclusive lock on one data directory, held by the operating system until `release()`.

    The lock is a lock on byte 0 of `<data>/instance.lock` (msvcrt.locking on Windows, fcntl.flock elsewhere).
    The operating system releases it when the handle is closed or the process ends, even after a crash, so a
    left-over lock FILE never blocks anyone: only a live lock does.
    """

    def __init__(self, data_dir: Path, descriptor: int) -> None:
        self.data_dir = data_dir
        self.profiles_dir = data_dir / "profiles"
        self.staging_dir = data_dir / "staging"
        self._descriptor: int | None = descriptor
        self.temporary_connections = storage.TemporaryConnections()

    @property
    def held(self) -> bool:
        return self._descriptor is not None

    def release(self) -> None:
        """Release the lock and close the lock file. Safe to call twice."""
        if self._descriptor is None:
            return
        if not self.temporary_connections.can_release:
            raise StorageError("storage.io", "Temporary database resources remain owned; instance lock retained.")
        descriptor, self._descriptor = self._descriptor, None
        try:
            _unlock_byte(descriptor)
        finally:
            os.close(descriptor)  # closing alone would also release the lock

    def finish_connections(self) -> None:
        """Close the temporary connections for good; no operation is allowed afterwards."""
        self.temporary_connections.finish()

    def __enter__(self) -> InstanceLock:
        return self

    def __exit__(self, exception_type: object, exception: BaseException | None, traceback: object) -> None:
        try:
            self.release()
        except BaseException as release_error:
            if exception is None:
                raise
            # release() closes the handle in any case, so the OS lock is gone. Keep the application's error as THE
            # error of the "with" block: a failure while unlocking must not replace or hide it.
            exception.add_note(f"Releasing the instance lock also failed: {release_error!r}")


def acquire_instance_lock(data_dir: Path) -> InstanceLock:
    """Lock `data_dir` for this process, creating the folder and its subfolders if needed.

    Raises `StorageError("instance.locked")` if another holder (another process, or another lock object in this
    process) has it, and `StorageError("storage.io")` if the folder or the lock file cannot be used, or if the
    folder (or its profiles/staging subfolder) is readable by other accounts or cannot be verified: such a
    folder is refused before anything is written in it, and its permissions are never changed.
    `data_dir` itself may be created; its parent must already exist.
    """
    data_dir = Path(data_dir).absolute()
    try:
        # mode=0o700: since Python 3.13 a NEW folder gets, on Windows too, a private access list (owner, SYSTEM,
        # Administrators) instead of inheriting broad permissions from its parent. An existing folder is
        # left exactly as it is.
        data_dir.mkdir(mode=0o700, exist_ok=True)
    except OSError as error:
        raise StorageError("storage.io", "The data folder cannot be created.") from error
    if not data_dir.is_dir():
        raise StorageError("storage.io", "The data folder path is not a folder.")
    require_private_folder(data_dir)  # an existing folder may be readable by other accounts: refuse it first
    try:
        # O_CREAT without O_TRUNC: an existing lock file is reused as it is, never replaced or deleted. O_BINARY
        # (Windows only, hence the getattr): a read-write TEXT-mode open would remove a final CTRL+Z byte (0x1A)
        # of an existing file; the lock file is never text.
        descriptor = os.open(data_dir / LOCK_FILE_NAME, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    except OSError as error:
        raise StorageError("storage.io", "The lock file cannot be opened.") from error
    try:
        _lock_byte(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    lock = InstanceLock(data_dir, descriptor)
    try:
        for folder in (lock.profiles_dir, lock.staging_dir):
            folder.mkdir(exist_ok=True)
            if not folder.is_dir():
                raise StorageError("storage.io", f"'{folder.name}' in the data folder is not a folder.")
            require_private_folder(folder)  # an existing subfolder may carry its own broad permissions
    except OSError as error:
        lock.release()
        raise StorageError("storage.io", "The data subfolders cannot be created.") from error
    except BaseException:
        lock.release()
        raise
    return lock


if sys.platform == "win32":
    import msvcrt

    def _lock_byte(descriptor: int) -> None:
        os.lseek(descriptor, 0, os.SEEK_SET)  # msvcrt.locking locks from the current position
        try:
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)  # non-blocking: fails at once if someone holds it
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EDEADLOCK):  # the byte is locked by another holder
                raise StorageError("instance.locked", "Another Pecunia instance is using this data folder.") from error
            raise StorageError("storage.io", "The lock file cannot be locked.") from error

    def _unlock_byte(descriptor: int) -> None:
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)

else:  # POSIX: written for portability but not tested; only Windows is tested
    import fcntl

    def _lock_byte(descriptor: int) -> None:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise StorageError("instance.locked", "Another Pecunia instance is using this data folder.") from error

    def _unlock_byte(descriptor: int) -> None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)


def default_data_dir(environ: Mapping[str, str] = os.environ, platform: str = sys.platform) -> Path:
    """The default data folder of the user. Tests pass their own folder and never use this."""
    if platform == "win32":
        if not environ.get("LOCALAPPDATA"):
            raise StorageError("storage.io", "LOCALAPPDATA is not set.")
        return Path(environ["LOCALAPPDATA"]) / "Pecunia"
    home = Path(environ.get("HOME") or Path.home())
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Pecunia"
    return Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "pecunia"


# Profiles


@dataclass(frozen=True)
class ProfileEntry:
    """One profile as seen in the profiles folder.

    status: "available" (JSON valid, database present), "unavailable" (JSON valid, database missing) or
    "damaged" (JSON unreadable or inconsistent: name and currency unknown). Nothing is repaired or deleted.

    protected: True if the database file looks encrypted, False if it is a plain SQLite file, None if it
    cannot be told (missing, not a regular file, unreadable, implausible size, or JSON damaged). It is read from
    the database header, never stored in the JSON, and it is only a hint: "available" does not mean the profile
    will open (`open_profile` validates everything).

    has_avatar: True only if the JSON flag `avatar` is true AND `<id>.png` is a regular file that passes
    `pecunia.avatar.check_avatar_png` right now; a missing, unreadable or invalid image is False (the GUI shows
    the initials). It is computed, never stored: the JSON keeps its seven keys.
    """

    id: str
    status: str
    name: str | None = None
    currency_code: str | None = None
    created_at: str | None = None
    protected: bool | None = None
    has_avatar: bool = False


def normalize_profile_name(name: str) -> str:
    """Display name of a profile: NFC, outer spaces removed, 1-80 characters; case and accents kept."""
    if not isinstance(name, str):
        raise StorageError("data.invalid", "The profile name must be text.")
    normalized = unicodedata.normalize("NFC", name).strip()
    if not 1 <= len(normalized) <= NAME_MAX_LENGTH:
        raise StorageError("data.invalid", "The profile name must have 1 to 80 characters.")
    return normalized


def new_profile_id() -> str:
    return secrets.token_hex(16)


def _creation_arguments(name, password, currency_code, avatar_png) -> tuple[str, bytes | None]:
    """Pure existing creation checks, also needed before a session switch can discard its old handle."""
    name = normalize_profile_name(name)
    storage.check_password_choice(password)
    if currency_code not in storage.CURRENCIES:
        raise StorageError("data.invalid", "Unsupported currency.")
    avatar = None if avatar_png is None else check_avatar_png(avatar_png)
    return name, avatar


def create_profile(lock: InstanceLock, name: str, password: str | None, currency_code: str, *,
                   avatar_png: bytes | None = None) -> ProfileEntry:
    """Create a new profile and publish it: encrypted with `password`, or plain when
    `password` is None (an explicit choice; "" or any non-text value is refused as a bad password).
    `avatar_png` is the optional avatar: None means no image, with or without a password.

    1. checks without writing: name (unique by casefold(NFC)), password rule or None, currency, avatar PNG
       (`profile.avatar_invalid`), free file names;
    2. `storage.create_database` builds and validates the database in `staging/pecunia-create-<hex>.db`;
    3. only with an avatar: `<id>.png` is written to a temporary file, flushed to disk and renamed into place;
    4. `<id>.json` (flag `avatar` true only with an image) is written the same way;
    5. the database is renamed from staging to `profiles/<id>.db`: only now is the profile "available".

    Steps 3-5 are separate renames: a crash between them leaves a PNG without JSON (ignored, never adopted or
    deleted automatically) or a JSON without database, listed as "unavailable", never a usable profile. On an
    error handled here, the files created by THIS call are removed.
    """
    _require_lock(lock)
    name, avatar = _creation_arguments(name, password, currency_code, avatar_png)
    if name_key(name) in {name_key(entry.name) for entry in list_profiles(lock) if entry.name is not None}:
        raise StorageError("profile.name_conflict", "A profile with this name already exists.")
    profile_id = new_profile_id()
    database_path, json_path = _profile_paths(lock, profile_id)
    if any(os.path.lexists(path) for path in _all_profile_files(database_path, json_path)):
        raise StorageError("storage.io", "Files with the new profile identifier already exist; nothing was written.")

    staging_path = lock.staging_dir / f"pecunia-create-{secrets.token_hex(16)}.db"
    entry = ProfileEntry(profile_id, "available", name, currency_code, _utc_timestamp(), protected=password is not None,
                         has_avatar=avatar is not None)
    if os.path.lexists(staging_path):  # never adopt a file this call did not create
        raise StorageError("storage.io", "The staging file name is already in use; nothing was written.")
    created: list[Path] = [staging_path]  # files created by this call, removed if a later step fails
    try:
        storage.create_database(staging_path, password, currency_code, owner=lock.temporary_connections)
        if avatar is not None:
            _write_new_avatar(_avatar_path(lock, profile_id), avatar, created)
        _write_public_json(json_path, entry, created)
        _publish_database(staging_path, database_path)
        created.remove(staging_path)  # it is now the published profile database
    except BaseException as error:
        _remove_own_files(created, error, owner=lock.temporary_connections)
        raise
    return entry


def list_profiles(lock: InstanceLock) -> list[ProfileEntry]:
    """Every `<id>.json` of the profiles folder with its status, sorted by name. Reads only; repairs nothing.

    A database without JSON is ignored; temporary files and other names are not profiles.
    `protected` comes from at most 18 bytes of the database header (`storage.read_protection`): no SQLite, no key,
    no financial data, no recovery. `has_avatar` reads and checks each flagged avatar (at most 2 MiB each, no
    pixel decoding): the cost grows with the number of profiles that have an avatar; there is no cache.
    """
    _require_lock(lock)
    entries = []
    for json_path in sorted(lock.profiles_dir.glob("*.json")):
        profile_id = json_path.stem
        if not PROFILE_ID.fullmatch(profile_id):
            continue
        metadata = _read_public_json(json_path, profile_id)
        if metadata is None:
            entries.append(ProfileEntry(profile_id, "damaged"))
            continue
        database_path = lock.profiles_dir / f"{profile_id}.db"
        status = "available" if os.path.lexists(database_path) else "unavailable"
        has_avatar = metadata["avatar"] and _usable_avatar(_avatar_path(lock, profile_id)) is not None
        entries.append(ProfileEntry(profile_id, status, metadata["name"], metadata["currency_code"], metadata["created_at"],
                                    storage.read_protection(database_path), has_avatar))
    return sorted(entries, key=lambda entry: (entry.name is None, name_key(entry.name or ""), entry.id))


def open_profile(lock: InstanceLock, profile_id: str, password: str | None, *,
                 _session_factory: Callable | None = None) -> sqlcipher3.Connection:
    """Open a profile for a session: public JSON checks, then `storage.open_database` with all its validation.

    `password` is the profile's password, or None for a plain profile; the other choice is refused
    (`profile.credentials`) without touching the files. The currency in the JSON must equal the one stored
    in the database, otherwise the profile is damaged: `storage.open_database` checks it in its
    read-only validations, so a mismatch is refused before any write, also when a journal must be
    recovered; it is checked once more on the session connection. A hot journal left by a crash is recovered by
    SQLite on a private copy in `staging/` first, and on the original only after the copy is valid
    (`storage.open_database`). The lock is checked
    right before, so no other Pecunia can use the folder during the recovery.
    The caller closes the returned connection.
    Only the SessionManager passes `_session_factory`, to create its own session connection class; ordinary
    openings and the short-lived validation and recovery connections keep sqlite3's same-thread check.
    """
    _require_lock(lock)
    if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id):
        raise StorageError("profile.unavailable", "Unknown profile identifier.")  # checked before building any path
    database_path, json_path = _profile_paths(lock, profile_id)
    if not os.path.lexists(json_path):
        raise StorageError("profile.unavailable", "The profile does not exist.")
    metadata = _read_public_json(json_path, profile_id)
    if metadata is None:
        raise StorageError("profile.damaged", "The public profile file is unreadable or inconsistent.")
    # profile.unavailable if the database is missing; recovery_dir is given only here, under the verified lock.
    options = {} if _session_factory is None else {"_session_factory": _session_factory}
    connection = storage.open_database(database_path, password, recovery_dir=lock.staging_dir,
                                       expected_currency=metadata["currency_code"], **options, owner=lock.temporary_connections)
    try:
        database_currency = connection.execute("SELECT currency_code FROM meta").fetchone()[0]
        if database_currency != metadata["currency_code"]:
            raise StorageError("profile.damaged", "The currency in the public file differs from the database.")
    except BaseException as primary:
        storage._close_connection(connection, primary)
        raise
    return connection


def protect_profile(lock: InstanceLock, profile_id: str, new_password: str) -> ProfileEntry:
    """Protect a profile that has no password with `new_password`: irreversible.

    Precondition (the caller's duty): no other connection to this profile is open, in this process or another,
    and no other operation on it runs. The SessionManager closes the session and serialises this call under its
    engine lock. Windows refuses the final replace while a handle is open.

    1. checks without writing: held lock, id, readable public JSON, the password rules (None is refused),
       private folders; `storage.encrypt_plain_database` then refuses a protected, missing, damaged or
       incompatible database, any journal, WAL or SHM (no recovery here) and a different public currency;
    2. `storage.encrypt_plain_database` writes and proves an encrypted copy `staging/pecunia-rekey-<hex>.db`;
    3. the lock is checked again, then `storage.replace_with_encrypted_copy` swaps the copy in with ONE
       `os.replace` and verifies the result read-only with the new password.
    The JSON, the PNG, the id and every row (revision included) stay as they are; only the database file becomes
    encrypted. Before step 3 any error leaves the plain original untouched and removes this call's own copy.
    After the replace a failed final check is `profile.protection_unverified`: the file was replaced and must be
    checked; it is never "restored" to plain. Returns the entry with `protected=True`; no connection stays open
    and the caller keeps the lock.
    """
    database_path, metadata = _admit_for_encryption(lock, profile_id, [new_password])
    copy = storage.encrypt_plain_database(database_path, new_password, lock.staging_dir,
                                          expected_currency=metadata["currency_code"], owner=lock.temporary_connections)
    return _publish_encrypted_copy(lock, profile_id, database_path, metadata, copy, new_password)


def change_password(lock: InstanceLock, profile_id: str, current_password: str, new_password: str) -> ProfileEntry:
    """Change the password of a protected profile: from then on only `new_password` opens it.

    Same precondition as `protect_profile`: no other connection to this profile is open and no other operation
    on it runs (the SessionManager closes the session and serialises this call under its engine lock).

    Order of the checks, all before any file is written:
    1. held lock, id, readable public JSON; both passwords follow the password rules (None, "" or other values:
    `password.policy`);
       private folders;
    2. `storage.reencrypt_database`: a plain profile is refused (`profile.not_protected`: protect it instead);
       any journal, WAL or SHM is refused (no recovery here); the database is authenticated and fully validated
       read-only with `current_password` (wrong: `profile.credentials`) and the public currency; only then a new
       password equal to the current one after NFC is refused (`password.policy`); then the new encrypted copy is
       written and proven in `staging/pecunia-rekey-<hex>.db`;
    3. the lock is checked again, then ONE `os.replace` and a final read-only check with the new password.
    The JSON, the PNG, the id and every row (revision included) stay as they are. Before the replace any error
    leaves the database openable with the current password only. After it, a failed final check is
    `profile.password_change_unverified`: the file was replaced and must be checked with the NEW password; the old
    password is never tried and nothing is restored. Existing backups keep the password they were made with.
    """
    database_path, metadata = _admit_for_encryption(lock, profile_id, [current_password, new_password])
    copy = storage.reencrypt_database(database_path, current_password, new_password, lock.staging_dir,
                                      expected_currency=metadata["currency_code"], owner=lock.temporary_connections)
    return _publish_encrypted_copy(lock, profile_id, database_path, metadata, copy, new_password)


def _admit_for_encryption(lock: InstanceLock, profile_id: object, passwords: list) -> tuple[Path, dict]:
    """The checks of `protect_profile` and `change_password` that need no database: lock, id (before any path is
    built), readable public JSON, the password rules for every given password, private folders."""
    _require_lock(lock)
    if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id):
        raise StorageError("profile.unavailable", "Unknown profile identifier.")  # checked before building any path
    database_path, json_path = _profile_paths(lock, profile_id)
    if not os.path.lexists(json_path):
        raise StorageError("profile.unavailable", "The profile does not exist.")
    metadata = _read_public_json(json_path, profile_id)
    if metadata is None:
        raise StorageError("profile.damaged", "The public profile file is unreadable or inconsistent.")
    for password in passwords:
        storage.check_password(password)  # the password rules only: None, "" or other values are not a password here
    for folder in (lock.profiles_dir, lock.staging_dir):
        require_private_folder(folder)  # the encrypted copy is written in staging: it must still be private
    return database_path, metadata


def _publish_encrypted_copy(lock: InstanceLock, profile_id: str, database_path: Path, metadata: dict,
                            copy: storage.EncryptedCopy, new_password: str) -> ProfileEntry:
    """The irreversible step shared by `protect_profile` and `change_password`: the lock checked again, then
    `storage.replace_with_encrypted_copy`. Before the replace this call's copy is removed on any error; after it
    (an "unverified" error) the copy IS the profile database and is kept."""
    try:
        _require_lock(lock)  # still this folder's lock, right before the irreversible step
        storage.replace_with_encrypted_copy(database_path, copy, new_password,
                                            expected_currency=metadata["currency_code"], owner=lock.temporary_connections)
    except StorageError as error:
        if error.code not in (storage.PROTECTION_UNVERIFIED, storage.PASSWORD_CHANGE_UNVERIFIED):
            _remove_own_files([copy.path], error, owner=lock.temporary_connections)
        raise
    except BaseException as error:
        _remove_own_files([copy.path], error, owner=lock.temporary_connections)
        raise
    has_avatar = metadata["avatar"] and _usable_avatar(_avatar_path(lock, profile_id)) is not None  # public avatar flag
    return ProfileEntry(profile_id, "available", metadata["name"], metadata["currency_code"], metadata["created_at"],
                        protected=True, has_avatar=has_avatar)


# Public metadata: rename, avatar, removal of a missing profile's reference
#
# None of these functions opens SQLite or changes a database. A rename or an avatar change needs an AVAILABLE
# profile (valid JSON, database present as a regular file); the SessionManager adds authentication and the
# engine lock on top. Every check is repeated, with the lock, right before each rename or deletion.


def rename_profile(lock: InstanceLock, profile_id: str, new_name: str) -> ProfileEntry:
    """Give a profile a new display name; returns the updated entry.

    The name follows `normalize_profile_name`; it must differ, by casefold(NFC), from the name in every readable
    JSON of the folder (unavailable profiles included) except this profile's own: otherwise `profile.name_conflict`
    and nothing is written. The same name after normalisation is a no-op (nothing written, the JSON keeps its
    time stamp); a change of case or accents of the own name is a real rename. Only the `name` key of `<id>.json`
    changes: id, currency, creation time, avatar flag, database, avatar file and revision stay as they are.
    """
    _require_lock(lock)
    _require_profile_id(profile_id)
    name = normalize_profile_name(new_name)
    database_path, _json_path, metadata = _admit_metadata_change(lock, profile_id)
    if name != metadata["name"]:
        others = {name_key(entry.name) for entry in list_profiles(lock) if entry.name is not None and entry.id != profile_id}
        if name_key(name) in others:
            raise StorageError("profile.name_conflict", "A profile with this name already exists.")
        require_private_folder(lock.profiles_dir)  # the temporary file is written there
        metadata = _replace_public_json(lock, profile_id, metadata, {"name": name})
    return _entry_from_metadata(lock, profile_id, metadata, database_path)


def set_profile_avatar(lock: InstanceLock, profile_id: str, png_bytes: bytes) -> ProfileEntry:
    """Add or replace the avatar of a profile with `png_bytes`; returns the updated entry.

    The PNG is checked first (`profile.avatar_invalid`, nothing written). Then, two separate steps:
    1. the image goes to `<id>.png.tmp-<32 hex>` (exclusive create, flush, fsync) and replaces `<id>.png` with
       one `os.replace`: a reader sees the old complete file or the new complete file, never a mixture;
    2. only if the JSON flag `avatar` was false: `<id>.json` is replaced with the flag true.
    An interruption between 1 and 2 leaves the new PNG with the flag false: not shown, the profile works. An
    error in step 2 is reported with the published part named in the message; nothing is rolled back (a rollback
    could lose the previous image). A `<id>.png` that is not a regular file (folder, link, reparse point) is
    never followed or replaced: `storage.io`, nothing written.
    """
    _require_lock(lock)
    _require_profile_id(profile_id)
    image = check_avatar_png(png_bytes)  # every input check comes before anything is written
    database_path, _json_path, metadata = _admit_metadata_change(lock, profile_id)
    require_private_folder(lock.profiles_dir)
    avatar_path = _avatar_path(lock, profile_id)
    if _path_kind(avatar_path) == "other":
        raise StorageError("storage.io", "The avatar path is not a regular file; nothing was changed.")
    created: list[Path] = []
    try:
        temporary_path = _write_temporary_file(avatar_path, image, created)
        if _admit_metadata_change(lock, profile_id)[2] != metadata or _path_kind(avatar_path) == "other":
            raise StorageError("storage.io", "The profile files changed during the operation; nothing was changed.")
        os.replace(temporary_path, avatar_path)
        created.remove(temporary_path)
    except OSError as error:
        _remove_own_files(created, error, owner=lock.temporary_connections)
        raise StorageError("storage.io", "The avatar image could not be saved; nothing was changed.") from error
    except BaseException as error:
        _remove_own_files(created, error, owner=lock.temporary_connections)
        raise
    if not metadata["avatar"]:
        try:
            metadata = _replace_public_json(lock, profile_id, metadata, {"avatar": True})
        except StorageError as error:
            raise StorageError(error.code, "The new avatar image was saved, but the public profile file was not "
                                           "updated, so the avatar is not shown yet; repeat the request.") from error
    return _entry_from_metadata(lock, profile_id, metadata, database_path)


def remove_profile_avatar(lock: InstanceLock, profile_id: str) -> ProfileEntry:
    """Remove the avatar of a profile; returns the updated entry. Idempotent.

    Order: first `<id>.json` with the flag false (from then on the image is not shown), then `<id>.png` is deleted.
    An interruption between the two leaves an image that is not shown; calling again deletes it. Flag false and no
    image: nothing to do, nothing written. A `<id>.png` that is not a regular file is neither followed nor deleted:
    `storage.io` before anything is written. If the deletion fails after the flag was published, the error says so.
    """
    _require_lock(lock)
    _require_profile_id(profile_id)
    database_path, _json_path, metadata = _admit_metadata_change(lock, profile_id)
    avatar_path = _avatar_path(lock, profile_id)
    if _path_kind(avatar_path) == "other":
        raise StorageError("storage.io", "The avatar path is not a regular file; nothing was changed.")
    if metadata["avatar"]:
        require_private_folder(lock.profiles_dir)
        metadata = _replace_public_json(lock, profile_id, metadata, {"avatar": False})
    try:
        if _admit_metadata_change(lock, profile_id)[2] != metadata:
            raise StorageError("storage.io", "The public profile file changed during the operation.")
        kind = _path_kind(avatar_path)
        if kind == "other":
            raise StorageError("storage.io", "The avatar path is not a regular file.")
        if kind == "regular":
            avatar_path.unlink()
    except (OSError, StorageError) as error:
        raise StorageError(error.code if isinstance(error, StorageError) else "storage.io",
                           "The avatar is not shown any more, but its image file could not be deleted; "
                           "repeat the removal.") from error
    return _entry_from_metadata(lock, profile_id, metadata, database_path)


def read_profile_avatar(lock: InstanceLock, profile_id: str) -> bytes | None:
    """The avatar PNG to show for a profile, or None: then the GUI shows the initials. Reads only.

    Errors of the lock, of the identifier or of the public JSON are raised (`profile.unavailable` for an unknown
    profile, `profile.damaged`, `storage.io`); a problem of the image itself never is. The JSON flag decides: with
    the flag false the PNG is not even read. With the flag true, a missing, unreadable, oversized, non-regular or
    invalid `<id>.png` gives None, and nothing is repaired, deleted or rewritten. The database is not needed (an
    "unavailable" profile with a valid JSON can still show its avatar) and is not looked at.
    """
    _require_lock(lock)
    _require_profile_id(profile_id)
    _database_path, json_path = _profile_paths(lock, profile_id)
    metadata = _read_metadata_strict(json_path, profile_id)
    if not metadata["avatar"]:
        return None
    return _usable_avatar(_avatar_path(lock, profile_id))


def remove_missing_profile_reference(lock: InstanceLock, profile_id: str) -> None:
    """Remove the reference to a profile whose database is really missing: `<id>.png`, then `<id>.json`.
    Only on an explicit request (the interface asks for a confirmation); not a way to delete a profile.

    Refused, before anything is deleted:
    - `profile.unavailable` if `<id>.json` does not exist; `profile.damaged` if it is not a regular file or not a
      valid JSON for this id; `storage.io` if `<id>.png` is not a regular file (uncertain material stays);
    - `data.conflict` if ANY object is at `<id>.db` (file, folder, link, also a dangling one): the reference is
      not missing any more; `storage.journal_present` if anything is at `<id>.db-journal`, `-wal` or `-shm`;
    - `storage.io` if one of these paths cannot be inspected (an access error is never taken for "missing").
    Everything is checked again, with the lock, right before deleting the PNG, and once more right before deleting
    the JSON: if the database or a sidecar appeared in between, the JSON stays and the error says the image was
    already removed. The database, its sidecars and every other file are never touched. The name becomes free only
    when the JSON is gone; an interrupted removal is completed by calling again.
    """
    _require_lock(lock)
    _require_profile_id(profile_id)
    database_path, json_path = _profile_paths(lock, profile_id)
    avatar_path = _avatar_path(lock, profile_id)
    metadata = _read_metadata_strict(json_path, profile_id)
    require_private_folder(lock.profiles_dir)

    def check_still_missing() -> None:
        _require_lock(lock)
        if _read_metadata_strict(json_path, profile_id) != metadata:
            raise StorageError("storage.io", "The public profile file changed during the operation; nothing was removed.")
        _require_missing_database(database_path)
        if _path_kind(avatar_path) == "other":
            raise StorageError("storage.io", "The avatar path is not a regular file; nothing was removed.")

    check_still_missing()
    image_removed = False
    if _path_kind(avatar_path) == "regular":
        try:
            avatar_path.unlink()
        except OSError as error:
            raise StorageError("storage.io", "The avatar image could not be deleted; nothing was removed.") from error
        image_removed = True
    try:
        check_still_missing()  # the database or a sidecar may have come back while the image was being deleted
        json_path.unlink()
    except (OSError, StorageError) as error:
        code = error.code if isinstance(error, StorageError) else "storage.io"
        if image_removed:  # the PNG is gone: say so, the JSON (the reference) is kept
            raise StorageError(code, "The avatar image was removed, but the profile reference was kept; check the "
                                     "profile files before repeating the request.") from error
        if isinstance(error, StorageError):
            raise  # its message ("nothing was removed") is true
        raise StorageError(code, "The public profile file could not be deleted; nothing was removed.") from error


def delete_profile(lock: InstanceLock, profile_id: str, *, password: str | None, confirmation_name: str,
                   consent: bool) -> None:
    """Delete a profile for good: its database, then its avatar, then its public JSON.

    Precondition (the caller's duty, as for the protection): no connection to this profile is open and no other
    operation on it runs; the SessionManager closes the session and serialises this call under its engine
    lock. On Windows an open connection makes the deletion of the database fail (nothing is deleted).

    Checks, all before anything is deleted, each failure leaving every file as it was:
    1. held lock, valid id; `consent` must be exactly True (`data.invalid`, field `consent`);
    2. the public JSON is read strictly (`profile.unavailable`, `profile.damaged`, `storage.io`) and
       `confirmation_name` must be EXACTLY the stored name (no trim, no case folding: `data.invalid`, field
       `confirmation_name`); `password` follows the opening rule: None for a plain profile, the CURRENT password
       for a protected one (`password.policy`); private folder;
    3. the database must be a regular file (missing: `profile.unavailable` — a reference without database is removed
       only on request with `remove_missing_profile_reference`; anything else: `profile.damaged`), nothing may be at
       its journal, WAL or SHM path (`storage.journal_present`: nothing is recovered here), the avatar is a regular
       file or missing, and no file has a second name (hard link: `storage.io`);
    4. `storage.verify_database`: authentication (a wrong or missing password is `profile.credentials`) and the full
       validation with the public currency, read-only only;
    5. the lock, the JSON and the identity (device, file number, size, time) of each file are checked again.
    Then `<id>.db` is deleted: the IRREVERSIBLE point. If that fails the error is `storage.io` and nothing else is
    touched. After it, the avatar and then the JSON are deleted, each after checking again that the database and
    its sidecars are still absent and that the files are those that were checked. Any failure after the database
    is gone is `profile.deletion_incomplete`: the reference is left (completed with `remove_missing_profile_reference`),
    a file that appeared meanwhile is never deleted, nothing is retried or restored.

    Backups, exports and every other file are never read or touched. This is not a secure erasure: the blocks of
    the deleted files may remain on the disk.
    """
    _require_lock(lock)
    _require_profile_id(profile_id)
    if consent is not True:  # only the boolean True: 1, "true" or any other truthy value is not a consent
        raise StorageError("data.invalid", "Invalid field 'consent': it must be exactly True; nothing was deleted.")
    database_path, json_path = _profile_paths(lock, profile_id)
    avatar_path = _avatar_path(lock, profile_id)
    metadata = _read_metadata_strict(json_path, profile_id)
    if not isinstance(confirmation_name, str) or confirmation_name != metadata["name"]:
        raise StorageError("data.invalid", "Invalid field 'confirmation_name': it must be exactly the profile name;"
                                           " nothing was deleted.")
    storage.check_password_choice(password)  # None (plain) or a password that follows the rules, as when opening
    require_private_folder(lock.profiles_dir)
    files = _deletion_identities(database_path, json_path, avatar_path)
    storage.verify_database(database_path, password, expected_currency=metadata["currency_code"], owner=lock.temporary_connections)

    _require_lock(lock)  # right before the irreversible step: still this folder's lock, still the checked files
    if _read_metadata_strict(json_path, profile_id) != metadata or \
            _deletion_identities(database_path, json_path, avatar_path) != files:
        raise StorageError("storage.io", "The profile files changed during the checks; nothing was deleted.")
    try:
        database_path.unlink()
    except OSError as error:
        try:
            still_there = _single_name_identity(database_path) == files[0]
        except StorageError:
            still_there = False
        if still_there:
            raise StorageError("storage.io", "The database could not be deleted (it may be open in another program);"
                                             " nothing was deleted.") from error
        raise StorageError("storage.io", "Deleting the database failed and its state is uncertain: check the profile"
                                         " files before going on; nothing else was deleted.",
                           operation_state="unverified") from error
    # From here on the profile has no database: every error must say so.
    try:
        _delete_public_files(lock, profile_id, metadata, files, database_path, json_path, avatar_path)
    except Exception as error:
        raise StorageError(DELETION_INCOMPLETE, "The profile database was deleted, but its public files could not be "
                                                "removed or checked; files that appeared meanwhile were not touched. "
                                                "Check the profile; its reference can be removed explicitly.") from error


def _deletion_identities(database_path: Path, json_path: Path, avatar_path: Path) -> tuple:
    """(database, JSON, avatar) identities for `delete_profile`, after the checks that make them deletable.

    The database must be a plain regular file and nothing may be at its sidecar paths; the JSON a regular file; the
    avatar a regular file or missing (None). A file with a second name (hard link) is refused: deleting one name
    would not delete the data, and the file could belong to something else too."""
    database_kind = _path_kind(database_path)
    if database_kind == "missing":
        raise StorageError("profile.unavailable", "The database file does not exist; its reference can be removed with"
                                                  " remove_missing_profile_reference. Nothing was deleted.")
    if database_kind == "other":
        raise StorageError("profile.damaged", "The database path is not a regular file; nothing was deleted.")
    for suffix in SQLITE_SIDECAR_SUFFIXES:
        if _path_kind(Path(f"{database_path}{suffix}")) != "missing":
            raise StorageError("storage.journal_present", "SQLite files of the profile (journal, WAL or SHM) exist;"
                                                          " nothing was deleted.")
    if _path_kind(json_path) != "regular":
        raise StorageError("profile.damaged", "The public profile file is not a regular file; nothing was deleted.")
    if _path_kind(avatar_path) == "other":
        raise StorageError("storage.io", "The avatar path is not a regular file; nothing was deleted.")
    return tuple(_single_name_identity(path) for path in (database_path, json_path, avatar_path))


def _single_name_identity(path: Path) -> tuple | None:
    """(device, file number, size, modification time) of a file with exactly one name, or None if it is missing.
    Seen with `os.lstat`; an access error is `storage.io`, never "missing"."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise StorageError("storage.io", "A profile file cannot be inspected; nothing was deleted.") from error
    if info.st_nlink != 1:
        raise StorageError("storage.io", "A profile file has other names (hard links); nothing was deleted.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _delete_public_files(lock: InstanceLock, profile_id: str, metadata: dict, files: tuple, database_path: Path,
                         json_path: Path, avatar_path: Path) -> None:
    """The steps after the database is deleted: the avatar if present, then the JSON, each only after checking that
    the lock is held, the database and its sidecars are still absent (`_require_missing_database`) and the
    JSON and avatar are still the checked files. Then all three paths must be absent."""
    _, json_identity, avatar_identity = files

    def check(avatar_identity_now: tuple | None) -> None:
        _require_lock(lock)
        _require_missing_database(database_path)  # a database or sidecar that came back is never deleted
        if _read_metadata_strict(json_path, profile_id) != metadata or _single_name_identity(json_path) != json_identity:
            raise StorageError("storage.io", "The public profile file changed.")
        if _path_kind(avatar_path) == "other" or _single_name_identity(avatar_path) != avatar_identity_now:
            raise StorageError("storage.io", "The avatar file changed.")

    check(avatar_identity)
    if avatar_identity is not None:
        avatar_path.unlink()
    check(None)  # the avatar is gone now (or never existed)
    json_path.unlink()
    if any(_path_kind(path) != "missing" for path in (database_path, json_path, avatar_path)):
        raise StorageError("storage.io", "A profile file is still present after the deletion.")


def remove_creation_residues(lock: InstanceLock) -> tuple[int, int]:
    """Delete only the leftovers of interrupted creations; return (removed, other staging files left untouched).

    Strict rule: only regular files (never links or folders), directly in `staging/` named
    `pecunia-create-<32 hex>.db` or `pecunia-recover-copy-<32 hex>.db` (and that file's own `-journal`, only together),
    `pecunia-rekey-<32 hex>.db` together with its `-journal` (the journal only with its database, both
    regular files), `pecunia-backup-<32 hex>.pecunia` and `pecunia-upload-<32 hex or 1.0.0 form>.pecunia` (regular
    files with a single link), or directly in `profiles/` named
    `<id>.json.tmp-<32 hex>` or `<id>.png.tmp-<32 hex>` (the latter only if it is also no reparse point).
    These are never a source of truth: the published database is renamed, never copied, and a temporary JSON or PNG is
    renamed into place only after it is complete. A final `<id>.png`, even without JSON or with the flag false, is
    not a temporary file and stays. Everything else stays where it is and is only counted (staging only).
    Call it right after acquiring the lock.
    """
    _require_lock(lock)
    removed = untouched = 0
    # Backup residues must never be found or deleted through a staging folder replaced by a junction.
    # Check the directories before enumeration; checking only each child would follow the junction first.
    for folder in (lock.data_dir, lock.profiles_dir, lock.staging_dir):
        try:
            info = folder.lstat()
        except OSError as error:
            raise StorageError("storage.io", "A residue folder cannot be inspected.") from error
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise StorageError("storage.io", "A residue folder is not a regular private folder.")
        require_private_folder(folder)
    candidates = [(path, STAGING_RESIDUE_FILE) for path in lock.staging_dir.iterdir()]
    candidates += [(path, JSON_TEMPORARY_FILE) for path in lock.profiles_dir.glob("*.json.tmp-*")]
    candidates += [(path, PNG_TEMPORARY_FILE) for path in lock.profiles_dir.glob("*.png.tmp-*")]
    for path, pattern in sorted(candidates):  # sorted: a "...db" comes before its "...db-journal"
        if not os.path.lexists(path):
            continue  # already removed together with its rekey database
        if path.parent == lock.staging_dir and (BACKUP_RESIDUE_FILE.fullmatch(path.name)
                                                or UPLOAD_RESIDUE_FILE.fullmatch(path.name)):
            # Prepared downloads and received uploads live only in memory of the instance that made them; under the
            # instance lock, before the server starts, none is in use.
            require_private_folder(lock.staging_dir)
            info = os.lstat(path)
            if _is_plain_regular_file(info) and info.st_nlink == 1:
                path.unlink()
                removed += 1
            else:
                untouched += 1
        elif pattern is PNG_TEMPORARY_FILE:
            if pattern.fullmatch(path.name) and _is_plain_regular_file(os.lstat(path)):
                path.unlink()
                removed += 1
        elif pattern.fullmatch(path.name) and stat.S_ISREG(os.lstat(path).st_mode):
            if path.parent == lock.staging_dir:
                if path.name.endswith("-journal"):
                    # An isolated journal has no demonstrable associated staging DB.
                    untouched += 1
                else:
                    removed += _remove_rekey_residue(path)
            else:
                path.unlink()
                removed += 1
        elif path.parent == lock.staging_dir and RESTORE_RESIDUE_FILE.fullmatch(path.name):
            pair_removed = _remove_restore_residue(path)
            removed += pair_removed
            untouched += 0 if pair_removed else 1
        elif path.parent == lock.staging_dir and REKEY_RESIDUE_FILE.fullmatch(path.name):
            pair_removed = _remove_rekey_residue(path)
            removed += pair_removed
            untouched += 0 if pair_removed else 1  # a journal left with it is counted on its own line
        elif path.parent == lock.staging_dir:
            untouched += 1
    return removed, untouched


def _remove_restore_residue(database: Path) -> int:
    """Remove a restore residue: only a regular staging database file and its own regular journal.

    Unknown WAL/SHM or ambiguous links retain the pair. Isolated journals are never candidates.
    Keep this separate from the historical create/recovery rules.
    """
    journal = Path(str(database) + "-journal")
    paths = [database, journal] if os.path.lexists(journal) else [database]
    if any(os.path.lexists(Path(str(database) + suffix)) for suffix in ("-wal", "-shm")):
        return 0
    for path in paths:
        info = path.lstat()
        if not _is_plain_regular_file(info) or info.st_nlink != 1:
            return 0
    for path in reversed(paths):
        path.unlink()
    return len(paths)


def _remove_rekey_residue(database: Path) -> int:
    """Remove an unpublished protection copy and its own journal; return how many files were removed (0 = left).

    Both must be regular files (never links or folders): otherwise ownership is not provable and both stay. The
    journal goes first, so an interruption never leaves a journal without its database (which would then stay)."""
    journal = Path(f"{database}-journal")
    if not stat.S_ISREG(os.lstat(database).st_mode):
        return 0
    if os.path.lexists(journal) and not stat.S_ISREG(os.lstat(journal).st_mode):
        return 0
    removed = 0
    if os.path.lexists(journal):
        journal.unlink()
        removed += 1
    database.unlink()
    return removed + 1


def name_key(name: str) -> str:
    """Comparison key of profile names: casefold(NFC(name))."""
    return storage.name_key_for(name)


# Small helpers


def _require_lock(lock: InstanceLock, *, allow_quarantine: bool = False) -> None:
    """The lock object must hold an open handle on THIS data folder's instance.lock, not just claim to."""
    if not isinstance(lock, InstanceLock) or not lock.held:
        raise StorageError("internal", "Profile operations need a held instance lock.")
    try:
        held_file = os.fstat(lock._descriptor)
        lock_file = os.stat(lock.data_dir / LOCK_FILE_NAME)
    except OSError as error:
        raise StorageError("internal", "The instance lock file is no longer available.") from error
    if (held_file.st_dev, held_file.st_ino) != (lock_file.st_dev, lock_file.st_ino):
        raise StorageError("internal", "The lock object does not hold this data folder's lock file.")
    if not allow_quarantine:
        lock.temporary_connections.require_available()


def _profile_paths(lock: InstanceLock, profile_id: str) -> tuple[Path, Path]:
    return lock.profiles_dir / f"{profile_id}.db", lock.profiles_dir / f"{profile_id}.json"


def _all_profile_files(database_path: Path, json_path: Path) -> list[Path]:
    """Every file that would belong to the profile, including SQLite sidecars and the avatar."""
    sidecars = [Path(f"{database_path}{suffix}") for suffix in ("-journal", "-wal", "-shm")]
    return [database_path, json_path, database_path.with_suffix(".png"), *sidecars]


def _avatar_path(lock: InstanceLock, profile_id: str) -> Path:
    return lock.profiles_dir / f"{profile_id}.png"


def _require_profile_id(profile_id: object) -> None:
    """The identifier is checked before any path is built from it (no traversal, no other folder)."""
    if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id):
        raise StorageError("profile.unavailable", "Unknown profile identifier.")


def _is_plain_regular_file(info: os.stat_result) -> bool:
    """A regular file that is not a link and carries no Windows reparse point (junction, cloud placeholder...).

    `os.lstat` reports a symbolic link or a junction as such, but a few other reparse points look like regular
    files; the attribute tells them apart (it is always 0 outside Windows)."""
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    return stat.S_ISREG(info.st_mode) and not reparse


def _path_kind(path: Path) -> str:
    """"missing", "regular" (see `_is_plain_regular_file`) or "other" (folder, link, also dangling, reparse point,
    device...), seen with `os.lstat`, which never follows a link. Only "file not found" counts as missing: any other
    error (access denied...) is `storage.io`, never taken for an absent file."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError as error:
        raise StorageError("storage.io", "A profile file cannot be inspected; nothing was changed.") from error
    return "regular" if _is_plain_regular_file(info) else "other"


def _read_plain_file(path: Path, info: os.stat_result, limit: int | None = None) -> bytes:
    """Read a file just seen by `os.lstat` as `info`, at most `limit + 1` bytes (so an oversized file shows).

    The opened file must be the same file (device and file number) as the one inspected: if a link or another
    file took its place in between, OSError, nothing is returned."""
    with open(path, "rb") as file:
        opened = os.fstat(file.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise OSError(errno.ESTALE, "The file changed while it was being opened")
        return file.read() if limit is None else file.read(limit + 1)


def _usable_avatar(avatar_path: Path) -> bytes | None:
    """The bytes of `<id>.png` if it is a regular file (no link, no reparse point) that passes the avatar check
    now, else None. Never raises for a problem of the image: the GUI falls back to the initials."""
    try:
        info = os.lstat(avatar_path)
        if not _is_plain_regular_file(info):
            return None
        return check_avatar_png(_read_plain_file(avatar_path, info, AVATAR_MAX_BYTES))
    except OSError:
        return None
    except StorageError as error:
        if error.code != "profile.avatar_invalid":
            raise
        return None


def _read_metadata_strict(json_path: Path, profile_id: str) -> dict:
    """The public JSON of ONE profile for an operation on it: `profile.unavailable` if missing,
    `profile.damaged` if not a regular file or invalid, `storage.io` if it cannot be read (never "missing")."""
    try:
        info = os.lstat(json_path)
    except FileNotFoundError:
        raise StorageError("profile.unavailable", "The profile does not exist.") from None
    except OSError as error:
        raise StorageError("storage.io", "The public profile file cannot be inspected.") from error
    if not _is_plain_regular_file(info):
        raise StorageError("profile.damaged", "The public profile file is not a regular file.")
    try:
        content = _read_plain_file(json_path, info)
    except OSError as error:
        raise StorageError("storage.io", "The public profile file cannot be read.") from error
    metadata = _parse_public_json(content, profile_id)
    if metadata is None:
        raise StorageError("profile.damaged", "The public profile file is unreadable or inconsistent.")
    return metadata


def _admit_metadata_change(lock: InstanceLock, profile_id: str) -> tuple[Path, Path, dict]:
    """The checks before changing the public files of an AVAILABLE profile, repeated before each rename: held lock,
    valid id, valid public JSON (`_read_metadata_strict`), database present as a regular file. The database is
    neither opened nor read: its presence is not a proof of financial integrity."""
    _require_lock(lock)
    _require_profile_id(profile_id)
    database_path, json_path = _profile_paths(lock, profile_id)
    metadata = _read_metadata_strict(json_path, profile_id)
    database_kind = _path_kind(database_path)
    if database_kind == "missing":
        raise StorageError("profile.unavailable", "The database file does not exist.")
    if database_kind == "other":
        raise StorageError("profile.damaged", "The database path is not a regular file.")
    return database_path, json_path, metadata


def _require_missing_database(database_path: Path) -> None:
    """For `remove_missing_profile_reference`: nothing at all at the database path nor at its SQLite sidecars."""
    if _path_kind(database_path) != "missing":
        raise StorageError("data.conflict", "The profile database exists, so the reference is not missing; "
                                            "nothing was removed.")
    for suffix in SQLITE_SIDECAR_SUFFIXES:
        if _path_kind(Path(f"{database_path}{suffix}")) != "missing":
            raise StorageError("storage.journal_present", "SQLite files of the profile (journal, WAL or SHM) exist; "
                                                          "nothing was removed.")


def _replace_public_json(lock: InstanceLock, profile_id: str, metadata: dict, changes: dict) -> dict:
    """Publish `<id>.json` with `changes` applied to `metadata` (all other keys kept); return the new metadata.

    Temporary `<id>.json.tmp-<32 hex>` (exclusive create, flush, fsync, closed), then the checks of
    `_admit_metadata_change` again (the JSON must still hold exactly `metadata`), then one `os.replace`. Until the
    replace the previous JSON stays valid; on any error before it only this call's temporary file is
    removed and the error says nothing was changed."""
    _database_path, json_path = _profile_paths(lock, profile_id)
    content = {**metadata, **changes}
    created: list[Path] = []
    try:
        temporary_path = _write_temporary_file(json_path, _public_json_text(content), created)
        if _admit_metadata_change(lock, profile_id)[2] != metadata:
            raise StorageError("storage.io", "The public profile file changed during the operation; "
                                             "nothing was overwritten.")
        os.replace(temporary_path, json_path)
        created.remove(temporary_path)
    except OSError as error:
        _remove_own_files(created, error, owner=lock.temporary_connections)
        raise StorageError("storage.io", "The public profile file could not be written; nothing was changed.") from error
    except BaseException as error:
        _remove_own_files(created, error, owner=lock.temporary_connections)
        raise
    return content


def _entry_from_metadata(lock: InstanceLock, profile_id: str, metadata: dict, database_path: Path) -> ProfileEntry:
    has_avatar = metadata["avatar"] and _usable_avatar(_avatar_path(lock, profile_id)) is not None
    return ProfileEntry(profile_id, "available", metadata["name"], metadata["currency_code"], metadata["created_at"],
                        storage.read_protection(database_path), has_avatar)


def _write_temporary_file(final_path: Path, content: bytes | str, created: list[Path]) -> Path:
    """Write `content` to a NEW file `<final name>.tmp-<32 hex>` next to `final_path` (same folder, so the later
    `os.replace` stays on one volume): exclusive create, flush, fsync, closed on return.

    The file is added to `created` only once the exclusive create has succeeded: if the name is taken, the other
    file is not this call's and is never removed. Text is written as UTF-8 in text mode (the public JSON format)."""
    temporary_path = final_path.with_name(f"{final_path.name}.tmp-{secrets.token_hex(16)}")
    mode, encoding = ("xb", None) if isinstance(content, bytes) else ("x", "utf-8")
    with open(temporary_path, mode, encoding=encoding) as file:  # "x": never reuses an existing file
        created.append(temporary_path)
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    return temporary_path


def _public_json_text(content: dict) -> str:
    """The seven keys of the public JSON v1 in their fixed order."""
    ordered = {key: content[key] for key in ("format", "format_version", "id", "name", "currency_code",
                                             "created_at", "avatar")}
    return json.dumps(ordered, ensure_ascii=False, indent=1)


def _write_public_json(json_path: Path, entry: ProfileEntry, created: list[Path]) -> None:
    """Write a NEW `<id>.json` through a temporary file in the same folder: flush, fsync, then rename.
    Used by creation only: an existing JSON is never overwritten here (see `_replace_public_json` for changes)."""
    content = {
        "format": PROFILE_JSON_FORMAT,
        "format_version": PROFILE_JSON_VERSION,
        "id": entry.id,
        "name": entry.name,
        "currency_code": entry.currency_code,
        "created_at": entry.created_at,
        "avatar": entry.has_avatar,
    }
    temporary_path = _write_temporary_file(json_path, _public_json_text(content), created)
    if os.path.lexists(json_path):  # cannot happen under the lock; checked again so nothing is ever overwritten
        raise StorageError("storage.io", "The public profile file appeared during creation; nothing was overwritten.")
    os.replace(temporary_path, json_path)
    created[created.index(temporary_path)] = json_path


def _write_new_avatar(avatar_path: Path, image: bytes, created: list[Path]) -> None:
    """Write a NEW `<id>.png` during creation, like `_write_public_json`: never over an existing file."""
    temporary_path = _write_temporary_file(avatar_path, image, created)
    if os.path.lexists(avatar_path):
        raise StorageError("storage.io", "The avatar file appeared during creation; nothing was overwritten.")
    os.replace(temporary_path, avatar_path)
    created[created.index(temporary_path)] = avatar_path


def _publish_database(staging_path: Path, database_path: Path) -> None:
    """Rename the validated staging database into place: the last step, after which the profile is available."""
    targets = [database_path, *(Path(f"{database_path}{suffix}") for suffix in ("-journal", "-wal", "-shm"))]
    if any(os.path.lexists(path) for path in targets):  # a stale journal would be applied to the new database
        raise StorageError("storage.io", "The profile database appeared during creation; nothing was overwritten.")
    os.replace(staging_path, database_path)


def _read_public_json(json_path: Path, profile_id: str) -> dict | None:
    """Return the validated public metadata, or None if the file is unreadable or inconsistent (never repaired)."""
    try:
        content = json_path.read_bytes()
    except OSError:
        return None
    return _parse_public_json(content, profile_id)


def _parse_public_json(content: bytes, profile_id: str) -> dict | None:
    """The checks of the public JSON (format version 1) on its bytes; None if anything is wrong."""
    try:
        metadata = json.loads(content.decode("utf-8"))
    except ValueError:  # UnicodeDecodeError is a ValueError too
        return None
    valid = (
        isinstance(metadata, dict)
        and set(metadata) == PROFILE_JSON_KEYS
        and metadata["format"] == PROFILE_JSON_FORMAT
        and type(metadata["format_version"]) is int  # not True, which equals 1 in Python
        and metadata["format_version"] == PROFILE_JSON_VERSION
        and metadata["id"] == profile_id
        and isinstance(metadata["name"], str)
        and metadata["currency_code"] in storage.CURRENCIES
        and isinstance(metadata["created_at"], str)
        and TIMESTAMP.fullmatch(metadata["created_at"]) is not None
        and isinstance(metadata["avatar"], bool)
    )
    if not valid:
        return None
    try:
        # The pattern enforces ASCII and field widths; strptime rejects impossible calendar dates and times
        # without normalizing the input.
        datetime.strptime(metadata["created_at"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    try:
        if normalize_profile_name(metadata["name"]) != metadata["name"]:
            return None
    except StorageError:
        return None
    return metadata


def _remove_own_files(paths: list[Path], error: BaseException, *, owner: storage.TemporaryConnections) -> None:
    """Remove files created by a failed creation, last created first. Never touches anything else.

    A staging database may have its own `-journal` if SQLite stopped mid-transaction: it belongs to that never
    published file and goes with it. A failure to remove is reported, not hidden.
    """
    if owner.blocked:
        error.add_note("Temporary database resources are uncertain; private files were retained.")
        return
    for path in reversed(paths):
        for own_file in (path, Path(f"{path}-journal")) if path.parent.name == "staging" else (path,):
            try:
                if os.path.lexists(own_file):
                    own_file.unlink()
            except OSError as cleanup_error:
                error.add_note(f"Could not remove the temporary file {own_file.name}: {cleanup_error.strerror}")


def read_journal_status(lock: InstanceLock, profile_id: str) -> str:
    """Authenticated caller only: conservative availability, never a hot/cold classifier."""
    _require_lock(lock)  # a missing lock must raise as such, never be reported as an I/O problem
    try:
        # The same rule as for backups: no folder may be a reparse point. Parents are checked before any path below
        # them is used. Permissions are never repaired.
        for folder in (lock.data_dir, lock.profiles_dir):
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return "unknown"
        database, _ = _profile_paths(lock, profile_id)
        if _path_kind(database) != "regular" or database.lstat().st_nlink != 1:
            return "unknown"
        for suffix in ("-wal", "-shm"):
            if _path_kind(Path(str(database) + suffix)) != "missing":
                return "unknown"
        journal = Path(str(database) + "-journal")
        kind = _path_kind(journal)
        if kind == "missing":
            return "absent"
        return "present" if kind == "regular" and journal.lstat().st_nlink == 1 else "unknown"
    except (StorageError, OSError):
        return "unknown"


def maintain_profile_journal(lock: InstanceLock, profile_id: str, connection: sqlcipher3.Connection,
                             *, protected: bool) -> dict:
    """Journal maintenance on the session connection: one explicit write of the database header.

    Changes no financial data and no revision. A confirmed COMMIT is never undone. The SessionManager must stop using
    the connection when the result says close_session.
    """
    _require_lock(lock)
    database, public = _profile_paths(lock, profile_id)
    status = read_journal_status(lock, profile_id)
    if status == "unknown":
        raise StorageError("storage.io", "Maintenance availability cannot be verified.")
    metadata = _read_metadata_strict(public, profile_id)
    main = [row for row in connection.execute("PRAGMA database_list") if row[1] == "main"]
    if len(main) != 1 or Path(main[0][2]) != database or connection.in_transaction:
        raise StorageError("internal", "Maintenance requires the current idle profile connection.")
    storage._validate(connection, encrypted=protected, expected_currency=metadata["currency_code"], full_integrity=True)
    revision = storage.read_revision(connection)
    if status == "absent":
        return dict(outcome="not_needed", committed=False, error_code=None, close_session=False)
    committing = False
    try:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("PRAGMA user_version").fetchone() != (1,):
            raise StorageError("profile.incompatible", "Maintenance requires the current schema version.")
        connection.execute("PRAGMA user_version = 1")
        committing = True
        connection.execute("COMMIT")
    except Exception as primary:
        uncertain = committing
        try:
            storage._rollback_after_error(connection, primary)
        except Exception:
            uncertain = True
        uncertain = uncertain or getattr(connection, "unreliable", False)
        try:
            uncertain = uncertain or connection.in_transaction
        except sqlcipher3.Error:
            uncertain = True
        return dict(outcome="unconfirmed" if uncertain else "rejected", committed=None if uncertain else False,
                    error_code=getattr(primary, "code", "storage.io"), close_session=True)
    try:
        storage._validate(connection, encrypted=protected, expected_currency=metadata["currency_code"], full_integrity=True)
        if storage.read_revision(connection) != revision:
            raise StorageError("profile.damaged", "Maintenance changed the revision.")
        status = read_journal_status(lock, profile_id)
        if status != "absent":
            return dict(outcome="postcondition_failed", committed=True, error_code="storage.journal_present",
                        close_session=status == "unknown")
    except Exception:
        return dict(outcome="postcondition_failed", committed=True, error_code="profile.damaged", close_session=True)
    return dict(outcome="completed", committed=True, error_code=None, close_session=False)


def _utc_timestamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
