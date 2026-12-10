"""Tests of the read-only inspection of backup archives (`backup.inspect_backup`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -m unittest tests.test_backup_inspection -v

Archives are produced by the real backup function (`backup.create_profile_backup`) on synthetic profiles and copied into
a "user" folder, as a user would keep them. Invalid variants are rebuilt with `zipfile`, or, only where `zipfile`
cannot write the anomaly, by patching bytes of a copy in this test (`patch_member`). Every refusal checks that the
archive and the data folder are byte for byte unchanged. Fault injection (mock) is used only at a declared I/O
boundary, never in place of `inspect_backup` or of a validator; each such test says so.
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import shutil
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import unicodedata
import unittest
import warnings
import zlib
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

from pecunia import backup, profiles, storage
from pecunia.storage import StorageError
from tests.test_avatar import chunk, png
from tests.test_profiles import fingerprint

WINDOWS = sys.platform == "win32"
INVALID = "backup.invalid_archive"
AVATAR = png(4, 3)
if WINDOWS:
    import _winapi


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def members_of(path: Path) -> list[tuple[zipfile.ZipInfo, bytes]]:
    """Test-only: every member with its bytes (small fixtures)."""
    with zipfile.ZipFile(path) as archive:
        return [(info, archive.read(info)) for info in archive.infolist()]


def write_zip(path: Path, entries: list[tuple[str | zipfile.ZipInfo, bytes, int]]) -> Path:
    """A new archive with these members, written by `zipfile` itself: (name or ZipInfo, data, method)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)  # duplicate names are written on purpose in some tests
        with zipfile.ZipFile(path, "w") as archive:
            for name, data, method in entries:
                archive.writestr(name, data, compress_type=method)
    return path


def central_records(data: bytes) -> list[tuple[int, int, str]]:
    """Test-only walk of the central directory: (record offset, local header offset, name) per member."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        position = archive.start_dir
        count = len(archive.infolist())
    records = []
    for _ in range(count):
        assert data[position:position + 4] == b"PK\x01\x02"
        name_size, extra_size, comment_size = struct.unpack_from("<HHH", data, position + 28)
        local = struct.unpack_from("<I", data, position + 42)[0]
        name = data[position + 46:position + 46 + name_size].decode("cp437")
        records.append((position, local, name))
        position += 46 + name_size + extra_size + comment_size
    return records


def patch_member(path: Path, name: str, *, flags: int | None = None, method: int | None = None,
                 sizes: tuple[int, int] | None = None, new_name: bytes | None = None,
                 local_name: bytes | None = None) -> None:
    """Test-only: rewrite fields of one member in BOTH its local header and its central record (same length)."""
    data = bytearray(path.read_bytes())
    for central, local, member in central_records(bytes(data)):
        if member != name:
            continue
        assert data[local:local + 4] == b"PK\x03\x04"
        if flags is not None:
            struct.pack_into("<H", data, local + 6, flags)
            struct.pack_into("<H", data, central + 8, flags)
        if method is not None:
            struct.pack_into("<H", data, local + 8, method)
            struct.pack_into("<H", data, central + 10, method)
        if sizes is not None:
            struct.pack_into("<II", data, local + 18, *sizes)
            struct.pack_into("<II", data, central + 20, *sizes)
        if new_name is not None:
            assert len(new_name) == len(name)
            data[local + 30:local + 30 + len(name)] = new_name
            data[central + 46:central + 46 + len(name)] = new_name
        if local_name is not None:
            assert len(local_name) == len(name)
            data[local + 30:local + 30 + len(name)] = local_name
    path.write_bytes(bytes(data))


class InspectionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-inspection-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data = self.root / "data"
        self.user = self.root / "user"  # an ordinary folder chosen by the user: no private access list needed
        self.user.mkdir()
        self.lock = profiles.acquire_instance_lock(self.data)
        self.addCleanup(self.lock.release)
        self.password = "Synthetic-backup-pass-1"

    def produce(self, name: str = "Mario Rossi", *, password: str | None = None, avatar: bytes | None = None,
                currency: str = "EUR", rows: int = 0, keep_profile: bool = True) -> Path:
        """A real backup archive of a new synthetic profile, copied to the user folder (as the user would keep it)."""
        entry = profiles.create_profile(self.lock, name, password, currency, avatar_png=avatar)
        with closing(profiles.open_profile(self.lock, entry.id, password)) as connection:
            if rows:
                seed_rows(connection, rows)
            with backup.create_profile_backup(self.lock, entry.id, connection) as result:
                target = self.user / result.filename
                shutil.copyfile(result.path, target)
            self.assertFalse(result.path.exists(), "the backup still removes its private archive")
        if not keep_profile:
            for path in self.lock.profiles_dir.glob(f"{entry.id}.*"):
                path.unlink()
        return target

    def rebuild(self, source: Path, target_name: str = "variant.pecunia", *, manifest: dict | bytes | None = None,
                database: bytes | None = None, method: dict[str, int] | None = None, drop: tuple = (),
                add: tuple = ()) -> Path:
        """Copy of `source` with members changed, rewritten by `zipfile` (CRCs are therefore correct)."""
        entries = []
        for info, data in members_of(source):
            if info.filename in drop:
                continue
            if info.filename == "manifest.json" and manifest is not None:
                data = manifest if isinstance(manifest, bytes) else json.dumps(manifest).encode("utf-8")
            if info.filename.endswith(".db") and database is not None:
                data = database
            entries.append((info.filename, data, (method or {}).get(info.filename, info.compress_type)))
        return write_zip(self.user / target_name, entries + list(add))

    def manifest(self, source: Path) -> dict:
        with zipfile.ZipFile(source) as archive:
            return json.loads(archive.read("manifest.json"))

    def database(self, source: Path) -> tuple[str, bytes]:
        with zipfile.ZipFile(source) as archive:
            info = next(item for item in archive.infolist() if item.filename.endswith(".db"))
            return info.filename, archive.read(info)

    def state(self) -> dict[str, str]:
        result = {f"data/{key}": value for key, value in fingerprint(self.data).items()}
        for path in sorted(self.user.rglob("*")):
            if path.is_file():
                info = path.lstat()
                result[f"user/{path.relative_to(self.user).as_posix()}"] = f"{sha256(path.read_bytes())} {info.st_size} {info.st_mtime_ns}"
        return result

    def assertRefused(self, code: str, path: Path, says: str | None = None, *, lock=None) -> StorageError:
        before = self.state()
        with self.assertRaises(StorageError) as caught:
            backup.inspect_backup(lock or self.lock, path)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if says is not None:
            self.assertIn(says, str(caught.exception))
        self.assertEqual(self.state(), before, "a refused inspection changed files")
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [], "nothing is ever written to staging")
        return caught.exception

    def assertInvalid(self, path: Path, says: str | None = None) -> StorageError:
        return self.assertRefused(INVALID, path, says)


def seed_rows(connection, count: int) -> None:
    """Synthetic accounting rows (one product, `count` expenses with a long note) through the storage write path."""
    product = "a" * 32

    def seed(c):
        c.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'cash',0)",
                  (product, "Conto sintetico", "conto sintetico"))
        c.executemany(
            "INSERT INTO transactions(id,product_id,date,kind,amount_minor,description,note,created_at,updated_at) "
            "VALUES (?,?,'2026-11-26','expense',-3000,'Sintetico',?,'2026-11-26T12:00:00Z','2026-11-26T12:00:00Z')",
            [(f"{index:032x}", product, "x" * 2000) for index in range(count)])

    storage.write(connection, storage.read_revision(connection), seed)


# A: positive path and interoperability with the backup function


class PositivePathTests(InspectionTestCase):
    def test_real_backup_archives_plain_and_encrypted_with_and_without_avatar(self) -> None:
        cases = [("Zoë Ünal", None, None, "EUR"), ("Anna", self.password, None, "USD"),
                 ("Bruno", None, AVATAR, "GBP"), ("Carla", self.password, AVATAR, "CHF")]
        for name, password, avatar, currency in cases:
            with self.subTest(name):
                archive = self.produce(unicodedata.normalize("NFD", name), password=password, avatar=avatar,
                                       currency=currency, rows=3)
                manifest = self.manifest(archive)
                database_file, database = self.database(archive)
                result = backup.inspect_backup(self.lock, archive)
                self.assertEqual(result, backup.BackupInspection(
                    unicodedata.normalize("NFC", name), currency, password is not None, manifest["created_at"],
                    database_file, len(database), sha256(database), avatar is not None,
                    unicodedata.normalize("NFC", name) + " (2)"))  # the source profile still uses the name
                self.assertTrue(profiles.TIMESTAMP.fullmatch(result.created_at))
                self.assertEqual(database_file[:-3], next(e.id for e in profiles.list_profiles(self.lock)
                                                            if e.name == result.name), "original opaque id kept")

    def test_no_password_no_sqlite_no_extraction_and_nothing_written(self) -> None:
        archive = self.produce("Protetto", password=self.password, avatar=AVATAR)
        entry = profiles.list_profiles(self.lock)[0]
        profiles.change_password(self.lock, entry.id, self.password, "Another-synthetic-pass-2")  # backup keeps the old
        forbidden = AssertionError("not allowed during an inspection")
        before = self.state()
        with mock.patch("sqlcipher3.connect", side_effect=forbidden), \
                mock.patch.object(storage, "open_database", side_effect=forbidden), \
                mock.patch.object(storage, "_connect", side_effect=forbidden), \
                mock.patch.object(profiles, "open_profile", side_effect=forbidden), \
                mock.patch.object(backup, "create_profile_backup", side_effect=forbidden), \
                mock.patch.object(zipfile.ZipFile, "extract", side_effect=forbidden), \
                mock.patch.object(zipfile.ZipFile, "extractall", side_effect=forbidden), \
                mock.patch.object(zipfile.ZipFile, "read", side_effect=forbidden), \
                mock.patch.object(zipfile.ZipFile, "testzip", side_effect=forbidden), \
                mock.patch.object(shutil, "unpack_archive", side_effect=forbidden):
            result = backup.inspect_backup(self.lock, archive)
        self.assertTrue(result.protected and result.has_avatar)
        self.assertEqual(self.state(), before, "no file created, changed or touched (size, bytes, mtime)")
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [])
        self.assertTrue(self.lock.held)

    def test_free_original_name_is_returned_exactly_in_another_data_folder(self) -> None:
        archive = self.produce("  Ada Lovelace ", keep_profile=False)
        other = profiles.acquire_instance_lock(self.root / "other-data")
        self.addCleanup(other.release)
        result = backup.inspect_backup(other, archive)
        self.assertEqual((result.name, result.suggested_name), ("Ada Lovelace", "Ada Lovelace"))
        self.assertEqual(profiles.list_profiles(other), [], "inspection creates no profile")

    def test_the_outer_file_name_and_extension_do_not_matter(self) -> None:
        archive = self.produce("Elena")
        expected = backup.inspect_backup(self.lock, archive)
        for name in ("renamed.zip", "no-extension", "backup_altro_nome_20200101_000000.pecunia"):
            with self.subTest(name):
                copy = self.user / name
                shutil.copyfile(archive, copy)
                self.assertEqual(backup.inspect_backup(self.lock, str(copy)), expected)

    @unittest.skipUnless(WINDOWS, "access lists are a Windows check of this module")
    def test_the_users_own_folder_needs_no_private_access_list(self) -> None:
        archive = self.produce("Franco")
        subprocess.run(["icacls", str(self.user), "/grant", "*S-1-5-32-545:(OI)(CI)(RX)"], check=True,
                       capture_output=True)
        self.assertEqual(backup.inspect_backup(self.lock, archive).name, "Franco")


# B — ZIP inventory and format


class InventoryTests(InspectionTestCase):
    def test_not_a_zip_empty_and_truncated_archives(self) -> None:
        archive = self.produce("Gina")
        data = archive.read_bytes()
        no_members = io.BytesIO()
        zipfile.ZipFile(no_members, "w").close()
        cases = {"empty": b"", "text": b"not a zip at all", "jpeg": b"\xff\xd8\xff\xe0" + b"\x00" * 100,
                 "half": data[:len(data) // 2], "no end record": data[:-10], "only end record": data[-22:],
                 "valid ZIP without members": no_members.getvalue()}
        for label, content in cases.items():
            with self.subTest(label):
                path = self.user / f"{label}.pecunia"
                path.write_bytes(content)
                self.assertInvalid(path)

    def test_a_directory_offset_outside_the_file_is_structure_not_io(self) -> None:
        """Byte patch of the end record: the central-directory offset makes zipfile seek before the file start,
        which a real file reports as OSError EINVAL."""
        archive = self.produce("Gina")
        data = bytearray(archive.read_bytes())
        struct.pack_into("<I", data, data.rindex(b"PK\x05\x06") + 16, 0x7FFFFFFF)
        variant = self.user / "offset.pecunia"
        variant.write_bytes(bytes(data))
        error = self.assertInvalid(variant, "points outside the file")
        with variant.open("rb") as file:
            with zipfile.ZipFile(file) as native:
                with self.assertRaises(OSError) as native_error:
                    native.read("manifest.json")
        self.assertEqual(native_error.exception.errno, errno.EINVAL)
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_local_header_and_central_directory_must_agree(self) -> None:
        archive = self.produce("Gina")
        variant = self.user / "mismatch.pecunia"
        shutil.copyfile(archive, variant)
        patch_member(variant, "manifest.json", local_name=b"manifest.jsoX")
        error = self.assertInvalid(variant, "damaged")
        with zipfile.ZipFile(variant) as native:
            with self.assertRaises(zipfile.BadZipFile):
                native.read("manifest.json")
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_unsupported_methods_and_method_against_protection(self) -> None:
        plain = self.produce("Plain")
        encrypted = self.produce("Encrypted", password=self.password)
        plain_db = self.database(plain)[0]
        encrypted_db = self.database(encrypted)[0]
        cases = {
            "bzip2 manifest": self.rebuild(plain, "a.pecunia", method={"manifest.json": zipfile.ZIP_BZIP2}),
            "lzma database": self.rebuild(plain, "b.pecunia", method={plain_db: zipfile.ZIP_LZMA}),
            "plain database stored": self.rebuild(plain, "c.pecunia", method={plain_db: zipfile.ZIP_STORED}),
            "encrypted database deflated": self.rebuild(encrypted, "d.pecunia", method={encrypted_db: zipfile.ZIP_DEFLATED}),
        }
        for label, path in cases.items():
            with self.subTest(label):
                self.assertInvalid(path, "compression")
        stored_manifest = self.rebuild(plain, "e.pecunia", method={"manifest.json": zipfile.ZIP_STORED})
        self.assertEqual(backup.inspect_backup(self.lock, stored_manifest).name, "Plain", "manifest may be STORED")

    def test_encryption_and_unsupported_flags_are_refused_before_any_content(self) -> None:
        archive = self.produce("Hugo")
        for label, flags in {"encrypted": 0x0001, "strong encryption": 0x0041, "patched data": 0x0020,
                             "masked headers": 0x2000, "reserved bit": 0x4000}.items():
            for member in ("manifest.json", self.database(archive)[0]):
                with self.subTest(f"{label} {member[-4:]}"):
                    variant = self.user / "flags.pecunia"
                    shutil.copyfile(archive, variant)
                    patch_member(variant, member, flags=flags)
                    with mock.patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("content read")):
                        self.assertInvalid(variant, "encrypted or uses unsupported ZIP features")

    def test_a_data_descriptor_written_natively_is_accepted(self) -> None:
        archive = self.produce("Ines")

        class Unseekable(io.RawIOBase):  # zipfile then writes data descriptors (flag bit 3)
            def __init__(self):
                self.buffer = bytearray()

            def writable(self):
                return True

            def write(self, data):
                self.buffer += data
                return len(data)

        stream = Unseekable()
        with zipfile.ZipFile(stream, "w") as target:
            for info, data in members_of(archive):
                target.writestr(info.filename, data, compress_type=info.compress_type)
        variant = self.user / "descriptor.pecunia"
        variant.write_bytes(bytes(stream.buffer))
        self.assertTrue(all(info.flag_bits & 0x08 for info, _ in members_of(variant)))
        self.assertEqual(backup.inspect_backup(self.lock, variant).name, "Ines")

    def test_missing_extra_duplicate_and_foreign_members(self) -> None:
        archive = self.produce("Luca", avatar=AVATAR)
        database_file, database = self.database(archive)
        manifest_bytes = json.dumps(self.manifest(archive)).encode()
        other_id = "b" * 32 + ".db"
        cases = {
            "no manifest": dict(drop=("manifest.json",)),
            "no database": dict(drop=(database_file,)),
            "two databases": dict(add=((other_id, database, zipfile.ZIP_DEFLATED),)),
            "duplicate manifest": dict(add=(("manifest.json", manifest_bytes, zipfile.ZIP_DEFLATED),)),
            "duplicate database": dict(add=((database_file, database, zipfile.ZIP_DEFLATED),)),
            "duplicate avatar": dict(add=(("avatar.png", AVATAR, zipfile.ZIP_DEFLATED),)),
            "extra file": dict(add=(("notes.txt", b"x", zipfile.ZIP_DEFLATED),)),
            "manifest copy": dict(add=(("manifest.json.bak", manifest_bytes, zipfile.ZIP_DEFLATED),)),
            "journal sidecar": dict(add=((database_file + "-journal", b"x", zipfile.ZIP_DEFLATED),)),
            "folder entry": dict(add=(("folder/", b"", zipfile.ZIP_STORED),)),
        }
        for label, change in cases.items():
            with self.subTest(label):
                self.assertInvalid(self.rebuild(archive, "members.pecunia", **change))

    def test_database_member_names_and_paths(self) -> None:
        archive = self.produce("Marta")
        database_file, database = self.database(archive)
        manifest = self.manifest(archive)
        bad_names = [database_file.upper(), "a" * 31 + ".db", "a" * 33 + ".db", "g" * 32 + ".db",
                     "dir/" + database_file, "/" + database_file, "../" + database_file, "C:" + database_file,
                     "dir\\" + database_file, database_file + ".db", "mario_rossi.pecunia"]
        for name in bad_names:
            with self.subTest(name):
                variant = write_zip(self.user / "names.pecunia", [
                    (name, database, zipfile.ZIP_DEFLATED),
                    ("manifest.json", json.dumps({**manifest, "database_file": name}).encode(), zipfile.ZIP_DEFLATED)])
                self.assertInvalid(variant)
        sentinel = self.root / database_file
        self.assertFalse(sentinel.exists(), "a traversal name never creates a file outside")

    def test_names_altered_by_zipfile_are_refused(self) -> None:
        archive = self.produce("Nadia")
        manifest = json.dumps(self.manifest(archive)).encode()
        # The only manifest is stored as "manifest.json\0": zipfile shows the allowed, unique name "manifest.json"
        # and reads it without complaint; only the comparison with the original name refuses it.
        variant = self.rebuild(archive, "nul.pecunia", drop=("manifest.json",),
                               add=(("manifest.jsonX", manifest, zipfile.ZIP_DEFLATED),))
        patch_member(variant, "manifest.jsonX", new_name=b"manifest.json\x00")
        with zipfile.ZipFile(variant) as opened:
            self.assertEqual([info.filename for info in opened.infolist()].count("manifest.json"), 1)
            self.assertEqual(json.loads(opened.read("manifest.json")), self.manifest(archive))
        self.assertInvalid(variant, "altered")
        # A backslash becomes "/" on Windows: never an allowed name, refused as well.
        variant = self.rebuild(archive, "backslash.pecunia", add=(("avatarXpng", b"x", zipfile.ZIP_DEFLATED),))
        patch_member(variant, "avatarXpng", new_name=b"avatar\\png")
        self.assertInvalid(variant)

    def test_member_types_and_attributes(self) -> None:
        archive = self.produce("Oscar")
        entries = [(info, data) for info, data in members_of(archive)]
        backup_attributes = {info.external_attr for info, _ in entries}
        self.assertEqual(backup_attributes, {0o600 << 16}, "the backup writes no file-type bits (Windows/Python default)")

        def with_attributes(target: str, value: int, system: int = 3) -> Path:
            rebuilt = []
            for info, data in entries:
                new = zipfile.ZipInfo(info.filename, info.date_time)
                new.compress_type = info.compress_type
                if info.filename == target:
                    new.external_attr, new.create_system = value, system
                rebuilt.append((new, data, info.compress_type))
            return write_zip(self.user / "types.pecunia", rebuilt)

        database_file = self.database(archive)[0]
        refused = {"unix symlink": (stat.S_IFLNK | 0o777) << 16, "unix fifo": (stat.S_IFIFO | 0o600) << 16,
                   "unix character device": (stat.S_IFCHR | 0o600) << 16, "unix directory": (stat.S_IFDIR | 0o700) << 16,
                   "dos directory": 0x10, "dos volume label": 0x08}
        for label, value in refused.items():
            for member in ("manifest.json", database_file):
                with self.subTest(f"{label} {member[-4:]}"):
                    self.assertInvalid(with_attributes(member, value, 3 if "unix" in label else 0), "regular file")
        for label, value in {"no type bits": 0, "unix regular": (stat.S_IFREG | 0o644) << 16,
                             "dos archive bit": 0x20}.items():
            with self.subTest(label):
                self.assertEqual(backup.inspect_backup(self.lock, with_attributes(database_file, value)).name, "Oscar")


# C — manifest, database and avatar


class ManifestTests(InspectionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.archive = self.produce("Paola")
        self.valid = self.manifest(self.archive)

    def test_every_field_rule(self) -> None:
        bad = {
            "format": ["pecunia-profile", "", None, 1, ["pecunia-backup"]],
            "format_version": [True, 1.0, "1", 2, 0, None],
            "name": ["", " Paola", "Paola ", "x" * 81, unicodedata.normalize("NFD", "Zoë"), 5, None, ["Paola"]],
            "currency_code": ["eur", "JPY", "", 978, None, ["EUR"], {"EUR": 1}],
            "protected": [1, 0, "false", None],
            "created_at": ["2026-11-26 21:00:00Z", "2026-11-26T21:00:00", "2026-02-30T10:00:00Z",
                           "2026-11-26T24:00:00Z", "2026-11-26T23:59:60Z", "2026-13-01T00:00:00Z", 1764190800, None,
                           "2026-11-26T21:00:00+00:00", "２０２６-11-26T21:00:00Z"],
            "database_file": ["b" * 32 + ".db", "", None, 5],
            "database_size": [True, 0, -1, "217088", 217088.0, None, 217089],
            "database_sha256": ["A" * 64, "a" * 63, "g" * 64, 5, None, self.valid["database_sha256"].upper()],
            "avatar": [1, "true", None],
        }
        for key, values in bad.items():
            for value in values:
                with self.subTest(f"{key}={value!r}"[:60]):
                    self.assertInvalid(self.rebuild(self.archive, manifest={**self.valid, key: value}))
        self.assertInvalid(self.rebuild(self.archive, manifest={**self.valid, "avatar": True}), "avatar flag")

    def test_json_structure(self) -> None:
        good = json.dumps(self.valid)
        cases = {
            "duplicate key, same value": good[:-1] + ', "format": "pecunia-backup"}',
            "missing key": json.dumps({k: v for k, v in self.valid.items() if k != "avatar"}),
            "extra key": json.dumps({**self.valid, "password": "x"}),
            "list": json.dumps([self.valid]), "string": '"manifest"', "number": "1", "null": "null",
            "truncated": good[:-5], "NaN": good[:-1] + ', "x": NaN}', "Infinity": good.replace('"avatar": false', '"avatar": Infinity'),
            "minus Infinity": good.replace('"avatar": false', '"avatar": -Infinity'),
            "huge integer": good.replace(f'"database_size": {self.valid["database_size"]}', '"database_size": ' + "9" * 5000),
            "deep nesting": good[:-1] + ', "x": ' + "[" * 6000 + "]" * 6000 + "}",
            "lone surrogate in name": good.replace('"Paola"', '"Pa\\ud800ola"'),
            "single quotes": good.replace('"', "'"),
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.assertInvalid(self.rebuild(self.archive, manifest=text.encode("utf-8")))
        for label, content in {"invalid UTF-8": good.encode() + b"\xff", "UTF-8 BOM": b"\xef\xbb\xbf" + good.encode(),
                               "UTF-16": good.encode("utf-16"), "empty": b""}.items():
            with self.subTest(label):
                self.assertInvalid(self.rebuild(self.archive, manifest=content))

    def test_order_and_spaces_may_differ_and_the_16_kib_limit_is_inclusive(self) -> None:
        reordered = json.dumps(dict(reversed(list(self.valid.items()))), indent=4).encode()
        self.assertEqual(backup.inspect_backup(self.lock, self.rebuild(self.archive, manifest=reordered)).name, "Paola")
        compact = json.dumps(self.valid, separators=(",", ":")).encode()
        at_limit = compact[:-1] + b" " * (backup.MANIFEST_MAX_BYTES - len(compact)) + b"}"
        self.assertEqual(len(at_limit), 16384)
        self.assertEqual(backup.inspect_backup(self.lock, self.rebuild(self.archive, manifest=at_limit)).name, "Paola")
        with mock.patch.object(backup, "_check_database", side_effect=AssertionError("database read")):
            self.assertInvalid(self.rebuild(self.archive, manifest=at_limit[:-1] + b" }"), "larger than allowed")
            self.assertInvalid(self.rebuild(self.archive, manifest={**self.valid, "name": 5}))
        oversized = self.rebuild(self.archive, manifest=at_limit[:-1] + b" }")
        native_open = zipfile.ZipFile.open

        def no_manifest_open(archive, member, *args, **kwargs):
            if getattr(member, "filename", member) == "manifest.json":
                raise AssertionError("an oversized manifest is refused by its declared size, before reading")
            return native_open(archive, member, *args, **kwargs)

        with mock.patch.object(zipfile.ZipFile, "open", no_manifest_open):
            self.assertInvalid(oversized, "larger than allowed")

    def test_declared_and_real_manifest_sizes_must_agree(self) -> None:
        """Byte patch of the declared sizes: zipfile stops at the declared size, so the CRC no longer matches."""
        variant = self.rebuild(self.archive, manifest=json.dumps(self.valid).encode(),
                               method={"manifest.json": zipfile.ZIP_STORED})
        real = len(json.dumps(self.valid).encode())
        patch_member(variant, "manifest.json", sizes=(real - 3, real - 3))
        self.assertInvalid(variant, "damaged")

    def test_every_member_read_is_bounded(self) -> None:
        archive = self.produce("Paola Bis", avatar=AVATAR)
        reads: dict[str, list[int]] = {}
        native_read = zipfile.ZipExtFile.read

        def bounded(member, size=-1):
            reads.setdefault(member.name.rsplit(".", 1)[-1], []).append(size)
            return native_read(member, size)

        with mock.patch.object(zipfile.ZipExtFile, "read", bounded):
            backup.inspect_backup(self.lock, archive)
        self.assertTrue(all(0 < size <= backup.MANIFEST_MAX_BYTES + 1 for size in reads["json"]))
        self.assertTrue(all(0 < size <= profiles.AVATAR_MAX_BYTES + 1 for size in reads["png"]))
        self.assertTrue(all(size == backup.BLOCK_SIZE for size in reads["db"]))

    def test_messages_never_repeat_archive_content(self) -> None:
        marker = "SEGRETO-SINTETICO"
        cases = [self.rebuild(self.archive, "m1.pecunia", manifest={**self.valid, "name": marker * 6}),
                 self.rebuild(self.archive, "m2.pecunia", manifest={**self.valid, "currency_code": marker}),
                 self.rebuild(self.archive, "m3.pecunia", add=((marker + ".txt", b"x", zipfile.ZIP_DEFLATED),)),
                 self.rebuild(self.archive, "m4.pecunia", manifest=("{" + f'"{marker}": 1' + "}").encode())]
        for path in cases:
            with self.subTest(path.name):
                error = self.assertInvalid(path)
                self.assertNotIn(marker, str(error))
                self.assertNotIn(str(self.user), str(error))


class DatabaseTests(InspectionTestCase):
    def test_digest_crc_and_size_are_separate_barriers(self) -> None:
        archive = self.produce("Quinto", password=self.password)  # STORED: data bytes appear as they are
        database_file, database = self.database(archive)
        altered = database[:5000] + bytes([database[5000] ^ 0xFF]) + database[5001:]  # same size, header intact
        error = self.assertInvalid(self.rebuild(archive, database=altered), "digest differs")  # CRC is correct here
        self.assertIsNone(error.__cause__)
        crc_variant = self.user / "crc.pecunia"
        data = bytearray(archive.read_bytes())
        offset = data.index(database[6000:6064])
        data[offset] ^= 0xFF
        crc_variant.write_bytes(bytes(data))
        error = self.assertInvalid(crc_variant, "damaged")
        with zipfile.ZipFile(crc_variant) as native:
            with self.assertRaises(zipfile.BadZipFile) as native_error:
                native.read(database_file)
        self.assertIn("CRC", str(native_error.exception))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        manifest = self.manifest(archive)
        self.assertInvalid(self.rebuild(archive, manifest={**manifest, "database_size": len(database) + 4096}),
                           "size in the manifest differs")

    def test_a_damaged_deflate_stream_is_refused(self) -> None:
        """Real damage: bytes in the middle of the compressed plain database are overwritten in a copy."""
        archive = self.produce("Raul", rows=50)
        database_file = self.database(archive)[0]
        record = next(entry for entry in central_records(archive.read_bytes()) if entry[2] == database_file)
        data = bytearray(archive.read_bytes())
        start = record[1] + 30 + len(database_file) + struct.unpack_from("<H", data, record[1] + 28)[0]
        for offset in range(start + 200, start + 260):
            data[offset] = 0xFF
        damaged = self.user / "deflate.pecunia"
        damaged.write_bytes(bytes(data))
        error = self.assertInvalid(damaged, "damaged")
        with zipfile.ZipFile(damaged) as native:
            with self.assertRaises((zlib.error, zipfile.BadZipFile, EOFError)):
                native.read(database_file)
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_a_member_shorter_than_declared_ends_early(self) -> None:
        """Byte patch: central and local sizes say 4096 bytes more than the stored data (premature EOF)."""
        archive = self.produce("Rita", password=self.password)
        database_file, database = self.database(archive)
        variant = self.rebuild(archive, manifest={**self.manifest(archive), "database_size": len(database) + 4096})
        patch_member(variant, database_file, sizes=(len(database) + 4096, len(database) + 4096))
        self.assertInvalid(variant)

    def test_own_count_checks_do_not_rely_on_zipfile_alone(self) -> None:
        """Injection at the native member read, simulating a reader that misbehaves: a silent early EOF, bytes after
        the declared end, a manifest longer than its limit. With a real archive zipfile itself raises first (see
        the tests above); these checks keep the contract explicit whatever the library does."""
        archive = self.produce("Sergio", password=self.password, rows=600)  # several 1 MiB blocks
        native_read = zipfile.ZipExtFile.read

        def misbehaving(kind):
            calls = {"n": 0, "extra": False}

            def read(member, size=-1):
                data = native_read(member, size)
                if kind == "early EOF" and member.name.endswith(".db"):
                    calls["n"] += 1
                    return data if calls["n"] == 1 else b""
                if kind == "beyond the end" and member.name.endswith(".db") and not data and not calls["extra"]:
                    calls["extra"] = True
                    return b"\x00" * 10
                if kind == "long manifest" and member.name == "manifest.json" and data:
                    return data + b" " * backup.MANIFEST_MAX_BYTES
                return data
            return read

        for kind, says in (("early EOF", "shorter than declared"), ("beyond the end", "longer than declared"),
                           ("long manifest", "larger than allowed")):
            with self.subTest(kind), mock.patch.object(zipfile.ZipExtFile, "read", misbehaving(kind)):
                self.assertInvalid(archive, says)

    def test_short_reads_and_bounded_requests(self) -> None:
        """Injection at the member-read boundary: the native read returns at most 7 bytes per call."""
        archive = self.produce("Sara", password=self.password, rows=600)  # several MiB, several blocks
        requests = []
        native_read = zipfile.ZipExtFile.read

        def short(member, size=-1):
            if member.name.endswith(".db"):
                requests.append(size)
                return native_read(member, min(size, 7) if len(requests) < 5 else size)
            return native_read(member, size)

        with mock.patch.object(zipfile.ZipExtFile, "read", short):
            result = backup.inspect_backup(self.lock, archive)
        self.assertTrue(result.protected)
        self.assertGreater(len(requests), 5)
        self.assertTrue(all(0 < size <= backup.BLOCK_SIZE for size in requests), "never an unbounded read")

    def test_header_against_declared_protection_and_its_limits(self) -> None:
        plain = self.produce("Tina")
        encrypted = self.produce("Ugo", password=self.password)
        plain_db = self.database(plain)[1]
        encrypted_db = self.database(encrypted)[1]

        def with_database(source, content, protected, name="db.pecunia"):
            manifest = {**self.manifest(source), "database_size": len(content), "database_sha256": sha256(content),
                        "protected": protected}
            method = zipfile.ZIP_STORED if protected else zipfile.ZIP_DEFLATED
            return self.rebuild(source, name, manifest=manifest, database=content,
                                method={self.database(source)[0]: method})

        illegal_page = plain_db[:16] + struct.pack(">H", 1000) + plain_db[18:]
        refused = {
            "plain declared protected": with_database(plain, plain_db, True),
            "encrypted declared plain": with_database(encrypted, encrypted_db, False),
            "plain size not whole pages": with_database(plain, plain_db[:-100], False),
            "encrypted size not 4096 pages": with_database(encrypted, encrypted_db[:-100], True),
            "illegal page size": with_database(plain, illegal_page, False),
            "header of 10 bytes": with_database(plain, plain_db[:10], False),
        }
        for label, path in refused.items():
            with self.subTest(label):
                self.assertInvalid(path, "header")
        foreign = self.root / "foreign.sqlite"
        with closing(sqlite3.connect(foreign)) as connection:
            connection.executescript("CREATE TABLE other (x); INSERT INTO other VALUES (1);")
        # Limits of a header check, not authentication: a non-Pecunia SQLite file and random aligned bytes pass.
        self.assertFalse(backup.inspect_backup(self.lock, with_database(plain, foreign.read_bytes(), False, "f.pecunia")).protected)
        self.assertTrue(backup.inspect_backup(self.lock, with_database(encrypted, os.urandom(8192), True, "r.pecunia")).protected)


class AvatarTests(InspectionTestCase):
    def test_declaration_and_member_must_agree_and_the_png_must_be_valid(self) -> None:
        with_avatar = self.produce("Vera", avatar=AVATAR)
        without = self.produce("Walter")
        self.assertFalse(backup.inspect_backup(self.lock, without).has_avatar)
        calls = []
        real_check = backup.check_avatar_png
        with mock.patch.object(backup, "check_avatar_png", lambda data: calls.append(len(data)) or real_check(data)):
            self.assertTrue(backup.inspect_backup(self.lock, with_avatar).has_avatar)
        self.assertEqual(calls, [len(AVATAR)], "the avatar validator is really called")
        manifest = self.manifest(with_avatar)
        cases = {
            "declared, missing": self.rebuild(with_avatar, "a.pecunia", drop=("avatar.png",)),
            "present, not declared": self.rebuild(with_avatar, "b.pecunia", manifest={**manifest, "avatar": False}),
            "empty": self.rebuild(with_avatar, "c.pecunia", drop=("avatar.png",), add=(("avatar.png", b"", zipfile.ZIP_STORED),)),
            "metadata chunk": self.rebuild(with_avatar, "d.pecunia", drop=("avatar.png",), add=(
                ("avatar.png", png(4, 3, before_idat=[chunk(b"tEXt", b"Author\x00x")]), zipfile.ZIP_DEFLATED),)),
            "over 2 MiB": self.rebuild(with_avatar, "e.pecunia", drop=("avatar.png",), add=(
                ("avatar.png", AVATAR + b"\x00" * profiles.AVATAR_MAX_BYTES, zipfile.ZIP_DEFLATED),)),
        }
        for label, path in cases.items():
            with self.subTest(label):
                self.assertInvalid(path)
        crc = self.rebuild(with_avatar, "f.pecunia", method={"avatar.png": zipfile.ZIP_STORED})
        data = bytearray(crc.read_bytes())
        data[data.index(AVATAR[20:40]) + 3] ^= 0xFF
        crc.write_bytes(bytes(data))
        self.assertInvalid(crc, "damaged")
        symlink = []
        for info, content in members_of(with_avatar):
            new = zipfile.ZipInfo(info.filename, info.date_time)
            if info.filename == "avatar.png":
                new.external_attr, new.create_system = (stat.S_IFLNK | 0o777) << 16, 3
            symlink.append((new, content, info.compress_type))
        self.assertInvalid(write_zip(self.user / "g.pecunia", symlink), "regular file")


# D — suggested name, lock and source file


class SuggestedNameTests(InspectionTestCase):
    def test_free_name_rules(self) -> None:
        key = profiles.name_key
        free = backup._free_profile_name
        self.assertEqual(free("Mario", set()), "Mario")
        self.assertEqual(free("Mario", {key("MARIO")}), "Mario (2)")
        self.assertEqual(free("Mario", {key("Mario"), key("mario (2)")}), "Mario (3)")
        self.assertEqual(free("Mario", {key("Mario"), key("Mario (3)")}), "Mario (2)", "first gap")
        self.assertEqual(free("Mario (2)", {key("Mario (2)")}), "Mario (2) (2)", "an existing suffix is plain text")
        self.assertEqual(free("Straße", {key("STRASSE")}), "Straße (2)")
        composed = unicodedata.normalize("NFC", "Zoë")
        self.assertEqual(free(composed, {key(unicodedata.normalize("NFD", "Zoë"))}), composed + " (2)")
        long = "x" * 80
        self.assertEqual(free(long, {key(long)}), "x" * 76 + " (2)")
        taken = {key(long)} | {key("x" * 76 + f" ({n})") for n in range(2, 10)}
        self.assertEqual(free(long, taken), "x" * 75 + " (10)", "shorter base when the number grows")
        spaced = "x" * 75 + " abcd"  # 80 characters, with a space where the base is cut
        self.assertEqual(len(spaced), 80)
        self.assertEqual(free(spaced, {key(spaced)}), "x" * 75 + " (2)", "no trailing space before the suffix")
        for candidate in (free(long, taken), free(spaced, {key(spaced)})):
            self.assertEqual(profiles.normalize_profile_name(candidate), candidate)

    def test_names_of_all_readable_profiles_count_and_nothing_is_reserved(self) -> None:
        archive = self.produce("Giulia", keep_profile=False)
        self.assertEqual(backup.inspect_backup(self.lock, archive).suggested_name, "Giulia")
        unavailable = profiles.create_profile(self.lock, "GIULIA", None, "EUR")
        (self.lock.profiles_dir / f"{unavailable.id}.db").rename(self.root / "moved.db")
        first = backup.inspect_backup(self.lock, archive)
        second = backup.inspect_backup(self.lock, archive)
        self.assertEqual((first.suggested_name, second.suggested_name), ("Giulia (2)", "Giulia (2)"), "not reserved")
        profiles.create_profile(self.lock, "Giulia (2)", None, "EUR")
        self.assertEqual(backup.inspect_backup(self.lock, archive).suggested_name, "Giulia (3)")
        self.assertEqual(first.suggested_name, "Giulia (2)", "an earlier result never changes")
        damaged = profiles.create_profile(self.lock, "Giulia (3)", None, "EUR")
        (self.lock.profiles_dir / f"{damaged.id}.json").write_text("{", encoding="utf-8")  # a damaged JSON gives no name
        self.assertEqual(backup.inspect_backup(self.lock, archive).suggested_name, "Giulia (3)")


class LockAndSourceTests(InspectionTestCase):
    def test_lock_and_private_folders(self) -> None:
        archive = self.produce("Hanna")
        released = profiles.acquire_instance_lock(self.root / "released")
        released.release()
        self.assertRefused("internal", archive, lock=released)
        with self.assertRaises(StorageError) as caught:
            backup.inspect_backup(object(), archive)
        self.assertEqual(caught.exception.code, "internal")
        if WINDOWS:
            subprocess.run(["icacls", str(self.lock.profiles_dir), "/grant", "*S-1-5-32-545:(OI)(CI)(RX)"],
                           check=True, capture_output=True)
            self.addCleanup(subprocess.run, ["icacls", str(self.lock.profiles_dir), "/remove:g", "*S-1-5-32-545"],
                            capture_output=True)
            self.assertRefused("storage.io", archive)

    @unittest.skipUnless(WINDOWS, "native junctions are a Windows feature")
    def test_a_staging_junction_is_refused_before_anything_is_read(self) -> None:
        archive = self.produce("Ivo")
        outside = self.root / "outside"
        outside.mkdir()
        self.lock.staging_dir.rmdir()
        _winapi.CreateJunction(str(outside), str(self.lock.staging_dir))
        self.addCleanup(lambda: (self.lock.staging_dir.rmdir(), self.lock.staging_dir.mkdir()))
        with mock.patch.object(Path, "open", side_effect=AssertionError("archive opened")):
            with self.assertRaises(StorageError) as caught:
                backup.inspect_backup(self.lock, archive)
        self.assertEqual(caught.exception.code, "storage.io")

    def test_missing_folder_link_and_non_path_sources(self) -> None:
        self.assertRefused("storage.io", self.user / "missing.pecunia", "does not exist")
        self.assertRefused("storage.io", self.user, "not a regular file")
        with self.assertRaises(StorageError) as caught:
            backup.inspect_backup(self.lock, b"C:\\bytes\\path")
        self.assertEqual(caught.exception.code, "internal")
        if WINDOWS:
            target = self.root / "junction-target"
            target.mkdir()
            _winapi.CreateJunction(str(target), str(self.user / "junction.pecunia"))
            self.assertRefused("storage.io", self.user / "junction.pecunia", "not a regular file")
        archive = self.produce("Jole")
        try:
            os.symlink(archive, self.user / "link.pecunia")
        except OSError as error:  # Windows without the symlink privilege: ERROR_PRIVILEGE_NOT_HELD (1314)
            print(f"[info] Native file symlink unavailable (winerror {getattr(error, 'winerror', None)}); "
                  "terminal reparse point covered by an injected lstat result.")
        else:
            self.assertRefused("storage.io", self.user / "link.pecunia", "not a regular file")

    def test_a_regular_looking_reparse_point_is_refused(self) -> None:
        """Injection: `os.lstat` of the archive reports the Windows reparse-point attribute on a regular file."""
        archive = self.produce("Kai")
        real_lstat = os.lstat

        def reparse(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if os.fspath(path) == os.fspath(archive):
                return os.stat_result(tuple(info)[:10], {"st_file_attributes": stat.FILE_ATTRIBUTE_REPARSE_POINT})
            return info

        with mock.patch.object(os, "lstat", reparse):
            self.assertRefused("storage.io", archive, "not a regular file")

    def test_a_hard_link_is_accepted_and_left_intact(self) -> None:
        archive = self.produce("Lea")
        os.link(archive, self.user / "hardlink.pecunia")
        self.assertEqual(backup.inspect_backup(self.lock, self.user / "hardlink.pecunia").name, "Lea")

    @unittest.skipUnless(WINDOWS, "access lists are a Windows check of this module")
    def test_access_denied_is_an_io_error_not_a_damaged_archive(self) -> None:
        archive = self.produce("Mia")
        sid = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
                             check=True).stdout.strip().split(",")[-1].strip('"')
        subprocess.run(["icacls", str(archive), "/deny", f"*{sid}:(RD)"], check=True, capture_output=True)
        try:
            with self.assertRaises(StorageError) as caught:
                backup.inspect_backup(self.lock, archive)
            self.assertEqual(caught.exception.code, "storage.io")
            with self.assertRaises(PermissionError):
                with archive.open("rb"):
                    self.fail("The native ACL denial was not reached")
            self.assertIsNone(caught.exception.__cause__)
            self.assertIsNone(caught.exception.__context__)
        finally:
            subprocess.run(["icacls", str(archive), "/remove:d", f"*{sid}"], check=True, capture_output=True)
        self.assertEqual(backup.inspect_backup(self.lock, archive).name, "Mia")

    def test_changes_of_the_source_are_detected_and_never_repaired(self) -> None:
        archive = self.produce("Nino", password=self.password, rows=600)
        native_read = zipfile.ZipExtFile.read
        outcomes = {}

        def during_database_read(action):
            def read(member, size=-1):
                if member.name.endswith(".db") and not outcomes.get("acted"):
                    outcomes["acted"] = True
                    action()
                return native_read(member, size)
            return read

        def touch():
            os.utime(archive, ns=(1_000_000_000, 1_000_000_000))

        def append():
            with open(archive, "ab") as writer:  # Windows lets another handle append: real change during the read
                writer.write(b"\x00" * 10)

        for label, action in {"modification time": touch, "appended bytes": append}.items():
            with self.subTest(label):
                outcomes.clear()
                shutil.copyfile(self.produce(f"Nino {label}", password=self.password), archive)
                with mock.patch.object(zipfile.ZipExtFile, "read", during_database_read(action)):
                    with self.assertRaises(StorageError) as caught:
                        backup.inspect_backup(self.lock, archive)
                self.assertEqual(caught.exception.code, "storage.io")
                self.assertTrue(archive.exists(), "the changed archive is kept as the actor left it")

        replacement = self.produce("Nino sostituto", password=self.password)
        shutil.copyfile(self.produce("Nino originale"), archive)

        def replace_while_open():
            try:
                os.replace(replacement, archive)
                outcomes["replace"] = "done"
            except PermissionError:
                outcomes["replace"] = "refused by Windows sharing"

        outcomes.clear()
        with mock.patch.object(zipfile.ZipExtFile, "read", during_database_read(replace_while_open)):
            try:
                result = backup.inspect_backup(self.lock, archive)
                outcomes["result"] = result.name
            except StorageError as error:
                outcomes["result"] = error.code
        print(f"[info] Rename over the open archive: {outcomes['replace']}; inspection outcome: {outcomes['result']}.")
        self.assertIn(outcomes["result"], ("Nino originale", "storage.io"))
        if outcomes["replace"] == "done":
            self.assertEqual(outcomes["result"], "storage.io")

    def test_replacement_before_opening_or_after_closing_is_detected(self) -> None:
        """Native renames at two boundaries, reached through wrappers of the module's own helpers."""
        archive = self.produce("Olga")
        other = self.produce("Olga altra")
        native_signature = backup._archive_signature
        calls = []

        def replace_after_first_check(path):
            signature = native_signature(path)
            calls.append(1)
            if len(calls) == 1:
                shutil.copyfile(other, self.root / "swap.pecunia")
                os.replace(self.root / "swap.pecunia", archive)
            return signature

        with mock.patch.object(backup, "_archive_signature", replace_after_first_check):
            with self.assertRaises(StorageError) as caught:
                backup.inspect_backup(self.lock, archive)
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertIn("being opened", str(caught.exception))

        shutil.copyfile(self.produce("Olga terza"), archive)
        native_list = profiles.list_profiles

        def replace_after_reading(lock):
            entries = native_list(lock)
            shutil.copyfile(other, self.root / "swap.pecunia")
            os.replace(self.root / "swap.pecunia", archive)
            return entries

        with mock.patch.object(profiles, "list_profiles", replace_after_reading):
            with self.assertRaises(StorageError) as caught:
                backup.inspect_backup(self.lock, archive)
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertIn("being inspected", str(caught.exception))

    def test_lock_lost_before_the_result_is_returned(self) -> None:
        """The lock is really released right after the names are read; the final check refuses the result."""
        archive = self.produce("Pia")
        native_list = profiles.list_profiles

        def release_after(lock):
            entries = native_list(lock)
            lock.release()
            return entries

        with mock.patch.object(profiles, "list_profiles", release_after):
            with self.assertRaises(StorageError) as caught:
                backup.inspect_backup(self.lock, archive)
        self.assertEqual(caught.exception.code, "internal")
        self.lock = profiles.acquire_instance_lock(self.data)
        self.addCleanup(self.lock.release)

    def test_io_errors_on_read_and_close(self) -> None:
        """Injection at the archive handle: the real file object, with `read` or `close` failing on demand."""
        archive = self.produce("Rosa")
        large = self.produce("Rosa grande", password=self.password, rows=600)  # STORED, several MiB
        large_size = large.stat().st_size
        native_open = Path.open
        state = {"mode": None, "reads": 0}

        class FailingHandle:
            def __init__(self, file):
                self.file = file

            def __getattr__(self, name):
                return getattr(self.file, name)

            def read(self, *args):
                state["reads"] += 1
                position = self.file.tell()
                if state["mode"] == "end-of-archive read" and state["reads"] == 1:
                    state["fault"] = state["mode"]
                    raise OSError(errno.EIO, "synthetic read failure")  # zipfile reads the end record first
                if state["mode"] == "database member read" and backup.BLOCK_SIZE < position < large_size - 70000:
                    state["fault"] = state["mode"]
                    raise OSError(errno.EIO, "synthetic late read failure")  # well inside the database data
                return self.file.read(*args)

            def close(self):
                self.file.close()
                if state["mode"] in ("close", "close-after-error"):
                    raise OSError(errno.EIO, "synthetic close failure")

        def opener(path, mode="r", *args, **kwargs):
            file = native_open(path, mode, *args, **kwargs)
            return FailingHandle(file) if path in (archive, large) and mode == "rb" else file

        with mock.patch.object(Path, "open", opener):
            for mode, source in (("end-of-archive read", archive), ("database member read", large)):
                with self.subTest(mode):
                    state.update(mode=mode, reads=0, fault=None)
                    with self.assertRaises(StorageError) as caught:
                        backup.inspect_backup(self.lock, source)
                    self.assertEqual(caught.exception.code, "storage.io", "an I/O error is never \"damaged\"")
                    self.assertEqual(state["fault"], mode, "the selected actual read boundary must fail")
                    self.assertIsNone(caught.exception.__cause__)
                    self.assertIsNone(caught.exception.__context__)
            state.update(mode="close", reads=0)
            with self.assertRaises(StorageError) as caught:
                backup.inspect_backup(self.lock, archive)
            self.assertEqual(caught.exception.code, "storage.io")
            self.assertIn("closed", str(caught.exception))
        bad = self.user / "bad.pecunia"
        bad.write_bytes(b"not a zip")
        with mock.patch.object(Path, "open", lambda path, mode="r", *a, **k: FailingHandle(native_open(path, mode, *a, **k))):
            state.update(mode="close-after-error", reads=0)
            with self.assertRaises(StorageError) as caught:
                backup.inspect_backup(self.lock, bad)
        self.assertEqual(caught.exception.code, INVALID, "the primary error is kept")
        self.assertIn("Closing the backup archive also failed.", caught.exception.__notes__)


# E — streaming and ZIP64


class StreamingTests(InspectionTestCase):
    def test_multiblock_database_and_native_zip64(self) -> None:
        with mock.patch.object(zipfile, "ZIP64_LIMIT", 1024):  # test-only threshold, as in the backup tests
            archive = self.produce("Ugo grande", rows=1200)
        database_file, database = self.database(archive)
        self.assertGreater(len(database), 2 * backup.BLOCK_SIZE)
        body = archive.read_bytes()
        self.assertIn(b"PK\x06\x06", body, "native ZIP64 end-of-central-directory record")
        name_size, extra_size = struct.unpack_from("<HH", body, 26)
        self.assertEqual(struct.unpack_from("<H", body, 30 + name_size)[0], 1, "ZIP64 extra record of the database")
        self.assertGreater(len(database) / len(body), 20, "highly compressible: no compression-ratio limit")
        requests = []
        native_read = zipfile.ZipExtFile.read

        def observe(member, size=-1):
            if member.name.endswith(".db"):
                requests.append(size)
            return native_read(member, size)

        with mock.patch.object(zipfile.ZipExtFile, "read", observe):
            result = backup.inspect_backup(self.lock, archive)
        self.assertEqual((result.database_size, result.database_sha256), (len(database), sha256(database)))
        self.assertGreater(len(requests), 2)
        self.assertTrue(all(size == backup.BLOCK_SIZE for size in requests))
        print(f"[info] ZIP64 inspection: DB {len(database)} bytes, archive {len(body)} bytes, "
              f"{len(requests)} DB reads of at most {max(requests)} bytes; test-only ZIP64_LIMIT=1024.")


if __name__ == "__main__":
    unittest.main()
