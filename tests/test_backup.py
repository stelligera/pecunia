"""Manual backups of synthetic profiles: contention on real files and real terminated child processes."""

import hashlib
import errno
import json
import os
import queue
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

from pecunia import backup, ledger, plans, profiles, storage
from tests.test_avatar import png


CHILD_TIMEOUT = 30  # Local native children normally start in <1 s; allow for a heavily loaded Windows machine.


def stop_child(process):
    """Collect only this test's child, including failures before a checkpoint."""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=CHILD_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=CHILD_TIMEOUT)
    output = process.communicate(timeout=CHILD_TIMEOUT)
    assert process.poll() is not None
    return output


def checkpoint(process, expected, timeout=CHILD_TIMEOUT):
    """Read one checkpoint with a bounded reader; a missing line is a failure, never a skip."""
    lines = queue.Queue()
    reader = threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True)
    reader.start()
    try:
        try:
            line = lines.get(timeout=timeout).strip()
        except queue.Empty:
            raise AssertionError(f"Checkpoint {expected!r} timed out after {timeout} s.") from None
        if line != expected:
            raise AssertionError(f"Checkpoint {expected!r} missing; received {line!r}.")
    except BaseException:
        stop_child(process)
        raise
    finally:
        reader.join(timeout=CHILD_TIMEOUT)
        if reader.is_alive():
            stop_child(process)
            reader.join(timeout=CHILD_TIMEOUT)
            if reader.is_alive():
                raise AssertionError("Checkpoint reader did not stop with its child.")


class ObservedFile:
    """Wrap a real stream only at the selected I/O boundary; keep native handles and close semantics."""
    def __init__(self, file, mode, events):
        self.file, self.mode, self.events = file, mode, events
        self.reads = 0

    def __getattr__(self, name):
        return getattr(self.file, name)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return self.file.__exit__(*args)

    def read(self, size=-1):
        if size <= 0:
            raise AssertionError("Database read must be bounded.")
        self.events.append(("read", size))
        self.reads += 1
        if self.mode == "read-error":
            raise OSError(errno.EIO, "synthetic read failure")
        if self.mode == "early-eof" and self.reads > 1:
            return b""
        if self.mode in {"early-eof", "short-read"}:
            size = min(size, 79)
        return self.file.read(size)

    def flush(self):
        self.events.append(("flush",))
        if self.mode == "flush-error":
            raise OSError(errno.EIO, "synthetic flush failure")
        return self.file.flush()

    def write(self, data):
        if self.mode == "central-write-error" and bytes(data[:4]) == b"PK\x01\x02":
            self.file.write(data[:9])
            self.events.append(("partial central directory",))
            raise OSError(errno.ENOSPC, "synthetic central-directory write failure")
        return self.file.write(data)


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name) / "private"
        self.lock = profiles.acquire_instance_lock(self.data)
        self.addCleanup(self.lock.release)
        self.profile = profiles.create_profile(self.lock, "Profilo sintetico", None, "EUR")
        self.db = self.lock.profiles_dir / f"{self.profile.id}.db"
        self.connection = profiles.open_profile(self.lock, self.profile.id, None)
        self.addCleanup(self.connection.close)

    def run_backup(self):
        with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
            self.assertFalse(self.connection.in_transaction)
            self.assertEqual(result.path.suffix, ".pecunia")
        self.assertFalse(result.path.exists())

    def profile_state(self):
        """No traversal through a link; hash only the fixture's regular public/original files."""
        state = {}
        for folder in (self.data, self.lock.profiles_dir):
            for path in folder.iterdir():
                info = path.lstat()
                if (path.name != "instance.lock" and stat.S_ISREG(info.st_mode)
                        and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    with open(path, "rb") as source:
                        fingerprint = hashlib.file_digest(source, "sha256").hexdigest()
                    state[str(path.relative_to(self.data))] = (fingerprint, info.st_size, info.st_mtime_ns)
        return state

    def assert_refused_unchanged(self, code="storage.io"):
        before = self.profile_state()
        with self.assertRaises(storage.StorageError) as caught:
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection):
                self.fail("A rejected backup was delivered")
        if code is not None:
            self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.profile_state(), before)
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(self.connection.execute("SELECT 1").fetchone(), (1,))
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [])
        return caught.exception

    def test_actual_file_open_read_eof_and_flush_failures(self):
        original = Path.open
        for mode in ("reserve", "source-open", "read-error", "early-eof", "flush-error", "central-write-error"):
            events = []
            def open_file(path, operation="r", *args, **kwargs):
                operation = kwargs.pop("mode", operation)
                if path.parent == self.lock.staging_dir and operation == "xb":
                    if mode == "reserve":
                        events.append(("reserve",))
                        raise PermissionError("synthetic reserve refusal")
                    file = original(path, operation, *args, **kwargs)
                    return ObservedFile(file, mode, events) if mode in {"flush-error", "central-write-error"} else file
                if path == self.db and operation == "rb":
                    if mode == "source-open":
                        events.append(("source-open",))
                        raise PermissionError("synthetic source-open refusal")
                    return ObservedFile(original(path, operation, *args, **kwargs), mode, events)
                return original(path, operation, *args, **kwargs)
            with self.subTest(point=mode), mock.patch.object(Path, "open", open_file):
                # Fingerprinting uses builtin open, independent of the injected Path boundary.
                self.assert_refused_unchanged()
            self.assertTrue(events, mode)

    def test_legal_short_reads_are_consumed_completely(self):
        events = []
        original = Path.open
        def open_file(path, operation="r", *args, **kwargs):
            operation = kwargs.pop("mode", operation)
            file = original(path, operation, *args, **kwargs)
            return ObservedFile(file, "short-read", events) if path == self.db and operation == "rb" else file
        with mock.patch.object(Path, "open", open_file):
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                with zipfile.ZipFile(result.path) as archive:
                    self.assertEqual(hashlib.sha256(archive.read(self.db.name)).hexdigest(), digest(self.db))
        self.assertGreater(len(events), 2)

    def test_actual_zip_write_close_and_fsync_failures(self):
        for point in ("member-write", "member-close", "archive-close", "fsync"):
            events = []
            write = zipfile._ZipWriteFile.write
            close_member = zipfile._ZipWriteFile.close
            close_archive = zipfile.ZipFile.close
            def write_member(member, data):
                if member._zinfo.filename.endswith(".db") and not events:
                    write(member, data[:37])
                    events.append("partial DB write")
                    raise OSError(errno.ENOSPC, "synthetic full disk")
                return write(member, data)
            def member_close(member):
                was_open = not member.closed
                close_member(member)
                if was_open and member._zinfo.filename.endswith(".db") and not events:
                    events.append("member close")
                    raise OSError(errno.EIO, "synthetic member-close failure")
            def archive_close(archive):
                was_open = archive.fp is not None and archive.mode == "w"
                close_archive(archive)
                if was_open and not events:
                    events.append("central-directory close")
                    raise OSError(errno.EIO, "synthetic archive-close failure")
            def fsync(descriptor):
                self.assertTrue(stat.S_ISREG(os.fstat(descriptor).st_mode))
                events.append("fsync")
                raise OSError(errno.EIO, "synthetic fsync failure")
            target, method, replacement = {
                "member-write": (zipfile._ZipWriteFile, "write", write_member),
                "member-close": (zipfile._ZipWriteFile, "close", member_close),
                "archive-close": (zipfile.ZipFile, "close", archive_close),
                "fsync": (os, "fsync", fsync),
            }[point]
            with self.subTest(point=point), mock.patch.object(target, method, replacement):
                self.assert_refused_unchanged()
            self.assertTrue(events)

    def test_actual_archive_reopen_and_member_read_failures(self):
        original = zipfile.ZipFile.open
        constructor = zipfile.ZipFile.__init__
        for point in ("reopen", "member-read"):
            events = []
            def construct(archive, file, mode="r", *args, **kwargs):
                if point == "reopen" and mode == "r":
                    events.append("archive reopen")
                    raise PermissionError("synthetic archive-open failure")
                return constructor(archive, file, mode, *args, **kwargs)
            def member_open(archive, name, mode="r", *args, **kwargs):
                file = original(archive, name, mode, *args, **kwargs)
                if point == "member-read" and archive.mode == "r" and str(name).endswith(".db"):
                    return ObservedFile(file, "read-error", events)
                return file
            with self.subTest(point=point), mock.patch.object(zipfile.ZipFile, "__init__", construct), \
                    mock.patch.object(zipfile.ZipFile, "open", member_open):
                self.assert_refused_unchanged()
            self.assertTrue(events)

    def test_sweep_refuses_replaced_staging_junction(self):
        import _winapi
        staging = self.lock.staging_dir
        saved = self.data / "own-original-staging"
        target = self.data / "controlled-target"
        target.mkdir()
        sentinel = target / ("pecunia-backup-" + "f" * 32 + ".pecunia")
        sentinel.write_bytes(b"foreign to staging")
        staging.rename(saved)
        _winapi.CreateJunction(str(target), str(staging))
        try:
            with self.assertRaises(storage.StorageError):
                profiles.remove_creation_residues(self.lock)
            self.assertEqual(sentinel.read_bytes(), b"foreign to staging")
        finally:
            staging.rmdir()  # Remove only this test's junction, never its target.
            saved.rename(staging)

    def test_native_junctions_sidecar_objects_and_private_acl(self):
        import _winapi
        from tests.test_profiles import broad_allow_aces
        staging = self.lock.staging_dir
        target = self.data / "controlled-junction-target"
        target.mkdir()
        sentinel = target / "sentinel"
        sentinel.write_bytes(b"untouched")
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = Path(str(self.db) + suffix)
            for kind in ("directory", "junction", "dangling-junction"):
                destination = target if kind != "dangling-junction" else self.data / "missing-target"
                if kind == "directory":
                    sidecar.mkdir()
                else:
                    if not destination.exists():
                        destination.mkdir()
                    _winapi.CreateJunction(str(destination), str(sidecar))
                    if kind == "dangling-junction":
                        destination.rmdir()
                try:
                    with self.subTest(suffix=suffix, kind=kind):
                        self.assert_refused_unchanged("storage.journal_present")
                        self.assertTrue(os.path.lexists(sidecar))
                        self.assertEqual(sentinel.read_bytes(), b"untouched")
                finally:
                    sidecar.rmdir()
        own = staging / ("pecunia-backup-" + "e" * 32 + ".pecunia")
        _winapi.CreateJunction(str(target), str(own))
        try:
            self.assertEqual(profiles.remove_creation_residues(self.lock), (0, 1))
            self.assertTrue(own.is_dir())
            self.assertEqual(sentinel.read_bytes(), b"untouched")
        finally:
            own.rmdir()
        self.assertEqual(broad_allow_aces(staging), [])
        subprocess.run(["icacls", str(staging), "/grant", "*S-1-5-32-545:(OI)(CI)(RX)"],
                       check=True, capture_output=True, timeout=CHILD_TIMEOUT)
        try:
            self.assert_refused_unchanged()
        finally:
            subprocess.run(["icacls", str(staging), "/remove:g", "*S-1-5-32-545"],
                           check=True, capture_output=True, timeout=CHILD_TIMEOUT)

    def test_metadata_and_avatar_identity_changes_before_delivery(self):
        public = self.db.with_suffix(".json")
        original_copy = backup._copy_database
        original_public = public.read_bytes()
        for file_kind in ("public", "avatar"):
            if file_kind == "avatar":
                profiles.set_profile_avatar(self.lock, self.profile.id, png(3, 3))
                changed_file = self.db.with_suffix(".png")
                saved = changed_file.read_bytes()
            else:
                changed_file = public
                saved = original_public
            before_db = digest(self.db)
            def copy(*args):
                result = original_copy(*args)
                if file_kind == "public":
                    body = json.loads(saved)
                    body["name"] = "Changed by controlled actor"
                    changed_file.write_text(json.dumps(body), encoding="utf-8")
                else:
                    changed_file.write_bytes(png(4, 4))
                return result
            try:
                with self.subTest(file=file_kind), mock.patch.object(backup, "_copy_database", side_effect=copy):
                    with self.assertRaises(storage.StorageError):
                        self.run_backup()
                self.assertEqual(digest(self.db), before_db)
                self.assertEqual(list(self.lock.staging_dir.iterdir()), [])
            finally:
                changed_file.write_bytes(saved)

    def test_released_lock_at_copy_boundary_retains_ambiguous_temporary(self):
        original = backup._copy_database
        before = self.profile_state()
        def copy(*args):
            result = original(*args)
            self.lock.release()
            return result
        with mock.patch.object(backup, "_copy_database", side_effect=copy):
            with self.assertRaises(storage.StorageError) as caught:
                self.run_backup()
        self.assertTrue(caught.exception.__notes__)
        self.assertEqual(self.profile_state(), before)
        self.assertEqual(len(list(self.lock.staging_dir.iterdir())), 1)
        with profiles.acquire_instance_lock(self.data) as lock:
            self.assertEqual(profiles.remove_creation_residues(lock), (1, 0))

    def test_missing_meta_is_incompatible_without_writing(self):
        self.connection.execute("DROP TABLE meta")
        self.assert_refused_unchanged("profile.incompatible")

    def test_avatar_matrix_preserves_originals(self):
        import _winapi
        from tests.test_profile_metadata import deny_read, allow_read
        avatar = self.db.with_suffix(".png")
        public = self.db.with_suffix(".json")
        image = png(3, 3)
        for case in ("flag-false-orphan", "valid", "missing", "invalid", "oversized", "denied",
                     "directory", "hardlink", "junction"):
            profiles.set_profile_avatar(self.lock, self.profile.id, image)
            if case == "flag-false-orphan":
                body = json.loads(public.read_bytes())
                body["avatar"] = False
                public.write_text(json.dumps(body), encoding="utf-8")
            elif case == "missing":
                avatar.unlink()
            elif case == "invalid":
                avatar.write_bytes(b"invalid synthetic PNG")
            elif case == "oversized":
                avatar.write_bytes(b"x" * (profiles.AVATAR_MAX_BYTES + 1))
            elif case in {"directory", "junction", "hardlink"}:
                avatar.unlink()
                target = self.data / ("avatar-target-" + case)
                if case == "hardlink":
                    target.write_bytes(image)
                    os.link(target, avatar)
                elif case == "directory":
                    avatar.mkdir()
                else:
                    target.mkdir()
                    (target / "sentinel").write_bytes(b"unchanged")
                    _winapi.CreateJunction(str(target), str(avatar))
            db_before, public_before = digest(self.db), public.read_bytes()
            expected = case == "valid"
            expected_warning = () if case in {"valid", "flag-false-orphan"} else ("backup.avatar_omitted",)
            original_avatar = avatar.read_bytes() if case not in {"missing", "directory", "junction"} else None
            if case == "denied":
                deny_read(avatar)
            try:
                with self.subTest(avatar=case):
                    with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                        self.assertEqual(result.warnings, expected_warning)
                        with zipfile.ZipFile(result.path) as archive:
                            manifest = json.loads(archive.read("manifest.json"))
                            self.assertIs(manifest["avatar"], expected)
                            self.assertEqual("avatar.png" in archive.namelist(), expected)
                            if expected:
                                self.assertEqual(archive.read("avatar.png"), image)
                    self.assertEqual(digest(self.db), db_before)
                    self.assertEqual(public.read_bytes(), public_before)
            finally:
                if case == "denied":
                    allow_read(avatar)
                if original_avatar is not None:
                    self.assertEqual(avatar.read_bytes(), original_avatar)
                if case in {"directory", "junction"}:
                    avatar.rmdir()
                elif os.path.lexists(avatar):
                    avatar.unlink()

    def test_orphan_avatar_is_not_read(self):
        self.db.with_suffix(".png").write_bytes(png(3, 3))
        with mock.patch.object(profiles, "_usable_avatar", side_effect=AssertionError("orphan must not be read")):
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                self.assertEqual(result.warnings, ())
                with zipfile.ZipFile(result.path) as archive:
                    self.assertNotIn("avatar.png", archive.namelist())

    def test_invalid_connections_metadata_and_ids(self):
        import sqlcipher3
        for name in (":memory:", ""):
            with closing(sqlcipher3.connect(name)) as connection:
                before = self.profile_state()
                with self.subTest(connection=name), self.assertRaises(storage.StorageError):
                    with backup.create_profile_backup(self.lock, self.profile.id, connection):
                        self.fail("Invalid main database accepted")
                self.assertEqual(connection.execute("SELECT 1").fetchone(), (1,))
                self.assertEqual(self.profile_state(), before)
        closed = profiles.open_profile(self.lock, self.profile.id, None)
        closed.close()
        with self.assertRaises(storage.StorageError):
            with backup.create_profile_backup(self.lock, self.profile.id, closed):
                self.fail("Closed connection accepted")
        self.connection.execute("CREATE TEMP TABLE shadow(x)")
        self.assert_refused_unchanged("internal")
        self.connection.execute("DROP TABLE temp.shadow")
        for identifier in (None, "../foreign", "A" * 32, "a" * 31):
            with self.subTest(identifier=identifier), self.assertRaises(storage.StorageError) as caught:
                with backup.create_profile_backup(self.lock, identifier, self.connection):
                    self.fail("Invalid ID accepted")
            self.assertEqual(caught.exception.code, "profile.unavailable")
        public = self.db.with_suffix(".json")
        original = public.read_bytes()
        for value in (b"{}", b"{malformed", json.dumps({**json.loads(original), "currency_code": "USD"}).encode()):
            public.write_bytes(value)
            try:
                self.assert_refused_unchanged("profile.damaged")
            finally:
                public.write_bytes(original)

    def test_native_incompatible_missing_and_anomalous_database(self):
        for pragma in ("application_id", "user_version"):
            original = self.connection.execute("PRAGMA " + pragma).fetchone()[0]
            self.connection.execute("PRAGMA " + pragma + "=2")
            try:
                with self.subTest(pragma=pragma):
                    self.assert_refused_unchanged("profile.incompatible")
            finally:
                self.connection.execute("PRAGMA " + pragma + "=" + str(original))
        before = self.db.read_bytes()
        for body in (b"", b"short header", before[:-1]):
            self.db.write_bytes(body)
            try:
                self.assert_refused_unchanged("profile.damaged")
            finally:
                self.db.write_bytes(before)
        # The open SQLite handle prevents native rename on Windows. Prove that barrier instead of forcing it.
        with self.assertRaises(PermissionError):
            self.db.rename(self.data / "other-name.db")
        missing = "f" * 32
        public = self.lock.profiles_dir / (missing + ".json")
        metadata = json.loads(self.db.with_suffix(".json").read_bytes())
        metadata["id"] = missing
        public.write_text(json.dumps(metadata), encoding="utf-8")
        with self.assertRaises(storage.StorageError) as caught:
            with backup.create_profile_backup(self.lock, missing, self.connection):
                self.fail("Missing DB accepted")
        self.assertEqual(caught.exception.code, "profile.unavailable")

    def test_fk_and_semantic_validation_refusals(self):
        # Real FK violation in an otherwise schema-valid fixture.
        self.connection.execute("PRAGMA foreign_keys=OFF")
        self.connection.execute("INSERT INTO products(id,group_id,name,name_key,type,position) VALUES (?,?,?,?,'cash',0)",
                                ("1" * 32, "2" * 32, "Synthetic", "synthetic"))
        self.assert_refused_unchanged("profile.damaged")
        self.connection.execute("DELETE FROM products")
        self.connection.execute("PRAGMA foreign_keys=ON")
        connection = self.connection
        for label, query in storage.INVARIANT_QUERIES.items():
            class ViolatingResult:
                def __getattr__(self, name):
                    return getattr(connection, name)
                def execute(self, statement, *args):
                    if statement == query:
                        return mock.Mock(fetchone=lambda: (1,))
                    return connection.execute(statement, *args)
            with self.subTest(invariant=label), self.assertRaises(storage.StorageError) as caught:
                with backup.create_profile_backup(self.lock, self.profile.id, ViolatingResult()):
                    self.fail("Semantic violation accepted")
            self.assertEqual(caught.exception.code, "profile.damaged")
            self.assertFalse(connection.in_transaction)
        for table in storage.NAMED_TABLES:
            class BadName:
                def __getattr__(self, name):
                    return getattr(connection, name)
                def execute(self, statement, *args):
                    if statement == f"SELECT name, name_key FROM {table}":
                        return [("Synthetic", "wrong-comparison-key")]
                    return connection.execute(statement, *args)
            with self.subTest(invariant="I4 " + table), self.assertRaises(storage.StorageError):
                with backup.create_profile_backup(self.lock, self.profile.id, BadName()):
                    self.fail("Invalid comparison key accepted")

    def test_encrypted_member_rejects_missing_and_wrong_password(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        password = "SyntheticPassword-42!"
        profile = profiles.create_profile(self.lock, "Encrypted copy fixture", password, "GBP")
        database = self.lock.profiles_dir / (profile.id + ".db")
        before = digest(database)
        with closing(profiles.open_profile(self.lock, profile.id, password)) as connection:
            with backup.create_profile_backup(self.lock, profile.id, connection) as result:
                self.assertEqual(list(self.lock.staging_dir.iterdir()), [result.path])
                copy = self.data / "synthetic-encrypted-member.db"
                with zipfile.ZipFile(result.path) as archive:
                    copy.write_bytes(archive.read(database.name))
                fingerprint = digest(copy)
                for wrong in (None, "DifferentSyntheticPassword-42!"):
                    with self.subTest(password="absent" if wrong is None else "wrong"), \
                            self.assertRaises(storage.StorageError):
                        storage.open_database(copy, wrong, owner=temporary_connections)
                    self.assertEqual(digest(copy), fingerprint)
                    self.assertFalse(any(os.path.lexists(str(copy) + s) for s in profiles.SQLITE_SIDECAR_SUFFIXES))
                with closing(storage.open_database(copy, password, owner=temporary_connections)) as restored:
                    storage._validate(restored, encrypted=True, expected_currency="GBP", full_integrity=True)
                self.assertEqual(digest(copy), fingerprint)
                self.assertEqual(digest(database), before)

    def test_missing_checkpoint_is_bounded_and_releases_lock(self):
        self.connection.close()
        self.lock.release()
        process = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_backup",
                                    "crash", str(self.data), self.profile.id, "missing"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            checkpoint(process, "ready")  # Prove the child already owns the real profile lock.
            with self.assertRaisesRegex(AssertionError, "never.*timed out"):
                checkpoint(process, "never", timeout=0.2)
            self.assertIsNotNone(process.poll())
            self.assertNotEqual(process.returncode, 0)
        finally:
            stop_child(process)
        with profiles.acquire_instance_lock(self.data) as lock:
            with closing(profiles.open_profile(lock, self.profile.id, None)) as connection:
                self.assertIsInstance(storage.read_revision(connection), int)
            self.assertEqual(profiles.remove_creation_residues(lock), (0, 0))

    def test_real_multiblock_stream_and_native_zip64_structure(self):
        product = "a" * 32
        def seed(connection):
            connection.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'cash',0)",
                               (product, "Synthetic", "synthetic"))
            connection.executemany(
                "INSERT INTO transactions(id,product_id,date,kind,amount_minor,description,note,created_at,updated_at) "
                "VALUES (?,?,'2026-11-26','expense',-3000,'Synthetic',?,'2026-11-26T12:00:00Z','2026-11-26T12:00:00Z')",
                [(f"{index:032x}", product, "x" * 2000) for index in range(1200)])
        storage.write(self.connection, storage.read_revision(self.connection), seed)
        self.assertGreater(self.db.stat().st_size, 2 * backup.BLOCK_SIZE)
        events, writes = [], []
        original = Path.open
        native_write = zipfile._ZipWriteFile.write
        def open_file(path, operation="r", *args, **kwargs):
            operation = kwargs.pop("mode", operation)
            file = original(path, operation, *args, **kwargs)
            return ObservedFile(file, "observe", events) if path == self.db and operation == "rb" else file
        def write(member, data):
            if member._zinfo.filename.endswith(".db"):
                writes.append(len(data))
            return native_write(member, data)
        with mock.patch.object(Path, "open", open_file), mock.patch.object(zipfile._ZipWriteFile, "write", write), \
                mock.patch.object(zipfile, "ZIP64_LIMIT", 1024):
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                with zipfile.ZipFile(result.path) as archive:
                    info = archive.getinfo(self.db.name)
                    self.assertEqual(info.extract_version, 45)
                    self.assertEqual(hashlib.sha256(archive.read(self.db.name)).hexdigest(), digest(self.db))
                    self.assertIsNone(archive.testzip())
                body = result.path.read_bytes()  # Reduced synthetic archive only; product never buffers it.
                self.assertIn(b"PK\x06\x06", body)  # Native ZIP64 end-of-central-directory record.
                with open(result.path, "rb") as file:
                    header = file.read(30)
                    name_size, extra_size = struct.unpack_from("<HH", header, 26)
                    file.read(name_size)
                    extra = file.read(extra_size)
                    self.assertEqual(struct.unpack_from("<H", extra)[0], 1)  # ZIP64 local extra record.
        self.assertTrue(events)
        self.assertGreater(len(writes), 2)
        self.assertLessEqual(max(writes), backup.BLOCK_SIZE)
        self.assertTrue(all(0 < size <= backup.BLOCK_SIZE for _, size in events))
        print(f"[info] Native ZIP64 fixture: DB {self.db.stat().st_size} bytes, archive {len(body)} bytes, "
              f"{len(writes)} DB writes, maximum block {max(writes)} bytes; test-only ZIP64_LIMIT=1024.")

    def test_shared_lock_is_acquired_before_validation(self):
        original = storage._validate
        def validate(connection, **kwargs):
            result = subprocess.run([sys.executable, "-B", "-E", "-s", "-m", "tests.test_backup", "writer", str(self.db)],
                                    capture_output=True, text=True, timeout=CHILD_TIMEOUT)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "blocked", "SHARED must precede validation, not only copying")
            return original(connection, **kwargs)
        with mock.patch.object(storage, "_validate", side_effect=validate):
            self.run_backup()

    def test_rollback_failure_keeps_primary_error_and_reports_uncertainty(self):
        connection = self.connection
        events = []
        class BrokenRollback:
            def __getattr__(self, name):
                return getattr(connection, name)
            def execute(self, statement, *args):
                if statement == "PRAGMA integrity_check":
                    return mock.Mock(fetchall=lambda: [("synthetic damage",)])
                return connection.execute(statement, *args)
            def rollback(self):
                import sqlcipher3
                events.append("rollback attempted")
                raise sqlcipher3.OperationalError("synthetic rollback failure")
        before = self.profile_state()
        try:
            with self.assertRaises(storage.StorageError) as caught:
                with backup.create_profile_backup(self.lock, self.profile.id, BrokenRollback()):
                    self.fail("Result delivered despite failed validation/rollback")
            self.assertEqual(caught.exception.code, "profile.damaged")
            self.assertTrue(caught.exception.__notes__)
            self.assertTrue(connection.in_transaction)  # Uncertainty is explicit; product did not pretend success.
            self.assertEqual(events, ["rollback attempted"])
            self.assertEqual(self.profile_state(), before)
        finally:
            connection.rollback()

    def test_native_open_handle_causes_visible_post_yield_cleanup_failure(self):
        before = self.profile_state()
        handle = None
        try:
            with self.assertRaises(storage.StorageError) as caught:
                with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                    handle = result.path.open("rb")
                    self.assertTrue(zipfile.is_zipfile(handle))
            self.assertEqual(caught.exception.code, "storage.io")
            self.assertIn("verified", str(caught.exception))
            self.assertTrue(result.path.exists())
            self.assertEqual(self.profile_state(), before)
        finally:
            if handle is not None:
                handle.close()
        self.assertEqual(profiles.remove_creation_residues(self.lock), (1, 0))

    def test_all_folder_guards_and_lock_descriptor_identity(self):
        import _winapi
        for attribute in ("data_dir", "profiles_dir", "staging_dir"):
            folder = getattr(self.lock, attribute)
            alias = self.data.parent / ("own-junction-" + attribute)
            _winapi.CreateJunction(str(folder), str(alias))
            setattr(self.lock, attribute, alias)
            try:
                with self.subTest(reparse=attribute), self.assertRaises(storage.StorageError):
                    self.run_backup()
            finally:
                setattr(self.lock, attribute, folder)
                alias.rmdir()
            subprocess.run(["icacls", str(folder), "/grant", "*S-1-5-32-545:(OI)(CI)(RX)"],
                           check=True, capture_output=True, timeout=CHILD_TIMEOUT)
            try:
                with self.subTest(acl=attribute):
                    self.assert_refused_unchanged()
            finally:
                subprocess.run(["icacls", str(folder), "/remove:g", "*S-1-5-32-545"],
                               check=True, capture_output=True, timeout=CHILD_TIMEOUT)
        descriptor = self.lock._descriptor
        sentinel = self.data / "own-descriptor-sentinel"
        sentinel.write_bytes(b"not the instance lock")
        with sentinel.open("rb") as file:
            self.lock._descriptor = file.fileno()
            try:
                self.assert_refused_unchanged("internal")
            finally:
                self.lock._descriptor = descriptor
        self.assertEqual(sentinel.read_bytes(), b"not the instance lock")
        with self.assertRaises(storage.StorageError):
            with backup.create_profile_backup(None, self.profile.id, self.connection):
                self.fail("Missing lock accepted")

    def test_json_junction_and_hardlink_are_refused(self):
        import _winapi
        public = self.db.with_suffix(".json")
        saved = self.data / "own-saved-public.json"
        public.rename(saved)
        target = self.data / "controlled-json-target"
        target.mkdir()
        (target / "sentinel").write_bytes(b"untouched")
        try:
            _winapi.CreateJunction(str(target), str(public))
            try:
                self.assert_refused_unchanged("profile.damaged")
                self.assertEqual((target / "sentinel").read_bytes(), b"untouched")
            finally:
                public.rmdir()
            os.link(saved, public)
            try:
                self.assert_refused_unchanged()
            finally:
                public.unlink()
        finally:
            saved.rename(public)

    def test_replaced_archive_is_preserved_before_delivery_and_cleanup(self):
        original = backup._verify_archive
        sentinel = b"controlled replacement, not owned by backup"
        paths = []
        def verify(path, *args):
            path.rename(self.data / "own-displaced-archive")
            path.write_bytes(sentinel)
            paths.append(path)
            return original(path, *args)
        before = self.profile_state()
        with mock.patch.object(backup, "_verify_archive", side_effect=verify):
            with self.assertRaises(storage.StorageError) as caught:
                self.run_backup()
        self.assertTrue(caught.exception.__notes__)
        self.assertEqual(paths[0].read_bytes(), sentinel)
        for name, value in before.items():
            self.assertEqual(self.profile_state()[name], value)
        # The test, not the product, owns this substituted sentinel and may now remove it.
        paths[0].unlink()

    def test_backup_preserves_auto_rows_and_before_after_snapshots(self):
        from datetime import datetime, UTC, timedelta, timezone
        class FixedInstant(datetime):
            @classmethod
            def now(cls, tz):
                assert tz is UTC
                return cls(2026, 11, 26, 21, 45, 55, tzinfo=UTC)
            def astimezone(self, tz=None):
                return super().astimezone(tz or timezone(timedelta(hours=5, minutes=45)))
        profiles.rename_profile(self.lock, self.profile.id, "É\u1ab0 / test")
        with mock.patch.object(backup, "datetime", FixedInstant):
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as first:
                with zipfile.ZipFile(first.path) as archive:
                    original = json.loads(archive.read("manifest.json"))
                self.assertEqual(first.filename, "backup_e_test_20261127_033055.pecunia")
                self.assertEqual(original["created_at"], "2026-11-26T21:45:55Z")
                def update(connection):
                    connection.execute("UPDATE backup_settings SET auto_enabled=1, frequency='monthly',copies=9,folder='synthetic-only'")
                    connection.execute("INSERT INTO auto_backup_copies VALUES ('synthetic-only','backup_synthetic.pecunia',1,?, '2026-11-26T12:00:00Z')", ("a" * 64,))
                storage.write(self.connection, storage.read_revision(self.connection), update)
                before = self.profile_state()
                revision = storage.read_revision(self.connection)
                with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as second:
                    self.assertEqual(first.filename, second.filename)
                    self.assertNotEqual(first.path, second.path)
                    self.assertTrue(first.path.exists())
                    with zipfile.ZipFile(second.path) as archive:
                        manifest = json.loads(archive.read("manifest.json"))
                        self.assertEqual(len(manifest), 10)
                        self.assertIs(type(manifest["format_version"]), int)
                        self.assertIs(type(manifest["protected"]), bool)
                        self.assertIs(type(manifest["avatar"]), bool)
                        self.assertNotEqual(original["database_sha256"], manifest["database_sha256"])
                        self.assertEqual(manifest["database_sha256"], digest(self.db))
                self.assertEqual(self.profile_state(), before)
                self.assertEqual(storage.read_revision(self.connection), revision)
                self.assertEqual(self.connection.execute("SELECT auto_enabled,frequency,copies,folder FROM backup_settings").fetchone(),
                                 (1, "monthly", 9, "synthetic-only"))
                self.assertEqual(self.connection.execute("SELECT count(*) FROM auto_backup_copies").fetchone(), (1,))

    def test_source_mtime_changes_at_copy_and_delivery_boundaries(self):
        for phase in ("before-copy", "after-copy", "after-verification"):
            info = self.db.stat()
            before = digest(self.db)
            target = "_verify_archive" if phase == "after-verification" else "_copy_database"
            original = getattr(backup, target)
            def call(*args):
                if phase == "before-copy":
                    os.utime(self.db, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000))
                result = original(*args)
                if phase != "before-copy":
                    os.utime(self.db, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000))
                return result
            try:
                with self.subTest(phase=phase), mock.patch.object(backup, target, side_effect=call):
                    with self.assertRaises(storage.StorageError):
                        self.run_backup()
                self.assertEqual(digest(self.db), before)
                self.assertFalse(self.connection.in_transaction)
                self.assertEqual(list(self.lock.staging_dir.iterdir()), [])
            finally:
                os.utime(self.db, ns=(info.st_atime_ns, info.st_mtime_ns))

    def test_actual_post_flush_truncation_and_same_size_change(self):
        original = storage._fsync_file
        for kind in ("truncate", "same-size"):
            reached = []
            def flush(path):
                original(path)
                with open(path, "r+b") as file:
                    reached.append(kind)
                    if kind == "truncate":
                        file.truncate(30)
                    else:
                        # Damage actual member data, not the EOCD comment-length field:
                        # zipfile legitimately tolerates a missing optional ZIP comment.
                        with zipfile.ZipFile(path) as archive:
                            member = archive.getinfo(self.db.name)
                        file.seek(member.header_offset + 26)
                        name_size, extra_size = struct.unpack("<HH", file.read(4))
                        offset = member.header_offset + 30 + name_size + extra_size + member.compress_size // 2
                        file.seek(offset)
                        last = file.read(1)
                        file.seek(offset)
                        file.write(bytes([last[0] ^ 255]))
            with self.subTest(kind=kind), mock.patch.object(storage, "_fsync_file", side_effect=flush):
                self.assert_refused_unchanged()
            self.assertEqual(reached, [kind])

    def test_independent_size_avatar_member_type_and_zip_flag_checks(self):
        profiles.set_profile_avatar(self.lock, self.profile.id, png(3, 3))
        for kind in ("size", "avatar", "symlink-member", "zip-encryption"):
            with self.subTest(kind=kind):
                with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                    with zipfile.ZipFile(result.path) as archive:
                        members = [(i.filename, archive.read(i), i.compress_type) for i in archive.infolist()]
                    manifest = json.loads(dict((name, body) for name, body, _ in members)["manifest.json"])
                    if kind == "size":
                        manifest["database_size"] += 1
                    with zipfile.ZipFile(result.path, "w") as archive:
                        for name, body, compression in members:
                            if name == "manifest.json":
                                body = json.dumps(manifest, ensure_ascii=False).encode()
                            if name == "avatar.png" and kind == "avatar":
                                body = png(4, 4)
                            info = zipfile.ZipInfo(name)
                            info.compress_type = compression
                            if name == "avatar.png" and kind == "symlink-member":
                                info.create_system = 3
                                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                            archive.writestr(info, body)
                    if kind == "zip-encryption":
                        body = bytearray(result.path.read_bytes())
                        central = body.index(b"PK\x01\x02")
                        struct.pack_into("<H", body, central + 8, struct.unpack_from("<H", body, central + 8)[0] | 1)
                        result.path.write_bytes(body)
                    with self.assertRaises(storage.StorageError) as caught:
                        backup._verify_archive(result.path, manifest, png(3, 3))
                    self.assertEqual(caught.exception.code, "backup.verification_failed")

    def test_foreign_library_lock_and_nonregular_database_refused(self):
        import _winapi
        with profiles.acquire_instance_lock(self.data.parent / "other-library") as other:
            before = self.profile_state()
            with self.assertRaises(storage.StorageError):
                with backup.create_profile_backup(other, self.profile.id, self.connection):
                    self.fail("Foreign library lock accepted")
            self.assertEqual(self.profile_state(), before)
        profile = profiles.create_profile(self.lock, "Nonregular fixture", None, "EUR")
        path = self.lock.profiles_dir / (profile.id + ".db")
        saved = self.data / "own-saved-database"
        path.rename(saved)
        target = self.data / "controlled-db-target"
        target.mkdir()
        sentinel = target / "sentinel"
        sentinel.write_bytes(b"untouched")
        try:
            for kind in ("directory", "junction"):
                if kind == "directory":
                    path.mkdir()
                else:
                    _winapi.CreateJunction(str(target), str(path))
                try:
                    with self.subTest(kind=kind), self.assertRaises(storage.StorageError) as caught:
                        with backup.create_profile_backup(self.lock, profile.id, self.connection):
                            self.fail("Nonregular database accepted")
                    self.assertEqual(caught.exception.code, "profile.damaged")
                    self.assertEqual(sentinel.read_bytes(), b"untouched")
                finally:
                    path.rmdir()
        finally:
            saved.rename(path)

    def test_fsync_open_refusal_and_admission_read_permission(self):
        from tests.test_profile_metadata import deny_read, allow_read
        native_open = os.open
        calls = []
        def open_sync(path, flags, *args, **kwargs):
            if str(path).endswith(".pecunia") and flags & os.O_RDWR:
                calls.append("binary sync open")
                raise PermissionError("synthetic synchronization-open refusal")
            return native_open(path, flags, *args, **kwargs)
        with mock.patch.object(os, "open", open_sync):
            self.assert_refused_unchanged()
        self.assertEqual(calls, ["binary sync open"])
        public = self.db.with_suffix(".json")
        before = self.profile_state()
        deny_read(public)
        try:
            with self.assertRaises(storage.StorageError) as caught:
                self.run_backup()
            self.assertEqual(caught.exception.code, "storage.io")
            self.assertFalse(self.connection.in_transaction)
        finally:
            allow_read(public)
        self.assertEqual(self.profile_state(), before)

    def test_additional_output_mutations_refused_before_yield(self):
        profiles.set_profile_avatar(self.lock, self.profile.id, png(3, 3))
        native_verify = backup._verify_archive
        for kind in ("size", "avatar", "member-type", "encryption-flag"):
            def verify(path, manifest, avatar):
                with zipfile.ZipFile(path) as archive:
                    members = [(i.filename, archive.read(i), i.compress_type) for i in archive.infolist()]
                with zipfile.ZipFile(path, "w") as archive:
                    for name, body, compression in members:
                        if kind == "size" and name == "manifest.json":
                            changed = json.loads(body)
                            changed["database_size"] += 1
                            body = json.dumps(changed, ensure_ascii=False).encode()
                        if kind == "avatar" and name == "avatar.png":
                            body = png(4, 4)
                        member = zipfile.ZipInfo(name)
                        member.compress_type = compression
                        if kind == "member-type" and name == "avatar.png":
                            member.create_system = 3
                            member.external_attr = (stat.S_IFLNK | 0o777) << 16
                        archive.writestr(member, body)
                if kind == "encryption-flag":
                    body = bytearray(path.read_bytes())
                    offset = body.index(b"PK\x01\x02")
                    struct.pack_into("<H", body, offset + 8, struct.unpack_from("<H", body, offset + 8)[0] | 1)
                    path.write_bytes(body)
                return native_verify(path, manifest, avatar)
            with self.subTest(kind=kind), mock.patch.object(backup, "_verify_archive", side_effect=verify):
                self.assert_refused_unchanged("backup.verification_failed")

    def test_missing_public_json_is_not_recreated(self):
        public = self.db.with_suffix(".json")
        saved = self.data / "own-missing-json-control"
        public.rename(saved)
        try:
            self.assert_refused_unchanged("profile.unavailable")
            self.assertFalse(public.exists())
        finally:
            saved.rename(public)

    def test_pre_yield_read_error_and_unlink_error_keep_primary(self):
        member_open = zipfile.ZipFile.open
        unlink = Path.unlink
        events = []
        before = self.profile_state()
        def open_member(archive, name, mode="r", *args, **kwargs):
            file = member_open(archive, name, mode, *args, **kwargs)
            if archive.mode == "r" and str(name).endswith(".db"):
                return ObservedFile(file, "read-error", events)
            return file
        def refuse_unlink(path, *args, **kwargs):
            if path.parent == self.lock.staging_dir:
                events.append(("unlink refused",))
                raise PermissionError("synthetic unlink failure")
            return unlink(path, *args, **kwargs)
        with mock.patch.object(zipfile.ZipFile, "open", open_member), mock.patch.object(Path, "unlink", refuse_unlink):
            with self.assertRaises(storage.StorageError) as caught:
                self.run_backup()
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.assertTrue(any(event[0] == "read" for event in events), "the injected EIO read must be reached")
        self.assertTrue(caught.exception.__notes__)
        self.assertEqual(self.profile_state(), before)
        self.assertFalse(self.connection.in_transaction)
        self.assertIn(("unlink refused",), events)
        self.assertEqual(profiles.remove_creation_residues(self.lock), (1, 0))

    def test_native_symlink_availability_and_regular_looking_reparse_guard(self):
        from types import SimpleNamespace
        alias = self.lock.staging_dir / ("pecunia-backup-" + "d" * 32 + ".pecunia")
        target = self.data / "own-symlink-control"
        target.write_bytes(b"untouched")
        try:
            os.symlink(target, alias)
        except OSError as error:
            self.assertEqual(getattr(error, "winerror", None), 1314)
            print("[info] Native file symlink unavailable: Windows privilege 1314; native junction cases and injected file-reparse case executed.")
        else:
            try:
                self.assertEqual(profiles.remove_creation_residues(self.lock), (0, 1))
                self.assertEqual(target.read_bytes(), b"untouched")
            finally:
                alias.unlink()
            print("[info] Native file symlink preserved by sweep.")
        before = digest(self.db)
        lstat = os.lstat
        def reparse(path, *args, **kwargs):
            info = lstat(path, *args, **kwargs)
            if os.fspath(path) == os.fspath(self.db):
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
                                       st_nlink=info.st_nlink)
            return info
        with mock.patch.object(os, "lstat", reparse):
            self.assert_refused_unchanged("profile.damaged")
        self.assertEqual(digest(self.db), before)

    def test_round_trip_plain_and_encrypted(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for password in (None, "SyntheticPassword-42!"):
            with self.subTest(protected=password is not None):
                profile = profiles.create_profile(self.lock, "Sintetico protetto" if password else "Sintetico chiaro", password, "CHF")
                db = self.lock.profiles_dir / f"{profile.id}.db"
                before = digest(db)
                with closing(profiles.open_profile(self.lock, profile.id, password)) as connection:
                    first, second = "1" * 32, "2" * 32
                    def seed(db):
                        db.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'checking',0)",
                                   (first, "First", "first"))
                        db.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'cash',1)",
                                   (second, "Second", "second"))
                        db.execute("UPDATE backup_settings SET frequency='daily', copies=7")
                    storage.write(connection, storage.read_revision(connection), seed)
                    ledger.save_movement(connection, storage.read_revision(connection), product_id=first,
                                         kind="expense", amount_minor=3000, date="2026-11-26", description="Synthetic expense")
                    ledger.save_transfer(connection, storage.read_revision(connection), from_product_id=first,
                                         to_product_id=second, amount_minor=500, date="2026-11-26", description="Synthetic transfer")
                    plans.save_plan(connection, storage.read_revision(connection), product_id=first,
                                    kind="income", amount_minor=2000, date="2026-12-01", description="Synthetic plan")
                    before = digest(db)
                    revision = storage.read_revision(connection)
                    with backup.create_profile_backup(self.lock, profile.id, connection) as result:
                        self.assertFalse(connection.in_transaction)
                        with zipfile.ZipFile(result.path) as archive:
                            self.assertEqual(archive.namelist(), [db.name, "manifest.json"])
                            manifest = json.loads(archive.read("manifest.json"))
                            self.assertEqual(len(manifest), 10)
                            self.assertIs(manifest["protected"], password is not None)
                            self.assertEqual(manifest["currency_code"], "CHF")
                            self.assertEqual(manifest["database_sha256"], before)
                            self.assertEqual(manifest["database_size"], db.stat().st_size)
                            self.assertEqual(hashlib.sha256(archive.read(db.name)).hexdigest(), before)
                            self.assertIsNone(archive.testzip())
                            self.assertEqual(archive.getinfo(db.name).compress_type,
                                             zipfile.ZIP_STORED if password else zipfile.ZIP_DEFLATED)
                            extracted = self.data / "synthetic-copy.db"
                            extracted.write_bytes(archive.read(db.name))
                        with closing(storage.open_database(extracted, password, owner=temporary_connections)) as restored:
                            self.assertEqual(storage.read_revision(restored), revision)
                            self.assertEqual(restored.execute("SELECT count(*) FROM transactions").fetchone(), (3,))
                            self.assertEqual(restored.execute("SELECT count(*) FROM planned").fetchone(), (1,))
                            self.assertEqual(restored.execute("SELECT frequency,copies FROM backup_settings").fetchone(), ("daily", 7))
                        extracted.unlink()
                    self.assertFalse(result.path.exists())
                    self.assertEqual(storage.read_revision(connection), revision)
                self.assertEqual(digest(db), before)

    def test_avatar_included_or_warned_without_repairs(self):
        profiles.set_profile_avatar(self.lock, self.profile.id, png(3, 3))
        avatar = self.db.with_suffix(".png")
        for valid in (True, False):
            if not valid:
                avatar.write_bytes(b"not a PNG")
            original = avatar.read_bytes()
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                with zipfile.ZipFile(result.path) as archive:
                    self.assertEqual("avatar.png" in archive.namelist(), valid)
                self.assertEqual(result.warnings, () if valid else ("backup.avatar_omitted",))
            self.assertEqual(avatar.read_bytes(), original)

    def test_caller_exception_removes_only_own_file(self):
        foreign = self.lock.staging_dir / "foreign.pecunia"
        foreign.write_bytes(b"foreign")
        with self.assertRaisesRegex(ValueError, "caller"):
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                raise ValueError("caller")
        self.assertFalse(result.path.exists())
        self.assertEqual(foreign.read_bytes(), b"foreign")

    def test_caller_transaction_is_preserved(self):
        self.connection.execute("BEGIN")
        self.connection.execute("UPDATE meta SET data_revision = data_revision + 1")
        trace = []
        self.connection.set_trace_callback(trace.append)
        try:
            with self.assertRaises(storage.StorageError):
                self.run_backup()
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(trace, [])
        self.assertTrue(self.connection.in_transaction)
        self.connection.rollback()

    def test_wrong_connection_and_attached_database_refused(self):
        other = profiles.create_profile(self.lock, "Other", None, "EUR")
        with closing(profiles.open_profile(self.lock, other.id, None)) as connection:
            with self.assertRaises(storage.StorageError):
                with backup.create_profile_backup(self.lock, self.profile.id, connection):
                    self.fail("Wrong connection accepted")
        self.connection.execute("ATTACH ':memory:' AS other")
        with self.assertRaises(storage.StorageError):
            self.run_backup()
        self.connection.execute("DETACH other")

    def test_caller_read_transaction_refused_before_sql(self):
        self.connection.execute("BEGIN")
        trace = []
        self.connection.set_trace_callback(trace.append)
        try:
            with self.assertRaises(storage.StorageError):
                self.run_backup()
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(trace, [])
        self.assertTrue(self.connection.in_transaction)
        self.connection.rollback()

    def test_sidecars_refused_before_sql(self):
        for suffix in ("-journal", "-wal", "-shm"):
            path = Path(str(self.db) + suffix)
            path.touch()
            trace = []
            self.connection.set_trace_callback(trace.append)
            try:
                with self.assertRaises(storage.StorageError) as caught:
                    self.run_backup()
                self.assertEqual(caught.exception.code, "storage.journal_present")
                self.assertEqual(trace, [])
                self.assertTrue(path.exists())
            finally:
                self.connection.set_trace_callback(None)
                path.unlink()

    def test_collision_is_never_removed(self):
        occupied = self.lock.staging_dir / ("pecunia-backup-" + "a" * 32 + ".pecunia")
        occupied.write_bytes(b"occupied")
        with mock.patch.object(backup.secrets, "token_hex", return_value="a" * 32):
            with self.assertRaises(storage.StorageError):
                self.run_backup()
        self.assertEqual(occupied.read_bytes(), b"occupied")

    def test_flush_change_is_refused(self):
        def alter(path):
            with path.open("ab") as file:
                file.write(b"changed")
        with mock.patch.object(storage, "_fsync_file", side_effect=alter):
            with self.assertRaises(storage.StorageError):
                self.run_backup()
        self.assertFalse(self.connection.in_transaction)
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [])

    def test_io_failure_cleans_and_preserves_source(self):
        before = digest(self.db)
        for method in ("_copy_database", "_verify_archive"):
            with self.subTest(method=method), mock.patch.object(backup, method, side_effect=PermissionError()):
                with self.assertRaises(storage.StorageError):
                    self.run_backup()
            self.assertFalse(self.connection.in_transaction)
            self.assertEqual(list(self.lock.staging_dir.iterdir()), [])
            self.assertEqual(digest(self.db), before)

    def test_shared_lock_blocks_real_writer_during_copy(self):
        original = backup._copy_database
        def observe(*args):
            result = subprocess.run([sys.executable, "-B", "-E", "-s", "-m", "tests.test_backup",
                                     "writer", str(self.db)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "blocked")
            return original(*args)
        with mock.patch.object(backup, "_copy_database", side_effect=observe):
            self.run_backup()
        result = subprocess.run([sys.executable, "-B", "-E", "-s", "-m", "tests.test_backup",
                                 "writer", str(self.db)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.strip(), "committed")

    def test_full_validation_is_inside_snapshot(self):
        observed = []
        original = storage._validate
        def validate(connection, **kwargs):
            observed.append((connection.in_transaction, kwargs))
            return original(connection, **kwargs)
        with mock.patch.object(storage, "_validate", side_effect=validate):
            self.run_backup()
        self.assertEqual(observed, [(True, dict(encrypted=False, expected_currency="EUR", full_integrity=True))])
        self.connection.execute("PRAGMA user_version=2")
        with self.assertRaises(storage.StorageError):
            self.run_backup()
        self.assertFalse(self.connection.in_transaction)

    def test_crc_hash_manifest_inventory_and_compression_tampering_refused(self):
        original = backup._verify_archive
        for kind in ("data", "manifest", "inventory", "duplicate", "compression"):
            def alter(path, manifest, avatar):
                with zipfile.ZipFile(path) as archive:
                    members = [(info.filename, archive.read(info), info.compress_type) for info in archive.infolist()]
                with zipfile.ZipFile(path, "w") as archive:
                    for name, body, method in members:
                        if kind == "data" and name.endswith(".db"):
                            body = body[:-1] + bytes([body[-1] ^ 1])
                        if kind == "manifest" and name == "manifest.json":
                            body = b"{}"
                        if kind == "compression" and name.endswith(".db"):
                            method = zipfile.ZIP_STORED
                        archive.writestr(name, body, compress_type=method)
                    if kind == "inventory":
                        archive.writestr("foreign", b"x")
                    if kind == "duplicate":
                        # A duplicate must be rejected even with matching bytes.
                        import warnings
                        with warnings.catch_warnings():
                            warnings.simplefilter("ignore", UserWarning)
                            archive.writestr("manifest.json", b"{}")
                return original(path, manifest, avatar)
            with self.subTest(kind=kind), mock.patch.object(backup, "_verify_archive", side_effect=alter):
                with self.assertRaises(storage.StorageError):
                    self.run_backup()
            self.assertEqual(list(self.lock.staging_dir.iterdir()), [])

    def test_cleanup_preserves_replaced_file(self):
        with self.assertRaises(storage.StorageError):
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                result.path.unlink()
                result.path.mkdir()
        self.assertTrue(result.path.is_dir())
        result.path.rmdir()

    def test_sidecar_appearing_during_copy_is_not_removed(self):
        original = backup._copy_database
        journal = Path(str(self.db) + "-journal")
        def copy(*args):
            result = original(*args)
            journal.write_bytes(b"synthetic non-hot journal")
            return result
        try:
            with mock.patch.object(backup, "_copy_database", side_effect=copy):
                with self.assertRaises(storage.StorageError):
                    self.run_backup()
            self.assertTrue(journal.exists())
        finally:
            journal.unlink()

    def test_binary_flush_preserves_control_z(self):
        path = self.lock.staging_dir / "synthetic-binary"
        path.write_bytes(b"synthetic\x1a")
        storage._fsync_file(path)
        self.assertEqual(path.read_bytes(), b"synthetic\x1a")

    def test_streaming_and_zip64(self):
        # Lower block size exercises the same real database across many blocks.
        with mock.patch.object(backup, "BLOCK_SIZE", 128):
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
                with zipfile.ZipFile(result.path) as archive:
                    self.assertGreater(archive.getinfo(self.db.name).extract_version, 20)
                    self.assertEqual(digest(self.db), hashlib.sha256(archive.read(self.db.name)).hexdigest())

    def test_sweep_exact_names_hardlinks_and_directories(self):
        staging = self.lock.staging_dir
        own = staging / ("pecunia-backup-" + "a" * 32 + ".pecunia")
        own.write_bytes(b"incomplete")
        foreign = staging / ("pecunia-backup-" + "b" * 32 + ".zip")
        foreign.write_bytes(b"foreign")
        linked = staging / ("pecunia-backup-" + "c" * 32 + ".pecunia")
        os.link(foreign, linked)
        directory = staging / ("pecunia-backup-" + "d" * 32 + ".pecunia")
        directory.mkdir()
        self.assertEqual(profiles.remove_creation_residues(self.lock), (1, 3))
        self.assertTrue(linked.exists())
        self.assertTrue(directory.is_dir())

    def test_slug_and_single_instant(self):
        from datetime import datetime, UTC
        instant = datetime(2026, 11, 26, 12, 30, tzinfo=UTC)
        for name, expected in (("È\u1ab0 / prova", "e_prova"), ("漢字", "profilo"), ("A" * 100, "a" * 60)):
            self.assertTrue(backup._suggested_name(name, instant).startswith("backup_" + expected + "_"))

    def test_caller_io_error_is_not_reclassified(self):
        error = OSError("synthetic caller error")
        with self.assertRaises(OSError) as caught:
            with backup.create_profile_backup(self.lock, self.profile.id, self.connection):
                raise error
        self.assertIs(caught.exception, error)

    def test_begin_alone_does_not_block_writer(self):
        self.connection.execute("BEGIN")
        try:
            result = subprocess.run([sys.executable, "-B", "-E", "-s", "-m", "tests.test_backup",
                                     "writer", str(self.db)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.stdout.strip(), "committed")
        finally:
            self.connection.rollback()

    def test_reserved_writer_journal_is_refused_without_rollback_of_writer(self):
        process = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_backup",
                                    "reserved", str(self.db)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            checkpoint(process, "reserved")
            journal = Path(str(self.db) + "-journal")
            before = journal.read_bytes()
            with self.assertRaises(storage.StorageError) as caught:
                self.run_backup()
            self.assertEqual(caught.exception.code, "storage.journal_present")
            self.assertEqual(journal.read_bytes(), before)
            self.assertIsNone(process.poll())
        finally:
            try:
                process.communicate("release", timeout=CHILD_TIMEOUT)
            finally:
                stop_child(process)

    def test_verifier_checks_own_stream_independently(self):
        with backup.create_profile_backup(self.lock, self.profile.id, self.connection) as result:
            with zipfile.ZipFile(result.path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                data = archive.read(self.db.name)
            with zipfile.ZipFile(result.path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(self.db.name, data[:-1] + bytes([data[-1] ^ 1]))
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
            with self.assertRaises(storage.StorageError):
                backup._verify_archive(result.path, manifest, None)

    def test_linked_source_is_refused(self):
        alias = self.data / "synthetic-alias.db"
        os.link(self.db, alias)
        with self.assertRaises(storage.StorageError):
            self.run_backup()
        self.assertTrue(alias.exists())

    def test_invalid_or_released_lock_refused(self):
        self.lock.release()
        with self.assertRaises(storage.StorageError):
            self.run_backup()

    def test_sweep_preserves_near_names(self):
        for name in ("PECUNIA-backup-" + "a" * 32 + ".pecunia",
                     "pecunia-backup-" + "a" * 31 + ".pecunia",
                     "pecunia-backup-" + "a" * 32 + ".zip"):
            (self.lock.staging_dir / name).write_bytes(b"foreign")
        self.assertEqual(profiles.remove_creation_residues(self.lock), (0, 3))

    def test_integrity_and_cipher_check_failures_refused(self):
        profile = profiles.create_profile(self.lock, "Cipher fixture", "SyntheticPassword-42!", "EUR")
        with closing(profiles.open_profile(self.lock, profile.id, "SyntheticPassword-42!")) as connection:
            for pragma in ("PRAGMA integrity_check", "PRAGMA cipher_integrity_check"):
                class FaultingConnection:
                    def __getattr__(self, name):
                        return getattr(connection, name)
                    def execute(self, statement, *args):
                        if statement == pragma:
                            return mock.Mock(fetchall=lambda: [("synthetic integrity failure",)])
                        return connection.execute(statement, *args)
                with self.subTest(pragma=pragma), self.assertRaises(storage.StorageError):
                    with backup.create_profile_backup(self.lock, profile.id, FaultingConnection()):
                        self.fail("Invalid integrity accepted")
                self.assertFalse(connection.in_transaction)

    def test_crc_failure_in_own_archive_is_refused(self):
        original = backup._verify_archive
        def corrupt(path, manifest, avatar):
            with zipfile.ZipFile(path) as archive:
                info = archive.getinfo("manifest.json")
                offset = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
            with path.open("r+b") as file:
                file.seek(offset)
                value = file.read(1)
                file.seek(offset)
                file.write(bytes([value[0] ^ 255]))
            return original(path, manifest, avatar)
        with mock.patch.object(backup, "_verify_archive", side_effect=corrupt):
            with self.assertRaises(storage.StorageError):
                self.run_backup()

    def test_primary_error_survives_cleanup_failure(self):
        primary = ValueError("synthetic primary")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("synthetic cleanup")):
            with self.assertRaises(ValueError) as caught:
                with backup.create_profile_backup(self.lock, self.profile.id, self.connection):
                    raise primary
        self.assertIs(caught.exception, primary)
        self.assertTrue(primary.__notes__)
        self.assertEqual(profiles.remove_creation_residues(self.lock), (1, 0))

    def test_real_process_termination_and_startup_sweep(self):
        profiles.create_profile(self.lock, "Crash control profile", None, "USD")
        foreign = self.lock.staging_dir / "foreign.zip"
        foreign.write_bytes(b"foreign staging control")
        originals = self.profile_state()
        self.connection.close()
        self.lock.release()
        before = digest(self.db)
        for stage in ("copy", "verify", "yield"):
            with self.subTest(stage=stage):
                process = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_backup",
                                            "crash", str(self.data), self.profile.id, stage],
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           text=True)
                try:
                    # Child announces a reached checkpoint; EOF or failure never counts as a crash pass.
                    checkpoint(process, stage)
                    process.terminate()
                    process.wait(timeout=30)
                    self.assertNotEqual(process.returncode, 0)
                finally:
                    stop_child(process)
                with profiles.acquire_instance_lock(self.data) as lock:
                    self.assertEqual(digest(self.db), before)
                    self.assertEqual(profiles.remove_creation_residues(lock), (1, 1))
                    self.assertEqual(foreign.read_bytes(), b"foreign staging control")
                    self.assertEqual(self.profile_state(), originals)
                    with closing(profiles.open_profile(lock, self.profile.id, None)) as connection:
                        self.assertIsInstance(storage.read_revision(connection), int)


def child():
    if sys.argv[1] in {"writer", "reserved"}:
        import sqlcipher3
        with closing(sqlcipher3.connect(sys.argv[2], isolation_level=None)) as connection:
            connection.execute("PRAGMA busy_timeout=0")
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("UPDATE meta SET data_revision = data_revision + 1")
                if sys.argv[1] == "reserved":
                    print("reserved", flush=True)
                    sys.stdin.read(1)
                    connection.rollback()
                    return
                connection.execute("COMMIT")
                print("committed", flush=True)
            except sqlcipher3.OperationalError:
                error = sys.exception()
                connection.rollback()
                if error.sqlite_errorcode not in {sqlcipher3.SQLITE_BUSY, sqlcipher3.SQLITE_LOCKED}:
                    raise
                print("blocked", flush=True)
        return
    _, _, data, identifier, stage = sys.argv
    def pause():
        print(stage, flush=True)
        sys.stdin.read(1)
    with profiles.acquire_instance_lock(Path(data)) as lock:
        with closing(profiles.open_profile(lock, identifier, None)) as connection:
            if stage == "missing":
                print("ready", flush=True)
                sys.stdin.read(1)
                return
            if stage == "copy":
                original = zipfile._ZipWriteFile.write
                def write(self, data):
                    count = original(self, data)
                    pause()
                    return count
                zipfile._ZipWriteFile.write = write
            elif stage == "verify":
                original = backup._verify_archive
                def verify(*args):
                    pause()
                    return original(*args)
                backup._verify_archive = verify
            with backup.create_profile_backup(lock, identifier, connection):
                if stage == "yield":
                    pause()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in {"writer", "reserved", "crash"}:
        child()
    else:
        unittest.main()
