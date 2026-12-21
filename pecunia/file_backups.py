"""Temporary backup files of one HTTP request: an uploaded archive to inspect or restore, or a backup to download.

Callers hold the engine lock while they create and clean up these files. The upload limit allows encrypted profiles
of several GiB plus the archive overhead. The separate limit on the database inside the archive allows a plain
profile that compresses well, without a compression-ratio rule. Both are limits of the HTTP transfer; they do not
change the backup format or the size of a download.
"""

from __future__ import annotations

import os
import secrets
import sys
import zipfile
from pathlib import Path
from typing import BinaryIO

from pecunia import backup, profiles
from pecunia.avatar import AVATAR_MAX_BYTES
from pecunia.storage import StorageError


MAX_BACKUP_UPLOAD = 8 * 1024**3
MAX_DATABASE_BYTES = 16 * 1024**3
MAX_ZIP_METADATA_BYTES = 1024**2
BLOCK_SIZE = backup.BLOCK_SIZE


class _MetadataReader:
    """File wrapper that limits every read made while `zipfile.ZipFile` opens the archive.

    zipfile reads the whole declared central directory before it exposes the members, so checking `infolist()`
    afterwards would be too late to stop a huge allocation. zipfile itself still parses the end records, ZIP64,
    name encodings and every other structure.
    """

    def __init__(self, source: BinaryIO, size: int):
        self.source = source
        self.size = size

    def tell(self):
        return self.source.tell()

    def seek(self, offset, whence=0):
        return self.source.seek(offset, whence)

    def read(self, size=-1):
        if size is None or size < 0:
            size = max(0, self.size - self.source.tell())
        if size > MAX_ZIP_METADATA_BYTES:
            raise StorageError(backup.INVALID_ARCHIVE, "Backup ZIP metadata exceeds the upload limit.")
        return self.source.read(size)


def _same_lock(expected, actual) -> None:
    if actual is not expected:
        raise StorageError("internal", "Backup resources need their owning instance lock.")


class BackupUpload:
    """One uploaded archive, written to a file created exclusively in `staging/`. It is used only after
    `finish` and inspection.

    `write` only writes bytes and does not need the engine lock; every other method must be called with the engine
    lock held. Closing the file is always safe, but deleting it still requires the instance lock and a check that
    the path is still the file this object created.
    """

    def __init__(self, lock, path: Path, handle: BinaryIO, identity: tuple):
        self.path = path
        self.handle = handle
        self.finished = False
        self._lock = lock
        self._identity = identity
        self._signature = None
        self._written = 0
        self._removed = False

    def write(self, block: bytes) -> None:
        if self.finished or self.handle.closed:
            raise StorageError("internal", "The backup upload is no longer writable.")
        if len(block) > BLOCK_SIZE or self._written + len(block) > MAX_BACKUP_UPLOAD:
            raise StorageError("data.invalid", "The backup upload exceeds the transport limit.")
        try:
            if self.handle.write(block) != len(block):
                raise StorageError("storage.io", "The backup upload was written incompletely.")
        except OSError:
            raise StorageError("storage.io", "The backup upload could not be written.") from None
        self._written += len(block)

    def _owned_signature(self, lock) -> tuple:
        _same_lock(self._lock, lock)
        backup._folders(lock)
        signature = backup._signature(self.path)
        if signature[:2] != self._identity:
            raise StorageError("storage.io", "The backup upload identity changed; the file was retained.")
        return signature

    def finish(self, lock) -> None:
        """Close the completed file before inspection; an open file is never inspected or restored."""
        if self.finished or self.handle.closed:
            raise StorageError("internal", "The backup upload is no longer writable.")
        self._owned_signature(lock)
        try:
            self.handle.flush()
            opened = backup._opened_signature(self.handle)
            self.handle.close()
        except OSError:
            raise StorageError("storage.io", "The backup upload could not be completed.") from None
        signature = self._owned_signature(lock)
        if signature != opened or not 0 < signature[2] <= MAX_BACKUP_UPLOAD:
            raise StorageError("data.invalid", "The backup upload is incomplete or exceeds the transport limit.")
        self._signature = signature
        self.finished = True

    def check(self, lock) -> tuple:
        """Check that the completed upload is still the same file before inspection or restoration."""
        if not self.finished:
            raise StorageError("internal", "The backup upload is incomplete.")
        signature = self._owned_signature(lock)
        if signature != self._signature:
            raise StorageError("storage.io", "The completed backup upload changed; the file was retained.")
        return signature

    def close(self, lock) -> None:
        """Delete only this object's file; keep it when its identity or ownership cannot be confirmed."""
        _same_lock(self._lock, lock)
        try:
            if not self.handle.closed:
                self.handle.close()
            if self._removed:
                return
            self._owned_signature(lock)
            self.path.unlink()
            self._removed = True
        except OSError:
            raise StorageError("storage.io", "The backup upload could not be removed; its file was retained.") from None


def new_upload(lock: profiles.InstanceLock) -> BackupUpload:
    """Create one temporary file exclusively in the existing private `staging/` folder.

    The name `pecunia-upload-<32 hex>.pecunia` is the one profiles.remove_creation_residues() recognises, so an upload
    left by a crash or power loss is removed at the next start, like an interrupted backup. Exclusive creation ("x")
    never opens an existing file, so two uploads can never share one.
    """
    backup._folders(lock)
    path = lock.staging_dir / f"pecunia-upload-{secrets.token_hex(16)}.pecunia"
    handle = None
    try:
        handle = path.open("xb")
        info = os.fstat(handle.fileno())
        return BackupUpload(lock, path, handle, (info.st_dev, info.st_ino))
    except OSError:
        if handle is not None:
            handle.close()
        # A reservation whose identity could not be established is preserved.
        raise StorageError("storage.io", "A private backup upload could not be reserved.") from None


def _check_zip_limits(handle: BinaryIO, size: int) -> None:
    with backup._reading_zip(), zipfile.ZipFile(_MetadataReader(handle, size), "r") as archive:
        members = archive.infolist()
        if len(members) > 3:
            raise StorageError(backup.INVALID_ARCHIVE, "The backup contains too many ZIP members.")
        database, manifest, avatar = backup._check_members(members)
        if not 0 < database.file_size <= MAX_DATABASE_BYTES:
            raise StorageError(backup.INVALID_ARCHIVE, "The backup database exceeds the upload limit.")
        if not 0 < manifest.file_size <= backup.MANIFEST_MAX_BYTES:
            raise StorageError(backup.INVALID_ARCHIVE, "The backup manifest exceeds the upload limit.")
        if avatar is not None and not 0 < avatar.file_size <= AVATAR_MAX_BYTES:
            raise StorageError(backup.INVALID_ARCHIVE, "The backup avatar exceeds the upload limit.")


def inspect_upload(lock: profiles.InstanceLock, upload: BackupUpload) -> backup.BackupInspection:
    """Inspect an uploaded archive with the limits of the HTTP transfer, then with the backup inspection.

    The declared database size is limited before anything is extracted. `backup` then counts the real decompressed
    bytes in blocks, refuses any mismatch and checks the digest, the CRC and the SQLite header. There is no
    project ZIP parser and no compression-ratio rule.
    """
    admitted = upload.check(lock)
    try:
        with upload.path.open("rb") as handle:
            if backup._opened_signature(handle) != admitted:
                raise StorageError("storage.io", "The backup upload changed while opening.")
            _check_zip_limits(handle, admitted[2])
            if backup._opened_signature(handle) != admitted:
                raise StorageError("storage.io", "The backup upload changed during ZIP checks.")
    except OSError:
        raise StorageError("storage.io", "The backup upload could not be inspected.") from None
    upload.check(lock)
    result = backup.inspect_backup(lock, upload.path)
    upload.check(lock)
    return result


class BackupDownload:
    """A prepared backup file kept until the HTTP response has been sent. Sending it does not use SQLite."""

    def __init__(self, lock, context, result: backup.ProfileBackup):
        self.path = result.path
        self.filename = result.filename
        self.warnings = result.warnings
        self._lock = lock
        self._context = context
        self._closed = False
        self._signature = backup._signature(result.path)
        self.size = self._signature[2]

    def open_reader(self) -> BinaryIO:
        """Open the prepared file for sending, without using the engine."""
        if self._closed:
            raise StorageError("internal", "The backup download is already closed.")
        handle = None
        try:
            if backup._signature(self.path) != self._signature:
                raise StorageError("storage.io", "The prepared backup download changed.")
            handle = self.path.open("rb")
            if (backup._opened_signature(handle) != self._signature
                    or backup._signature(self.path) != self._signature):
                raise StorageError("storage.io", "The prepared backup download changed while opening.")
            return handle
        except (OSError, StorageError):
            if handle is not None:
                handle.close()
            raise StorageError("storage.io", "The prepared backup download could not be opened safely.") from None

    def close(self, lock) -> None:
        """End the backup context exactly once, with the engine lock held by the caller.

        It is ended now even when the session is being shut down: the backup context itself refuses an unsafe
        deletion and keeps its file. No later finalizer retries the cleanup outside the engine lock.
        """
        _same_lock(self._lock, lock)
        if not self._closed:
            self._closed = True
            self._context.__exit__(None, None, None)


def prepare_download(lock: profiles.InstanceLock, profile_id: str, connection) -> BackupDownload:
    """Create a backup of the open profile for download; its read transaction ends before this returns."""
    context = backup.create_profile_backup(lock, profile_id, connection)
    result = context.__enter__()
    try:
        return BackupDownload(lock, context, result)
    except BaseException:
        context.__exit__(*sys.exc_info())
        raise
