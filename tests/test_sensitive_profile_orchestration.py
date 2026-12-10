"""Sensitive profile operations through the session layer: real profiles, independent financial oracles and
contention made deterministic."""
import hashlib
import os
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import sqlcipher3
from pecunia import backup, ledger, profiles, session, storage
from tests.test_profile_protection import oracle_profile
from tests.test_avatar import png
from tests.test_session import Clock, ObservedLock, snapshot

PASSWORD = 'SyntheticSensitive-77!'
NEW_PASSWORD = 'SyntheticChanged-77!'
WAIT = 30


class SensitiveProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pecunia-sensitive-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = profiles.acquire_instance_lock(self.root / 'private')
        self.addCleanup(self.lock.release)
        self.clock = Clock()
        self.clock.value = 100.0
        self.manager = session.SessionManager(self.lock, clock=self.clock)
        self.addCleanup(self.cleanup_manager)

    def cleanup_manager(self):
        if self.lock.held:
            self.manager.shutdown()

    def opened(self, protected=False, populated=False):
        if populated:
            entry, _ = oracle_profile(SimpleNamespace(lock_object=self.lock))
            profiles.set_profile_avatar(self.lock, entry.id, png(4, 3))
            if protected:
                profiles.protect_profile(self.lock, entry.id, PASSWORD)
        else:
            entry = profiles.create_profile(self.lock, 'Synthetic', PASSWORD if protected else None, 'CHF')
        return entry, self.manager.open(entry.id, PASSWORD if protected else None)

    def invoke(self, operation, token):
        if operation == 'protect':
            return self.manager.protect_profile(token, NEW_PASSWORD)
        if operation == 'password':
            return self.manager.change_password(token, PASSWORD, NEW_PASSWORD)
        return self.manager.delete_profile(token, password=None, confirmation_name='Synthetic', consent=True)

    def fingerprint(self):
        # Byte zero is held by the native Windows instance lock; prove its identity, not a forbidden read.
        state = {p.relative_to(self.root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in self.root.rglob('*') if p.is_file() and p.name != 'instance.lock'}
        identity = os.fstat(self.lock._descriptor)
        state['instance_lock_identity'] = (identity.st_dev, identity.st_ino)
        return state

    def test_required_stale_and_wrong_profile_requests_never_invoke_primitives(self):
        entry, opened = self.opened()
        other = profiles.create_profile(self.lock, 'Other', None, 'USD')
        second = self.manager.open(other.id, None)
        before = self.fingerprint()
        for operation in ('protect', 'password', 'delete'):
            for token, code in ((None, 'session.required'), ('invalid', 'session.stale'),
                                (opened.session_id, 'session.stale')):
                with self.subTest(operation=operation, code=code):
                    with self.assertRaises(storage.StorageError) as caught:
                        self.invoke(operation, token)
                    self.assertEqual(caught.exception.code, code)
                    self.assertTrue(self.manager._token == second.session_id)
        self.assertEqual(self.fingerprint(), before)

    def test_structural_inputs_preserve_session_and_activity(self):
        entry, opened = self.opened()
        original_time = self.manager._last_activity
        self.clock.value += 10
        actions = [lambda:self.manager.protect_profile(opened.session_id, 'short'),
                   lambda:self.manager.change_password(opened.session_id, None, NEW_PASSWORD),
                   lambda:self.manager.delete_profile(opened.session_id, password=None,
                       confirmation_name='Synthetic', consent=1),
                   lambda:self.manager.delete_profile(opened.session_id, password=None,
                       confirmation_name='synthetic', consent=True)]
        before = self.fingerprint()
        for action in actions:
            with self.assertRaises(storage.StorageError):
                action()
            self.assertTrue(self.manager._token == opened.session_id)
            self.assertEqual(self.manager._last_activity, original_time)
        self.assertEqual(self.fingerprint(), before)

    def test_native_protect_then_password_change_preserve_every_typed_table_and_old_backups(self):
        entry, opened = self.opened(populated=True)
        expected = self.manager.execute(opened.session_id, snapshot)
        old_connection = self.manager._connection
        metadata = {suffix:hashlib.sha256((self.lock.profiles_dir / (entry.id+suffix)).read_bytes()).hexdigest()
                    for suffix in ('.json', '.png')}
        with mock.patch.object(backup, 'run_auto_backup', side_effect=AssertionError('No backup on sensitive work')):
            protected = self.manager.protect_profile(opened.session_id, PASSWORD)
        self.assertEqual(protected.outcome, 'completed')
        self.assertTrue(old_connection.closed)
        self.assertTrue(protected.session.session_id != opened.session_id)
        self.assertEqual(self.manager.execute(protected.session.session_id, snapshot), expected)
        archive = self.root / 'original-password.pecunia'
        def make_backup(connection):
            with backup.create_profile_backup(self.lock, entry.id, connection) as result:
                archive.write_bytes(result.path.read_bytes())
        self.manager.execute(protected.session.session_id, make_backup)
        before = hashlib.sha256(archive.read_bytes()).hexdigest()
        with mock.patch.object(backup, 'run_auto_backup', side_effect=AssertionError('No backup on sensitive work')):
            changed = self.manager.change_password(protected.session.session_id, PASSWORD, NEW_PASSWORD)
        self.assertEqual(changed.outcome, 'completed')
        self.assertTrue(changed.session.session_id != protected.session.session_id)
        self.assertEqual(self.manager.execute(changed.session.session_id, snapshot), expected)
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), before)
        self.assertEqual(metadata, {suffix:hashlib.sha256((self.lock.profiles_dir / (entry.id+suffix)).read_bytes()).hexdigest() for suffix in metadata})
        with self.assertRaises(storage.StorageError):
            profiles.open_profile(self.lock, entry.id, PASSWORD)
        with closing(profiles.open_profile(self.lock, entry.id, NEW_PASSWORD)) as connection:
            self.assertEqual(snapshot(connection), expected)
            self.assertEqual(connection.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(connection.execute('PRAGMA cipher_integrity_check').fetchall(), [])
        restored = backup.restore_profile(self.lock, archive, name='Restored original password', password=PASSWORD)
        with closing(profiles.open_profile(self.lock, restored.id, PASSWORD)) as connection:
            actual = snapshot(connection)
            for table in expected:
                if table not in ('backup_settings', 'auto_backup_copies'):
                    self.assertEqual(actual[table], expected[table])
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), before)

    def test_authentication_precedes_equivalent_password_and_failure_never_reopens(self):
        entry, opened = self.opened(True)
        before = self.fingerprint()
        wrong = 'SyntheticWrong-77!'
        result = self.manager.change_password(opened.session_id, wrong, wrong)
        self.assertEqual((result.outcome, result.error_code), ('failed', 'profile.credentials'))
        self.assertTrue(result.session is None)
        self.assertTrue(self.manager._token is None)
        self.assertEqual(self.fingerprint(), before)
        with self.assertRaises(storage.StorageError):
            self.manager.execute(opened.session_id, lambda c:None)

    def test_already_not_protected_and_equal_nfc_keep_native_codes(self):
        entry, opened = self.opened()
        result = self.manager.change_password(opened.session_id, PASSWORD, NEW_PASSWORD)
        self.assertEqual(result.error_code, 'profile.not_protected')
        opened = self.manager.open(entry.id, None)
        self.manager.protect_profile(opened.session_id, PASSWORD)
        opened = self.manager.open(entry.id, PASSWORD)
        result = self.manager.protect_profile(opened.session_id, NEW_PASSWORD)
        self.assertEqual(result.error_code, 'profile.already_protected')
        opened = self.manager.open(entry.id, PASSWORD)
        result = self.manager.change_password(opened.session_id, PASSWORD, PASSWORD)
        self.assertEqual(result.error_code, 'password.policy')
        self.assertTrue(self.manager._token is None)

    def test_confirmed_mutation_survives_failed_session_open(self):
        entry, opened = self.opened()
        with mock.patch.object(self.manager, '_open', side_effect=storage.StorageError('internal', 'Synthetic private opener')) as opener:
            result = self.manager.protect_profile(opened.session_id, NEW_PASSWORD)
        self.assertEqual(result.outcome, 'completed')
        self.assertTrue(result.session is None)
        self.assertEqual(result.session_error_code, 'internal')
        self.assertEqual(opener.call_count, 1)
        with closing(profiles.open_profile(self.lock, entry.id, NEW_PASSWORD)) as connection:
            self.assertEqual(storage.read_revision(connection), 0)

    def test_known_and_unverified_replace_errors_never_open_or_retry(self):
        for changed in (False, True):
            with self.subTest(changed=changed):
                entry = profiles.create_profile(self.lock, 'Replace '+str(changed), None, 'EUR')
                opened = self.manager.open(entry.id, None)
                native = profiles.storage.replace_with_encrypted_copy
                def replace(*args, **kwargs):
                    if changed:
                        native(*args, **kwargs)
                        raise storage.StorageError(storage.PROTECTION_UNVERIFIED, 'Controlled final refusal')
                    raise storage.StorageError('storage.io', 'Controlled pre-replace refusal')
                with mock.patch.object(storage, 'replace_with_encrypted_copy', replace), \
                        mock.patch.object(self.manager, '_open', side_effect=AssertionError('No reopening')):
                    result = self.manager.protect_profile(opened.session_id, NEW_PASSWORD)
                self.assertEqual(result.outcome, 'unverified' if changed else 'failed')
                self.assertTrue(self.manager._token is None)
                with closing(profiles.open_profile(self.lock, entry.id, NEW_PASSWORD if changed else None)):
                    pass

    def test_actual_ambiguous_replace_preserves_native_structured_uncertainty(self):
        entry, opened = self.opened()
        target = self.lock.profiles_dir / (entry.id + '.db')
        original = profiles.os.replace
        def replace(source, destination):
            original(source, destination)
            if Path(destination) == target:
                raise OSError('Synthetic uncertain return')
        with mock.patch.object(profiles.os, 'replace', replace):
            result = self.manager.protect_profile(opened.session_id, NEW_PASSWORD)
        self.assertEqual((result.outcome, result.error_code), ('unverified', 'storage.io'))
        self.assertTrue(result.session is None)
        with closing(profiles.open_profile(self.lock, entry.id, NEW_PASSWORD)):
            pass

    def test_delete_plain_and_protected_keep_other_profiles_and_backup_files(self):
        for protected in (False, True):
            with self.subTest(protected=protected):
                entry = profiles.create_profile(self.lock, 'Delete '+str(protected), PASSWORD if protected else None, 'GBP')
                bystander = self.root / ('backup-'+str(protected)+'.pecunia')
                bystander.write_bytes(b'Synthetic preserved archive')
                before = hashlib.sha256(bystander.read_bytes()).hexdigest()
                profiles.set_profile_avatar(self.lock, entry.id, png(3, 3))
                opened = self.manager.open(entry.id, PASSWORD if protected else None)
                previous = self.manager._connection
                native_unlink, unlinked = Path.unlink, []
                def unlink(path, *args, **kwargs):
                    if path.name in (entry.id+'.db', entry.id+'.png', entry.id+'.json'):
                        self.assertTrue(previous.closed)
                        unlinked.append(path.suffix)
                    return native_unlink(path, *args, **kwargs)
                with mock.patch.object(Path, 'unlink', unlink):
                    result = self.manager.delete_profile(opened.session_id, password=PASSWORD if protected else None,
                                                        confirmation_name=entry.name, consent=True)
                self.assertEqual(unlinked, ['.db', '.png', '.json'])
                self.assertEqual(result.outcome, 'completed')
                self.assertTrue(result.session is None)
                self.assertFalse((self.lock.profiles_dir / (entry.id+'.db')).exists())
                self.assertEqual(hashlib.sha256(bystander.read_bytes()).hexdigest(), before)
                self.assertTrue(self.manager._token is None)

    def test_partial_delete_preserves_residue_and_does_not_compensate(self):
        entry, opened = self.opened()
        original_unlink = Path.unlink
        def unlink(path, *args, **kwargs):
            if path.name == entry.id+'.json':
                raise PermissionError('Synthetic metadata refusal')
            return original_unlink(path, *args, **kwargs)
        with mock.patch.object(Path, 'unlink', unlink):
            result = self.manager.delete_profile(opened.session_id, password=None,
                                                confirmation_name=entry.name, consent=True)
        self.assertEqual((result.outcome, result.error_code), ('partial', profiles.DELETION_INCOMPLETE))
        self.assertFalse((self.lock.profiles_dir / (entry.id+'.db')).exists())
        self.assertTrue((self.lock.profiles_dir / (entry.id+'.json')).exists())
        self.assertTrue(self.manager._token is None)

    def test_rename_revalidation_and_bad_delete_password(self):
        entry, opened = self.opened(True)
        profiles.rename_profile(self.lock, entry.id, 'Renamed')
        with self.assertRaises(storage.StorageError):
            self.manager.delete_profile(opened.session_id, password=PASSWORD,
                                        confirmation_name='Synthetic', consent=True)
        self.assertTrue(self.manager._token == opened.session_id)
        result = self.manager.delete_profile(opened.session_id, password=NEW_PASSWORD,
                                            confirmation_name='Renamed', consent=True)
        self.assertEqual(result.error_code, 'profile.credentials')
        self.assertTrue(self.manager._token is None)
        self.assertTrue((self.lock.profiles_dir / (entry.id+'.db')).exists())

    def test_final_connection_close_uncertainty_blocks_all_sensitive_work(self):
        entry, opened = self.opened()
        connection = self.manager._connection
        with mock.patch.object(session._SessionConnection, 'close', side_effect=sqlcipher3.OperationalError('Synthetic close')), \
                mock.patch.object(profiles, 'protect_profile', side_effect=AssertionError('No primitive')):
            with self.assertRaises(storage.StorageError):
                self.manager.protect_profile(opened.session_id, NEW_PASSWORD)
        self.assertTrue(self.manager._terminal)
        self.assertTrue(self.manager._quarantined is connection)

    def test_temporary_close_uncertainty_is_reported_without_new_session(self):
        entry, opened = self.opened()
        with mock.patch.object(storage._TemporaryConnection, '_native_close',
                               side_effect=sqlcipher3.OperationalError('Synthetic private close')):
            result = self.manager.protect_profile(opened.session_id, NEW_PASSWORD)
        self.assertEqual(result.error_code, 'storage.io')
        self.assertTrue(result.session is None)
        self.assertTrue(self.manager._terminal)
        self.assertTrue(self.lock.temporary_connections.blocked)
        with self.assertRaises(storage.StorageError):
            self.manager.open(entry.id, None)

    def test_inclusive_timeout_before_and_during_reopen_preserves_mutation(self):
        for during_open in (False, True):
            with self.subTest(during_open=during_open):
                entry = profiles.create_profile(self.lock, 'Timeout '+str(during_open), None, 'EUR')
                opened = self.manager.open(entry.id, None)
                admitted = self.clock.value
                protect = profiles.protect_profile
                native_open = self.manager._open
                opened_calls = []
                def mutation(*args):
                    result = protect(*args)
                    if not during_open:
                        self.clock.value += 15*60
                    return result
                def reopen(*args):
                    opened_calls.append(True)
                    result = native_open(*args)
                    self.clock.value += 15*60
                    return result
                with mock.patch.object(profiles, 'protect_profile', mutation), \
                        mock.patch.object(self.manager, '_open', reopen):
                    result = self.manager.protect_profile(opened.session_id, NEW_PASSWORD)
                self.assertEqual(result.outcome, 'completed')
                self.assertTrue(result.session is None)
                self.assertEqual(result.session_error_code, 'session.expired')
                self.assertEqual(len(opened_calls), int(during_open))
                self.assertEqual(self.manager._last_activity, admitted)

    def test_success_before_timeout_keeps_admission_clock_without_completion_refresh(self):
        entry, opened = self.opened(True)
        admitted = self.clock.value
        change = profiles.change_password
        def mutation(*args):
            result = change(*args)
            self.clock.value += 899
            return result
        with mock.patch.object(profiles, 'change_password', mutation):
            result = self.manager.change_password(opened.session_id, PASSWORD, NEW_PASSWORD)
        self.assertEqual(result.outcome, 'completed')
        self.assertTrue(result.session is not None)
        self.assertEqual(self.manager._last_activity, admitted)
        self.clock.value += 1
        with self.assertRaises(storage.StorageError) as caught:
            self.manager.execute(result.session.session_id, lambda c:None)
        self.assertEqual(caught.exception.code, 'session.expired')

    def test_interruption_after_native_reopening_leaves_no_unreturned_token(self):
        entry, opened = self.opened(True)
        native = self.manager._open
        def interrupted(*args):
            native(*args)
            raise KeyboardInterrupt
        with mock.patch.object(self.manager, '_open', interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.manager.change_password(opened.session_id, PASSWORD, NEW_PASSWORD)
        self.assertTrue(self.manager._token is None)
        self.assertTrue(self.manager._connection is None)
        with closing(profiles.open_profile(self.lock, entry.id, NEW_PASSWORD)):
            pass

    def test_real_lock_serializes_financial_write_and_sensitive_work_then_rejects_queued_token(self):
        entry, opened = self.opened(populated=True)
        observed = ObservedLock()
        self.manager._engine_lock = observed
        entered, release = threading.Event(), threading.Event()
        first_errors, results, second_errors = [], [], []
        before = self.manager.execute(opened.session_id, snapshot)
        product = self.manager.execute(opened.session_id, lambda c:c.execute('SELECT id FROM products LIMIT 1').fetchone()[0])
        revision = self.manager.execute(opened.session_id, storage.read_revision)
        native_write = storage.write
        def held_write(connection, expected_revision, operation):
            def inside_transaction(c):
                self.assertTrue(c.in_transaction)
                entered.set()
                if not release.wait(WAIT):
                    raise RuntimeError('Fixture release missing')
                return operation(c)
            return native_write(connection, expected_revision, inside_transaction)
        def write(connection):
            return ledger.save_movement(connection, revision, product_id=product, kind='expense', amount_minor=17,
                                        date='2026-11-27', description='Synthetic queued expense')
        def first():
            try:self.manager.execute(opened.session_id, write)
            except BaseException as error:first_errors.append(error)
        def second():
            try:results.append(self.manager.protect_profile(opened.session_id, NEW_PASSWORD))
            except BaseException as error:second_errors.append(error)
        one=threading.Thread(target=first);two=threading.Thread(target=second)
        with mock.patch.object(storage, 'write', held_write):
            one.start()
            try:
                self.assertTrue(entered.wait(WAIT))
                observed.attempted.clear();two.start()
                self.assertTrue(observed.attempted.wait(WAIT))
            finally:
                release.set();one.join(WAIT)
                if two.ident is not None:two.join(WAIT)
        self.assertFalse(one.is_alive());self.assertFalse(two.is_alive())
        self.assertFalse(first_errors);self.assertFalse(second_errors)
        self.assertEqual(results[0].outcome, 'completed')
        after = self.manager.execute(results[0].session.session_id, snapshot)
        self.assertNotEqual(before['transactions'], after['transactions'])
        self.assertEqual(self.manager.execute(results[0].session.session_id, storage.read_revision), revision+1)
        with self.assertRaises(storage.StorageError) as caught:
            self.manager.protect_profile(opened.session_id, PASSWORD)
        self.assertEqual(caught.exception.code, 'session.stale')

    def test_private_primitive_error_is_sanitized_and_result_contains_no_credential_or_token(self):
        entry, opened = self.opened()
        secret = 'SYNTHETIC_PRIVATE_SENTINEL'
        with mock.patch.object(profiles, 'protect_profile', side_effect=OSError(secret)):
            result = self.manager.protect_profile(opened.session_id, NEW_PASSWORD)
        rendered = repr(result)
        self.assertNotIn(secret, rendered)
        self.assertNotIn(NEW_PASSWORD, rendered)
        self.assertNotIn(opened.session_id, rendered)
        self.assertEqual(result.outcome, 'unverified')
        reopened = self.manager.open(entry.id, None)
        primary = storage.StorageError('storage.io', secret)
        primary.add_note(secret)
        primary.add_note('Temporary database resources are uncertain; private files were retained.')
        with mock.patch.object(profiles, 'protect_profile', side_effect=primary):
            result = self.manager.protect_profile(reopened.session_id, NEW_PASSWORD)
        self.assertEqual(result.warnings, ('Temporary database resources are uncertain; private files were retained.',))
        self.assertNotIn(secret, repr(result))

    def test_request_queued_behind_sensitive_work_revalidates_old_token(self):
        entry, opened = self.opened()
        observed = ObservedLock()
        self.manager._engine_lock = observed
        entered, release = threading.Event(), threading.Event()
        results, errors, queued_errors = [], [], []
        native = profiles.protect_profile
        def held(*args):
            result = native(*args)
            entered.set()
            if not release.wait(WAIT):
                raise RuntimeError('Fixture release missing')
            return result
        def first():
            try:results.append(self.manager.protect_profile(opened.session_id, NEW_PASSWORD))
            except BaseException as error:errors.append(error)
        def second():
            try:self.manager.run_auto_backup(opened.session_id)
            except BaseException as error:queued_errors.append(error)
        one, two = threading.Thread(target=first), threading.Thread(target=second)
        with mock.patch.object(profiles, 'protect_profile', held), \
                mock.patch.object(backup, 'run_auto_backup', side_effect=AssertionError('No stale backup')):
            one.start()
            try:
                self.assertTrue(entered.wait(WAIT))
                observed.attempted.clear();two.start()
                self.assertTrue(observed.attempted.wait(WAIT))
            finally:
                release.set();one.join(WAIT)
                if two.ident is not None:two.join(WAIT)
        self.assertFalse(one.is_alive());self.assertFalse(two.is_alive())
        self.assertFalse(errors)
        self.assertEqual(results[0].outcome, 'completed')
        self.assertEqual([e.code for e in queued_errors], ['session.stale'])

    def test_waiting_sensitive_request_expires_before_mutation_is_admitted(self):
        entry, opened = self.opened(True)
        observed = ObservedLock()
        self.manager._engine_lock = observed
        entered, release = threading.Event(), threading.Event()
        first_errors, second_errors = [], []
        def holding(connection):
            entered.set()
            if not release.wait(WAIT):
                raise RuntimeError('Fixture release missing')
        def first():
            try:self.manager.execute(opened.session_id, holding, user_activity=False)
            except BaseException as error:first_errors.append(error)
        def second():
            try:self.manager.change_password(opened.session_id, PASSWORD, NEW_PASSWORD)
            except BaseException as error:second_errors.append(error)
        one, two = threading.Thread(target=first), threading.Thread(target=second)
        with mock.patch.object(profiles, 'change_password', side_effect=AssertionError('No expired mutation')):
            one.start()
            try:
                self.assertTrue(entered.wait(WAIT))
                observed.attempted.clear();two.start()
                self.assertTrue(observed.attempted.wait(WAIT))
                self.clock.value += 900
            finally:
                release.set();one.join(WAIT)
                if two.ident is not None:two.join(WAIT)
        self.assertFalse(one.is_alive());self.assertFalse(two.is_alive())
        self.assertFalse(first_errors)
        self.assertEqual([e.code for e in second_errors], ['session.expired'])

    def test_ambiguous_database_unlink_is_not_reported_as_complete_or_intact(self):
        entry, opened = self.opened()
        original = Path.unlink
        def unlink(path, *args, **kwargs):
            original(path, *args, **kwargs)
            if path.name == entry.id+'.db':
                raise OSError('Synthetic uncertain unlink return')
        with mock.patch.object(Path, 'unlink', unlink):
            result = self.manager.delete_profile(opened.session_id, password=None,
                                                confirmation_name=entry.name, consent=True)
        self.assertEqual((result.outcome, result.error_code), ('unverified', 'storage.io'))
        self.assertTrue(result.session is None)
        self.assertFalse((self.lock.profiles_dir / (entry.id+'.db')).exists())
        self.assertTrue((self.lock.profiles_dir / (entry.id+'.json')).exists())

    def test_lost_instance_authority_after_confirmation_prevents_reopening(self):
        entry, opened = self.opened()
        native = profiles.protect_profile
        def mutate(*args):
            result = native(*args)
            self.lock.release()
            return result
        with mock.patch.object(profiles, 'protect_profile', mutate), \
                mock.patch.object(self.manager, '_open', side_effect=AssertionError('No opening after authority loss')):
            result = self.manager.protect_profile(opened.session_id, NEW_PASSWORD)
        self.assertEqual(result.outcome, 'completed')
        self.assertTrue(result.session is None)
        self.assertEqual(result.session_error_code, 'internal')
        self.assertTrue(self.manager._token is None)
        self.assertTrue(self.manager._terminal)
