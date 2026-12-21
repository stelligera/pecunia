"""Backup upload and download resources, and their size limits tested at a reduced scale."""

from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

from pecunia import backup, file_backups, profiles, storage
from tests.test_avatar import png
from tests.test_backup_inspection import seed_rows


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


class ObservedReader(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.read_sizes = []

    def read(self, size=-1):
        self.read_sizes.append(size)
        return super().read(size)


class MetadataLimitTests(unittest.TestCase):
    def test_central_directory_is_refused_before_the_large_read(self):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            for index in range(20):
                archive.writestr(str(index) + "x" * 80, b"small")
        source = ObservedReader(content.getvalue())
        reader = file_backups._MetadataReader(source, len(source.getvalue()))
        with mock.patch.object(file_backups, "MAX_ZIP_METADATA_BYTES", 2048):
            with self.assertRaises(storage.StorageError) as caught:
                zipfile.ZipFile(reader)
        self.assertEqual(caught.exception.code, backup.INVALID_ARCHIVE)
        self.assertTrue(source.read_sizes)
        self.assertLessEqual(max(source.read_sizes), 2048)

    def test_read_all_is_bounded_before_delegating(self):
        source = ObservedReader(b"x" * 33)
        reader = file_backups._MetadataReader(source, 33)
        with mock.patch.object(file_backups, "MAX_ZIP_METADATA_BYTES", 32):
            with self.assertRaises(storage.StorageError):
                reader.read()
            self.assertEqual(source.read_sizes, [])
            reader.seek(1)
            self.assertEqual(reader.read(), b"x" * 32)
            self.assertEqual(source.read_sizes, [32])

    def test_native_zip64_end_records_and_local_headers_are_accepted(self):
        content = io.BytesIO()
        with mock.patch.object(zipfile, "ZIP64_LIMIT", 64):
            with zipfile.ZipFile(content, "w", allowZip64=True) as archive:
                with archive.open("a" * 32 + ".db", "w", force_zip64=True) as target:
                    target.write(b"x" * 128)
                archive.writestr("manifest.json", b"{}")
        source = ObservedReader(content.getvalue())
        reader = file_backups._MetadataReader(source, len(source.getvalue()))
        with zipfile.ZipFile(reader) as archive:
            self.assertEqual(len(archive.infolist()), 2)
            self.assertEqual(archive.infolist()[0].file_size, 128)
        self.assertIn(b"PK\x06\x06", source.getvalue())

    def test_member_count_is_bounded_before_native_inventory(self):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            for index in range(4):
                archive.writestr(str(index), b"small")
        content.seek(0)
        with mock.patch.object(backup, "_check_members", side_effect=AssertionError("too late")):
            with self.assertRaises(storage.StorageError) as caught:
                file_backups._check_zip_limits(content, len(content.getvalue()))
        self.assertEqual(caught.exception.code, backup.INVALID_ARCHIVE)

    def test_declared_small_member_limits_precede_native_content_reads(self):
        for name, size in (("manifest.json", backup.MANIFEST_MAX_BYTES + 1),
                           ("avatar.png", file_backups.AVATAR_MAX_BYTES + 1)):
            with self.subTest(member=name):
                content = io.BytesIO()
                with zipfile.ZipFile(content, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr("a" * 32 + ".db", b"x")
                    archive.writestr("manifest.json", b"{}" if name != "manifest.json" else b"x" * size)
                    if name == "avatar.png":
                        archive.writestr(name, b"x" * size)
                content.seek(0)
                with self.assertRaises(storage.StorageError) as caught:
                    file_backups._check_zip_limits(content, len(content.getvalue()))
                self.assertEqual(caught.exception.code, backup.INVALID_ARCHIVE)


class BackupResourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="pecunia-file-backups-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = profiles.acquire_instance_lock(self.root / "private")
        self.addCleanup(self.lock.release)

    def new_upload(self):
        upload = file_backups.new_upload(self.lock)
        self.addCleanup(self.close_if_present, upload)
        return upload

    def close_if_present(self, upload):
        if not upload.handle.closed:
            upload.handle.close()
        # Tests intentionally retain uncertain files; TemporaryDirectory owns the
        # whole synthetic fixture and removes it after the instance lock closes.

    def produce(self, password=None, *, avatar=None, zip64=False):
        profile = profiles.create_profile(self.lock, "Synthetic source", password, "CHF", avatar_png=avatar)
        with closing(profiles.open_profile(self.lock, profile.id, password)) as connection:
            seed_rows(connection, 3)
            revision = storage.read_revision(connection)
            if zip64:
                with mock.patch.object(zipfile, "ZIP64_LIMIT", 64):
                    download = file_backups.prepare_download(self.lock, profile.id, connection)
            else:
                download = file_backups.prepare_download(self.lock, profile.id, connection)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(storage.read_revision(connection), revision)
        self.addCleanup(download.close, self.lock)
        return profile, download

    def upload_download(self, download):
        upload = self.new_upload()
        with download.open_reader() as source:
            while block := source.read(file_backups.BLOCK_SIZE):
                upload.write(block)
        upload.finish(self.lock)
        return upload

    def round_trip(self, password):
        profile, download = self.produce(password, avatar=png(4, 3))
        original_db = self.lock.profiles_dir / (profile.id + ".db")
        original_json = original_db.with_suffix(".json")
        originals = digest(original_db), digest(original_json)
        upload = self.upload_download(download)
        uploaded = digest(upload.path)
        inspection = file_backups.inspect_upload(self.lock, upload)
        self.assertEqual((inspection.currency_code, inspection.protected, inspection.has_avatar),
                         ("CHF", password is not None, True))
        restored = backup.restore_profile(self.lock, upload.path, name="Synthetic restored", password=password)
        self.assertNotEqual(restored.id, profile.id)
        self.assertEqual(restored.protected, password is not None)
        with closing(profiles.open_profile(self.lock, restored.id, password)) as connection:
            self.assertEqual(connection.execute("SELECT count(*),sum(amount_minor) FROM transactions").fetchone(),
                             (3, -9000))
            self.assertEqual(connection.execute("SELECT * FROM backup_settings").fetchone(),
                             (1, 0, "weekly", 3, None, None, None, None))
            self.assertEqual(connection.execute("SELECT count(*) FROM auto_backup_copies").fetchone(), (0,))
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual((digest(original_db), digest(original_json)), originals)
        self.assertEqual(digest(upload.path), uploaded)
        self.assertEqual(profiles.read_profile_avatar(self.lock, restored.id), png(4, 3))
        upload.close(self.lock)
        download.close(self.lock)
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [])

    def test_plain_native_round_trip_and_originals_unchanged(self):
        self.round_trip(None)

    def test_protected_native_round_trip_and_originals_unchanged(self):
        self.round_trip("SyntheticBackup-42!")

    def test_native_producer_zip64_archive_survives_preflight(self):
        _, download = self.produce(zip64=True)
        upload = self.upload_download(download)
        self.assertGreater(file_backups.inspect_upload(self.lock, upload).database_size, 0)
        with upload.path.open("rb") as source:
            source.seek(-98, os.SEEK_END)
            self.assertIn(b"PK\x06\x06", source.read())
        upload.close(self.lock)

    def test_declared_database_boundary_is_checked_before_native_inspection(self):
        _, download = self.produce()
        upload = self.upload_download(download)
        with zipfile.ZipFile(upload.path) as archive:
            size = next(member.file_size for member in archive.infolist() if member.filename.endswith(".db"))
        with mock.patch.object(file_backups, "MAX_DATABASE_BYTES", size - 1):
            with mock.patch.object(backup, "inspect_backup", side_effect=AssertionError("must be bounded first")):
                with self.assertRaises(storage.StorageError) as caught:
                    file_backups.inspect_upload(self.lock, upload)
        self.assertEqual(caught.exception.code, backup.INVALID_ARCHIVE)
        with mock.patch.object(file_backups, "MAX_DATABASE_BYTES", size):
            self.assertEqual(file_backups.inspect_upload(self.lock, upload).database_size, size)
        upload.close(self.lock)

    def test_inspection_does_not_open_sqlite(self):
        _, download = self.produce()
        upload = self.upload_download(download)
        with mock.patch.object(storage, "open_database", side_effect=AssertionError("inspection is metadata only")):
            self.assertFalse(file_backups.inspect_upload(self.lock, upload).protected)
        upload.close(self.lock)

    def test_wrong_password_and_name_conflict_preserve_upload_for_explicit_retry(self):
        _, download = self.produce("SyntheticBackup-42!")
        upload = self.upload_download(download)
        file_backups.inspect_upload(self.lock, upload)
        before = digest(upload.path)
        for name, password, code in (("Synthetic source", "SyntheticBackup-42!", "profile.name_conflict"),
                                     ("Restored", "IncorrectPassword-42!", "backup.password")):
            with self.subTest(code=code), self.assertRaises(storage.StorageError) as caught:
                backup.restore_profile(self.lock, upload.path, name=name, password=password)
            self.assertEqual(caught.exception.code, code)
            upload.check(self.lock)
            self.assertEqual(digest(upload.path), before)
        self.assertEqual(len(profiles.list_profiles(self.lock)), 1)
        upload.close(self.lock)

    def test_upload_requires_finish_and_can_clean_partial_receive(self):
        upload = self.new_upload()
        upload.write(b"partial")
        with self.assertRaises(storage.StorageError):
            file_backups.inspect_upload(self.lock, upload)
        upload.close(self.lock)
        upload.close(self.lock)
        self.assertTrue(upload.handle.closed)
        self.assertFalse(upload.path.exists())

    def test_upload_size_boundary_is_enforced_during_write(self):
        upload = self.new_upload()
        with mock.patch.object(file_backups, "MAX_BACKUP_UPLOAD", 8):
            upload.write(b"1234")
            upload.write(b"5678")
            with self.assertRaises(storage.StorageError):
                upload.write(b"9")
            upload.finish(self.lock)
        self.assertEqual(upload.path.stat().st_size, 8)
        upload.close(self.lock)

    def test_upload_rejects_an_unbounded_receive_block_before_writing(self):
        upload = self.new_upload()
        with mock.patch.object(file_backups, "BLOCK_SIZE", 8):
            with self.assertRaises(storage.StorageError):
                upload.write(b"x" * 9)
        upload.handle.flush()
        self.assertEqual(upload.path.stat().st_size, 0)
        upload.close(self.lock)

    def test_empty_or_invalid_archive_is_never_inspectable(self):
        for content in (b"", b"not a backup"):
            with self.subTest(empty=not content):
                upload = self.new_upload()
                if content:
                    upload.write(content)
                    upload.finish(self.lock)
                    operation = lambda: file_backups.inspect_upload(self.lock, upload)
                else:
                    operation = lambda: upload.finish(self.lock)
                with self.assertRaises(storage.StorageError):
                    operation()
                upload.close(self.lock)

    def test_completed_upload_change_is_refused(self):
        upload = self.new_upload()
        upload.write(b"complete")
        upload.finish(self.lock)
        with upload.path.open("ab") as writer:
            writer.write(b"changed")
        with self.assertRaises(storage.StorageError) as caught:
            upload.check(self.lock)
        self.assertEqual(caught.exception.code, "storage.io")
        upload.close(self.lock)

    def test_replaced_upload_path_is_retained(self):
        upload = self.new_upload()
        upload.write(b"complete")
        upload.finish(self.lock)
        replacement = self.root / "own-replacement"
        replacement.write_bytes(b"unrelated synthetic file")
        os.replace(replacement, upload.path)
        with self.assertRaises(storage.StorageError):
            upload.close(self.lock)
        self.assertEqual(upload.path.read_bytes(), b"unrelated synthetic file")

    def test_quarantine_closes_upload_handle_but_retains_file(self):
        upload = self.new_upload()
        upload.write(b"partial")
        self.lock.temporary_connections.blocked = True
        with self.assertRaises(storage.StorageError):
            upload.close(self.lock)
        self.assertTrue(upload.handle.closed)
        self.assertTrue(upload.path.exists())

    def test_upload_cleanup_io_failure_retains_file_and_is_reported(self):
        upload = self.new_upload()
        upload.write(b"partial")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("synthetic private path")):
            with self.assertRaises(storage.StorageError) as caught:
                upload.close(self.lock)
        self.assertNotIn("synthetic private path", str(caught.exception))
        self.assertTrue(upload.path.exists())
        upload.close(self.lock)

    def test_download_is_readable_after_connection_closes_and_cleanup_is_idempotent(self):
        _, download = self.produce()
        # produce closed the original connection; download still owns its file.
        self.assertGreater(download.path.stat().st_size, 0)
        self.assertTrue(download.filename.endswith(".pecunia"))
        self.assertEqual(backup.inspect_backup(self.lock, download.path).name, "Synthetic source")
        with download.open_reader() as reader:
            self.assertEqual(reader.read(4), b"PK\x03\x04")
        self.assertEqual(download.size, download.path.stat().st_size)
        download.close(self.lock)
        download.close(self.lock)
        self.assertFalse(download.path.exists())

    def test_download_reader_refuses_changed_prepared_file(self):
        _, download = self.produce()
        with download.path.open("ab") as writer:
            writer.write(b"synthetic alteration")
        with self.assertRaises(storage.StorageError) as caught:
            download.open_reader()
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertTrue(download.path.exists())

    def test_download_reader_rechecks_the_actual_open_handle(self):
        _, download = self.produce()
        other = self.root / "own-unrelated-file"
        other.write_bytes(b"unrelated synthetic bytes")
        handle = other.open("rb")
        # Inject only the file-open race: the path check still sees the genuine
        # backup, but the returned descriptor belongs to another real file.
        with mock.patch.object(Path, "open", return_value=handle):
            with self.assertRaises(storage.StorageError):
                download.open_reader()
        self.assertTrue(handle.closed)
        self.assertTrue(download.path.exists())

    def test_quarantined_download_finalizes_context_once_and_retains_file(self):
        _, download = self.produce()
        self.lock.temporary_connections.blocked = True
        with self.assertRaises(storage.StorageError):
            download.close(self.lock)
        self.assertTrue(download.path.exists())
        self.assertIsNone(download._context.gen.gi_frame)
        download.close(self.lock)

    def test_wrong_lock_does_not_release_owned_resource(self):
        upload = self.new_upload()
        upload.write(b"partial")
        with self.assertRaises(storage.StorageError):
            upload.close(object())
        self.assertFalse(upload.handle.closed)
        self.assertTrue(upload.path.exists())
        upload.close(self.lock)


class UploadResidueTests(unittest.TestCase):
    """A received backup left by a crash is removed at the next start, and nothing else is."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data_dir = Path(self.temp.name) / "private"

    def test_uploads_get_distinct_exclusive_names_that_the_start_recognises(self):
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            first, second = file_backups.new_upload(lock), file_backups.new_upload(lock)
            try:
                self.assertNotEqual(first.path, second.path)
                for upload in (first, second):
                    self.assertEqual(upload.path.parent, lock.staging_dir)
                    self.assertRegex(upload.path.name, r"\Apecunia-upload-[0-9a-f]{32}\.pecunia\Z")
                    self.assertTrue(profiles.UPLOAD_RESIDUE_FILE.fullmatch(upload.path.name))
                # An existing file of the same name is never opened: creation is exclusive.
                occupied = lock.staging_dir / ("pecunia-upload-" + "a" * 32 + ".pecunia")
                occupied.write_bytes(b"synthetic occupant")
                with mock.patch.object(file_backups.secrets, "token_hex", return_value="a" * 32):
                    with self.assertRaises(storage.StorageError) as refused:
                        file_backups.new_upload(lock)
                self.assertEqual(refused.exception.code, "storage.io")
                self.assertEqual(occupied.read_bytes(), b"synthetic occupant")
            finally:
                for upload in (first, second):
                    upload.close(lock)

    def test_upload_left_by_an_abrupt_end_is_removed_at_the_next_start(self):
        # A real child process receives part of a synthetic plain backup and ends without any cleanup (os._exit), as
        # after a crash or power loss: only the operating system releases its instance lock.
        script = ("import os, sys; from pathlib import Path; from pecunia import file_backups, profiles; "
                  "lock = profiles.acquire_instance_lock(Path(sys.argv[1])); upload = file_backups.new_upload(lock); "
                  "upload.write(b'synthetic plain profile copy'); upload.handle.flush(); "
                  "print(upload.path.name, flush=True); os._exit(0)")
        child = subprocess.run([sys.executable, "-B", "-E", "-s", "-c", script, str(self.data_dir)],
                               cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60)
        self.assertEqual((child.returncode, child.stderr), (0, ""))
        name = child.stdout.strip()
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            residue = lock.staging_dir / name
            self.assertEqual(residue.read_bytes(), b"synthetic plain profile copy")
            self.assertEqual(profiles.remove_creation_residues(lock), (1, 0))
            self.assertFalse(residue.exists())

    def test_sweep_removes_new_and_1_0_0_uploads_only_under_the_strict_rule(self):
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            staging = lock.staging_dir
            removed = [staging / ("pecunia-upload-" + "b" * 32 + ".pecunia"),
                       staging / "pecunia-upload-k3_9xq0a.pecunia"]  # the tempfile.mkstemp form of Pecunia 1.0.0
            kept = [staging / name for name in (
                "pecunia-upload-" + "b" * 31 + ".pecunia", "pecunia-upload-" + "c" * 33 + ".pecunia",
                "pecunia-upload-k3_9xq0.pecunia", "pecunia-upload-k3_9xq0ab.pecunia",
                # Upper case: distinct names here, because Windows compares file names without case.
                "pecunia-upload-Q7_2MN4Z.pecunia", "PECUNIA-upload-" + "9" * 32 + ".pecunia", "pecunia-upload-" + "b" * 32 + ".zip",
                "pecunia-upload-k3_9xq0a.pecunia.part", "pecunia-upload-" + "d" * 32 + ".db")]
            for path in removed + kept:
                path.write_bytes(b"synthetic")
            linked = staging / ("pecunia-upload-" + "e" * 32 + ".pecunia")
            os.link(kept[0], linked)  # a second name for another file is never deleted
            folder = staging / ("pecunia-upload-" + "f" * 32 + ".pecunia")
            folder.mkdir()
            self.assertEqual(profiles.remove_creation_residues(lock), (2, len(kept) + 2))
            self.assertFalse(any(path.exists() for path in removed))
            self.assertTrue(all(path.read_bytes() == b"synthetic" for path in kept + [linked]))
            self.assertTrue(folder.is_dir())


if __name__ == "__main__":
    unittest.main()
