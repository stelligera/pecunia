"""Tests of the password change of a protected profile (`profiles.change_password`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_profile_password_change -v

The shared steps (digest, copy validation, fsync, replace, residues) are tested in tests/test_profile_protection.py
 and are reused here through its fixtures and helpers: these tests cover what the password change adds, i.e.
an ENCRYPTED source authenticated with the current password, the new key on the copy, the NFC comparison, the
refusals before any staging file and the distinct error after the replace. Passwords are random and never printed;
child processes receive them on stdin in explicit UTF-8.

Interruptions are REAL, at six crash points named C1-C6 in this module: C1 after the source is validated, C2
before the export, C3 during the export, C4 after the copy is flushed, C5 after os.replace, C6 after the final
check. A child process runs the real `change_password` and dies with os._exit at the chosen point, or is killed with
TerminateProcess while SQLCipher's `sqlcipher_export` runs (C3, as for the protection: the copy is seen growing and
the call never returns). A kill of a
process does not prove anything about a power loss. Fault injection (patches in this process) is named as such.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import time
import traceback
import unittest
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import ledger, profiles, storage
from pecunia.profiles import acquire_instance_lock
from pecunia.storage import StorageError
from tests.test_profile_protection import (INVALID_PASSWORDS, MARKER, STAMP, ConversionConnection, ProbedConnection,
                                           ProtectionTestCase, alter_the_copy_after_its_flush, cut_last_byte, dump,
                                           export_cells, fingerprint, new_password, oracle_profile, readers)
from tests.test_storage_recovery import JOURNAL_MAGIC, add_uncommitted_rows, finish

ROOT = Path(__file__).resolve().parents[1]


# Child processes (two passwords on stdin, one per line, UTF-8)


def start_child(role: str, *arguments: object, passwords: tuple[str, ...]) -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, "-B", "-E", "-s", "-m", "tests.test_profile_password_change", "child", role,
         *map(str, arguments)],
        cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
    )
    process.stdin.write("".join(password + "\n" for password in passwords))
    process.stdin.flush()
    return process


def child_main(role: str, *arguments: str) -> None:
    say = lambda text: print(text, flush=True)
    current = sys.stdin.buffer.readline().decode("utf-8").rstrip("\r\n")
    if role == "change-crash":
        new = sys.stdin.buffer.readline().decode("utf-8").rstrip("\r\n")
        data_dir, profile_id, checkpoint = Path(arguments[0]), arguments[1], arguments[2]
        lock = acquire_instance_lock(data_dir)
        calls = {"validated": 0}
        real = {"validated": storage._validated_digest, "replace": os.replace, "connect": sqlcipher3.connect,
                "publish": storage.replace_with_encrypted_copy}

        def stop(name: str) -> None:
            say(f"CHECKPOINT {name}")
            os._exit(0)  # no finally, no cleanup, no lock release by Python: like a crash

        def validated(path, password, expected_currency, *, owner):
            calls["validated"] += 1
            result = real["validated"](path, password, expected_currency, owner=owner)
            if checkpoint == "C1" and calls["validated"] == 1:
                stop("C1")  # the source is authenticated and validated; no staging file exists yet
            return result

        def replace(source, target):
            if checkpoint == "C4":
                stop("C4")  # the copy is complete, validated and flushed; os.replace has not been called
            real["replace"](source, target)
            if checkpoint == "C5":
                stop("C5")  # os.replace returned; the final check has not started

        def publish(*args, **kwargs):
            real["publish"](*args, **kwargs)
            if checkpoint == "C6":
                stop("C6")  # the final check succeeded; change_password has not returned yet

        def connect(database, *args, **kwargs):
            connection = real["connect"](database, *args, **kwargs)
            if "pecunia-rekey-" in str(database) and "mode=rw" in str(database):
                # C2 = checkpoint 3 of the protection tests (before the export), C3 = their checkpoint 4 (during it)
                return ConversionConnection(connection, {"C2": 3, "C3": 4}.get(checkpoint, 0), say)
            return connection

        with mock.patch.object(storage, "_validated_digest", validated), mock.patch.object(os, "replace", replace), \
                mock.patch.object(storage, "replace_with_encrypted_copy", publish), \
                mock.patch.object(sqlcipher3, "connect", connect):
            profiles.change_password(lock, profile_id, current, new)
        say("NOT CRASHED")
    elif role == "encrypted-crash":  # a protected session: one committed write, then a crash inside the next one
        lock = acquire_instance_lock(Path(arguments[0]))
        connection = profiles.open_profile(lock, arguments[1], current)
        revision = storage.read_revision(connection)
        committed = "Committed " + secrets.token_hex(4)
        storage.write(connection, revision, lambda c: c.execute(
            "INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)", (secrets.token_hex(16), committed,
                                                                             committed.casefold())))

        def crash_before_commit(c) -> None:
            add_uncommitted_rows(c)
            say(committed)
            os._exit(0)

        storage.write(connection, revision + 1, crash_before_commit)


# Fixtures


class PasswordChangeTestCase(ProtectionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.current = self.password  # the password the profiles below are protected with
        self.new = new_password()

    def protected_profile(self, name: str = "Protetto") -> profiles.ProfileEntry:
        profile = self.plain_profile(name)
        profiles.protect_profile(self.lock_object, profile.id, self.current)
        return profile

    def change(self, profile_id: str, current=None, new=None) -> profiles.ProfileEntry:
        return profiles.change_password(self.lock_object, profile_id, self.current if current is None else current,
                                        self.new if new is None else new)

    def assertRefusedBeforeStaging(self, code: str, action) -> StorageError:
        """Refused with `code`, files unchanged, and no staging file was ever created."""
        with mock.patch.object(storage, "_reserve_new_file", side_effect=AssertionError("no staging expected")):
            error = self.assertRefusedUnchanged(code, action)
        for secret in (self.current, self.new):
            self.assertNotIn(secret, "".join(traceback.format_exception(error)))
        return error


def connections_made() -> tuple[list, mock._patch]:
    """Fault-free spy of storage._connect: records (file name, mode, which password) — never the password."""
    seen, real = [], storage._connect

    def spy(path, mode, password, *, owner):
        seen.append((Path(path).name, mode, password))
        return real(path, mode, password, owner=owner)

    return seen, mock.patch.object(storage, "_connect", spy)


# Contract


class PasswordChangeContract(PasswordChangeTestCase):
    def test_a_complete_profile_keeps_everything_and_only_the_new_password_opens_it(self) -> None:
        profile, ids = oracle_profile(self)
        profiles.protect_profile(self.lock_object, profile.id, self.current)
        database, _, public = self.paths(profile.id)
        avatar = database.with_suffix(".png")
        avatar.write_bytes(b"\x89PNG synthetic")
        backup_folder = self.root / "backup-sintetici"  # a synthetic backup file: never opened or changed
        backup_folder.mkdir()
        (backup_folder / "backup_completo_20260101_000000.zip").write_bytes(b"synthetic zip")
        backups_before = fingerprint(backup_folder)
        json_before, salt_before, content = public.read_bytes(), database.read_bytes()[:16], dump(database,
                                                                                                  self.current)
        connection = profiles.open_profile(self.lock_object, profile.id, self.current)
        try:
            before, cells_before = readers(connection, ids), export_cells(connection)
        finally:
            connection.close()

        entry = self.change(profile.id)
        self.assertEqual(entry, profiles.ProfileEntry(profile.id, "available", "Completo", "EUR", profile.created_at,
                                                      protected=True))
        self.assertEqual({e.id: e.protected for e in profiles.list_profiles(self.lock_object)}, {profile.id: True})
        self.assertEqual((public.read_bytes(), avatar.read_bytes()), (json_before, b"\x89PNG synthetic"))
        self.assertEqual(fingerprint(backup_folder), backups_before)
        self.assertEqual(list((self.data_dir / "staging").iterdir()), [])
        self.assertEqual(dump(database, self.new), content)  # every row, type, schema object and pragma
        self.assertNotEqual(database.read_bytes()[:16], salt_before, "fresh key material (a new salt)")
        self.assertOnlyMode(profile.id, self.new)
        with self.assertRaises(StorageError) as caught:
            profiles.open_profile(self.lock_object, profile.id, self.current)
        self.assertEqual(caught.exception.code, "profile.credentials")
        observer = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                observer.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        finally:
            observer.close()
        self.assertNoExtraPlainData()
        connection = profiles.open_profile(self.lock_object, profile.id, self.new)
        try:
            self.assertEqual(readers(connection, ids), before)  # revision included: nothing was "written"
            self.assertEqual(export_cells(connection), cells_before)
            ledger.save_movement(connection, storage.read_revision(connection), product_id=ids["B"], kind="income",
                                 amount_minor=5, date="2026-11-20", description="Dopo")
            self.assertEqual(storage.read_revision(connection), before["balances"].revision + 1)
        finally:
            connection.close()
        third = new_password()  # the new password is now the current one
        self.assertRefusedBeforeStaging("profile.credentials", lambda: self.change(profile.id, self.current, third))
        profiles.change_password(self.lock_object, profile.id, self.new, third)
        self.assertOnlyMode(profile.id, third)

    def test_nfc_spellings_authenticate_and_an_equal_new_password_is_refused_after_authentication(self) -> None:
        tail = secrets.token_hex(4)
        nfd, nfc = "Café-" + tail, "Café-" + tail
        profile = self.plain_profile()
        profiles.protect_profile(self.lock_object, profile.id, nfd)  # the key comes from the NFC form
        seen, spy = connections_made()
        with spy:
            self.assertRefusedBeforeStaging("password.policy", lambda: profiles.change_password(
                self.lock_object, profile.id, nfc, nfd))  # equal after NFC, although spelled differently
        self.assertEqual([mode for _, mode, _ in seen], ["ro"], "refused after the source was authenticated")
        with spy:  # a wrong current password is reported as such, even with "new == current"
            wrong = new_password()
            self.assertRefusedBeforeStaging("profile.credentials", lambda: profiles.change_password(
                self.lock_object, profile.id, wrong, wrong))
        profiles.change_password(self.lock_object, profile.id, nfc, self.new)
        self.assertOnlyMode(profile.id, self.new)

    def test_both_passwords_follow_the_password_rules_before_anything_else(self) -> None:
        profile = self.protected_profile()
        with mock.patch.object(storage, "reencrypt_database", side_effect=AssertionError("checked before")):
            for value in INVALID_PASSWORDS:
                with self.subTest(value=repr(value)[:16]):
                    self.assertRefusedUnchanged("password.policy", lambda: profiles.change_password(
                        self.lock_object, profile.id, value, self.new))
                    self.assertRefusedUnchanged("password.policy", lambda: profiles.change_password(
                        self.lock_object, profile.id, self.current, value))
        self.assertOnlyMode(profile.id, self.current)


class RefusalsBeforeAnyWrite(PasswordChangeTestCase):
    def test_a_wrong_current_password_is_refused_and_never_replaced_by_the_new_one(self) -> None:
        profile = self.protected_profile()
        seen, spy = connections_made()
        with spy:
            self.assertRefusedBeforeStaging("profile.credentials", lambda: self.change(profile.id, new_password()))
        self.assertTrue(all(password is not None and password != self.new for _, _, password in seen),
                        "the source is never opened without a key or with the new password")
        self.assertEqual([mode for _, mode, _ in seen], ["ro"])
        self.assertOnlyMode(profile.id, self.current)

    def test_a_plain_profile_is_not_protected_implicitly(self) -> None:
        profile = self.plain_profile()
        with mock.patch.object(storage, "_connect", side_effect=AssertionError("never opened")):
            self.assertRefusedBeforeStaging("profile.not_protected", lambda: self.change(profile.id))
        self.assertOnlyMode(profile.id, None)

    def test_missing_damaged_incompatible_and_inconsistent_profiles(self) -> None:
        profile = self.protected_profile()
        database, _, public = self.paths(profile.id)
        for profile_id in (secrets.token_hex(16), "../" + profile.id):
            self.assertRefusedBeforeStaging("profile.unavailable", lambda: self.change(profile_id))
        original_json = public.read_bytes()
        content = json.loads(original_json)
        content["currency_code"] = "CHF"
        public.write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
        self.assertRefusedBeforeStaging("profile.damaged", lambda: self.change(profile.id))
        public.write_bytes(original_json)
        original = database.read_bytes()
        database.write_bytes(original[:-100] + bytes([original[-100] ^ 1]) + original[-99:])  # one bit, last page
        self.assertRefusedBeforeStaging("profile.damaged", lambda: self.change(profile.id))
        database.unlink()
        raw = sqlcipher3.connect(str(database), isolation_level=None)  # test-only: an incompatible encrypted file
        try:
            raw.execute("PRAGMA key = '" + self.current.replace("'", "''") + "'")
            raw.executescript(storage.SCHEMA_FILE.read_text(encoding="utf-8").replace(
                "PRAGMA user_version = 1;", "PRAGMA user_version = 2;"))
        finally:
            raw.close()
        self.assertRefusedBeforeStaging("profile.incompatible", lambda: self.change(profile.id))
        database.unlink()
        database.write_bytes(original)
        self.assertOnlyMode(profile.id, self.current)

    def test_sidecars_are_refused_and_a_real_hot_journal_is_never_recovered(self) -> None:
        profile = self.protected_profile()
        database, journal, _ = self.paths(profile.id)
        Path(f"{database}-wal").mkdir()  # an anomalous sidecar: a folder with that name
        self.assertRefusedBeforeStaging("profile.damaged", lambda: self.change(profile.id))
        Path(f"{database}-wal").rmdir()
        self.lock_object.release()
        child = start_child("encrypted-crash", self.data_dir, profile.id, passwords=(self.current,))
        committed = child.stdout.readline().strip()
        finish(child)
        self.lock_object = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock_object.release)
        self.assertEqual(journal.read_bytes()[:8], JOURNAL_MAGIC)
        with mock.patch.object(storage, "_recover_through_private_copy", side_effect=AssertionError("no recovery")):
            self.assertRefusedBeforeStaging("storage.journal_present", lambda: self.change(profile.id))
        # Journal recovery of a plain profile, separately
        connection = profiles.open_profile(self.lock_object, profile.id, self.current)
        try:
            self.assertIn(committed, [row[0] for row in connection.execute("SELECT name FROM categories")])
        finally:
            connection.close()

    def test_a_lock_lost_before_the_replace_and_an_open_connection(self) -> None:
        profile = self.protected_profile()
        real = storage.reencrypt_database

        def reencrypt_then_lose_the_lock(*args, **kwargs):  # fault injection between the two steps
            copy = real(*args, **kwargs)
            self.lock_object.release()
            return copy

        before = self.files()
        with mock.patch.object(storage, "reencrypt_database", reencrypt_then_lose_the_lock), \
                mock.patch.object(storage, "replace_with_encrypted_copy", side_effect=AssertionError("no replace")):
            with self.assertRaises(StorageError) as caught:
                self.change(profile.id)
        self.assertEqual(caught.exception.code, "internal")
        self.assertEqual(self.files(), before, "the copy was removed, the original untouched")
        self.lock_object = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock_object.release)
        database = self.paths(profile.id)[0]
        idle = sqlcipher3.connect(f"{database.as_uri()}?mode=ro", uri=True)  # REAL: an inactive keyed reader
        idle.execute("PRAGMA key = '" + self.current.replace("'", "''") + "'")
        idle.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        replaces, real_replace = [], os.replace

        def count_replace(source, target):
            replaces.append(1)
            return real_replace(source, target)

        try:
            with mock.patch.object(os, "replace", count_replace):
                error = self.assertRefusedUnchanged("storage.io", lambda: self.change(profile.id))
        finally:
            idle.close()
        self.assertEqual(replaces, [1], "one attempt, no retry")
        self.assertIsInstance(error.__cause__, PermissionError)
        self.assertOnlyMode(profile.id, self.current)
        self.change(profile.id)  # explicit new attempt, now free
        self.assertOnlyMode(profile.id, self.new)


# The conversion from an encrypted source, and failures around the replace


class EncryptedSourceConversion(PasswordChangeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.profile = self.protected_profile()
        self.database = self.paths(self.profile.id)[0]

    def probe(self, changes=None, after_export=(), statements=None):
        real = sqlcipher3.connect

        class Recording(ProbedConnection):
            def execute(self, sql, *parameters):
                if statements is not None and not sql.startswith("PRAGMA key"):
                    statements.append(sql.split("?")[0][:60])  # never a parameter or a key
                return super().execute(sql, *parameters)

        def connect(database, *args, **kwargs):
            connection = real(database, *args, **kwargs)
            if "pecunia-rekey-" in str(database) and "mode=rw" in str(database):
                return Recording(connection, changes or {}, after_export)
            return connection

        return mock.patch.object(sqlcipher3, "connect", connect)

    def test_the_source_is_attached_read_only_with_its_key_in_one_snapshot(self) -> None:
        statements: list[str] = []
        with self.probe(after_export=["UPDATE source.meta SET ungrouped_position = ungrouped_position"]):
            self.assertRefusedUnchanged("storage.io", lambda: self.change(self.profile.id))  # write refused by SQLite
        with self.probe(statements=statements):
            self.change(self.profile.id)
        attach = [s for s in statements if s.startswith("ATTACH")]
        self.assertEqual(attach, ["ATTACH DATABASE "], "path and key are bound parameters")
        begin, commit = statements.index("BEGIN"), statements.index("COMMIT")
        inside = statements[begin + 1:commit]
        self.assertTrue(any("FROM source." in s for s in inside), "the digest reads the source in the snapshot")
        self.assertIn("SELECT sqlcipher_export('main', 'source')", inside)
        self.assertLess(statements.index("ATTACH DATABASE "), begin)
        self.assertOnlyMode(self.profile.id, self.new)

    def test_a_copy_without_the_new_key_or_with_other_content_is_never_published(self) -> None:
        other_key = "PRAGMA key = '" + new_password().replace("'", "''") + "'"
        old_key = "PRAGMA key = '" + self.current.replace("'", "''") + "'"
        cases = {
            "copy left in plain": ({"PRAGMA key": None}, [], "internal"),
            "copy keyed with the CURRENT password": ({"PRAGMA key": old_key}, [], "profile.credentials"),
            "copy keyed with another password": ({"PRAGMA key": other_key}, [], "profile.credentials"),
            "content changed after the export": ({}, ["UPDATE transactions SET note = 'altra'"], "internal"),
            "application_id not set": ({"PRAGMA main.application_id": None}, [], "profile.incompatible"),
        }
        for label, (changes, after, code) in cases.items():
            with self.subTest(label), self.probe(changes, after):
                self.assertRefusedUnchanged(code, lambda: self.change(self.profile.id))
        self.assertOnlyMode(self.profile.id, self.current)

    def test_a_failure_before_the_replace_keeps_the_current_password(self) -> None:
        with mock.patch.object(storage.os, "fsync", side_effect=OSError(5, "synthetic fsync failure")):
            self.assertRefusedUnchanged("storage.io", lambda: self.change(self.profile.id))
        self.assertOnlyMode(self.profile.id, self.current)

    def test_a_copy_changed_by_its_flush_keeps_the_current_password(self) -> None:
        # STORAGE-REKEY-INTERMITTENT-IO on the password change itself (source already protected): the real flush,
        # then the validated private copy loses its last byte; the copy writer refuses it before any replace.
        flush, altered = alter_the_copy_after_its_flush(cut_last_byte)
        with flush, mock.patch.object(storage, "replace_with_encrypted_copy",
                                      wraps=storage.replace_with_encrypted_copy) as replace_step, \
                mock.patch.object(os, "replace", wraps=os.replace) as replace:
            raised = self.assertRefusedUnchanged("storage.io", lambda: self.change(self.profile.id))
        self.assertIn("changed while being flushed", str(raised))
        self.assertEqual(len(altered), 1)
        self.assertEqual((replace_step.call_count, replace.call_count), (0, 0), "no copy reached the replace")
        for secret in (self.current, self.new):
            self.assertNotIn(secret, "".join(traceback.format_exception(raised)))
        self.assertOnlyMode(self.profile.id, self.current)
        self.change(self.profile.id)  # a new explicit call succeeds
        self.assertOnlyMode(self.profile.id, self.new)

    def test_after_the_replace_a_failed_check_is_distinct_and_never_falls_back(self) -> None:
        real_validated = storage._validated_digest

        def fail_the_final_check(path, password, expected_currency, *, owner):
            if path == self.database and password == self.new:
                raise StorageError("profile.damaged", "synthetic failure of the final check")
            return real_validated(path, password, expected_currency, owner=owner)

        seen, spy = connections_made()
        with spy, mock.patch.object(storage, "_validated_digest", fail_the_final_check):
            with self.assertRaises(StorageError) as caught:
                self.change(self.profile.id)
        self.assertEqual(caught.exception.code, storage.PASSWORD_CHANGE_UNVERIFIED)
        self.assertIn("was replaced", str(caught.exception))
        self.assertIn("NEW password", str(caught.exception))
        self.assertNotIn("unchanged", str(caught.exception))
        source_opens = [mode for name, mode, password in seen if name == self.database.name]
        self.assertEqual(source_opens, ["ro"], "only the validation of the source: no fallback to the old password")
        self.assertEqual(list((self.data_dir / "staging").iterdir()), [])  # the copy IS the database now
        self.assertOnlyMode(self.profile.id, self.new)
        with self.assertRaises(StorageError):
            profiles.open_profile(self.lock_object, self.profile.id, self.current)


# Real interruptions at the crash points C1-C6


class RealInterruptions(PasswordChangeTestCase):
    def big_protected_profile(self) -> profiles.ProfileEntry:
        """A protected profile large enough (~100 MB) that the native export takes about a second."""
        profile = self.plain_profile("Grande")
        connection = profiles.open_profile(self.lock_object, profile.id, None)
        try:
            (product,) = connection.execute("SELECT id FROM products").fetchone()

            def fill(db) -> None:  # test-only SQL, one transaction
                db.executemany("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description, note,"
                               " created_at, updated_at) VALUES (?, ?, '2026-01-01', 'income', ?, ?, ?, ?, ?)",
                               ((secrets.token_hex(16), product, n + 1, f"{MARKER} {n} " + "x" * 30, "nota " * 10,
                                 STAMP, STAMP) for n in range(200_000)))

            storage.write(connection, storage.read_revision(connection), fill)
        finally:
            connection.close()
        profiles.protect_profile(self.lock_object, profile.id, self.current)
        return profile

    def run_checkpoint(self, checkpoint: str, profile: profiles.ProfileEntry) -> tuple[list[str], list[int]]:
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        database, journal, public = self.paths(profile.id)
        original = {"db": database.read_bytes(), "json": public.read_bytes()}
        content = dump(database, self.current)
        self.lock_object.release()
        child = start_child("change-crash", self.data_dir, profile.id, checkpoint, passwords=(self.current, self.new))
        observed = []
        if checkpoint == "C3":
            self.assertEqual(child.stdout.readline().strip(), "EXPORT ENTERED")
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:  # the copy grows while SQLCipher exports natively
                copies = [p for p in (self.data_dir / "staging").iterdir() if p.name.endswith(".db")]
                observed.append(copies[0].stat().st_size if copies else 0)
                if len(observed) >= 3 and observed[-1] > observed[-2] > 0:
                    break
                time.sleep(0.01)
            child.kill()  # TerminateProcess: no Python code of the child runs any more
            child.wait(timeout=60)
            remaining = child.stdout.read()
            child.stdout.close()
            child.stdin.close()
            self.assertNotIn("EXPORT RETURNED", remaining, "the kill must happen during the native call")
            self.assertGreater(observed[-1], observed[-2], "the copy was growing when the child was killed")
        else:
            line = child.stdout.readline().strip()
            finish(child)
            # C2 = checkpoint 3 of the protection tests
            expected = "CHECKPOINT 3" if checkpoint == "C2" else f"CHECKPOINT {checkpoint}"
            self.assertEqual(line, expected, "the child reached the declared checkpoint")
        # Evidence before any cleanup; this process is independent of the dead child.
        staging = sorted(p.name for p in (self.data_dir / "staging").iterdir())
        self.assertEqual(public.read_bytes(), original["json"])
        self.assertFalse(journal.exists(), "never a journal next to the authoritative database")
        self.lock_object = acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock_object.release)
        committed = checkpoint in ("C5", "C6")
        if committed:
            self.assertEqual(dump(database, self.new), content, "after the replace: the complete copy")
            self.assertOnlyMode(profile.id, self.new)
            with self.assertRaises(StorageError):
                profiles.open_profile(self.lock_object, profile.id, self.current)
        else:
            self.assertEqual(database.read_bytes(), original["db"], "before the replace: byte for byte the same")
            self.assertOnlyMode(profile.id, self.current)
            with self.assertRaises(StorageError):
                profiles.open_profile(self.lock_object, profile.id, self.new)
        if checkpoint == "C4":  # the complete copy left in staging opens only with the new password
            (copy,) = [self.data_dir / "staging" / name for name in staging if name.endswith(".db")]
            for other in (None, self.current):
                with self.assertRaises(StorageError):
                    storage.open_database(copy, other, owner=temporary_connections)
            self.assertEqual(dump(copy, self.new), content)
        self.assertNoExtraPlainData()
        foreign = self.data_dir / "staging" / "estraneo.txt"
        foreign.write_bytes(b"not Pecunia's")
        self.assertEqual(profiles.remove_creation_residues(self.lock_object), (len(staging), 1), staging)
        self.assertEqual(sorted(p.name for p in (self.data_dir / "staging").iterdir()), ["estraneo.txt"])
        foreign.unlink()
        connection = profiles.open_profile(self.lock_object, profile.id, self.new if committed else self.current)
        try:
            ledger.save_movement(connection, storage.read_revision(connection), product_id=connection.execute(
                "SELECT id FROM products").fetchone()[0], kind="income", amount_minor=1, date="2026-11-20",
                description="Dopo il crash")
        finally:
            connection.close()
        return staging, observed[-3:]

    def test_every_crash_point_outside_the_export_leaves_exactly_one_complete_state(self) -> None:
        for checkpoint in ("C1", "C2", "C4", "C5", "C6"):
            with self.subTest(checkpoint=checkpoint):
                staging, _ = self.run_checkpoint(checkpoint, self.protected_profile(f"Crash {checkpoint}"))
                if checkpoint in ("C1", "C5", "C6"):
                    self.assertEqual(staging, [])
                else:
                    self.assertRegex(staging[0], r"^pecunia-rekey-[0-9a-f]{32}\.db$")
                    self.assertTrue(staging[1:] in ([], [staging[0] + "-journal"]), staging)

    def test_a_kill_during_the_sqlcipher_export(self) -> None:
        staging, sizes = self.run_checkpoint("C3", self.big_protected_profile())
        self.assertTrue(staging and all(name.startswith("pecunia-rekey-") for name in staging), staging)
        print(f"\n[info] C3: copy sizes seen during the export {sizes}, residues {len(staging)}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
