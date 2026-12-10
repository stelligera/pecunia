"""Tests of profiles and of the cooperative instance lock (`pecunia.profiles`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -m unittest tests.test_profiles -v

Each test uses its own new temporary data folder with synthetic profiles and random passwords (never printed).
Cross-process cases start child processes of THIS file (`python -m tests.test_profiles child ...`) and coordinate
with explicit lines on stdin/stdout (barriers), never with sleeps. A child is only ever stopped by the test that
started it. Refused operations are checked with a SHA-256 fingerprint of the whole data folder before and after.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import profiles, storage
from pecunia.profiles import acquire_instance_lock
from pecunia.storage import StorageError

NEW_DIR = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"
SDDL_ACE = re.compile(r"\(([^;]*);([^;]*);([^;]*);[^;]*;[^;]*;([^)]*)\)")  # (type;flags;rights;;;trustee)


# Windows access lists of the private folder rule, read with built-in tools only


def read_dacl(path: Path) -> tuple[str, list[tuple[str, str, str]]]:
    """DACL of `path` as (control flags, [(type, flags, trustee)]), in language-neutral SDDL (SY, BA, OW, BU, WD...).

    `icacls <path> /save <file>` only reads `path`; it writes the access list as text into our own file.
    """
    with tempfile.TemporaryDirectory(prefix="pecunia-acl-read-") as folder:
        saved = Path(folder) / "acl.txt"
        subprocess.run(["icacls", str(path), "/save", str(saved)], check=True, capture_output=True)
        sddl = saved.read_bytes().decode("utf-16").splitlines()[1]  # line 0: the name, line 1: "D:<flags>(ace)..."
    control = sddl[2:sddl.index("(")] if "(" in sddl else sddl[2:]
    return control, [(kind, flags, trustee) for kind, flags, _, trustee in SDDL_ACE.findall(sddl)]


def broad_allow_aces(path: Path) -> list[tuple[str, str, str]]:
    """Allow entries for anyone other than the owner, SYSTEM, Administrators or the current user."""
    current_user = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
                                  check=True).stdout.strip().split(",")[-1].strip('"')
    allowed = {"SY", "BA", "OW", current_user}
    return [ace for ace in read_dacl(path)[1] if ace[0] == "A" and ace[2] not in allowed]


def grant_users_read(folder: Path) -> None:
    """Make a folder OF THIS TEST permissive: BUILTIN\\Users may read it and everything created below it."""
    subprocess.run(["icacls", str(folder), "/grant", "*S-1-5-32-545:(OI)(CI)(RX)"], check=True, capture_output=True)


def new_password() -> str:
    return secrets.token_urlsafe(12) + "'\\ü"


def fingerprint(folder: Path) -> dict[str, str]:
    """SHA-256 of every file under `folder` (folders marked as such): any created/changed/removed byte shows.

    instance.lock is recorded by size only: while a lock is held, Windows refuses to read the locked byte.
    """
    result = {}
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if not path.is_file():
            result[relative] = "<folder>"
        elif path.name == "instance.lock":
            result[relative] = f"<lock file, {path.stat().st_size} bytes>"
        else:
            result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


# Child processes


def start_child(role: str, data_dir: Path, *arguments: str, password: str = "") -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, "-B", "-E", "-s", "-m", "tests.test_profiles", "child", role, str(data_dir), *arguments],
        cwd=NEW_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    process.stdin.write(password + "\n")
    process.stdin.flush()
    return process


def read_line(process: subprocess.Popen) -> str:
    return process.stdout.readline().strip()


def finish(process: subprocess.Popen) -> None:
    """Let a waiting child go on, then wait for it (it was started by the test itself). Safe to call twice."""
    if process.stdin.closed:
        return
    try:
        process.stdin.write("GO\n")
        process.stdin.flush()
    except OSError:
        pass  # the child already ended (for example after os._exit): there is nobody to signal
    process.wait(timeout=60)
    for stream in (process.stdin, process.stdout):
        try:
            stream.close()
        except OSError:
            pass  # closing the pipe of a child that already ended reports a broken pipe; nothing is lost


def child_main(role: str, data_dir: str, *arguments: str) -> None:
    say = lambda text: print(text, flush=True)
    password = sys.stdin.readline().rstrip("\n")
    wait = sys.stdin.readline
    if role == "try":  # try once and report the error code
        try:
            acquire_instance_lock(Path(data_dir)).release()
            say("ACQUIRED")
        except StorageError as error:
            say(error.code)
        return
    if role == "session":  # the lifecycle a runtime uses: ONE lock for the whole session, released by "with"
        with acquire_instance_lock(Path(data_dir)) as lock:
            profiles.remove_creation_residues(lock)
            profile = profiles.create_profile(lock, "Sessione", password, "EUR")
            say("STEP 1")
            wait()
            with closing(profiles.open_profile(lock, profile.id, password)) as connection:  # closed BEFORE the lock
                storage.write(connection, 0, lambda c: c.execute(
                    "INSERT INTO categories (id, name, name_key) VALUES (?, 'Casa', 'casa')", (secrets.token_hex(16),)))
            try:
                connection.execute("SELECT 1")
                connection_closed = False
            except sqlcipher3.ProgrammingError:
                connection_closed = True
            say(f"STEP 2 profiles={len(profiles.list_profiles(lock))} connection_closed={connection_closed}")
            wait()
        say("RELEASED")
        wait()
        return
    lock = acquire_instance_lock(Path(data_dir))
    if role == "hold":  # hold the lock until told to release it
        say("READY")
        wait()
        lock.release()
        say("RELEASED")
    elif role == "crash":  # hold the lock, then die without releasing anything
        say("READY")
        wait()
        os._exit(0)
    elif role == "create-and-hold":
        profiles.create_profile(lock, arguments[0], password, "EUR")
        say("READY")
        wait()
        lock.release()
    elif role == "create-crash":  # die at a chosen point of create_profile, as a real crash would
        point = arguments[0]
        real_replace = os.replace
        calls = []

        def crash_before_replace(source, target):
            calls.append(target)
            if (point == "before-json-rename" and len(calls) == 1) or (point == "before-database-rename" and len(calls) == 2):
                os._exit(0)
            return real_replace(source, target)

        def crash_before_json(*args):
            os._exit(0)

        with mock.patch.object(profiles.os, "replace", crash_before_replace), \
                mock.patch.object(profiles, "_write_public_json", crash_before_json if point == "after-staging" else profiles._write_public_json):
            profiles.create_profile(lock, "Crash", password, "EUR")
        say("NOT CRASHED")


# Tests


class ProfilesTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-profiles-test-"))
        self.addCleanup(shutil.rmtree, self.root)  # fails on Windows if a handle is still open
        self.data_dir = self.root / "data"
        self.password = new_password()

    def lock(self) -> profiles.InstanceLock:
        lock = acquire_instance_lock(self.data_dir)
        self.addCleanup(lock.release)
        return lock

    def assertRefused(self, code: str, action) -> None:
        before = fingerprint(self.data_dir)
        with self.assertRaises(StorageError) as caught:
            action()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(fingerprint(self.data_dir), before, "a refused operation changed files")


class InstanceLockTests(ProfilesTestCase):
    def test_second_process_on_the_same_folder_is_refused(self) -> None:
        holder = start_child("hold", self.data_dir)
        self.addCleanup(finish, holder)
        self.assertEqual(read_line(holder), "READY")
        other = start_child("try", self.data_dir)
        self.assertEqual(read_line(other), "instance.locked")
        finish(other)
        self.assertRefused("instance.locked", lambda: acquire_instance_lock(self.data_dir))
        holder.stdin.write("GO\n"); holder.stdin.flush()
        self.assertEqual(read_line(holder), "RELEASED")
        self.lock()  # free again once the holder released it

    def test_different_folders_do_not_block_each_other(self) -> None:
        holder = start_child("hold", self.root / "first")
        self.addCleanup(finish, holder)
        self.assertEqual(read_line(holder), "READY")
        lock = acquire_instance_lock(self.root / "second")
        self.assertTrue(lock.held)
        lock.release()

    def test_release_and_error_exit_allow_a_new_acquisition(self) -> None:
        lock = acquire_instance_lock(self.data_dir)
        self.assertRefused("instance.locked", lambda: acquire_instance_lock(self.data_dir))  # same process, second holder
        lock.release()
        lock.release()  # idempotent
        self.assertFalse(lock.held)
        with self.assertRaises(RuntimeError):
            with acquire_instance_lock(self.data_dir):
                raise RuntimeError("synthetic failure")
        with acquire_instance_lock(self.data_dir) as again:
            self.assertTrue(again.held)

    def test_crashed_holder_does_not_block_forever(self) -> None:
        holder = start_child("crash", self.data_dir)
        self.assertEqual(read_line(holder), "READY")
        self.assertEqual(start_and_read(self.data_dir), "instance.locked")
        finish(holder)  # GO: the child dies with os._exit while holding the lock
        self.assertNotEqual(holder.returncode, None)
        self.assertTrue((self.data_dir / "instance.lock").exists(), "the lock file stays, as designed")
        self.assertTrue(self.lock().held)

    def test_existing_inactive_lock_file_is_reused_unchanged(self) -> None:
        self.data_dir.mkdir()
        # A final 0x1A (CTRL+Z) byte: a read-write TEXT-mode open on Windows would remove it (the lock is binary).
        for content in (b"left over", b"left over\x1a"):
            with self.subTest(content=content):
                (self.data_dir / "instance.lock").write_bytes(content)
                lock = acquire_instance_lock(self.data_dir)
                self.assertTrue(lock.held)
                lock.release()  # the locked byte cannot be read through another handle while held (Windows)
                self.assertEqual((self.data_dir / "instance.lock").read_bytes(), content, "every byte unchanged")

    def test_unusable_paths_are_io_errors_not_another_instance(self) -> None:
        with self.subTest("parent folder missing"):
            with self.assertRaises(StorageError) as caught:
                acquire_instance_lock(self.root / "missing" / "data")
            self.assertEqual(caught.exception.code, "storage.io")
            self.assertFalse((self.root / "missing").exists())
        with self.subTest("data path is a file"):
            (self.root / "file").write_bytes(b"x")
            with self.assertRaises(StorageError) as caught:
                acquire_instance_lock(self.root / "file")
            self.assertEqual(caught.exception.code, "storage.io")
        with self.subTest("lock path is a folder"):
            (self.data_dir / "instance.lock").mkdir(parents=True)
            self.assertRefused("storage.io", lambda: acquire_instance_lock(self.data_dir))
            (self.data_dir / "instance.lock").rmdir()
        with self.subTest("lock file read-only"):
            lock_file = self.data_dir / "instance.lock"
            lock_file.write_bytes(b"")
            os.chmod(lock_file, stat.S_IREAD)
            self.addCleanup(os.chmod, lock_file, stat.S_IREAD | stat.S_IWRITE)
            self.assertRefused("storage.io", lambda: acquire_instance_lock(self.data_dir))
            os.chmod(lock_file, stat.S_IREAD | stat.S_IWRITE)
        with self.subTest("profiles is a file: the lock is released again"):
            (self.data_dir / "profiles").write_bytes(b"x")
            self.assertRefused("storage.io", lambda: acquire_instance_lock(self.data_dir))
            self.assertEqual(start_and_read(self.data_dir), "storage.io", "not instance.locked: nothing kept the lock")

    def test_profile_functions_need_a_held_lock(self) -> None:
        lock = acquire_instance_lock(self.data_dir)
        profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
        lock.release()
        for action in (lambda: profiles.list_profiles(lock), lambda: profiles.create_profile(lock, "Bruno", self.password, "EUR"),
                       lambda: profiles.open_profile(lock, profile.id, self.password), lambda: profiles.remove_creation_residues(lock),
                       lambda: profiles.list_profiles(self.data_dir)):
            self.assertRefused("internal", action)

    def test_lock_is_held_while_profiles_are_used(self) -> None:
        child = start_child("create-and-hold", self.data_dir, "Bruno", password=self.password)
        self.addCleanup(finish, child)
        self.assertEqual(read_line(child), "READY")
        self.assertRefused("instance.locked", lambda: acquire_instance_lock(self.data_dir))
        finish(child)
        lock = self.lock()
        self.assertEqual([(entry.name, entry.status) for entry in profiles.list_profiles(lock)], [("Bruno", "available")])


class SessionLifecycleTests(ProfilesTestCase):
    """The lifecycle the runtime relies on: one lock held across several operations of a session."""

    def test_one_lock_for_a_whole_session_in_a_real_process(self) -> None:
        self.data_dir.mkdir()
        lock_file = self.data_dir / "instance.lock"
        lock_file.write_bytes(b"left by an earlier run")
        identity = os.stat(lock_file).st_ino
        child = start_child("session", self.data_dir, password=self.password)
        self.addCleanup(finish, child)
        self.assertEqual(read_line(child), "STEP 1")
        self.assertEqual(start_and_read(self.data_dir), "instance.locked", "held between two operations")
        child.stdin.write("GO\n"); child.stdin.flush()
        self.assertEqual(read_line(child), "STEP 2 profiles=1 connection_closed=True")
        self.assertEqual(start_and_read(self.data_dir), "instance.locked", "still held after the connection closed")
        child.stdin.write("GO\n"); child.stdin.flush()
        self.assertEqual(read_line(child), "RELEASED")
        self.assertEqual(start_and_read(self.data_dir), "ACQUIRED", "free as soon as the with block ends")
        finish(child)
        self.assertEqual(child.returncode, 0)
        self.assertEqual(os.stat(lock_file).st_ino, identity, "the lock file is the same file")
        self.assertEqual(lock_file.read_bytes(), b"left by an earlier run", "never truncated or rewritten")
        lock = self.lock()
        self.assertEqual([(entry.name, entry.status) for entry in profiles.list_profiles(lock)], [("Sessione", "available")])

    def test_with_block_keeps_the_application_error_when_unlocking_fails(self) -> None:
        with mock.patch.object(profiles, "_unlock_byte", side_effect=OSError("synthetic unlock failure")):
            with self.assertRaises(RuntimeError) as caught:
                with acquire_instance_lock(self.data_dir):
                    raise RuntimeError("application error")
            self.assertIn("Releasing the instance lock also failed", "".join(caught.exception.__notes__))
            with self.assertRaises(OSError):  # without an application error the unlock failure is raised, not hidden
                with acquire_instance_lock(self.data_dir):
                    pass
        self.assertEqual(start_and_read(self.data_dir), "ACQUIRED", "closing the handle released the OS lock")


@unittest.skipUnless(WINDOWS, "Windows access lists; only Windows is qualified")
class PrivateDataFolderTests(ProfilesTestCase):
    """Private folder rule: a NEW data folder is private even under a permissive parent; an EXISTING folder is used only
    if private,
    otherwise refused before anything is written in it, and its permissions are never changed.

    These tests read the access lists (configuration). Reading a file from a second account is NOT RUN.
    """

    def setUp(self) -> None:
        super().setUp()
        self.parent = self.root / "parent"
        self.parent.mkdir()
        grant_users_read(self.parent)  # only this test's own new folder
        self.assertEqual([ace[2] for ace in broad_allow_aces(self.parent)], ["BU"], "precondition: a broad parent")

    def test_new_data_folder_is_private_even_under_a_permissive_parent(self) -> None:
        data_dir = self.parent / "data"
        with acquire_instance_lock(data_dir) as lock:
            profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
            self.assertIn("P", read_dacl(data_dir)[0], "protected: nothing is inherited from the parent")
            created = [data_dir, data_dir / "instance.lock", lock.profiles_dir, lock.staging_dir,
                       lock.profiles_dir / f"{profile.id}.json", lock.profiles_dir / f"{profile.id}.db"]
            for path in created:
                with self.subTest(path.name):
                    self.assertEqual(broad_allow_aces(path), [])

    def test_existing_broad_data_folder_is_refused_and_left_unchanged(self) -> None:
        # An existing folder readable by other accounts is never changed, and it is refused before anything is written
        # in it.
        data_dir = self.parent / "data"
        data_dir.mkdir()  # created before Pecunia, inheriting the broad entry
        (data_dir / "instance.json").write_text('{"pid": 1, "port": 1, "token": "stale"}', encoding="utf-8")
        (data_dir / "profiles").mkdir()
        (data_dir / "profiles" / "notes.json").write_text("synthetic", encoding="utf-8")
        acl_before, files_before = read_dacl(data_dir), fingerprint(data_dir)
        with self.assertRaises(StorageError) as caught:
            acquire_instance_lock(data_dir)
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertIn("other accounts", str(caught.exception))
        self.assertEqual(read_dacl(data_dir), acl_before, "Pecunia never changes the access list of an existing folder")
        self.assertEqual(fingerprint(data_dir), files_before, "nothing written, not even instance.lock")
        self.assertFalse((data_dir / "instance.lock").exists())

    def test_existing_private_data_folder_is_accepted_at_every_restart(self) -> None:
        data_dir = self.parent / "data"
        with acquire_instance_lock(data_dir) as lock:  # first run creates it private
            profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
        for restart in range(2):
            with self.subTest(restart=restart), acquire_instance_lock(data_dir) as lock:
                profiles.open_profile(lock, profile.id, self.password).close()

    def test_broad_subfolder_or_harmless_looking_grant_is_refused(self) -> None:
        data_dir = self.parent / "data"
        acquire_instance_lock(data_dir).release()
        subprocess.run(["icacls", str(data_dir / "staging"), "/grant", "*S-1-5-32-545:(OI)(CI)(RX)"], check=True,
                       capture_output=True)  # this test's own folder only
        with self.assertRaises(StorageError) as caught:
            acquire_instance_lock(data_dir)
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertEqual(start_and_read(data_dir), "storage.io", "refused, and the lock was released again")
        traverse_only = self.parent / "traverse-only"
        acquire_instance_lock(traverse_only).release()
        subprocess.run(["icacls", str(traverse_only), "/grant", "*S-1-5-32-545:(X)"], check=True, capture_output=True)
        with self.assertRaises(StorageError):  # only "traverse" for others: refused on purpose (no rights analyser)
            acquire_instance_lock(traverse_only)


def start_and_read(data_dir: Path) -> str:
    child = start_child("try", data_dir)
    line = read_line(child)
    finish(child)
    return line


class CreateAndOpenTests(ProfilesTestCase):
    def test_create_publishes_a_valid_encrypted_profile(self) -> None:
        lock = self.lock()
        profile = profiles.create_profile(lock, "  Alba Verdi ", self.password, "CHF")
        self.assertRegex(profile.id, r"^[0-9a-f]{32}$")
        self.assertEqual(sorted(path.name for path in lock.profiles_dir.iterdir()), [f"{profile.id}.db", f"{profile.id}.json"])
        self.assertEqual(list(lock.staging_dir.iterdir()), [], "nothing left in staging")
        metadata = json.loads((lock.profiles_dir / f"{profile.id}.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata, {"format": "pecunia-profile", "format_version": 1, "id": profile.id, "name": "Alba Verdi",
                                    "currency_code": "CHF", "created_at": profile.created_at, "avatar": False})
        self.assertEqual(profiles.list_profiles(lock), [profile])
        connection = profiles.open_profile(lock, profile.id, self.password)
        try:
            self.assertEqual(connection.execute("SELECT currency_code FROM meta").fetchone()[0], "CHF")
            self.assertEqual(storage.read_revision(connection), 0)
        finally:
            connection.close()
        for path in self.data_dir.rglob("*"):
            if path.name == "instance.lock":
                self.assertEqual(path.stat().st_size, 0, "the lock file holds no data")
            elif path.is_file():
                content = path.read_bytes()
                for secret in (self.password, self.password.replace("'", "''")):
                    self.assertNotIn(secret.encode("utf-8"), content, path.name)

    def test_reopen_with_a_new_lock_and_sorted_list(self) -> None:
        with acquire_instance_lock(self.data_dir) as lock:
            for name in ("bruno", "Alba", "Carla"):
                profiles.create_profile(lock, name, self.password, "EUR")
        with acquire_instance_lock(self.data_dir) as lock:
            entries = profiles.list_profiles(lock)
            self.assertEqual([entry.name for entry in entries], ["Alba", "bruno", "Carla"])
            profiles.open_profile(lock, entries[1].id, self.password).close()

    def test_name_rules_and_conflicts_write_nothing(self) -> None:
        lock = self.lock()
        profiles.create_profile(lock, "Straße Café", self.password, "EUR")
        for name in ("STRASSE CAFÉ", "strasse cafe\u0301", " Straße Café "):
            with self.subTest(name):
                self.assertRefused("profile.name_conflict", lambda: profiles.create_profile(lock, name, self.password, "EUR"))
        for name in ("", "   ", "x" * 81, None):
            with self.subTest(repr(name)):
                self.assertRefused("data.invalid", lambda: profiles.create_profile(lock, name, self.password, "EUR"))
        self.assertRefused("password.policy", lambda: profiles.create_profile(lock, "Nuovo", "short", "EUR"))
        # Password rules: emoji, format characters and lone surrogates are refused before any file exists.
        for label, password in (("emoji", "abcdefg" + chr(0x1F600)), ("zero-width space", "abcd" + chr(0x200B) + "efgh"),
                                ("lone surrogate", "abcd" + chr(0xD800) + "efgh")):
            with self.subTest(label):
                self.assertRefused("password.policy", lambda: profiles.create_profile(lock, "Nuovo", password, "EUR"))
        self.assertRefused("data.invalid", lambda: profiles.create_profile(lock, "Nuovo", self.password, "JPY"))
        profiles.create_profile(lock, "x" * 80, self.password, "EUR")

    def test_wrong_password_changes_nothing(self) -> None:
        lock = self.lock()
        profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
        self.assertRefused("profile.credentials", lambda: profiles.open_profile(lock, profile.id, new_password()))
        emoji_password = "abcdefg" + chr(0x1F600)  # refused by the password rules before the file is read
        self.assertRefused("password.policy", lambda: profiles.open_profile(lock, profile.id, emoji_password))

    def test_journal_next_to_the_database_is_left_to_sqlite(self) -> None:
        # open_profile lets SQLite decide about a journal and
        # recovers a hot one through a private copy (tests/test_storage_recovery.py); a direct storage call without
        # the profile lock still refuses it. This journal is not a valid rollback journal (no SQLite header):
        # SQLite sees it as hot (first byte not zero), finds nothing to roll back and discards it itself.
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        lock = self.lock()
        profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
        database = lock.profiles_dir / f"{profile.id}.db"
        journal = lock.profiles_dir / f"{profile.id}.db-journal"
        journal.write_bytes(b"\xff" * 512)
        database_before = hashlib.sha256(database.read_bytes()).hexdigest()
        self.assertRefused("storage.journal_present", lambda: storage.open_database(database, self.password, owner=temporary_connections))
        connection = profiles.open_profile(lock, profile.id, self.password)
        try:
            self.assertEqual(storage.read_revision(connection), 0)
        finally:
            connection.close()
        self.assertFalse(journal.exists(), "removed by SQLite, not by Pecunia")
        self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(), database_before, "nothing to roll back")
        self.assertEqual(list(lock.staging_dir.iterdir()), [], "the private copy was removed")

    def test_invalid_identifiers_never_build_a_path(self) -> None:
        lock = self.lock()
        profiles.create_profile(lock, "Alba", self.password, "EUR")
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        for profile_id in ("../outside", str(outside.with_suffix("")), "A" * 32, "a" * 31, "", "a" * 32 + "\x00", None, 7):
            with self.subTest(repr(profile_id)):
                self.assertRefused("profile.unavailable", lambda: profiles.open_profile(lock, profile_id, self.password))


class DamagedAndUnavailableTests(ProfilesTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.lock_object = self.lock()
        self.profile = profiles.create_profile(self.lock_object, "Alba", self.password, "EUR")
        self.json_path = self.lock_object.profiles_dir / f"{self.profile.id}.json"
        self.database_path = self.lock_object.profiles_dir / f"{self.profile.id}.db"

    def rewrite_json(self, **changes) -> None:
        metadata = json.loads(self.json_path.read_text(encoding="utf-8"))
        metadata.update(changes)
        self.json_path.write_text(json.dumps(metadata), encoding="utf-8")

    def test_public_timestamp_ascii_calendar_and_round_trip(self):
        original = json.loads(self.json_path.read_bytes())
        self.assertRegex(original["created_at"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
        for timestamp in (original["created_at"], "0001-01-01T00:00:00Z",
                          "2000-02-29T23:59:59Z", "2024-02-29T12:34:56Z"):
            with self.subTest(timestamp=timestamp):
                self.rewrite_json(created_at=timestamp)
                before = fingerprint(self.data_dir)
                metadata = profiles._parse_public_json(self.json_path.read_bytes(), self.profile.id)
                self.assertEqual(metadata["created_at"], timestamp)
                self.assertEqual(profiles.list_profiles(self.lock_object)[0].status, "available")
                with closing(profiles.open_profile(self.lock_object, self.profile.id, self.password)) as connection:
                    self.assertEqual(storage.read_revision(connection), 0)
                self.assertEqual(fingerprint(self.data_dir), before)

    def test_invalid_public_timestamps_are_refused_without_file_changes(self):
        from pecunia import backup

        profiles.create_profile(self.lock_object, "Other timestamp profile", None, "USD")
        # Even an unrelated optional file must stay byte-identical on refusal.
        self.json_path.with_suffix(".png").write_bytes(b"synthetic unrelated avatar bytes")
        ascii_timestamp = "2026-11-29T12:34:56Z"
        invalid = ["2026-02-30T12:34:56Z", "1900-02-29T12:34:56Z", "0000-01-01T00:00:00Z",
                   "2026-00-29T12:34:56Z", "2026-13-29T12:34:56Z", "2026-11-00T12:34:56Z",
                   "2026-11-29T24:00:00Z", "2026-11-29T12:60:00Z", "2026-11-29T12:34:60Z",
                   "2026-1-29T12:34:56Z", "2026-11-29 12:34:56Z", "2026-11-29T12:34:56z",
                   "2026-11-29T12:34:56+00:00", "2026-11-29T12:34:56.000Z",
                   ascii_timestamp + "\n", " " + ascii_timestamp, "", None, 2026, True, [], {}]
        for alphabet in ("０１２３４５６７８９", "٠١٢٣٤٥٦٧٨٩", "०१२३४५६७८९"):
            translation = str.maketrans("0123456789", alphabet)
            invalid.append(ascii_timestamp.translate(translation))
            # Replace one digit in each date/time group, leaving all others ASCII.
            for index in (0, 5, 8, 11, 14, 17):
                invalid.append(ascii_timestamp[:index] + ascii_timestamp[index].translate(translation)
                               + ascii_timestamp[index + 1:])
        with closing(profiles.open_profile(self.lock_object, self.profile.id, self.password)) as connection:
            for timestamp in invalid:
                with self.subTest(timestamp=timestamp):
                    self.rewrite_json(created_at=timestamp)
                    before = fingerprint(self.data_dir)
                    self.assertIsNone(profiles._parse_public_json(self.json_path.read_bytes(), self.profile.id))
                    entries = {entry.id: entry for entry in profiles.list_profiles(self.lock_object)}
                    self.assertEqual(entries[self.profile.id].status, "damaged")
                    self.assertEqual(sum(entry.status == "available" for entry in entries.values()), 1)
                    self.assertRefused("profile.damaged", lambda: profiles.open_profile(
                        self.lock_object, self.profile.id, self.password))
                    self.assertRefused("profile.damaged", lambda: profiles.rename_profile(
                        self.lock_object, self.profile.id, "Must not publish"))
                    self.assertRefused("profile.damaged", lambda: backup.create_profile_backup(
                        self.lock_object, self.profile.id, connection).__enter__())
                    self.assertRefused("profile.damaged", lambda: backup.run_auto_backup(
                        self.lock_object, self.profile.id, connection))
                    self.assertEqual(fingerprint(self.data_dir), before)

    def test_malformed_public_files_are_damaged(self) -> None:
        original = self.json_path.read_bytes()
        variants = {
            "not json": lambda: self.json_path.write_text("{", encoding="utf-8"),
            "other id": lambda: self.rewrite_json(id="0" * 32),
            "extra key": lambda: self.rewrite_json(password_hint="x"),
            "version true": lambda: self.rewrite_json(format_version=True),
            "unknown currency": lambda: self.rewrite_json(currency_code="JPY"),
            "name not normalized": lambda: self.rewrite_json(name=" Alba"),
            "bad timestamp": lambda: self.rewrite_json(created_at="yesterday"),
        }
        for label, damage in variants.items():
            with self.subTest(label):
                self.json_path.write_bytes(original)
                damage()
                self.assertEqual([(entry.id, entry.status, entry.name) for entry in profiles.list_profiles(self.lock_object)],
                                 [(self.profile.id, "damaged", None)])
                self.assertRefused("profile.damaged", lambda: profiles.open_profile(self.lock_object, self.profile.id, self.password))

    def test_currency_mismatch_is_damaged(self) -> None:
        self.rewrite_json(currency_code="USD")
        self.assertRefused("profile.damaged", lambda: profiles.open_profile(self.lock_object, self.profile.id, self.password))

    def test_missing_database_is_unavailable_and_keeps_its_name(self) -> None:
        moved = self.root / "moved-away.db"
        self.database_path.rename(moved)  # synthetic file of this test
        self.assertEqual([entry.status for entry in profiles.list_profiles(self.lock_object)], ["unavailable"])
        self.assertRefused("profile.unavailable", lambda: profiles.open_profile(self.lock_object, self.profile.id, self.password))
        self.assertRefused("profile.name_conflict", lambda: profiles.create_profile(self.lock_object, "alba", self.password, "EUR"))

    def test_incompatible_database_is_refused_unchanged(self) -> None:
        self.database_path.unlink()  # synthetic file of this test, replaced by an incompatible one
        connection = sqlcipher3.connect(str(self.database_path), isolation_level=None)
        try:
            connection.execute("PRAGMA key = '" + self.password.replace("'", "''") + "'")
            connection.executescript(storage.SCHEMA_FILE.read_text(encoding="utf-8").replace(
                "PRAGMA user_version = 1;", "PRAGMA user_version = 2;"))
        finally:
            connection.close()
        self.assertRefused("profile.incompatible", lambda: profiles.open_profile(self.lock_object, self.profile.id, self.password))

    def test_database_without_json_is_ignored_and_kept(self) -> None:
        self.json_path.unlink()
        self.assertEqual(profiles.list_profiles(self.lock_object), [])
        self.assertTrue(self.database_path.exists())


class CreationFailureTests(ProfilesTestCase):
    def test_identifier_collision_overwrites_nothing(self) -> None:
        lock = self.lock()
        existing = profiles.create_profile(lock, "Alba", self.password, "EUR")
        with mock.patch.object(profiles, "new_profile_id", return_value=existing.id):
            self.assertRefused("storage.io", lambda: profiles.create_profile(lock, "Bruno", self.password, "EUR"))

    def test_handled_failures_remove_only_files_of_the_call(self) -> None:
        lock = self.lock()
        profiles.create_profile(lock, "Alba", self.password, "EUR")
        (lock.staging_dir / "notes.txt").write_text("user file", encoding="utf-8")
        failures = {
            "database creation": mock.patch.object(profiles.storage, "create_database", side_effect=StorageError("storage.io", "synthetic")),
            "public file": mock.patch.object(profiles, "_write_public_json", side_effect=OSError("synthetic")),
            "database rename": mock.patch.object(profiles, "_publish_database", side_effect=OSError("synthetic")),
        }
        for label, failure in failures.items():
            with self.subTest(label):
                before = fingerprint(self.data_dir)
                with failure, self.assertRaises((StorageError, OSError)):
                    profiles.create_profile(lock, "Bruno", self.password, "EUR")
                self.assertEqual(fingerprint(self.data_dir), before)

    def test_crash_at_each_step_never_shows_a_usable_profile(self) -> None:
        expectations = {  # crash point -> statuses listed afterwards, residues removed by the sweep
            "after-staging": ([], 1),
            "before-json-rename": ([], 2),
            "before-database-rename": (["unavailable"], 1),
        }
        for point, (statuses, residues) in expectations.items():
            with self.subTest(point):
                data_dir = self.root / point
                child = start_child("create-crash", data_dir, point, password=self.password)
                self.assertEqual(read_line(child), "", "the child must die inside create_profile")
                finish(child)
                with acquire_instance_lock(data_dir) as lock:  # the crash released the lock
                    entries = profiles.list_profiles(lock)
                    self.assertEqual([entry.status for entry in entries], statuses)
                    for entry in entries:
                        self.assertRefused_in(data_dir, "profile.unavailable", lambda: profiles.open_profile(lock, entry.id, self.password))
                    removed, untouched = profiles.remove_creation_residues(lock)
                    self.assertEqual((removed, untouched), (residues, 0))
                    self.assertEqual(list(lock.staging_dir.iterdir()), [])
                    self.assertEqual([entry.status for entry in profiles.list_profiles(lock)], statuses, "JSON kept (explicit removal only)")
                    self.assertEqual(profiles.create_profile(lock, "Dopo", self.password, "EUR").status, "available")

    def assertRefused_in(self, data_dir: Path, code: str, action) -> None:
        before = fingerprint(data_dir)
        with self.assertRaises(StorageError) as caught:
            action()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(fingerprint(data_dir), before)

    def test_residue_sweep_is_strict(self) -> None:
        lock = self.lock()
        kept = [
            lock.staging_dir / f"pecunia-create-{secrets.token_hex(16)}.db-journal",
            lock.staging_dir / f"pecunia-upload-{secrets.token_hex(16)}.db",  # other operation: not this module's
            lock.staging_dir / "pecunia-create-xyz.db",                        # not the exact name rule
            lock.staging_dir / "notes.txt",
            lock.profiles_dir / f"{secrets.token_hex(16)}.json.tmp-zzz",
        ]
        removed = [
            lock.staging_dir / f"pecunia-create-{secrets.token_hex(16)}.db",
            lock.profiles_dir / f"{secrets.token_hex(16)}.json.tmp-{secrets.token_hex(16)}",
            # an unpublished protection copy is also a residue that this module removes
            lock.staging_dir / f"pecunia-rekey-{secrets.token_hex(16)}.db",
        ]
        for path in kept + removed:
            path.write_bytes(b"synthetic")
        folder_like_residue = lock.staging_dir / f"pecunia-create-{secrets.token_hex(16)}.db"
        folder_like_residue.mkdir()
        self.assertEqual(profiles.remove_creation_residues(lock), (3, 5))
        self.assertTrue(all(path.exists() for path in kept) and folder_like_residue.is_dir())
        self.assertFalse(any(path.exists() for path in removed))


    def test_staging_pairs_delete_journal_first_and_keep_isolated_journals(self):
        lock = self.lock()
        for prefix in ("pecunia-create-", "pecunia-recover-copy-", "pecunia-rekey-"):
            database = lock.staging_dir / (prefix + secrets.token_hex(16) + ".db")
            journal = Path(str(database) + "-journal")
            database.write_bytes(b"synthetic unpublished DB")
            journal.write_bytes(b"synthetic associated journal")
            self.assertEqual(profiles.remove_creation_residues(lock), (2, 0))
            self.assertFalse(database.exists())
            self.assertFalse(journal.exists())
            journal.write_bytes(b"synthetic isolated journal")
            before = journal.stat()
            self.assertEqual(profiles.remove_creation_residues(lock), (0, 1))
            self.assertEqual(journal.read_bytes(), b"synthetic isolated journal")
            self.assertEqual(journal.stat().st_mtime_ns, before.st_mtime_ns)
            journal.unlink()  # only this test's synthetic file


class DefaultDataDirTests(unittest.TestCase):
    def test_default_locations_per_platform(self) -> None:
        self.assertEqual(profiles.default_data_dir({"LOCALAPPDATA": r"C:\Users\x\AppData\Local"}, "win32"),
                         Path(r"C:\Users\x\AppData\Local") / "Pecunia")
        self.assertEqual(profiles.default_data_dir({"HOME": "/home/x"}, "linux"), Path("/home/x/.local/share/pecunia"))
        self.assertEqual(profiles.default_data_dir({"HOME": "/home/x", "XDG_DATA_HOME": "/data"}, "linux"), Path("/data/pecunia"))
        self.assertEqual(profiles.default_data_dir({"HOME": "/Users/x"}, "darwin"), Path("/Users/x/Library/Application Support/Pecunia"))
        with self.assertRaises(StorageError) as caught:
            profiles.default_data_dir({}, "win32")
        self.assertEqual(caught.exception.code, "storage.io")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
