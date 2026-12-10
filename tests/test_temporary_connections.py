"""`storage.TemporaryConnections`: ownership of short-lived connections and cleanup barriers; synthetic
fixtures only."""
import hashlib
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock
import sqlcipher3
from pecunia import backup, profiles, session, storage

PASSWORD = 'SyntheticOwner-77!'


class TemporaryOwnershipTests(unittest.TestCase):
    def scenario(self, operation, *, protected=False, final_check=False):
        with tempfile.TemporaryDirectory(prefix='pecunia-temporary-owner-') as directory:
            root = Path(directory)
            lock = profiles.acquire_instance_lock(root / 'private')
            manager = session.SessionManager(lock)
            owner = lock.temporary_connections
            original = profiles.create_profile(lock, 'Synthetic', PASSWORD if protected else None, 'CHF')
            database = lock.profiles_dir / (original.id + '.db')
            before = hashlib.sha256(database.read_bytes()).hexdigest()
            archive = root / 'source.pecunia'
            if operation == 'restore':
                with closing(profiles.open_profile(lock, original.id, PASSWORD if protected else None)) as connection:
                    with backup.create_profile_backup(lock, original.id, connection) as result:
                        archive.write_bytes(result.path.read_bytes())
            paths, events, attempts = {}, [], []
            factory = owner.factory
            native_close = storage._TemporaryConnection._native_close
            def capture(*args, **kwargs):
                handle = factory(*args, **kwargs)
                paths[id(handle)] = str(args[0])
                return handle
            checks = 0
            def fail_close(handle):
                nonlocal checks
                path = paths[id(handle)]
                target = ('pecunia-rekey-' in path) if operation in ('protect', 'password') else True
                if final_check:
                    if operation == 'restore':
                        target = '/profiles/' in path and original.id not in path
                    else:
                        if original.id in path:
                            checks += 1
                        target = original.id in path and checks == 2
                if target:
                    events.append('close_failed')
                    raise sqlcipher3.OperationalError('synthetic private close')
                return native_close(handle)
            native_unlink = Path.unlink
            def unlink(path, *args, **kwargs):
                if owner.blocked:
                    attempts.append(path.name)
                return native_unlink(path, *args, **kwargs)
            try:
                with mock.patch.object(owner, 'factory', capture), \
                        mock.patch.object(storage._TemporaryConnection, '_native_close', fail_close), \
                        mock.patch.object(Path, 'unlink', unlink):
                    with self.assertRaises(storage.StorageError) as caught:
                        if operation == 'protect':
                            profiles.protect_profile(lock, original.id, PASSWORD)
                        elif operation == 'password':
                            profiles.change_password(lock, original.id, PASSWORD, 'SyntheticChanged-77!')
                        elif operation == 'delete':
                            profiles.delete_profile(lock, original.id, password=PASSWORD if protected else None,
                                                    confirmation_name='Synthetic', consent=True)
                        elif operation == 'create':
                            profiles.create_profile(lock, 'New', None, 'EUR')
                        elif operation == 'open':
                            manager.open(original.id, PASSWORD if protected else None)
                        elif operation == 'restore':
                            backup.restore_profile(lock, archive, name='Restored', password=PASSWORD if protected else None)
                        else:
                            self.fail('Unknown fixture operation')
                self.assertEqual(events, ['close_failed'])
                self.assertEqual(attempts, [])
                self.assertTrue(owner.blocked)
                self.assertFalse(owner.can_release)
                self.assertNotIn('synthetic private close', str(caught.exception))
                if not final_check:
                    self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(), before)
                # Discarding the exception must not release a connection whose close failed.
                with self.assertRaises(storage.StorageError):
                    profiles.list_profiles(lock)
                with self.assertRaises(storage.StorageError):
                    manager.open(original.id, PASSWORD if protected else None)
                with self.assertRaises(storage.StorageError):
                    lock.release()
                self.assertTrue(lock.held)
                lock.finish_connections()
                self.assertTrue(owner.blocked)
                self.assertTrue(owner.can_release)
                with self.assertRaises(storage.StorageError):
                    profiles.list_profiles(lock)
            finally:
                # Fixture-only terminal release after injection ends; no product retry or retained-file cleanup.
                if not owner.can_release:
                    lock.finish_connections()
                manager.shutdown()
                lock.release()

    def test_protection_and_password_export_close_uncertainty_retains_staging(self):
        for operation, protected in (('protect', False), ('password', True)):
            with self.subTest(operation=operation):
                self.scenario(operation, protected=protected)

    def test_deletion_verification_close_prevents_every_unlink(self):
        for protected in (False, True):
            with self.subTest(protected=protected):
                self.scenario('delete', protected=protected)

    def test_creation_and_opening_keep_temporaries_before_final_session(self):
        for operation in ('create', 'open'):
            with self.subTest(operation=operation):
                self.scenario(operation)

    def test_post_replace_verification_never_reopens_or_cleans_uncertain_handle(self):
        self.scenario('protect', final_check=True)

    def test_restore_source_and_published_verification_keep_uncertain_files(self):
        for final_check in (False, True):
            with self.subTest(final_check=final_check):
                self.scenario('restore', final_check=final_check)

    def test_direct_context_is_owned_before_authentication_and_survives_discarded_error(self):
        with tempfile.TemporaryDirectory() as directory:
            owner = storage.TemporaryConnections()
            path = Path(directory) / 'synthetic.db'
            storage.create_database(path, PASSWORD, 'EUR', owner=owner)
            seen = []
            def fail_key(connection, password):
                seen.append(owner._connection is connection)
                raise storage.StorageError('profile.credentials', 'Controlled authentication refusal.')
            def fail_close(connection):
                raise sqlcipher3.OperationalError('synthetic private close')
            with mock.patch.object(storage, '_apply_key', fail_key), \
                    mock.patch.object(storage._TemporaryConnection, '_native_close', fail_close):
                with self.assertRaises(storage.StorageError) as caught:
                    storage.open_database(path, PASSWORD, owner=owner)
            self.assertEqual(caught.exception.code, 'profile.credentials')
            self.assertEqual(seen, [True])
            self.assertTrue(owner.blocked)
            with self.assertRaises(storage.StorageError):
                storage.open_database(path, PASSWORD, owner=owner)
            owner.finish()

    def test_ordinary_io_failure_cleans_confirmed_handles_without_quarantine(self):
        with tempfile.TemporaryDirectory() as directory:
            with profiles.acquire_instance_lock(Path(directory) / 'private') as lock:
                entry = profiles.create_profile(lock, 'Synthetic', None, 'EUR')
                with mock.patch.object(storage, '_fsync_file', side_effect=OSError('Synthetic I/O')):
                    with self.assertRaises(OSError):
                        profiles.protect_profile(lock, entry.id, PASSWORD)
                self.assertFalse(lock.temporary_connections.blocked)
                self.assertEqual(list(lock.staging_dir.iterdir()), [])
                self.assertEqual(profiles.list_profiles(lock)[0].id, entry.id)

    def test_consumed_temporary_error_revokes_session_before_any_boundary_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            lock = profiles.acquire_instance_lock(Path(directory) / 'private')
            manager = session.SessionManager(lock)
            entry = profiles.create_profile(lock, 'Synthetic', None, 'EUR')
            opened = manager.open(entry.id, None)
            def operation(connection):
                try:
                    storage.verify_database(lock.profiles_dir / (entry.id + '.db'), None,
                                            expected_currency='EUR', owner=lock.temporary_connections)
                except storage.StorageError:
                    return 'known outcome'
            try:
                with mock.patch.object(storage._TemporaryConnection, '_native_close',
                                       side_effect=sqlcipher3.OperationalError('synthetic private close')):
                    with self.assertRaises(storage.StorageError):
                        manager.execute(opened.session_id, operation)
                self.assertTrue(manager._token is None)
                self.assertTrue(manager._terminal)
                self.assertTrue(lock.temporary_connections.blocked)
            finally:
                manager.shutdown()
                lock.release()
    def test_recovery_copy_close_uncertainty_retains_original_pair_and_private_copy(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as directory:
            lock = profiles.acquire_instance_lock(Path(directory) / 'private')
            entry = profiles.create_profile(lock, 'Synthetic recovery', PASSWORD, 'EUR')
            path = lock.profiles_dir / (entry.id + '.db')
            child = subprocess.run([sys.executable, '-B', '-E', '-s', '-m', 'tests.test_storage_recovery',
                                    'child', 'raw-crash', str(path)], input=PASSWORD + '\n',
                                   capture_output=True, text=True, timeout=60)
            self.assertEqual(child.returncode, 0)
            self.assertIn('CRASHING', child.stdout)
            journal = Path(str(path) + '-journal')
            before = (hashlib.sha256(path.read_bytes()).hexdigest(), hashlib.sha256(journal.read_bytes()).hexdigest())
            owner = lock.temporary_connections
            factory = owner.factory
            native_close = storage._TemporaryConnection._native_close
            paths, attempts = {}, []
            def capture(*args, **kwargs):
                connection = factory(*args, **kwargs)
                paths[id(connection)] = str(args[0])
                return connection
            def fail(connection):
                if 'pecunia-recover-copy-' in paths[id(connection)]:
                    raise sqlcipher3.OperationalError('Synthetic close refusal')
                return native_close(connection)
            original_unlink = Path.unlink
            def unlink(p, *args, **kwargs):
                if owner.blocked:
                    attempts.append(p.name)
                return original_unlink(p, *args, **kwargs)
            try:
                with mock.patch.object(owner, 'factory', capture), \
                        mock.patch.object(storage._TemporaryConnection, '_native_close', fail), \
                        mock.patch.object(Path, 'unlink', unlink):
                    with self.assertRaises(storage.StorageError):
                        profiles.open_profile(lock, entry.id, PASSWORD)
                self.assertTrue(owner.blocked)
                self.assertEqual(attempts, [])
                self.assertEqual(before, (hashlib.sha256(path.read_bytes()).hexdigest(),
                                          hashlib.sha256(journal.read_bytes()).hexdigest()))
                self.assertTrue(any('pecunia-recover-copy-' in p.name for p in lock.staging_dir.iterdir()))
            finally:
                lock.finish_connections()
                lock.release()

    def test_native_rollback_close_is_observed_without_second_close(self):
        with tempfile.TemporaryDirectory() as directory:
            owner = storage.TemporaryConnections()
            path = Path(directory) / 'synthetic.db'
            storage.create_database(path, None, 'EUR', owner=owner)
            connection = storage._connect(path.absolute(), 'rw', None, owner=owner)
            def deny_rollback(action, first, second, database, trigger):
                return sqlcipher3.SQLITE_DENY if action == sqlcipher3.SQLITE_TRANSACTION and first == 'ROLLBACK' else sqlcipher3.SQLITE_OK
            connection.set_authorizer(deny_rollback)
            primary = storage.StorageError('data.invalid', 'Synthetic primary')
            native_close = storage._TemporaryConnection._native_close
            calls = []
            def close(handle):
                calls.append(True)
                return native_close(handle)
            with mock.patch.object(storage._TemporaryConnection, '_native_close', close):
                with self.assertRaises(storage.StorageError) as caught:
                    with storage._closing_connection(connection):
                        connection.execute('BEGIN')
                        storage._rollback_after_error(connection, primary)
                        raise primary
            self.assertTrue(caught.exception is primary)
            self.assertEqual(primary.__notes__, ['ROLLBACK failed; the connection was closed.'])
            self.assertEqual(calls, [True])
            self.assertFalse(owner.blocked)
            self.assertTrue(owner.can_release)
            owner.finish()

    def test_interrupted_close_keeps_authority_and_reraises_interruption(self):
        with tempfile.TemporaryDirectory() as directory:
            lock = profiles.acquire_instance_lock(Path(directory) / 'private')
            entry = profiles.create_profile(lock, 'Synthetic', None, 'EUR')
            try:
                with mock.patch.object(storage._TemporaryConnection, '_native_close', side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        profiles.protect_profile(lock, entry.id, PASSWORD)
                self.assertTrue(lock.temporary_connections.blocked)
                with self.assertRaises(storage.StorageError):
                    lock.release()
                self.assertTrue(lock.held)
            finally:
                lock.finish_connections()
                lock.release()
