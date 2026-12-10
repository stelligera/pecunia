"""Tests of the definitive deletion of a profile (`profiles.delete_profile`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_profile_deletion -v

Every test works in its own temporary folder with synthetic profiles, synthetic backups (plain files with backup-like
names, never real backups) and foreign files. Refusals are checked with a SHA-256 fingerprint of every file of the
profiles, staging and backup folders and of an "external" folder, before and after; and `os.unlink` is watched so a
refusal is shown to delete nothing. Passwords are random and reach child processes on stdin in UTF-8 only.

Real cases (Windows/NTFS): an open SQLCipher connection that makes the deletion of the database fail, open file
handles that make the deletion of the avatar or of the JSON fail after the database is gone, directory junctions,
hard links, an authentic hot journal. Fault injection (patches in this process) is named as such in each test.
Interruptions are REAL: a child process runs the real `delete_profile` and dies with os._exit right before or after
a declared `os.unlink`; another process (this one) checks the state afterwards. A kill does not simulate a power loss.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import profiles, storage
from pecunia.profiles import acquire_instance_lock
from pecunia.storage import StorageError
from tests.test_avatar import png
from tests.test_profile_protection import ProtectionTestCase, fingerprint, new_password, oracle_profile
from tests.test_profile_protection import start_child as start_protection_child
from tests.test_storage_recovery import JOURNAL_MAGIC, finish

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"
if WINDOWS:
    import _winapi

AVATAR = png(4, 3)
INVALID_CONSENTS = [False, None, 1, "true", "True", [True], 1.0]
CREATED_NAME = object()  # sentinel of DeletionTestCase.delete: "the name given at creation"


def make_junction(link: Path, target: Path) -> None:
    """A directory junction at `link` (target created if needed). Not a symbolic link: no privilege needed."""
    target.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(link))


# Audit hook (PEP 578): records the paths Python opens, lists or removes while `_EVENTS["on"]` is True. Used to show
# that a deletion never looks into a backup folder. It cannot be removed; it costs nothing while off.
_EVENTS: dict = {"on": False, "seen": []}


def _record_events(event: str, arguments: tuple) -> None:
    if _EVENTS["on"] and event in ("open", "os.listdir", "os.scandir", "os.remove", "os.rmdir", "os.rename"):
        _EVENTS["seen"].append((event, os.fspath(arguments[0]) if arguments and isinstance(
            arguments[0], (str, bytes, os.PathLike)) else ""))


sys.addaudithook(_record_events)


# Child process: real interruptions around each os.unlink of delete_profile


CHECKPOINTS = {  # name -> (suffix of the unlinked path, die before or after the call)
    "before-db-unlink": (".db", "before"),
    "after-db-unlink": (".db", "after"),
    "after-png-unlink": (".png", "after"),
    "after-json-unlink": (".json", "after"),
}


def child_main(data_dir: str, profile_id: str, name: str, checkpoint: str) -> None:
    line = sys.stdin.buffer.readline().decode("utf-8").rstrip("\r\n")
    password = None if line == "<no password>" else line
    suffix, when = CHECKPOINTS[checkpoint]
    real_unlink = os.unlink

    def stop_at_checkpoint(path, *args, **kwargs):
        hit = os.fspath(path).endswith(suffix)
        if hit and when == "before":
            print(f"CHECKPOINT {checkpoint}", flush=True)
            os._exit(0)  # no finally, no cleanup, no lock release by Python: like a crash
        real_unlink(path, *args, **kwargs)
        if hit and when == "after":
            print(f"CHECKPOINT {checkpoint}", flush=True)
            os._exit(0)

    lock = acquire_instance_lock(Path(data_dir))
    with mock.patch.object(os, "unlink", stop_at_checkpoint):
        profiles.delete_profile(lock, profile_id, password=password, confirmation_name=name, consent=True)
    print("NOT CRASHED", flush=True)


def run_child(data_dir: Path, profile_id: str, name: str, checkpoint: str, password: str | None) -> str:
    process = subprocess.Popen(
        [sys.executable, "-B", "-E", "-s", "-m", "tests.test_profile_deletion", "child", str(data_dir), profile_id,
         name, checkpoint], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    output, _ = process.communicate(("<no password>" if password is None else password) + "\n", timeout=120)
    return output.strip()


# Fixtures


class DeletionTestCase(ProtectionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.external = self.root / "Backup esterni"  # a folder chosen by the user for backups (synthetic)
        self.external.mkdir()
        self.backups = self.data_dir / "backups"

    def watched_folders(self) -> tuple[Path, ...]:
        return (self.data_dir / "profiles", self.data_dir / "staging", self.backups, self.external)

    def everything(self) -> dict[str, str]:
        return fingerprint(*self.watched_folders())

    def profile_with_backups(self, name: str, password: str | None, *, avatar: bool = True) -> profiles.ProfileEntry:
        profile = profiles.create_profile(self.lock_object, name, password, "EUR",
                                          avatar_png=AVATAR if avatar else None)
        folder = self.backups / profile.id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"backup_{name.lower()}_20260101_000000.zip").write_bytes(b"synthetic backup " + name.encode())
        (self.external / f"backup_{name.lower()}_20260102_000000.zip").write_bytes(b"synthetic external " + name.encode())
        return profile

    def bystanders(self) -> profiles.ProfileEntry:
        """Another profile (with avatar), its backups, a database without JSON and foreign files: never touched."""
        other = self.profile_with_backups("Estraneo", new_password())
        (self.data_dir / "profiles" / f"{profiles.new_profile_id()}.db").write_bytes(b"database without json")
        (self.data_dir / "profiles" / "note.txt").write_bytes(b"foreign")
        (self.data_dir / "staging" / "estraneo.tmp").write_bytes(b"foreign")
        return other

    def delete(self, profile: profiles.ProfileEntry, password=None, name=CREATED_NAME, consent=True) -> None:
        """`name` defaults to the name the profile was created with (a sentinel: None is a value to test)."""
        profiles.delete_profile(self.lock_object, profile.id, password=password,
                                confirmation_name=profile.name if name is CREATED_NAME else name, consent=consent)

    def assertDeletesNothing(self, code: str, action) -> StorageError:
        """Refused with `code`, no os.unlink at all, every watched byte unchanged, the lock still held."""
        unlinked, real = [], os.unlink

        def watch(path, *args, **kwargs):
            unlinked.append(os.fspath(path))
            return real(path, *args, **kwargs)

        before = self.everything()
        with mock.patch.object(os, "unlink", watch), self.assertRaises(StorageError) as caught:
            action()
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        self.assertEqual(unlinked, [], "a refusal deleted something")
        self.assertEqual(self.everything(), before, "a refusal changed files")
        self.assertTrue(self.lock_object.held)
        return caught.exception

    def assertGone(self, profile_id: str) -> None:
        database, journal, public = self.paths(profile_id)
        for path in (database, database.with_suffix(".png"), public, journal):
            self.assertFalse(os.path.lexists(path), path.name)
        self.assertNotIn(profile_id, [entry.id for entry in profiles.list_profiles(self.lock_object)])


# Contract


class DeletionContract(DeletionTestCase):
    def test_a_plain_populated_profile_with_avatar_is_deleted_in_order_and_nothing_else(self) -> None:
        profile, _ = oracle_profile(self)  # every table filled
        profiles.set_profile_avatar(self.lock_object, profile.id, AVATAR)
        folder = self.backups / profile.id
        folder.mkdir(parents=True)
        (folder / "backup_completo_20260101_000000.zip").write_bytes(b"synthetic backup")
        (self.external / "backup_completo_20260102_000000.zip").write_bytes(b"synthetic external")
        other = self.bystanders()
        database, _, public = self.paths(profile.id)
        survivors = {key: value for key, value in self.everything().items()
                     if not key.endswith((f"{profile.id}.db", f"{profile.id}.png", f"{profile.id}.json"))}
        unlinked, modes, real_unlink, real_connect = [], [], os.unlink, storage._connect

        def watch_unlink(path, *args, **kwargs):
            unlinked.append(Path(path).name)
            return real_unlink(path, *args, **kwargs)

        def watch_connect(path, mode, password, *, owner):
            modes.append((Path(path).name, mode))
            return real_connect(path, mode, password, owner=owner)

        _EVENTS["seen"].clear()
        _EVENTS["on"] = True
        try:
            with mock.patch.object(os, "unlink", watch_unlink), mock.patch.object(storage, "_connect", watch_connect):
                self.delete(profile, None, "Completo")
        finally:
            _EVENTS["on"] = False
        self.assertEqual(unlinked, [f"{profile.id}.db", f"{profile.id}.png", f"{profile.id}.json"])
        self.assertEqual(modes, [(database.name, "ro")], "validated read-only only: no write, no recovery, no copy")
        backup_access = [path for _, path in _EVENTS["seen"] if "backup" in path.lower()]
        self.assertEqual(backup_access, [], "the deletion never looks into backups")
        self.assertGone(profile.id)
        self.assertEqual(self.everything(), survivors, "backups, the other profile and foreign files stay")
        self.assertEqual([entry.id for entry in profiles.list_profiles(self.lock_object)], [other.id])
        self.assertEqual(list((self.data_dir / "staging").iterdir()), [self.data_dir / "staging" / "estraneo.tmp"])
        profiles.create_profile(self.lock_object, "Completo", None, "EUR")  # the name is free again

    def test_a_protected_profile_needs_its_current_password_in_any_nfc_spelling(self) -> None:
        tail = secrets.token_hex(4)
        profile = self.profile_with_backups("Protetto", "Café-" + tail, avatar=False)
        for wrong in (None, new_password(), "Cafe-" + tail):
            self.assertDeletesNothing("profile.credentials", lambda: self.delete(profile, wrong))
        self.delete(profile, "Café-" + tail)  # NFC spelling of the same password
        self.assertGone(profile.id)
        self.assertTrue(any(self.backups.iterdir()), "its backups stay")


class RefusalsBeforeAnyDeletion(DeletionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.bystanders()
        self.plain = self.profile_with_backups("Alba Verdi", None)
        self.protected = self.profile_with_backups("Bruno", self.password)

    def test_consent_name_and_password_must_be_exact(self) -> None:
        for consent in INVALID_CONSENTS:
            with self.subTest(consent=consent):
                error = self.assertDeletesNothing("data.invalid", lambda: self.delete(self.plain, consent=consent))
                self.assertIn("'consent'", str(error))
        with self.assertRaises(TypeError):  # all three keywords are required
            profiles.delete_profile(self.lock_object, self.plain.id, password=None, confirmation_name="Alba Verdi")
        for name in ("alba verdi", "Alba Verdi ", " Alba Verdi", "Alba  Verdi", "Alba", None, 7):
            with self.subTest(name=name):
                error = self.assertDeletesNothing("data.invalid", lambda: self.delete(self.plain, name=name))
                self.assertIn("'confirmation_name'", str(error))
        for password in ("", "short", True, b"bytes-password", "spazio interno x"):
            self.assertDeletesNothing("password.policy", lambda: self.delete(self.protected, password))
        self.assertDeletesNothing("profile.credentials", lambda: self.delete(self.plain, self.password))
        self.assertDeletesNothing("profile.credentials", lambda: self.delete(self.protected, None))
        profiles.rename_profile(self.lock_object, self.plain.id, "Alba Rossi")
        self.assertDeletesNothing("data.invalid", lambda: self.delete(self.plain, name="Alba Verdi"))  # old name
        nfd = "Café Nero"
        profiles.rename_profile(self.lock_object, self.plain.id, nfd)  # stored in NFC
        self.assertDeletesNothing("data.invalid", lambda: self.delete(self.plain, name=nfd))
        self.delete(self.plain, name="Café Nero")
        self.assertGone(self.plain.id)

    def test_missing_damaged_and_incompatible_profiles_and_wrong_locks(self) -> None:
        database, journal, public = self.paths(self.plain.id)
        for profile_id in (secrets.token_hex(16), "../" + self.plain.id, self.plain.id.upper()):
            self.assertDeletesNothing("profile.unavailable", lambda: profiles.delete_profile(
                self.lock_object, profile_id, password=None, confirmation_name="Alba Verdi", consent=True))
        released = acquire_instance_lock(self.root / "altro")
        released.release()
        self.assertDeletesNothing("internal", lambda: profiles.delete_profile(
            released, self.plain.id, password=None, confirmation_name="Alba Verdi", consent=True))
        with self.assertRaises(StorageError) as caught:  # a real second instance on the same folder
            acquire_instance_lock(self.data_dir)
        self.assertEqual(caught.exception.code, "instance.locked")
        original_json = public.read_bytes()
        public.write_text("{damaged", encoding="utf-8")
        self.assertDeletesNothing("profile.damaged", lambda: self.delete(self.plain, name="Alba Verdi"))
        public.write_bytes(original_json.replace(b'"EUR"', b'"USD"'))  # formally valid, another currency
        self.assertDeletesNothing("profile.damaged", lambda: self.delete(self.plain, name="Alba Verdi"))
        public.write_bytes(original_json)
        original = database.read_bytes()
        cases = {
            "missing database": (lambda: database.unlink(), "profile.unavailable"),
            "foreign SQLite": (lambda: self.write_foreign(database), "profile.incompatible"),
            "damaged page": (lambda: database.write_bytes(original[:-4096] + secrets.token_bytes(4096)),
                             "profile.damaged"),
            "folder": (lambda: (database.unlink(), database.mkdir()), "profile.damaged"),
        }
        if WINDOWS:
            cases["junction"] = (lambda: (database.unlink(), make_junction(database, self.root / "altrove")),
                                 "profile.damaged")
        for label, (make, code) in cases.items():
            with self.subTest(label):
                make()
                with mock.patch.object(profiles, "remove_missing_profile_reference",
                                       side_effect=AssertionError("never called automatically")):
                    error = self.assertDeletesNothing(code, lambda: self.delete(self.plain, name="Alba Verdi"))
                if label == "missing database":
                    self.assertIn("remove_missing_profile_reference", str(error))
                if database.is_dir() or (WINDOWS and os.path.lexists(database) and not database.is_file()):
                    os.rmdir(database)  # the junction or folder made by this test
                else:
                    database.unlink(missing_ok=True)
                database.write_bytes(original)
        protected_db = self.paths(self.protected.id)[0]
        data = protected_db.read_bytes()
        protected_db.write_bytes(data[:-100] + bytes([data[-100] ^ 1]) + data[-99:])
        self.assertDeletesNothing("profile.damaged", lambda: self.delete(self.protected, self.password))
        protected_db.write_bytes(data)

    @staticmethod
    def write_foreign(path: Path) -> None:
        path.unlink()
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript("CREATE TABLE other (x); INSERT INTO other VALUES (1);")

    def test_sidecars_anomalous_files_and_hard_links_block_everything(self) -> None:
        database = self.paths(self.plain.id)[0]
        avatar = database.with_suffix(".png")
        sidecars = {"-journal": lambda p: p.write_bytes(b""), "-wal": lambda p: p.mkdir()}
        if WINDOWS:
            sidecars["-shm"] = lambda p: (make_junction(p, self.root / "scratch"), (self.root / "scratch").rmdir())
        for suffix, make in sidecars.items():  # cold, empty, a folder, a dangling junction: all block
            with self.subTest(suffix):
                sidecar = Path(f"{database}{suffix}")
                make(sidecar)
                self.assertDeletesNothing("storage.journal_present", lambda: self.delete(self.plain, name="Alba Verdi"))
                if sidecar.is_file():
                    sidecar.unlink()
                else:
                    os.rmdir(sidecar)
        avatar.unlink()
        avatar.mkdir()
        self.assertDeletesNothing("storage.io", lambda: self.delete(self.plain, name="Alba Verdi"))
        avatar.rmdir()
        alias = self.root / "alias.db"
        os.link(database, alias)  # a second name for the database (NTFS hard link, no privilege needed)
        self.assertDeletesNothing("storage.io", lambda: self.delete(self.plain, name="Alba Verdi"))
        alias.unlink()
        self.delete(self.plain, name="Alba Verdi")  # a missing avatar is simply skipped
        self.assertGone(self.plain.id)

    def test_a_real_hot_journal_blocks_the_deletion_and_is_never_recovered(self) -> None:
        database, journal, _ = self.paths(self.plain.id)
        self.lock_object.release()
        child = start_protection_child("plain-crash", self.data_dir, self.plain.id, password="unused-password")
        committed = child.stdout.readline().strip()
        finish(child)
        self.lock_object = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock_object.release)
        self.assertEqual(journal.read_bytes()[:8], JOURNAL_MAGIC)
        with mock.patch.object(storage, "_recover_through_private_copy", side_effect=AssertionError("no recovery")):
            self.assertDeletesNothing("storage.journal_present", lambda: self.delete(self.plain, name="Alba Verdi"))
        # Journal recovery of a plain profile, separately
        connection = profiles.open_profile(self.lock_object, self.plain.id, None)
        try:
            self.assertIn(committed, [row[0] for row in connection.execute("SELECT name FROM categories")])
        finally:
            connection.close()

    def test_files_changed_or_the_lock_lost_after_the_validation(self) -> None:
        database = self.paths(self.plain.id)[0]
        real_verify = storage.verify_database
        changes = {  # fault injection: something happens between the validation and the first deletion
            "database touched": lambda: os.utime(database, ns=(1, 1)),
            "avatar replaced": lambda: database.with_suffix(".png").write_bytes(png(5, 2, colour_type=2)),
            "renamed meanwhile": lambda: profiles.rename_profile(self.lock_object, self.plain.id, "Alba Nuova"),
            "lock lost": lambda: self.lock_object.release(),
        }
        for label, change in changes.items():
            with self.subTest(label):
                def verify_then_change(*args, **kwargs):
                    real_verify(*args, **kwargs)
                    change()

                unlinked, real_unlink = [], os.unlink
                with mock.patch.object(storage, "verify_database", verify_then_change), \
                        mock.patch.object(os, "unlink", lambda p, *a, **k: (unlinked.append(p), real_unlink(p, *a, **k))):
                    with self.assertRaises(StorageError) as caught:
                        self.delete(self.plain, name=self.current_name())
                self.assertEqual(caught.exception.code, "internal" if label == "lock lost" else "storage.io")
                self.assertEqual(unlinked, [])
                self.assertTrue(database.exists())
                if label == "lock lost":
                    self.lock_object = acquire_instance_lock(self.data_dir)
                    self.addCleanup(self.lock_object.release)
        self.delete(self.plain, name=self.current_name())
        self.assertGone(self.plain.id)

    def current_name(self) -> str:
        return {e.id: e.name for e in profiles.list_profiles(self.lock_object)}[self.plain.id]


# Around the irreversible point


class AroundTheIrreversiblePoint(DeletionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.other = self.bystanders()
        self.profile = self.profile_with_backups("Carla", self.password)
        self.database, _, self.public = self.paths(self.profile.id)
        self.avatar = self.database.with_suffix(".png")

    def delete_it(self) -> None:
        self.delete(self.profile, self.password)

    def assertIncomplete(self, *, json_kept: bool, avatar_kept: bool) -> StorageError:
        with self.assertRaises(StorageError) as caught:
            self.delete_it()
        self.assertEqual(caught.exception.code, profiles.DELETION_INCOMPLETE)
        self.assertIn("database was deleted", str(caught.exception))
        self.assertNotIn("nothing was deleted", str(caught.exception))
        self.assertEqual((self.public.exists(), self.avatar.exists()), (json_kept, avatar_kept))
        return caught.exception

    def test_an_open_connection_makes_windows_refuse_the_database_deletion(self) -> None:
        idle = sqlcipher3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)  # REAL: an inactive keyed reader
        idle.execute("PRAGMA key = '" + self.password.replace("'", "''") + "'")
        idle.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        attempts, real_unlink = [], os.unlink

        def count_unlink(path, *args, **kwargs):
            attempts.append(Path(path).name)
            return real_unlink(path, *args, **kwargs)

        before = self.everything()
        try:
            with mock.patch.object(os, "unlink", count_unlink), self.assertRaises(StorageError) as caught:
                self.delete_it()
        finally:
            idle.close()
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertIn("nothing was deleted", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, PermissionError)
        self.assertEqual(attempts, [self.database.name], "one attempt on the database, nothing else")
        self.assertEqual(self.everything(), before)
        self.delete_it()  # explicit new request, now free
        self.assertGone(self.profile.id)

    def test_open_handles_on_the_avatar_or_the_json_leave_a_removable_reference(self) -> None:
        for held in ("avatar", "json"):
            with self.subTest(held):
                profile = self.profile_with_backups(f"Tenuto {held}", self.password)
                database, _, public = self.paths(profile.id)
                avatar = database.with_suffix(".png")
                handle = open(avatar if held == "avatar" else public, "rb")  # REAL: Windows refuses to delete it
                try:
                    with self.assertRaises(StorageError) as caught:
                        self.delete(profile, self.password)
                finally:
                    handle.close()
                self.assertEqual(caught.exception.code, profiles.DELETION_INCOMPLETE)
                self.assertIsInstance(caught.exception.__cause__, PermissionError)  # the real refusal of Windows
                self.assertFalse(database.exists())
                self.assertEqual((avatar.exists(), public.exists()), (held == "avatar", True))
                entry = {e.id: e for e in profiles.list_profiles(self.lock_object)}[profile.id]
                self.assertEqual((entry.status, entry.protected), ("unavailable", None))
                profiles.remove_missing_profile_reference(self.lock_object, profile.id)  # explicit completion
                self.assertGone(profile.id)

    def test_a_database_or_sidecar_that_appears_after_the_deletion_is_never_touched(self) -> None:
        for appearing in ("database", "journal"):
            with self.subTest(appearing):
                profile = self.profile_with_backups(f"Ricomparso {appearing}", self.password)
                database, journal, public = self.paths(profile.id)
                newcomer = database if appearing == "database" else journal
                real_unlink = os.unlink

                def unlink_then_something_appears(path, *args, **kwargs):  # fault injection
                    real_unlink(path, *args, **kwargs)
                    if os.fspath(path) == os.fspath(database):
                        newcomer.write_bytes(b"someone else's file")

                with mock.patch.object(os, "unlink", unlink_then_something_appears):
                    with self.assertRaises(StorageError) as caught:
                        self.delete(profile, self.password)
                self.assertEqual(caught.exception.code, profiles.DELETION_INCOMPLETE)
                self.assertEqual(newcomer.read_bytes(), b"someone else's file")
                self.assertTrue(public.exists() and database.with_suffix(".png").exists())
                code = "data.conflict" if appearing == "database" else "storage.journal_present"
                with self.assertRaises(StorageError) as refused:  # the metadata operations refuse as well
                    profiles.remove_missing_profile_reference(self.lock_object, profile.id)
                self.assertEqual(refused.exception.code, code)
                newcomer.unlink()
                profiles.remove_missing_profile_reference(self.lock_object, profile.id)
                self.assertGone(profile.id)

    def test_an_avatar_replaced_after_the_database_is_never_deleted(self) -> None:
        newcomer, real_unlink = png(5, 2, colour_type=2), os.unlink

        def unlink_then_replace_the_avatar(path, *args, **kwargs):  # fault injection
            real_unlink(path, *args, **kwargs)
            if os.fspath(path) == os.fspath(self.database):
                self.avatar.write_bytes(newcomer)  # another image at the same path

        with mock.patch.object(os, "unlink", unlink_then_replace_the_avatar):
            self.assertIncomplete(json_kept=True, avatar_kept=True)
        self.assertEqual(self.avatar.read_bytes(), newcomer, "the file that appeared was not deleted")

    def test_injected_failures_after_the_database_and_an_uncertain_database_deletion(self) -> None:
        real_unlink, real_lstat = os.unlink, os.lstat

        def lose_lock_after_database(path, *args, **kwargs):  # fault injection
            real_unlink(path, *args, **kwargs)
            if os.fspath(path) == os.fspath(self.database):
                self.lock_object.release()

        with mock.patch.object(os, "unlink", lose_lock_after_database):
            self.assertIncomplete(json_kept=True, avatar_kept=True)
        self.lock_object = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock_object.release)
        profiles.remove_missing_profile_reference(self.lock_object, self.profile.id)

        self.profile = self.profile_with_backups("Dora", self.password)
        self.database, _, self.public = self.paths(self.profile.id)
        self.avatar = self.database.with_suffix(".png")
        calls = {"after": False}

        def unlink_and_mark(path, *args, **kwargs):
            real_unlink(path, *args, **kwargs)
            calls["after"] = os.fspath(path) == os.fspath(self.public)

        def final_check_fails(path, *args, **kwargs):  # fault injection: the final check cannot be done
            if calls["after"] and os.fspath(path) == os.fspath(self.avatar):
                raise PermissionError(13, "synthetic inspection failure")
            return real_lstat(path, *args, **kwargs)

        with mock.patch.object(os, "unlink", unlink_and_mark), mock.patch.object(os, "lstat", final_check_fails):
            self.assertIncomplete(json_kept=False, avatar_kept=False)  # all deleted, but not verifiable: no success

        self.profile = self.profile_with_backups("Elio", self.password)
        self.database, _, self.public = self.paths(self.profile.id)
        self.avatar = self.database.with_suffix(".png")

        def fails_but_deletes(path, *args, **kwargs):  # fault injection: an error although the file is gone
            real_unlink(path, *args, **kwargs)
            if os.fspath(path) == os.fspath(self.database):
                raise OSError(5, "synthetic ambiguous failure")

        with mock.patch.object(os, "unlink", fails_but_deletes), self.assertRaises(StorageError) as caught:
            self.delete_it()
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertIn("uncertain", str(caught.exception))
        self.assertTrue(self.public.exists() and self.avatar.exists(), "nothing else is touched")


# Real interruptions


class RealInterruptions(DeletionTestCase):
    def test_the_four_states_after_a_kill(self) -> None:
        cases = [("before-db-unlink", None), ("after-db-unlink", self.password), ("after-png-unlink", None),
                 ("after-json-unlink", self.password)]
        other = self.bystanders()
        for checkpoint, password in cases:
            with self.subTest(checkpoint=checkpoint):
                name = f"Crash {checkpoint}"
                profile = self.profile_with_backups(name, password)
                database, journal, public = self.paths(profile.id)
                avatar = database.with_suffix(".png")
                original = {path: path.read_bytes() for path in (database, avatar, public)}
                survivors = {k: v for k, v in self.everything().items() if profile.id not in k
                             or "backups" in k}
                self.lock_object.release()
                output = run_child(self.data_dir, profile.id, name, checkpoint, password)
                self.assertEqual(output, f"CHECKPOINT {checkpoint}", "the child reached the declared checkpoint")
                self.lock_object = acquire_instance_lock(self.data_dir)  # after the kill, from this process
                self.addCleanup(self.lock_object.release)
                present = {path.suffix: os.path.lexists(path) for path in (database, avatar, public)}
                expected = {"before-db-unlink": (True, True, True), "after-db-unlink": (False, True, True),
                            "after-png-unlink": (False, False, True), "after-json-unlink": (False, False, False)}
                self.assertEqual((present[".db"], present[".png"], present[".json"]), expected[checkpoint])
                for path, content in original.items():
                    if path.exists():
                        self.assertEqual(path.read_bytes(), content, f"{path.name} unchanged")
                self.assertFalse(os.path.lexists(journal))
                kept = {k: v for k, v in self.everything().items() if profile.id not in k or "backups" in k}
                self.assertEqual(kept, survivors, "other profiles, backups and foreign files intact")
                self.assertEqual(profiles.remove_creation_residues(self.lock_object), (0, 1))  # never a definitive file
                listed = {e.id: e.status for e in profiles.list_profiles(self.lock_object)}
                if checkpoint == "before-db-unlink":
                    connection = profiles.open_profile(self.lock_object, profile.id, password)
                    connection.close()
                    self.delete(profile, password, name)  # the same explicit request again
                elif checkpoint == "after-json-unlink":
                    self.assertNotIn(profile.id, listed)
                else:
                    self.assertEqual(listed[profile.id], "unavailable")
                    profiles.remove_missing_profile_reference(self.lock_object, profile.id)
                self.assertGone(profile.id)
        self.assertIn(other.id, [e.id for e in profiles.list_profiles(self.lock_object)])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
