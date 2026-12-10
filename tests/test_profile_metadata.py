"""Tests of the public profile metadata: rename, avatar, removal of a missing profile's reference.

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -m unittest tests.test_profile_metadata -v

Each test uses its own temporary data folder with synthetic profiles, random passwords (never printed) and synthetic
PNG files built by `tests.test_avatar.png`. Refused operations are checked with a SHA-256 fingerprint of the
whole data folder before and after. Fault injection (mock) is used only where a real fault cannot be produced on
demand, and each such test says so. Real interruptions run a child process of THIS file
(`python -m tests.test_profile_metadata child ...`) that dies with `os._exit` at a declared checkpoint, right before
or right after one `os.replace` / `os.unlink`; the next process checks the files under a new lock.

Windows specifics: junctions (also dangling ones) are created with `_winapi.CreateJunction`, which needs no
privilege; symbolic links need a privilege this account does not have, so they are not exercised here.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
import unicodedata
from contextlib import closing
from pathlib import Path
from unittest import mock

from pecunia import profiles, storage
from pecunia.private_folder import _current_user_sid
from pecunia.profiles import acquire_instance_lock
from pecunia.storage import StorageError
from tests.test_avatar import chunk, ihdr, png
from tests.test_profiles import NEW_DIR, WINDOWS, broad_allow_aces, fingerprint, new_password

AVATAR_A = png(4, 3)
AVATAR_B = png(5, 2, colour_type=2)
INVALID_AVATAR = png(4, 3, before_idat=[chunk(b"tEXt", b"Author\x00synthetic")])

if WINDOWS:
    import _winapi


def make_junction(link: Path, target: Path) -> None:
    """A directory junction at `link` (target created if needed). Not a symbolic link: no privilege needed."""
    target.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(link))


def make_dangling_junction(link: Path, scratch: Path) -> None:
    make_junction(link, scratch)
    scratch.rmdir()  # the junction now points nowhere: os.path.exists is False, os.path.lexists True


def write_foreign_sqlite(path: Path) -> None:
    """A plain SQLite file that is not a Pecunia database (incompatible schema), closed on return."""
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("CREATE TABLE other (x); INSERT INTO other VALUES (1);")


def deny_read(path: Path) -> None:
    """Deny reading the content of `path` (RD: read data) to the current account, a real access error; its
    access list stays readable, so allow_read can undo it."""
    subprocess.run(["icacls", str(path), "/deny", f"*{_current_user_sid()}:(RD)"], check=True, capture_output=True)


def allow_read(path: Path) -> None:
    subprocess.run(["icacls", str(path), "/remove:d", f"*{_current_user_sid()}"], check=True, capture_output=True)


# Child processes: real interruptions


CHECKPOINTS = {  # name -> (os function, suffix of the path it acts on, die before or after the call)
    "before-json-replace": ("replace", ".json", "before"),
    "after-json-replace": ("replace", ".json", "after"),
    "before-png-replace": ("replace", ".png", "before"),
    "after-png-replace": ("replace", ".png", "after"),
    "before-db-replace": ("replace", ".db", "before"),
    "before-png-unlink": ("unlink", ".png", "before"),
    "after-png-unlink": ("unlink", ".png", "after"),
    "after-json-unlink": ("unlink", ".json", "after"),
}


def child_main(operation: str, data_dir: str, checkpoint: str, profile_id: str) -> None:
    function_name, suffix, when = CHECKPOINTS[checkpoint]
    real_function = getattr(os, function_name)

    def stop_at_checkpoint(*args, **kwargs):
        target = os.fspath(args[1] if function_name == "replace" else args[0])
        hit = target.endswith(suffix)
        if hit and when == "before":
            print(f"CHECKPOINT {checkpoint}", flush=True)
            os._exit(0)
        result = real_function(*args, **kwargs)
        if hit and when == "after":
            print(f"CHECKPOINT {checkpoint}", flush=True)
            os._exit(0)
        return result

    lock = acquire_instance_lock(Path(data_dir))
    with mock.patch.object(os, function_name, stop_at_checkpoint):
        if operation == "rename":
            profiles.rename_profile(lock, profile_id, "Rinominato")
        elif operation == "set-avatar":
            profiles.set_profile_avatar(lock, profile_id, AVATAR_B)
        elif operation == "remove-avatar":
            profiles.remove_profile_avatar(lock, profile_id)
        elif operation == "create":
            profiles.create_profile(lock, "Nuovo", None, "EUR", avatar_png=AVATAR_B)
        elif operation == "remove-reference":
            profiles.remove_missing_profile_reference(lock, profile_id)
    print("NOT CRASHED", flush=True)


def run_child(operation: str, data_dir: Path, checkpoint: str, profile_id: str = "-") -> str:
    completed = subprocess.run(
        [sys.executable, "-B", "-E", "-s", "-m", "tests.test_profile_metadata", "child", operation, str(data_dir),
         checkpoint, profile_id], cwd=NEW_DIR, capture_output=True, text=True, timeout=120)
    return completed.stdout.strip()


# Tests


class MetadataTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-metadata-test-"))
        self.addCleanup(shutil.rmtree, self.root)  # fails on Windows if a handle is still open
        self.data_dir = self.root / "data"
        self.password = new_password()
        self.lock = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock.release)

    def profile(self, name: str = "Alba", *, protected: bool = True, avatar: bytes | None = None) -> profiles.ProfileEntry:
        return profiles.create_profile(self.lock, name, self.password if protected else None, "EUR", avatar_png=avatar)

    def paths(self, profile_id: str) -> tuple[Path, Path, Path]:
        folder = self.lock.profiles_dir
        return folder / f"{profile_id}.db", folder / f"{profile_id}.json", folder / f"{profile_id}.png"

    def metadata(self, profile_id: str) -> dict:
        return json.loads(self.paths(profile_id)[1].read_text(encoding="utf-8"))

    def files(self) -> dict[str, str]:
        return fingerprint(self.data_dir)

    def revision(self, entry: profiles.ProfileEntry) -> int:
        password = self.password if entry.protected else None
        with closing(profiles.open_profile(self.lock, entry.id, password)) as connection:
            return storage.read_revision(connection)

    def assertRefused(self, code: str, action, *, says: str | None = None) -> StorageError:
        before = self.files()
        with self.assertRaises(StorageError) as caught:
            action()
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if says is not None:
            self.assertIn(says, str(caught.exception))
        self.assertEqual(self.files(), before, "a refused operation changed files")
        return caught.exception

    def assertOnlyChanged(self, before: dict[str, str], changed: set[str]) -> None:
        """Every file of the data folder is byte-identical to `before`, except the listed relative paths."""
        after = self.files()
        self.assertEqual({path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}, changed)

    def release_lock_after(self, function_name: str):
        """Really lose the lock (release it) right after `profiles.<function_name>` ran; `take_new_lock` gives the
        rest of the test a new one. Not a mock of the lock: `_require_lock` sees a released lock object."""
        real_function = getattr(profiles, function_name)
        lost_lock = self.lock

        def run_then_release(*args, **kwargs):
            result = real_function(*args, **kwargs)
            lost_lock.release()
            return result

        return mock.patch.object(profiles, function_name, run_then_release)

    def take_new_lock(self) -> None:
        if not self.lock.held:
            self.lock = acquire_instance_lock(self.data_dir)
            self.addCleanup(self.lock.release)

    def assertNoTemporaryFiles(self) -> None:
        self.assertEqual([path.name for path in self.lock.profiles_dir.iterdir() if ".tmp-" in path.name], [])


class RenameTests(MetadataTestCase):
    def test_rename_changes_only_the_name_key(self) -> None:
        entry = self.profile("Alba", avatar=AVATAR_A)
        other = self.profile("Bruno", protected=False)
        revision = self.revision(entry)
        database, json_path, _ = self.paths(entry.id)
        before, metadata = self.files(), self.metadata(entry.id)
        renamed = profiles.rename_profile(self.lock, entry.id, "  Alba Rossi \t")
        self.assertEqual(renamed, profiles.ProfileEntry(entry.id, "available", "Alba Rossi", "EUR", entry.created_at,
                                                        True, True))
        self.assertEqual(self.metadata(entry.id), {**metadata, "name": "Alba Rossi"})
        self.assertEqual(list(self.metadata(entry.id)), list(metadata), "same seven keys in the same order")
        self.assertOnlyChanged(before, {f"profiles/{entry.id}.json"})
        self.assertEqual(self.revision(entry), revision)
        self.assertEqual(profiles.list_profiles(self.lock)[0].name, "Alba Rossi")
        self.assertEqual(self.revision(other), 0)
        self.assertNoTemporaryFiles()
        if WINDOWS:
            self.assertEqual(broad_allow_aces(json_path), [], "the replaced JSON keeps the private access list")

    def test_name_normalisation_lengths_and_types(self) -> None:
        entry = self.profile("Alba")
        decomposed = unicodedata.normalize("NFD", "Zoë Ünal")
        self.assertEqual(profiles.rename_profile(self.lock, entry.id, decomposed).name, "Zoë Ünal")
        self.assertEqual(self.metadata(entry.id)["name"], unicodedata.normalize("NFC", "Zoë Ünal"))
        self.assertEqual(profiles.rename_profile(self.lock, entry.id, "x").name, "x")
        self.assertEqual(profiles.rename_profile(self.lock, entry.id, "é" * 80).name, "é" * 80)
        for bad in ("é" * 81, "", "   ", None, 5, b"Alba", ["Alba"]):
            with self.subTest(repr(bad)[:20]):
                self.assertRefused("data.invalid", lambda: profiles.rename_profile(self.lock, entry.id, bad))

    def test_same_name_is_a_no_op_and_case_or_accent_of_the_own_name_is_a_rename(self) -> None:
        entry = self.profile("Alba")
        json_path = self.paths(entry.id)[1]
        before, modified = self.files(), os.lstat(json_path).st_mtime_ns
        with mock.patch.object(profiles, "_write_temporary_file", side_effect=AssertionError("no write")):
            self.assertEqual(profiles.rename_profile(self.lock, entry.id, " Alba ").name, "Alba")
            self.assertEqual(profiles.rename_profile(self.lock, entry.id, unicodedata.normalize("NFD", "Alba")).name, "Alba")
        self.assertEqual(self.files(), before)
        self.assertEqual(os.lstat(json_path).st_mtime_ns, modified, "a no-op does not even touch the time stamp")
        self.assertEqual(profiles.rename_profile(self.lock, entry.id, "ALBA").name, "ALBA")
        self.assertEqual(profiles.rename_profile(self.lock, entry.id, "Àlba").name, "Àlba")
        self.assertEqual(self.metadata(entry.id)["name"], "Àlba")

    def test_conflicts_include_unavailable_profiles_and_casefold(self) -> None:
        entry = self.profile("Alba")
        self.profile("Straße")
        missing = self.profile("Carla")
        self.paths(missing.id)[0].rename(self.root / "moved-away.db")  # now "unavailable": its name stays taken
        for taken in ("STRASSE", "strasse", "CARLA", unicodedata.normalize("NFD", "Straße"), " carla "):
            with self.subTest(taken):
                self.assertRefused("profile.name_conflict", lambda: profiles.rename_profile(self.lock, entry.id, taken))
        damaged = self.profile("Dario")
        self.paths(damaged.id)[1].write_text("{broken", encoding="utf-8")  # a damaged JSON gives no name
        self.assertEqual(profiles.rename_profile(self.lock, entry.id, "Dario").name, "Dario")

    def test_refusals_on_identifiers_locks_and_files_write_nothing(self) -> None:
        entry = self.profile("Alba")
        database, json_path, _ = self.paths(entry.id)
        with mock.patch.object(profiles, "_profile_paths", side_effect=AssertionError("path built")):
            for bad in ("../" + entry.id[3:], entry.id.upper(), entry.id[:31], entry.id + "0", None, 7):
                with self.subTest(repr(bad)):
                    self.assertRefused("profile.unavailable", lambda: profiles.rename_profile(self.lock, bad, "Nuovo"))
        unknown = "0" * 32
        self.assertRefused("profile.unavailable", lambda: profiles.rename_profile(self.lock, unknown, "Nuovo"))
        released = acquire_instance_lock(self.root / "other")
        released.release()
        self.assertRefused("internal", lambda: profiles.rename_profile(released, entry.id, "Nuovo"))
        self.assertRefused("internal", lambda: profiles.rename_profile(object(), entry.id, "Nuovo"))
        moved = self.root / "moved.db"
        database.rename(moved)
        self.assertRefused("profile.unavailable", lambda: profiles.rename_profile(self.lock, entry.id, "Nuovo"))
        database.mkdir()
        self.assertRefused("profile.damaged", lambda: profiles.rename_profile(self.lock, entry.id, "Nuovo"))
        database.rmdir()
        moved.rename(database)
        original = json_path.read_bytes()
        for content in (b"{broken", b"", json.dumps({**self.metadata(entry.id), "id": "f" * 32}).encode()):
            json_path.write_bytes(content)
            self.assertRefused("profile.damaged", lambda: profiles.rename_profile(self.lock, entry.id, "Nuovo"))
        json_path.unlink()
        json_path.mkdir()
        self.assertRefused("profile.damaged", lambda: profiles.rename_profile(self.lock, entry.id, "Nuovo"))
        json_path.rmdir()
        if WINDOWS:
            outside = self.root / "outside"
            make_junction(json_path, outside)
            self.assertRefused("profile.damaged", lambda: profiles.rename_profile(self.lock, entry.id, "Nuovo"))
            self.assertEqual(list(outside.iterdir()), [], "the junction target is never written")
            json_path.rmdir()
        json_path.write_bytes(original)
        self.assertEqual(profiles.rename_profile(self.lock, entry.id, "Nuovo").name, "Nuovo")

    @unittest.skipUnless(WINDOWS, "access lists are a Windows test of this module")
    def test_an_unreadable_json_is_an_io_error_not_a_missing_profile(self) -> None:
        entry = self.profile("Alba")
        json_path = self.paths(entry.id)[1]
        before = self.files()
        deny_read(json_path)
        try:
            with self.assertRaises(StorageError) as caught:
                profiles.rename_profile(self.lock, entry.id, "Nuovo")
            self.assertEqual(caught.exception.code, "storage.io")
            self.assertEqual(profiles.list_profiles(self.lock)[0].status, "damaged", "list rule unchanged")
            with self.assertRaises(StorageError) as caught:
                profiles.read_profile_avatar(self.lock, entry.id)
            self.assertEqual(caught.exception.code, "storage.io")
        finally:
            allow_read(json_path)
        self.assertEqual(self.files(), before)

    def test_changes_between_the_checks_and_the_replace_publish_nothing(self) -> None:
        """A lock really released before the replace; fault injection: an outside change of the JSON and every write
        step failing."""
        entry = self.profile("Alba")
        json_path = self.paths(entry.id)[1]
        real_write = profiles._write_temporary_file

        def write_then(action):
            def wrapper(*args, **kwargs):
                result = real_write(*args, **kwargs)
                action()
                return result
            return wrapper

        with self.release_lock_after("_write_temporary_file"), self.assertRaises(StorageError) as caught:
            profiles.rename_profile(self.lock, entry.id, "Nuovo")
        self.assertEqual(caught.exception.code, "internal")
        self.take_new_lock()
        self.assertEqual(self.metadata(entry.id)["name"], "Alba")
        self.assertNoTemporaryFiles()

        outside = {**self.metadata(entry.id), "name": "Modificato fuori"}
        with mock.patch.object(profiles, "_write_temporary_file",
                               write_then(lambda: json_path.write_text(json.dumps(outside), encoding="utf-8"))):
            with self.assertRaises(StorageError) as caught:
                profiles.rename_profile(self.lock, entry.id, "Nuovo")
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertEqual(self.metadata(entry.id)["name"], "Modificato fuori", "the outside change is not overwritten")
        self.assertNoTemporaryFiles()

        before = self.files()
        failures = {
            "write": mock.patch.object(profiles, "_write_temporary_file", side_effect=OSError("synthetic")),
            "fsync": mock.patch.object(profiles.os, "fsync", side_effect=OSError("synthetic")),
            "replace": mock.patch.object(profiles.os, "replace", side_effect=PermissionError("synthetic")),
        }
        for label, failure in failures.items():
            with self.subTest(label), failure:
                with self.assertRaises(StorageError) as caught:
                    profiles.rename_profile(self.lock, entry.id, "Nuovo")
                self.assertEqual(caught.exception.code, "storage.io")
                self.assertIn("nothing was changed", str(caught.exception))
            self.assertEqual(self.files(), before)

    def test_a_colliding_temporary_name_is_never_adopted_or_removed(self) -> None:
        entry = self.profile("Alba")
        json_path = self.paths(entry.id)[1]
        foreign = json_path.with_name(f"{json_path.name}.tmp-{'a' * 32}")
        foreign.write_bytes(b"someone else's file")
        before = self.files()
        with mock.patch.object(profiles.secrets, "token_hex", return_value="a" * 32):
            with self.assertRaises(StorageError) as caught:
                profiles.rename_profile(self.lock, entry.id, "Nuovo")
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertEqual(self.files(), before)
        self.assertEqual(foreign.read_bytes(), b"someone else's file")

    def test_metadata_functions_never_open_sqlite(self) -> None:
        entry = self.profile("Alba", avatar=AVATAR_A)
        missing = self.profile("Bruno")
        self.paths(missing.id)[0].rename(self.root / "moved.db")
        forbidden = AssertionError("SQLite must not be opened for metadata")
        with mock.patch.object(storage, "_connect", side_effect=forbidden), \
                mock.patch.object(storage, "open_database", side_effect=forbidden), \
                mock.patch("sqlcipher3.connect", side_effect=forbidden):
            profiles.rename_profile(self.lock, entry.id, "Nuovo")
            profiles.set_profile_avatar(self.lock, entry.id, AVATAR_B)
            self.assertEqual(profiles.read_profile_avatar(self.lock, entry.id), AVATAR_B)
            profiles.remove_profile_avatar(self.lock, entry.id)
            profiles.list_profiles(self.lock)
            profiles.remove_missing_profile_reference(self.lock, missing.id)


class AvatarTests(MetadataTestCase):
    def test_creation_with_and_without_avatar_for_both_kinds_of_profile(self) -> None:
        for protected in (True, False):
            with self.subTest(protected=protected):
                entry = self.profile(f"Con {protected}", protected=protected, avatar=AVATAR_A)
                plain = self.profile(f"Senza {protected}", protected=protected)
                self.assertEqual((entry.has_avatar, entry.protected), (True, protected))
                self.assertTrue(self.metadata(entry.id)["avatar"])
                self.assertEqual(self.paths(entry.id)[2].read_bytes(), AVATAR_A)
                self.assertEqual(profiles.read_profile_avatar(self.lock, entry.id), AVATAR_A)
                self.assertEqual(self.revision(entry), 0)
                self.assertFalse(plain.has_avatar or self.metadata(plain.id)["avatar"])
                self.assertFalse(os.path.lexists(self.paths(plain.id)[2]))
                self.assertIsNone(profiles.read_profile_avatar(self.lock, plain.id))
                self.assertEqual(set(self.metadata(entry.id)), profiles.PROFILE_JSON_KEYS)
                if WINDOWS:
                    self.assertEqual(broad_allow_aces(self.paths(entry.id)[2]), [])
        self.assertNoTemporaryFiles()
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [])

    def test_an_invalid_avatar_is_refused_before_anything_is_written(self) -> None:
        self.profile("Alba")
        for label, value in {"metadata chunk": INVALID_AVATAR, "JPEG": b"\xff\xd8\xff\xe0", "empty": b"",
                             "text": "png", "16-bit": png(header=ihdr(bit_depth=16))}.items():
            with self.subTest(label), mock.patch.object(storage, "create_database", side_effect=AssertionError("written")):
                self.assertRefused("profile.avatar_invalid",
                                   lambda: profiles.create_profile(self.lock, "Bruno", None, "EUR", avatar_png=value))
                existing = profiles.list_profiles(self.lock)[0].id
                self.assertRefused("profile.avatar_invalid", lambda: profiles.set_profile_avatar(self.lock, existing, value))

    def test_handled_creation_failures_remove_the_avatar_of_the_call_only(self) -> None:
        """Fault injection at each step after the image was written."""
        self.profile("Alba", avatar=AVATAR_A)
        failures = {
            "public file": mock.patch.object(profiles, "_write_public_json", side_effect=OSError("synthetic")),
            "database rename": mock.patch.object(profiles, "_publish_database", side_effect=OSError("synthetic")),
        }
        for label, failure in failures.items():
            with self.subTest(label):
                before = self.files()
                with failure, self.assertRaises(OSError):
                    profiles.create_profile(self.lock, "Bruno", None, "EUR", avatar_png=AVATAR_B)
                self.assertEqual(self.files(), before)

    def test_add_replace_and_remove_follow_the_approved_order(self) -> None:
        entry = self.profile("Alba", protected=False)
        other = self.profile("Bruno", avatar=AVATAR_A)
        database, json_path, avatar = self.paths(entry.id)
        others_before = {path: digest for path, digest in self.files().items() if entry.id not in path}

        before = self.files()
        self.assertTrue(profiles.set_profile_avatar(self.lock, entry.id, AVATAR_A).has_avatar)  # add: PNG, then flag
        self.assertOnlyChanged(before, {f"profiles/{entry.id}.json", f"profiles/{entry.id}.png"})
        self.assertTrue(self.metadata(entry.id)["avatar"])

        json_bytes, modified = json_path.read_bytes(), os.lstat(json_path).st_mtime_ns
        before = self.files()
        replaced = profiles.set_profile_avatar(self.lock, entry.id, bytearray(AVATAR_B))  # replace: PNG only
        self.assertEqual((replaced.has_avatar, replaced.protected), (True, False))
        self.assertOnlyChanged(before, {f"profiles/{entry.id}.png"})
        self.assertEqual((json_path.read_bytes(), os.lstat(json_path).st_mtime_ns), (json_bytes, modified))
        self.assertEqual(profiles.read_profile_avatar(self.lock, entry.id), AVATAR_B)

        before = self.files()
        self.assertFalse(profiles.remove_profile_avatar(self.lock, entry.id).has_avatar)  # remove: flag, then PNG
        self.assertOnlyChanged(before, {f"profiles/{entry.id}.json", f"profiles/{entry.id}.png"})
        self.assertFalse(self.metadata(entry.id)["avatar"] or os.path.lexists(avatar))
        before = self.files()
        with mock.patch.object(profiles, "_write_temporary_file", side_effect=AssertionError("no write")):
            profiles.remove_profile_avatar(self.lock, entry.id)  # idempotent: nothing written
        self.assertEqual(self.files(), before)

        self.assertEqual({path: digest for path, digest in self.files().items() if entry.id not in path}, others_before)
        self.assertEqual(self.revision(entry), 0)
        self.assertEqual(profiles.read_profile_avatar(self.lock, other.id), AVATAR_A)
        self.assertNoTemporaryFiles()

    def test_leftover_and_broken_images_are_handled_only_by_explicit_requests(self) -> None:
        entry = self.profile("Alba", avatar=AVATAR_A)
        _, json_path, avatar = self.paths(entry.id)
        # flag true, image invalid / oversized / missing: fallback to the initials, nothing repaired or deleted
        for label, content in {"invalid": INVALID_AVATAR, "truncated": AVATAR_A[:-5],
                               "oversized": AVATAR_A + b"\x00" * profiles.AVATAR_MAX_BYTES, "missing": None}.items():
            with self.subTest(label):
                if content is None:
                    avatar.unlink()
                else:
                    avatar.write_bytes(content)
                before = self.files()
                self.assertIsNone(profiles.read_profile_avatar(self.lock, entry.id))
                self.assertFalse(profiles.list_profiles(self.lock)[0].has_avatar)
                with closing(profiles.open_profile(self.lock, entry.id, self.password)):  # money stays reachable
                    pass
                self.assertEqual(self.files(), before)
                self.assertTrue(profiles.set_profile_avatar(self.lock, entry.id, AVATAR_B).has_avatar)  # explicit fix
                self.assertEqual(avatar.read_bytes(), AVATAR_B)
        # flag false with a leftover PNG: never read, never shown; an explicit add replaces it, a removal deletes it
        profiles.remove_profile_avatar(self.lock, entry.id)
        avatar.write_bytes(AVATAR_A)
        with mock.patch.object(profiles, "_usable_avatar", side_effect=AssertionError("PNG read")):
            self.assertIsNone(profiles.read_profile_avatar(self.lock, entry.id))
            self.assertFalse(profiles.list_profiles(self.lock)[0].has_avatar)
        json_bytes = json_path.read_bytes()
        profiles.remove_profile_avatar(self.lock, entry.id)
        self.assertFalse(os.path.lexists(avatar))
        self.assertEqual(json_path.read_bytes(), json_bytes, "flag already false: the JSON is not rewritten")
        avatar.write_bytes(INVALID_AVATAR)
        self.assertTrue(profiles.set_profile_avatar(self.lock, entry.id, AVATAR_A).has_avatar)
        self.assertEqual(avatar.read_bytes(), AVATAR_A)

    def test_anomalous_avatar_paths_are_never_followed_or_deleted(self) -> None:
        entry = self.profile("Alba", avatar=AVATAR_A)
        avatar = self.paths(entry.id)[2]
        avatar.unlink()
        cases = {"folder": lambda: avatar.mkdir()}
        if WINDOWS:
            cases["junction"] = lambda: make_junction(avatar, self.root / "outside")
            cases["dangling junction"] = lambda: make_dangling_junction(avatar, self.root / "gone")
        for label, make in cases.items():
            with self.subTest(label):
                make()
                if label == "junction":
                    (self.root / "outside" / "keep.txt").write_bytes(b"outside")
                self.assertIsNone(profiles.read_profile_avatar(self.lock, entry.id))
                self.assertFalse(profiles.list_profiles(self.lock)[0].has_avatar)
                self.assertRefused("storage.io", lambda: profiles.set_profile_avatar(self.lock, entry.id, AVATAR_B))
                self.assertRefused("storage.io", lambda: profiles.remove_profile_avatar(self.lock, entry.id))
                self.assertTrue(os.path.lexists(avatar))
                avatar.rmdir()  # removes the folder or the junction itself, never its target
        if WINDOWS:
            self.assertEqual((self.root / "outside" / "keep.txt").read_bytes(), b"outside")

    @unittest.skipUnless(WINDOWS, "Windows refuses to replace or delete a file that is open without delete sharing")
    def test_a_real_file_in_use_refuses_the_replace_and_the_deletion(self) -> None:
        entry = self.profile("Alba", avatar=AVATAR_A)
        _, json_path, avatar = self.paths(entry.id)
        before = self.files()
        with open(avatar, "rb"):  # another reader holds the image (Python opens without FILE_SHARE_DELETE)
            with self.assertRaises(StorageError) as caught:
                profiles.set_profile_avatar(self.lock, entry.id, AVATAR_B)
            self.assertEqual(caught.exception.code, "storage.io")
            self.assertIn("nothing was changed", str(caught.exception))
            self.assertIsInstance(caught.exception.__cause__, PermissionError)
            self.assertNoTemporaryFiles()
            self.assertEqual(self.files(), before)
            with self.assertRaises(StorageError) as caught:
                profiles.remove_profile_avatar(self.lock, entry.id)
            self.assertEqual(caught.exception.code, "storage.io")
            self.assertIn("not shown any more", str(caught.exception))  # the flag WAS published: said, not hidden
            self.assertFalse(self.metadata(entry.id)["avatar"])
            self.assertEqual(avatar.read_bytes(), AVATAR_A)
        profiles.remove_profile_avatar(self.lock, entry.id)  # a new explicit request completes the removal
        self.assertFalse(os.path.lexists(avatar))

    def test_a_failed_flag_after_the_published_image_is_reported_as_such(self) -> None:
        """Fault injection: the JSON replace fails after the PNG was published."""
        entry = self.profile("Alba")
        avatar = self.paths(entry.id)[2]
        real_replace = os.replace

        def replace_png_only(source, target):
            if os.fspath(target).endswith(".json"):
                raise PermissionError("synthetic")
            return real_replace(source, target)

        with mock.patch.object(profiles.os, "replace", replace_png_only):
            with self.assertRaises(StorageError) as caught:
                profiles.set_profile_avatar(self.lock, entry.id, AVATAR_A)
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertIn("image was saved", str(caught.exception))
        self.assertEqual(avatar.read_bytes(), AVATAR_A)  # not rolled back
        self.assertFalse(self.metadata(entry.id)["avatar"])
        self.assertIsNone(profiles.read_profile_avatar(self.lock, entry.id))
        self.assertNoTemporaryFiles()
        self.assertTrue(profiles.set_profile_avatar(self.lock, entry.id, AVATAR_A).has_avatar)

    def test_a_png_write_failure_or_a_lost_lock_changes_nothing(self) -> None:
        """Fault injection on the PNG temporary file; a lock really released right before the replace."""
        entry = self.profile("Alba", avatar=AVATAR_A)
        before = self.files()
        for label, failure in {
            "write": mock.patch.object(profiles, "_write_temporary_file", side_effect=OSError("synthetic")),
            "fsync": mock.patch.object(profiles.os, "fsync", side_effect=OSError("synthetic")),
            "replace": mock.patch.object(profiles.os, "replace", side_effect=PermissionError("synthetic")),
        }.items():
            with self.subTest(label), failure:
                with self.assertRaises(StorageError) as caught:
                    profiles.set_profile_avatar(self.lock, entry.id, AVATAR_B)
                self.assertEqual(caught.exception.code, "storage.io")
            self.assertEqual(self.files(), before)
        with self.release_lock_after("_write_temporary_file"), self.assertRaises(StorageError) as caught:
            profiles.set_profile_avatar(self.lock, entry.id, AVATAR_B)
        self.assertEqual(caught.exception.code, "internal")
        self.take_new_lock()
        self.assertEqual(self.files(), before)

    def test_avatar_operations_need_an_available_profile(self) -> None:
        entry = self.profile("Alba", avatar=AVATAR_A)
        database = self.paths(entry.id)[0]
        database.rename(self.root / "moved.db")
        self.assertEqual(profiles.read_profile_avatar(self.lock, entry.id), AVATAR_A, "the public choice screen")
        self.assertTrue(profiles.list_profiles(self.lock)[0].has_avatar)
        self.assertRefused("profile.unavailable", lambda: profiles.set_profile_avatar(self.lock, entry.id, AVATAR_B))
        self.assertRefused("profile.unavailable", lambda: profiles.remove_profile_avatar(self.lock, entry.id))
        self.assertRefused("profile.unavailable", lambda: profiles.read_profile_avatar(self.lock, "0" * 32))
        self.assertRefused("profile.unavailable", lambda: profiles.read_profile_avatar(self.lock, "../x"))
        self.paths(entry.id)[1].write_text("{", encoding="utf-8")
        self.assertRefused("profile.damaged", lambda: profiles.read_profile_avatar(self.lock, entry.id))

    def test_metadata_before_and_after_protection_and_password_change(self) -> None:
        entry = self.profile("Alba", protected=False, avatar=AVATAR_A)
        profiles.rename_profile(self.lock, entry.id, "Alba prima")
        protected = profiles.protect_profile(self.lock, entry.id, self.password)
        self.assertEqual((protected.protected, protected.has_avatar, protected.name), (True, True, "Alba prima"))
        self.assertEqual(self.paths(entry.id)[2].read_bytes(), AVATAR_A)
        renamed = profiles.rename_profile(self.lock, entry.id, "Alba dopo")
        self.assertTrue(renamed.protected)
        new = new_password()
        changed = profiles.change_password(self.lock, entry.id, self.password, new)
        self.assertEqual((changed.has_avatar, changed.name), (True, "Alba dopo"))
        profiles.remove_profile_avatar(self.lock, entry.id)
        self.assertFalse(profiles.change_password(self.lock, entry.id, new, self.password).has_avatar)
        with closing(profiles.open_profile(self.lock, entry.id, self.password)) as connection:
            self.assertEqual(storage.read_revision(connection), 0)
            self.assertEqual(connection.execute("SELECT currency_code FROM meta").fetchone()[0], "EUR")


class MissingReferenceTests(MetadataTestCase):
    def unavailable(self, name: str = "Alba", avatar: bytes | None = AVATAR_A) -> profiles.ProfileEntry:
        entry = self.profile(name, avatar=avatar)
        self.paths(entry.id)[0].rename(self.root / f"{entry.id}-moved.db")
        return entry

    def test_only_the_json_and_the_png_of_a_missing_profile_are_removed(self) -> None:
        kept = self.profile("Bruno", avatar=AVATAR_B)
        (self.lock.staging_dir / "notes.txt").write_bytes(b"user file")
        for name, avatar in (("Alba", AVATAR_A), ("Carla", None)):
            with self.subTest(name):
                entry = self.unavailable(name, avatar)
                moved_database = self.root / f"{entry.id}-moved.db"
                moved = moved_database.read_bytes()
                before = self.files()
                self.assertIsNone(profiles.remove_missing_profile_reference(self.lock, entry.id))
                self.assertOnlyChanged(before, {f"profiles/{entry.id}.json"} | (
                    {f"profiles/{entry.id}.png"} if avatar else set()))
                listed = [item.id for item in profiles.list_profiles(self.lock)]
                self.assertNotIn(entry.id, listed)
                self.assertIn(kept.id, listed)
                self.assertEqual(moved_database.read_bytes(), moved, "the moved database is never touched")
                self.assertEqual(self.profile(name).name, name, "the name is free again")
        self.assertEqual(profiles.read_profile_avatar(self.lock, kept.id), AVATAR_B)

    def test_any_object_at_the_database_path_blocks_the_removal(self) -> None:
        entry = self.unavailable()
        database = self.paths(entry.id)[0]
        plain = self.profile("Chiaro", protected=False)
        cases = {
            "encrypted database": lambda: shutil.copyfile(self.root / f"{entry.id}-moved.db", database),
            "plain database": lambda: shutil.copyfile(self.paths(plain.id)[0], database),
            "damaged bytes": lambda: database.write_bytes(os.urandom(5000)),
            "empty file": lambda: database.write_bytes(b""),
            "incompatible SQLite": lambda: write_foreign_sqlite(database),
            "folder": lambda: database.mkdir(),
        }
        if WINDOWS:
            cases["junction"] = lambda: make_junction(database, self.root / "outside")
            cases["dangling junction"] = lambda: make_dangling_junction(database, self.root / "gone")
        for label, make in cases.items():
            with self.subTest(label):
                make()
                self.assertRefused("data.conflict", lambda: profiles.remove_missing_profile_reference(self.lock, entry.id))
                database.rmdir() if database.is_dir() or os.path.isjunction(database) else database.unlink()

    def test_any_sqlite_sidecar_blocks_the_removal_and_is_never_touched(self) -> None:
        entry = self.unavailable()
        database = self.paths(entry.id)[0]
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = Path(f"{database}{suffix}")
            cases = {"file": lambda: sidecar.write_bytes(b"synthetic"), "folder": lambda: sidecar.mkdir()}
            if WINDOWS:
                cases["dangling junction"] = lambda: make_dangling_junction(sidecar, self.root / "gone")
            for label, make in cases.items():
                with self.subTest(f"{suffix} {label}"):
                    make()
                    self.assertRefused("storage.journal_present",
                                       lambda: profiles.remove_missing_profile_reference(self.lock, entry.id))
                    sidecar.rmdir() if sidecar.is_dir() or os.path.isjunction(sidecar) else sidecar.unlink()

    def test_uncertain_public_files_and_access_errors_block_the_removal(self) -> None:
        entry = self.unavailable()
        database, json_path, avatar = self.paths(entry.id)
        original = json_path.read_bytes()
        json_path.write_text("{broken", encoding="utf-8")
        self.assertRefused("profile.damaged", lambda: profiles.remove_missing_profile_reference(self.lock, entry.id))
        json_path.unlink()
        json_path.mkdir()
        self.assertRefused("profile.damaged", lambda: profiles.remove_missing_profile_reference(self.lock, entry.id))
        json_path.rmdir()
        self.assertRefused("profile.unavailable", lambda: profiles.remove_missing_profile_reference(self.lock, entry.id))
        json_path.write_bytes(original)
        avatar.unlink()
        avatar.mkdir()
        self.assertRefused("storage.io", lambda: profiles.remove_missing_profile_reference(self.lock, entry.id))
        avatar.rmdir()
        # Fault injection: a real "access denied" on lstat cannot be produced for one path without changing the
        # permissions of the folder; an error other than "not found" must never count as a missing database.
        real_lstat = os.lstat

        def denied(path, *args, **kwargs):
            if os.fspath(path) == os.fspath(database):
                raise PermissionError(13, "synthetic access denied")
            return real_lstat(path, *args, **kwargs)

        with mock.patch.object(profiles.os, "lstat", denied):
            self.assertRefused("storage.io", lambda: profiles.remove_missing_profile_reference(self.lock, entry.id))
        released = acquire_instance_lock(self.root / "other")
        released.release()
        self.assertRefused("internal", lambda: profiles.remove_missing_profile_reference(released, entry.id))
        self.assertRefused("profile.unavailable", lambda: profiles.remove_missing_profile_reference(self.lock, "../x"))
        profiles.remove_missing_profile_reference(self.lock, entry.id)
        self.assertEqual(profiles.list_profiles(self.lock), [])

    def test_a_database_that_comes_back_is_never_left_without_its_reference(self) -> None:
        # Before the confirmation: the list said "unavailable", the database is back when the request arrives.
        entry = self.unavailable()
        database, json_path, avatar = self.paths(entry.id)
        self.assertEqual(profiles.list_profiles(self.lock)[0].status, "unavailable")
        (self.root / f"{entry.id}-moved.db").rename(database)
        self.assertRefused("data.conflict", lambda: profiles.remove_missing_profile_reference(self.lock, entry.id))
        database.rename(self.root / f"{entry.id}-moved.db")
        # Between the two deletions (fault injection: the database reappears right after the PNG is deleted).
        real_unlink = os.unlink

        def unlink_then_restore(path, *args, **kwargs):
            real_unlink(path, *args, **kwargs)
            if os.fspath(path).endswith(".png"):
                shutil.copyfile(self.root / f"{entry.id}-moved.db", database)

        with mock.patch.object(profiles.os, "unlink", unlink_then_restore):
            with self.assertRaises(StorageError) as caught:
                profiles.remove_missing_profile_reference(self.lock, entry.id)
        self.assertEqual(caught.exception.code, "data.conflict")
        self.assertIn("avatar image was removed", str(caught.exception))
        self.assertTrue(json_path.exists() and not os.path.lexists(avatar))
        self.assertEqual(database.read_bytes(), (self.root / f"{entry.id}-moved.db").read_bytes())
        listed = profiles.list_profiles(self.lock)[0]
        self.assertEqual((listed.status, listed.has_avatar), ("available", False))
        with closing(profiles.open_profile(self.lock, entry.id, self.password)):
            pass  # the profile works: its reference was kept

    def test_a_lost_lock_before_the_deletions_removes_nothing(self) -> None:
        """The lock is really released after the first checks, before the checks repeated right before deleting."""
        entry = self.unavailable()
        before = self.files()
        with self.release_lock_after("require_private_folder"), self.assertRaises(StorageError) as caught:
            profiles.remove_missing_profile_reference(self.lock, entry.id)
        self.assertEqual(caught.exception.code, "internal")
        self.take_new_lock()
        self.assertEqual(self.files(), before)


class ResidueTests(MetadataTestCase):
    def test_only_own_png_temporary_files_are_swept(self) -> None:
        entry = self.profile("Alba", avatar=AVATAR_A)
        folder = self.lock.profiles_dir
        hex32 = "b" * 32
        removed = [folder / f"{entry.id}.png.tmp-{hex32}", folder / f"{'c' * 32}.png.tmp-{'d' * 32}",
                   folder / f"{entry.id}.json.tmp-{hex32}"]
        kept = [folder / f"{entry.id.upper()}.png.tmp-{'8' * 32}", folder / f"{entry.id}.png.tmp-{hex32[:31]}",
                folder / f"{entry.id}.png.tmp-{hex32}.bak", folder / f"{entry.id}.PNG.tmp-{'7' * 32}",
                folder / f"{'e' * 32}.png", self.lock.staging_dir / f"{entry.id}.png.tmp-{hex32}"]
        for path in removed + kept:
            path.write_bytes(b"synthetic")
        folder_residue = folder / f"{'f' * 32}.png.tmp-{hex32}"
        folder_residue.mkdir()
        junction_residue = folder / f"{'9' * 32}.png.tmp-{hex32}"
        if WINDOWS:
            make_junction(junction_residue, self.root / "outside")
            (self.root / "outside" / "keep.txt").write_bytes(b"outside")
        avatar_before = self.paths(entry.id)[2].read_bytes()
        self.assertEqual(profiles.remove_creation_residues(self.lock), (3, 1))  # staging: only the stray file counted
        self.assertFalse(any(os.path.lexists(path) for path in removed))
        self.assertTrue(all(path.exists() for path in kept) and folder_residue.is_dir())
        self.assertEqual(self.paths(entry.id)[2].read_bytes(), avatar_before, "a final PNG is never a residue")
        if WINDOWS:
            self.assertTrue(os.path.lexists(junction_residue))
            self.assertEqual((self.root / "outside" / "keep.txt").read_bytes(), b"outside")

    def test_a_regular_looking_file_with_a_reparse_point_is_never_used_or_swept(self) -> None:
        """Fault injection: a reparse point that `os.lstat` reports as a regular file (a cloud placeholder, for
        example) cannot be created without extra tools or privileges, so its `lstat` result is simulated."""
        entry = self.profile("Alba", avatar=AVATAR_A)
        avatar = self.paths(entry.id)[2]
        residue = self.lock.profiles_dir / f"{entry.id}.png.tmp-{'b' * 32}"
        residue.write_bytes(b"synthetic")
        real_lstat = os.lstat

        def reparse_lstat(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if os.fspath(path) in (os.fspath(avatar), os.fspath(residue)):
                return os.stat_result(tuple(info)[:10], {"st_file_attributes": stat.FILE_ATTRIBUTE_REPARSE_POINT})
            return info

        with mock.patch.object(profiles.os, "lstat", reparse_lstat):
            self.assertIsNone(profiles.read_profile_avatar(self.lock, entry.id))
            self.assertRefused("storage.io", lambda: profiles.set_profile_avatar(self.lock, entry.id, AVATAR_B))
            self.assertEqual(profiles.remove_creation_residues(self.lock), (0, 0))
        self.assertTrue(residue.exists())
        self.assertEqual(profiles.read_profile_avatar(self.lock, entry.id), AVATAR_A)


class RealInterruptionTests(unittest.TestCase):
    """A child process dies at each new publication boundary; a new process checks the files under the lock."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-metadata-crash-"))
        self.addCleanup(shutil.rmtree, self.root)

    def prepare(self, label: str, *, avatar: bytes | None, missing: bool = False) -> tuple[Path, str, dict[str, str]]:
        data_dir = self.root / label
        with acquire_instance_lock(data_dir) as lock:
            entry = profiles.create_profile(lock, "Alba", None, "EUR", avatar_png=avatar)
            profiles.create_profile(lock, "Bruno", None, "EUR", avatar_png=AVATAR_A)
            if missing:
                (lock.profiles_dir / f"{entry.id}.db").rename(data_dir / "moved.db")
        return data_dir, entry.id, fingerprint(data_dir)

    def crash(self, operation: str, data_dir: Path, checkpoint: str, profile_id: str = "-") -> None:
        self.assertEqual(run_child(operation, data_dir, checkpoint, profile_id), f"CHECKPOINT {checkpoint}")

    def after(self, data_dir: Path, before: dict[str, str], profile_id: str, *, residues: int) -> dict[str, str]:
        """Files changed by the interruption (relative path -> new digest or None), after the residue sweep."""
        with acquire_instance_lock(data_dir) as lock:
            self.assertEqual(profiles.remove_creation_residues(lock)[0], residues)
        after = fingerprint(data_dir)
        changed = {path: after.get(path) for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
        self.assertTrue(all(profile_id in path or path.startswith("staging/") for path in changed),
                        f"only this profile's public files may change: {sorted(changed)}")
        return changed

    def test_rename(self) -> None:
        data_dir, profile_id, before = self.prepare("rename-before", avatar=None)
        self.crash("rename", data_dir, "before-json-replace", profile_id)
        self.assertEqual(self.after(data_dir, before, profile_id, residues=1), {}, "original JSON intact")
        data_dir, profile_id, before = self.prepare("rename-after", avatar=None)
        self.crash("rename", data_dir, "after-json-replace", profile_id)
        self.assertEqual(set(self.after(data_dir, before, profile_id, residues=0)), {f"profiles/{profile_id}.json"})
        with acquire_instance_lock(data_dir) as lock:
            self.assertIn("Rinominato", [entry.name for entry in profiles.list_profiles(lock)])

    def test_avatar_addition(self) -> None:
        for checkpoint, residues in (("after-png-replace", 0), ("before-json-replace", 1)):
            with self.subTest(checkpoint):
                data_dir, profile_id, before = self.prepare(f"add-{checkpoint}", avatar=None)
                self.crash("set-avatar", data_dir, checkpoint, profile_id)
                changed = self.after(data_dir, before, profile_id, residues=residues)
                self.assertEqual(set(changed), {f"profiles/{profile_id}.png"}, "PNG published, JSON flag still false")
                with acquire_instance_lock(data_dir) as lock:
                    self.assertIsNone(profiles.read_profile_avatar(lock, profile_id))
                    entry = next(item for item in profiles.list_profiles(lock) if item.id == profile_id)
                    self.assertEqual((entry.status, entry.has_avatar), ("available", False))
                    self.assertTrue(profiles.set_profile_avatar(lock, profile_id, AVATAR_B).has_avatar)

    def test_avatar_replacement(self) -> None:
        for checkpoint, residues, expected in (("before-png-replace", 1, AVATAR_A), ("after-png-replace", 0, AVATAR_B)):
            with self.subTest(checkpoint):
                data_dir, profile_id, before = self.prepare(f"replace-{checkpoint}", avatar=AVATAR_A)
                self.crash("set-avatar", data_dir, checkpoint, profile_id)
                changed = self.after(data_dir, before, profile_id, residues=residues)
                self.assertEqual(set(changed), set() if expected == AVATAR_A else {f"profiles/{profile_id}.png"})
                with acquire_instance_lock(data_dir) as lock:
                    self.assertEqual(profiles.read_profile_avatar(lock, profile_id), expected, "old or new, complete")

    def test_avatar_removal(self) -> None:
        for checkpoint, residues in (("before-json-replace", 1), ("before-png-unlink", 0)):
            with self.subTest(checkpoint):
                data_dir, profile_id, before = self.prepare(f"remove-{checkpoint}", avatar=AVATAR_A)
                self.crash("remove-avatar", data_dir, checkpoint, profile_id)
                changed = self.after(data_dir, before, profile_id, residues=residues)
                with acquire_instance_lock(data_dir) as lock:
                    if checkpoint == "before-json-replace":
                        self.assertEqual(changed, {})
                        self.assertEqual(profiles.read_profile_avatar(lock, profile_id), AVATAR_A)
                    else:  # flag false published, PNG still there: not shown; a new request completes the removal
                        self.assertEqual(set(changed), {f"profiles/{profile_id}.json"})
                        self.assertIsNone(profiles.read_profile_avatar(lock, profile_id))
                        self.assertTrue((lock.profiles_dir / f"{profile_id}.png").exists())
                    profiles.remove_profile_avatar(lock, profile_id)
                    self.assertFalse((lock.profiles_dir / f"{profile_id}.png").exists())

    def test_creation_with_avatar(self) -> None:
        for checkpoint in ("before-json-replace", "before-db-replace"):
            with self.subTest(checkpoint):
                data_dir, _, before = self.prepare(f"create-{checkpoint}", avatar=None)
                self.crash("create", data_dir, checkpoint)
                residues = 2 if checkpoint == "before-json-replace" else 1  # staging database (+ temporary JSON)
                with acquire_instance_lock(data_dir) as lock:
                    self.assertEqual(profiles.remove_creation_residues(lock), (residues, 0))
                    pngs = [path for path in lock.profiles_dir.glob("*.png") if path.name[:-4] not in before_ids(before)]
                    self.assertEqual(len(pngs), 1, "the new PNG is neither removed nor adopted by the sweep")
                    new_id = pngs[0].name[:-4]
                    entries = {entry.id: entry for entry in profiles.list_profiles(lock)}
                    self.assertFalse(os.path.lexists(lock.profiles_dir / f"{new_id}.db"))
                    if checkpoint == "before-json-replace":  # PNG without JSON: ignored, not a profile
                        self.assertNotIn(new_id, entries)
                    else:  # JSON without database: "unavailable", never usable; the avatar can still be shown
                        self.assertEqual((entries[new_id].status, entries[new_id].has_avatar), ("unavailable", True))
                        with self.assertRaises(StorageError) as caught:
                            profiles.open_profile(lock, new_id, None)
                        self.assertEqual(caught.exception.code, "profile.unavailable")
                        profiles.remove_missing_profile_reference(lock, new_id)
                        self.assertFalse(os.path.lexists(pngs[0]))
                    self.assertEqual(profiles.create_profile(lock, "Nuovo", None, "EUR").status, "available")

    def test_removal_of_a_missing_reference(self) -> None:
        data_dir, profile_id, before = self.prepare("reference-after-png", avatar=AVATAR_A, missing=True)
        self.crash("remove-reference", data_dir, "after-png-unlink", profile_id)
        self.assertEqual(self.after(data_dir, before, profile_id, residues=0), {f"profiles/{profile_id}.png": None})
        with acquire_instance_lock(data_dir) as lock:
            entry = next(item for item in profiles.list_profiles(lock) if item.id == profile_id)
            self.assertEqual((entry.status, entry.has_avatar), ("unavailable", False), "still visible, initials")
            profiles.remove_missing_profile_reference(lock, profile_id)  # a new request completes the removal
        data_dir, profile_id, before = self.prepare("reference-after-json", avatar=AVATAR_A, missing=True)
        self.crash("remove-reference", data_dir, "after-json-unlink", profile_id)
        self.assertEqual(self.after(data_dir, before, profile_id, residues=0),
                         {f"profiles/{profile_id}.png": None, f"profiles/{profile_id}.json": None})
        self.assertTrue((data_dir / "moved.db").exists())


def before_ids(before: dict[str, str]) -> set[str]:
    return {Path(path).stem for path in before if path.startswith("profiles/")}


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
