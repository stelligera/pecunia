"""Automatic backup, using synthetic profiles only."""
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
import base64
import errno
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import traceback
import unittest
import zipfile
from unittest import mock

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sqlcipher3
from pecunia import backup, profiles, storage, ledger, plans
from tests.test_backup_settings import rows
from tests.test_avatar import png
from tests.test_backup import checkpoint


class AutoBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = profiles.acquire_instance_lock(self.root / 'private')
        self.addCleanup(self.lock.release)
        self.entry = profiles.create_profile(self.lock, 'Synthetic auto backup', None, 'CHF')
        self.connection = profiles.open_profile(self.lock, self.entry.id, None)
        self.addCleanup(self.connection.close)
        self.instant = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)

    def enable(self, **changes):
        choices = dict(auto_enabled=True, frequency='daily', copies=1, folder=None)
        choices.update(changes)
        return backup.save_backup_settings(self.connection, **choices)

    def run_auto(self):
        with mock.patch.object(backup, '_auto_now', return_value=self.instant):
            return backup.run_auto_backup(self.lock, self.entry.id, self.connection)

    def default(self):
        return self.lock.data_dir / 'backups' / self.entry.id

    def test_disabled_and_not_due_have_no_destination_or_sql_writes(self):
        for enabled in (False, True):
            self.enable(auto_enabled=enabled, folder=str(self.root / 'missing'))
            self.connection.execute("UPDATE backup_settings SET last_success_at='2026-11-27T11:59:59Z'")
            before = rows(self.connection)
            sql=[]
            self.connection.set_trace_callback(sql.append)
            lstat=Path.lstat
            def no_staging(path,*args,**kwargs):
                if path==self.lock.staging_dir:raise AssertionError('no-op touched staging')
                return lstat(path,*args,**kwargs)
            with mock.patch.object(backup, '_auto_destination', side_effect=AssertionError('destination I/O')), \
                    mock.patch.object(backup, 'create_profile_backup', side_effect=AssertionError('archive')), \
                    mock.patch.object(Path,'lstat',no_staging):
                self.assertEqual(self.run_auto().status, 'not_due' if enabled else 'disabled')
            self.connection.set_trace_callback(None)
            self.assertFalse(any(query.upper().startswith(('BEGIN','UPDATE','INSERT','DELETE','COMMIT')) for query in sql))
            self.assertEqual(rows(self.connection), before)
            self.assertFalse(self.default().exists())

    def test_native_success_registry_hash_roundtrip_and_next_noop(self):
        for password in (None, 'SyntheticPassword73'):
            with self.subTest(protected=password is not None):
                avatar=png()
                entry = profiles.create_profile(self.lock, 'Original '+str(password is not None), password, 'USD',avatar_png=avatar)
                with closing(profiles.open_profile(self.lock, entry.id, password)) as connection:
                    first,second='1'*32,'2'*32
                    def seed(db):
                        db.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'cash',0)",(first,'First','first'))
                        db.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'checking',1)",(second,'Second','second'))
                    storage.write(connection,storage.read_revision(connection),seed)
                    ledger.save_movement(connection,storage.read_revision(connection),product_id=first,kind='expense',
                                         amount_minor=3000,date='2026-11-26',description='Synthetic expense')
                    ledger.save_transfer(connection,storage.read_revision(connection),from_product_id=first,to_product_id=second,
                                         amount_minor=500,date='2026-11-26',description='Synthetic transfer')
                    plans.save_plan(connection,storage.read_revision(connection),product_id=first,kind='income',
                                    amount_minor=2000,date='2026-12-01',description='Synthetic plan')
                    backup.save_backup_settings(connection, auto_enabled=True, frequency='daily', copies=1, folder=None)
                    before = rows(connection)
                    with mock.patch.object(backup, '_auto_now', return_value=self.instant):
                        result = backup.run_auto_backup(self.lock, entry.id, connection)
                    self.assertEqual(result.status, 'completed')
                    folder, name, size, digest, created = connection.execute('SELECT * FROM auto_backup_copies').fetchone()
                    file = Path(folder) / name
                    raw = file.read_bytes()
                    self.assertEqual((size, digest), (len(raw), hashlib.sha256(raw).hexdigest()))
                    with zipfile.ZipFile(file) as archive:
                        manifest=json.loads(archive.read('manifest.json'))
                    self.assertEqual(created,manifest['created_at'])
                    local=datetime.fromisoformat(created).astimezone().strftime('%Y%m%d_%H%M%S')
                    self.assertEqual(name,'backup_original_'+str(password is not None).lower()+'_'+local+'.pecunia')
                    self.assertEqual(backup.inspect_backup(self.lock, file).protected, password is not None)
                    restored = backup.restore_profile(self.lock, file, name='Restored '+str(password is not None), password=password)
                    self.assertEqual(profiles.read_profile_avatar(self.lock,restored.id),avatar)
                    after = rows(connection)
                    with closing(profiles.open_profile(self.lock, restored.id, password)) as opened:
                        recovered = rows(opened)
                        for table, contents in before.items():
                            if table not in ('backup_settings', 'auto_backup_copies'):
                                self.assertEqual(after[table], contents, table)
                                self.assertEqual(recovered[table], contents, table)
                    with mock.patch.object(backup, '_auto_now', return_value=self.instant):
                        self.assertEqual(backup.run_auto_backup(self.lock, entry.id, connection).status, 'not_due')
                    self.assertEqual(rows(connection), after)

    def test_wrong_profile_connection_and_caller_transaction_are_preserved(self):
        self.enable()
        other = profiles.create_profile(self.lock, 'Other', None, 'EUR')
        before = rows(self.connection)
        with self.assertRaises(storage.StorageError):
            backup.run_auto_backup(self.lock, other.id, self.connection)
        self.connection.execute('BEGIN')
        with self.assertRaises(storage.StorageError):
            self.run_auto()
        self.assertTrue(self.connection.in_transaction)
        self.assertEqual(rows(self.connection), before)
        self.connection.rollback()

    def test_lost_lock_refuses_without_changes(self):
        self.enable()
        before = rows(self.connection)
        self.lock.release()
        with self.assertRaises(storage.StorageError):
            self.run_auto()
        self.assertEqual(rows(self.connection), before)

    def test_missing_custom_folder_failure_records_only_attempt_and_error(self):
        missing = self.root / 'never-created' / 'destination'
        self.enable(folder=str(missing))
        before = rows(self.connection)
        result = self.run_auto()
        self.assertEqual(result.status, 'failed')
        self.assertFalse(missing.parent.exists())
        after = rows(self.connection)
        for table in before:
            if table != 'backup_settings':
                self.assertEqual(before[table], after[table])
        settings = backup.read_backup_settings(self.connection)
        self.assertEqual(settings.last_attempt_at, '2026-11-27T12:00:00Z')
        self.assertIsNone(settings.last_success_at)
        self.assertEqual(settings.last_error_code, 'storage.io')

    def test_reserved_and_non_directory_destinations_refused(self):
        file = self.root / 'file'; file.write_bytes(b'sentinel')
        for folder in (self.lock.data_dir, self.lock.profiles_dir, self.lock.staging_dir, file,
                       self.lock.staging_dir / '..' / 'profiles',
                       self.lock.data_dir / 'backups' / ('f'*32)):
            with self.subTest(folder=folder.name):
                self.enable(folder=str(folder))
                self.assertEqual(self.run_auto().status, 'failed')
        self.assertEqual(file.read_bytes(), b'sentinel')

    def test_unqualified_volume_refused_before_default_creation(self):
        self.enable()
        with mock.patch.object(backup, '_auto_volume', side_effect=storage.StorageError('backup.destination', 'Synthetic')):
            result = self.run_auto()
        self.assertEqual(result.status, 'failed')
        self.assertFalse(self.default().parent.exists())

    def test_collision_file_registry_and_multiple_copies_preserved(self):
        self.enable(copies=3)
        name = 'backup_fixed_20261127_100000.pecunia'
        folder = self.default(); folder.mkdir(parents=True)
        occupied = folder / name; occupied.write_bytes(b'foreign sentinel')
        self.connection.execute('INSERT INTO auto_backup_copies VALUES (?,?,?,?,?)',
                                (str(folder), name[:-8]+'_2.pecunia', 1, 'a'*64, '2026-11-27T10:00:00Z'))
        with mock.patch.object(backup, '_suggested_name', return_value=name):
            self.assertEqual(self.run_auto().status, 'completed')
            self.instant += timedelta(days=1)
            self.assertEqual(self.run_auto().status, 'completed')
        self.assertEqual(occupied.read_bytes(), b'foreign sentinel')
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [name, name[:-8]+'_3.pecunia',name[:-8]+'_4.pecunia'])
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM auto_backup_copies').fetchone()[0],3)

    def test_native_collision_between_check_and_rename_uses_suffix(self):
        self.enable()
        rename = os.rename
        seen = []
        def competing(source, target):
            if not seen:
                Path(target).write_bytes(b'concurrent complete sentinel')
                seen.append(Path(target))
            return rename(source, target)
        with mock.patch.object(backup.os, 'rename', competing):
            self.assertEqual(self.run_auto().status, 'completed')
        self.assertEqual(seen[0].read_bytes(), b'concurrent complete sentinel')
        self.assertTrue(any(p.name.endswith('_2.pecunia') for p in self.default().iterdir()))

    def test_uncertain_rename_keeps_final_without_registration_or_retry(self):
        self.enable()
        rename = os.rename
        def renamed(source, target):
            rename(source, target)
            raise OSError(errno.EIO, 'PRIVATE SENTINEL')
        before = rows(self.connection)
        with mock.patch.object(backup.os, 'rename', side_effect=renamed) as operation:
            result = self.run_auto()
            self.assertEqual(operation.call_count,1)
        self.assertEqual(result.status, 'unconfirmed')
        self.assertNotIn('PRIVATE SENTINEL', repr(result))
        self.assertEqual(rows(self.connection), before)
        self.assertEqual(len(list(self.default().glob('*.pecunia'))),1)

    def test_copy_corruption_is_rejected_and_previous_success_preserved(self):
        self.enable()
        self.connection.execute("UPDATE backup_settings SET last_success_at='2026-11-20T12:00:00Z'")
        native = backup._auto_digest
        for mode in ('append','flip','truncate'):
            def corrupt(path, **kwargs):
                if '.tmp-' in path.name:
                    with path.open('r+b') as file:
                        if mode=='append':file.seek(0,2);file.write(b'corrupt')
                        elif mode=='flip':
                            byte=file.read(1);file.seek(0);file.write(bytes([byte[0]^1]))
                        else:file.truncate(1)
                return native(path, **kwargs)
            with self.subTest(mode=mode),mock.patch.object(backup, '_auto_digest', corrupt):
                self.assertEqual(self.run_auto().status, 'failed')
        self.assertEqual(backup.read_backup_settings(self.connection).last_success_at,'2026-11-20T12:00:00Z')
        self.assertFalse(list(self.default().iterdir()))

    def test_configuration_change_before_publication_preserves_new_settings(self):
        self.enable()
        native = backup._auto_copy
        def changed(*args, **kwargs):
            result = native(*args, **kwargs)
            backup.save_backup_settings(self.connection,auto_enabled=False,frequency='monthly',copies=9,folder=None)
            return result
        with mock.patch.object(backup, '_auto_copy', changed):
            result = self.run_auto()
        self.assertEqual(result.status,'failed_unrecorded')
        self.assertFalse(backup.read_backup_settings(self.connection).auto_enabled)
        self.assertIsNone(backup.read_backup_settings(self.connection).last_attempt_at)
        self.assertFalse(list(self.default().iterdir()))

    def test_multiblock_binary_control_z_copy_and_exclusive_temporary(self):
        source=self.root/'source';target=self.root/'target'
        raw=os.urandom(backup.BLOCK_SIZE*2+17)+b'\x1a'
        source.write_bytes(raw);owned=[]
        signature,value=backup._auto_copy(source,target,owned)
        self.assertEqual(target.read_bytes(),raw)
        self.assertEqual(value,(len(raw),hashlib.sha256(raw).hexdigest()))
        with self.assertRaises(FileExistsError):backup._auto_copy(source,target,[])
        self.assertEqual(target.read_bytes(),raw)

    def test_full_archive_streams_multiple_blocks_with_independent_registry_oracle(self):
        import secrets
        def seed(connection):
            connection.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,'Synthetic','synthetic','cash',0)",('a'*32,))
            connection.executemany(
                "INSERT INTO transactions(id,product_id,date,kind,amount_minor,description,note,created_at,updated_at) "
                "VALUES (?,?,'2026-11-26','expense',-3000,'Synthetic',?,'2026-11-26T12:00:00Z','2026-11-26T12:00:00Z')",
                [(f'{index:032x}','a'*32,secrets.token_hex(1000)) for index in range(1300)])
        storage.write(self.connection,storage.read_revision(self.connection),seed)
        self.enable()
        before=rows(self.connection)
        self.assertEqual(self.run_auto().status,'completed')
        folder,name,size,digest,created=self.connection.execute('SELECT * FROM auto_backup_copies').fetchone()
        path=Path(folder)/name
        self.assertGreater(size,1024*1024)
        with open(path,'rb') as file:self.assertEqual(hashlib.file_digest(file,'sha256').hexdigest(),digest)
        after=rows(self.connection)
        for table in before:
            if table not in ('backup_settings','auto_backup_copies'):self.assertEqual(before[table],after[table],table)
    def test_recording_faults_have_atomic_rows_and_no_compensating_write(self):
        self.check_recording_faults()

    def test_protected_recording_faults_have_atomic_rows(self):
        self.entry=profiles.create_profile(self.lock,'Protected faults','SyntheticPassword73','EUR')
        self.connection=profiles.open_profile(self.lock,self.entry.id,'SyntheticPassword73')
        self.addCleanup(self.connection.close)
        self.check_recording_faults()

    def check_recording_faults(self):
        self.enable()
        native = self.connection
        for stage in ('INSERT','AFTER_INSERT','UPDATE','AFTER_UPDATE','COMMIT','AFTER_COMMIT'):
            with self.subTest(stage=stage):
                backup.save_backup_settings(native,auto_enabled=True,frequency='daily',copies=1,folder=None)
                native.execute('UPDATE backup_settings SET last_success_at=NULL')
                before=rows(native)
                class Fault:
                    def __getattr__(self,name):return getattr(native,name)
                    def execute(self,sql,*args):
                        if sql.startswith(stage) or stage.startswith('AFTER_') and sql.startswith(stage[6:]):
                            if stage.startswith('AFTER_'):native.execute(sql,*args)
                            raise sqlcipher3.OperationalError('PRIVATE DRIVER SENTINEL')
                        return native.execute(sql,*args)
                with mock.patch.object(backup,'_auto_now',return_value=self.instant):
                    result=backup.run_auto_backup(self.lock,self.entry.id,Fault())
                self.assertEqual(result.status,'unconfirmed' if stage in ('COMMIT','AFTER_COMMIT') else 'published_unrecorded')
                self.assertNotIn('PRIVATE DRIVER SENTINEL',repr(result))
                self.assertFalse(native.in_transaction)
                after=rows(native)
                if stage!='AFTER_COMMIT':self.assertEqual(before,after)
                else:
                    self.assertEqual(len(after['auto_backup_copies']),len(before['auto_backup_copies'])+1)
                    self.assertEqual(backup.read_backup_settings(native).last_success_at,'2026-11-27T12:00:00Z')
                for table in before:
                    if table not in ('backup_settings','auto_backup_copies'):self.assertEqual(before[table],after[table])

    def test_exact_deadline_future_success_and_long_elapsed_period(self):
        self.enable(copies=3)
        for last in ('2026-11-26T12:00:00Z','2026-11-28T12:00:00Z','2020-01-01T00:00:00Z'):
            with self.subTest(last=last):
                self.connection.execute('UPDATE backup_settings SET last_success_at=?',(last,))
                count=self.connection.execute('SELECT COUNT(*) FROM auto_backup_copies').fetchone()[0]
                self.assertEqual(self.run_auto().status,'completed')
                self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM auto_backup_copies').fetchone()[0],count+1)

    def test_distinct_start_completion_manual_does_not_reset_and_folder_change_does(self):
        self.enable()
        completed=self.instant+timedelta(seconds=12)
        with mock.patch.object(backup,'_auto_now',side_effect=[self.instant,completed]):
            self.assertEqual(backup.run_auto_backup(self.lock,self.entry.id,self.connection).status,'completed')
        settings=backup.read_backup_settings(self.connection)
        self.assertEqual((settings.last_attempt_at,settings.last_success_at),('2026-11-27T12:00:00Z','2026-11-27T12:00:12Z'))
        with backup.create_profile_backup(self.lock,self.entry.id,self.connection):pass
        self.assertEqual(backup.read_backup_settings(self.connection),settings)
        folder=self.root/'external';folder.mkdir()
        self.enable(folder=str(folder))
        self.assertIsNone(backup.read_backup_settings(self.connection).last_success_at)
        self.assertEqual(self.run_auto().status,'completed')

    def test_native_junction_is_refused_and_external_sentinel_preserved(self):
        target=self.root/'external';target.mkdir();(target/'sentinel').write_bytes(b'private sentinel')
        junction=self.root/'junction'
        result=subprocess.run(['cmd','/c','mklink','/J',str(junction),str(target)],capture_output=True,timeout=10)
        self.assertEqual(result.returncode,0)
        self.enable(folder=str(junction))
        self.assertEqual(self.run_auto().status,'failed')
        self.assertEqual(list(p.name for p in target.iterdir()),['sentinel'])

    def test_collision_exhaustion_and_exclusive_temporary_never_adopt_foreign(self):
        self.enable()
        real_exists=os.path.lexists
        def occupied(path):return True if str(path).endswith('.pecunia') and 'backups' in Path(path).parts else real_exists(path)
        with mock.patch.object(backup.os.path,'lexists',side_effect=occupied):
            result=self.run_auto()
        self.assertEqual((result.status,result.error_code),('failed','backup.collision'))
        self.assertFalse(list(self.default().iterdir()))

    def test_io_failures_are_private_and_never_publish_partial_archives(self):
        self.enable()
        for operation in ('fsync','rename'):
            with self.subTest(operation=operation),mock.patch.object(backup.os,operation,side_effect=OSError(errno.ENOSPC,'PRIVATE PATH SENTINEL')):
                result=self.run_auto()
                self.assertNotIn('PRIVATE PATH SENTINEL',repr(result))
                self.assertIn(result.status,('failed','unconfirmed'))
        self.assertFalse(list(self.default().glob('*.pecunia')))

    def test_directory_substitution_and_configuration_during_registration(self):
        self.enable()
        native=self.connection
        class Changed:
            def __getattr__(self,name):return getattr(native,name)
            def execute(self,sql,*args):
                result=native.execute(sql,*args)
                if sql.startswith('INSERT INTO auto_backup_copies'):
                    native.execute("UPDATE backup_settings SET frequency='monthly'")
                return result
        before=rows(native)
        with mock.patch.object(backup,'_auto_now',return_value=self.instant):
            result=backup.run_auto_backup(self.lock,self.entry.id,Changed())
        self.assertEqual(result.status,'published_unrecorded')
        self.assertEqual(rows(native),before)
        self.assertEqual(len(list(self.default().glob('*.pecunia'))),1)

    def test_short_write_read_flush_and_close_failures_preserve_foreign_files(self):
        source=self.root/'source';source.write_bytes(os.urandom(backup.BLOCK_SIZE+7))
        original_open=Path.open
        for mode in ('short-write','short-read','flush','close','source-open','target-open'):
            target=self.root/mode
            class File:
                def __init__(self,file):self.file=file;self.reads=0
                def __getattr__(self,name):return getattr(self.file,name)
                def __enter__(self):return self
                def __exit__(self,*args):
                    self.file.close()
                    if mode=='close':raise OSError(errno.EIO,'PRIVATE CLOSE')
                def write(self,data):
                    if len(data)>1024*1024:raise AssertionError('unbounded write')
                    if mode=='short-write':return self.file.write(data[:-1])
                    return self.file.write(data)
                def read(self,count):
                    self.assert_count(count)
                    self.reads+=1
                    if mode=='short-read' and self.reads>1:return b''
                    return self.file.read(count)
                def assert_count(self,count):
                    if count>1024*1024:raise AssertionError('unbounded read')
                def flush(self):
                    if mode=='flush':raise OSError(errno.ENOSPC,'PRIVATE FLUSH')
                    return self.file.flush()
            def opened(path,*args,**kwargs):
                if mode=='source-open' and path==source or mode=='target-open' and path==target:
                    raise PermissionError('PRIVATE OPEN')
                file=original_open(path,*args,**kwargs)
                return File(file) if path==source and mode=='short-read' or path==target else file
            with self.subTest(mode=mode),mock.patch.object(Path,'open',opened):
                with self.assertRaises((OSError,storage.StorageError)):
                    backup._auto_copy(source,target,[])
            self.assertEqual(source.stat().st_size,backup.BLOCK_SIZE+7)

    def test_copy_fsync_is_required_before_publication(self):
        source=self.root/'source';source.write_bytes(b'complete binary\x1a')
        native=os.fsync
        with mock.patch.object(backup.os,'fsync',side_effect=native) as sync:
            backup._auto_copy(source,self.root/'target',[])
            sync.assert_called_once()

    def test_primary_failure_survives_failed_failure_recording(self):
        self.enable()
        native=self.connection
        class Broken:
            def __getattr__(self,name):return getattr(native,name)
            def execute(self,sql,*args):
                if sql.startswith('UPDATE backup_settings'):raise sqlcipher3.OperationalError('PRIVATE SQL')
                return native.execute(sql,*args)
        before=rows(native)
        with mock.patch.object(backup,'_auto_copy',side_effect=storage.StorageError('backup.verification','PRIVATE COPY')), \
                mock.patch.object(backup,'_auto_now',return_value=self.instant):
            result=backup.run_auto_backup(self.lock,self.entry.id,Broken())
        self.assertEqual(result.status,'failed_unrecorded')
        self.assertEqual(result.error_code,'backup.verification')
        self.assertNotIn('PRIVATE',repr(result))
        self.assertEqual(rows(native),before)

    def test_a_refused_backup_state_never_authorizes_outcome_writes(self):
        self.enable()
        before=rows(self.connection)
        for code in ('profile.damaged','profile.incompatible','profile.unavailable','data.invalid','internal','storage.journal_present'):
            with self.subTest(code=code),mock.patch.object(backup,'create_profile_backup',side_effect=storage.StorageError(code,'PRIVATE STATE')):
                result=self.run_auto()
                self.assertEqual((result.status,result.error_code),('failed_unrecorded',code))
                self.assertEqual(rows(self.connection),before)

    def test_source_identity_and_temporary_collision_are_not_adopted(self):
        source=self.root/'source';source.write_bytes(b'source')
        expected=backup._signature(source)
        source.write_bytes(b'changed')
        with self.assertRaises(storage.StorageError):
            backup._auto_copy(source,self.root/'target',[],expected_source=expected)
        self.enable()
        name='backup_constant_20261127_120000.pecunia'
        folder=self.default();folder.mkdir(parents=True)
        # The temporary name is independent of the final name: sixteen zero bytes encode to 26 'a'.
        foreign=folder/('.tmp-'+'a'*26);foreign.write_bytes(b'foreign')
        with mock.patch.object(backup.secrets,'token_bytes',return_value=bytes(16)), \
                mock.patch.object(backup,'_suggested_name',return_value=name):
            self.assertEqual(self.run_auto().status,'failed')
        self.assertEqual(foreign.read_bytes(),b'foreign')
        native_copy=backup._auto_copy
        for mode in ('append','bad-manifest'):
            def changed_source(source,*args,**kwargs):
                result=native_copy(source,*args,**kwargs)
                if mode=='append':
                    with source.open('ab') as file:file.write(b'changed source')
                else:
                    with zipfile.ZipFile(source,'w') as archive:archive.writestr('manifest.json',b'PRIVATE MALFORMED')
                return result
            with self.subTest(mode=mode),mock.patch.object(backup,'_auto_copy',changed_source):
                result=self.run_auto()
            self.assertEqual((result.status,result.error_code),('failed','backup.verification' if mode=='append' else 'storage.io'))
            self.assertNotIn('PRIVATE',repr(result))
        self.assertEqual(foreign.read_bytes(),b'foreign')

    def test_cleanup_after_success_is_observable_without_losing_commit(self):
        from contextlib import contextmanager
        self.enable()
        create=backup.create_profile_backup
        @contextmanager
        def cleanup(*args):
            with create(*args) as result:yield result
            raise storage.StorageError('storage.io','PRIVATE CLEANUP SENTINEL')
        with mock.patch.object(backup,'create_profile_backup',cleanup):
            result=self.run_auto()
        self.assertEqual(result.status,'completed')
        self.assertIn('backup.cleanup',result.warnings)
        self.assertNotIn('PRIVATE',repr(result))
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM auto_backup_copies').fetchone()[0],1)

    def test_recording_rollback_and_close_failure_keep_primary_safe(self):
        self.enable()
        native=self.connection
        class Broken:
            closed=False
            def __getattr__(self,name):return getattr(native,name)
            def execute(self,sql,*args):
                if sql.startswith('UPDATE backup_settings') or sql=='ROLLBACK':
                    raise sqlcipher3.OperationalError('PRIVATE DRIVER')
                return native.execute(sql,*args)
            def close(self):
                native.close()
                self.closed=True
                raise sqlcipher3.OperationalError('PRIVATE CLOSE')
        broken=Broken()
        with mock.patch.object(backup,'_auto_now',return_value=self.instant):
            result=backup.run_auto_backup(self.lock,self.entry.id,broken)
        self.assertTrue(broken.closed)
        self.assertEqual(result.status,'published_unrecorded')
        self.assertNotIn('PRIVATE',repr(result))
        self.assertTrue(result.warnings)
        # The product helper closes an uncertain handle; the test cleanup tolerates double close.

    def test_commit_exception_on_closed_connection_is_safe_and_not_compensated(self):
        self.enable()
        native=self.connection
        class Closed:
            def __getattr__(self,name):return getattr(native,name)
            def execute(self,sql,*args):
                result=native.execute(sql,*args)
                if sql=='COMMIT':
                    native.close()
                    raise sqlcipher3.OperationalError('PRIVATE CLOSED SENTINEL')
                return result
        with mock.patch.object(backup,'_auto_now',return_value=self.instant):
            result=backup.run_auto_backup(self.lock,self.entry.id,Closed())
        self.assertEqual(result.status,'unconfirmed')
        self.assertTrue(result.warnings)
        self.assertNotIn('PRIVATE',repr(result))
        with closing(profiles.open_profile(self.lock,self.entry.id,None)) as reopened:
            self.assertEqual(reopened.execute('SELECT COUNT(*) FROM auto_backup_copies').fetchone()[0],1)

    def test_volume_classification_rejects_remote_non_ntfs_unknown_and_other_os(self):
        import ctypes
        class Call:
            def __init__(self,function):self.function=function
            def __call__(self,*args):return self.function(*args)
        for drive,filesystem,identified in [(4,'NTFS',True),(3,'exFAT',True),(0,'NTFS',True),(3,'NTFS',False)]:
            class Kernel:
                GetVolumePathNameW=Call(lambda path,output,count:setattr(output,'value','C:\\') or identified)
                GetDriveTypeW=Call(lambda path:drive)
                GetVolumeInformationW=Call(lambda *args:setattr(args[-2],'value',filesystem) or True)
            with self.subTest(drive=drive,filesystem=filesystem,identified=identified), \
                    mock.patch.object(ctypes,'WinDLL',return_value=Kernel()):
                with self.assertRaises(storage.StorageError):backup._auto_volume(self.root)
        with mock.patch.object(backup.os,'name','posix'):
            with self.assertRaises(storage.StorageError):backup._auto_volume(self.root)

    def test_admission_driver_errors_have_no_private_exception_chain(self):
        native=self.connection
        class Broken:
            def __getattr__(self,name):return getattr(native,name)
            def execute(self,*args):raise sqlcipher3.OperationalError('PRIVATE DRIVER SENTINEL')
        for connection in (None,object(),Broken()):
            with self.subTest(role=type(connection).__name__):
                try:backup.run_auto_backup(self.lock,self.entry.id,connection)
                except storage.StorageError as error:
                    self.assertIsNone(error.__cause__)
                    self.assertIsNone(error.__context__)
                    self.assertNotIn('PRIVATE DRIVER SENTINEL',''.join(traceback.format_exception(error)))
                    self.assertNotIn('PRIVATE DRIVER SENTINEL',str((str(error),repr(error),error.args,getattr(error,'__notes__',()))))
                else:self.fail('invalid connection admitted')
        with mock.patch.object(backup,'_auto_admission',side_effect=storage.StorageError('storage.io','PRIVATE DOMAIN SENTINEL')):
            try:self.run_auto()
            except storage.StorageError as error:
                self.assertIsNone(error.__context__)
                self.assertNotIn('PRIVATE DOMAIN SENTINEL',repr(error))
            else:self.fail('domain failure swallowed')

    def test_foreign_replacement_during_copy_is_retained_with_cleanup_warning(self):
        self.enable()
        native=backup._auto_copy
        saved=[]
        def replaced(source,target,owned,**kwargs):
            signature,value=native(source,target,owned,**kwargs)
            # Keep the original inode alive so a fresh file cannot reuse its identity.
            displaced=target.with_name(target.name+'.displaced')
            target.rename(displaced)
            target.write_bytes(b'FOREIGN SENTINEL')
            saved.append(target)
            return signature,value
        with mock.patch.object(backup,'_auto_copy',replaced):
            result=self.run_auto()
        self.assertEqual(result.status,'failed')
        self.assertIn('backup.cleanup',result.warnings)
        self.assertEqual(saved[0].read_bytes(),b'FOREIGN SENTINEL')

    def test_lost_lock_before_publication_does_not_record_or_clean_without_authority(self):
        self.enable()
        native=backup._auto_copy
        def lost(*args,**kwargs):
            value=native(*args,**kwargs)
            self.lock.release()
            return value
        before=rows(self.connection)
        with mock.patch.object(backup,'_auto_copy',lost):result=self.run_auto()
        self.assertEqual(result.status,'failed_unrecorded')
        self.assertEqual(rows(self.connection),before)
        self.assertFalse(list(self.default().glob('*.pecunia')))
        self.assertTrue(list(self.default().glob('*.tmp-*')))

    def test_injected_reparse_and_directory_identity_change_are_refused(self):
        from types import SimpleNamespace
        folder=self.root/'external';folder.mkdir()
        # The destination is canonicalised before the identity recheck; match that spelling in the injection.
        folder=folder.resolve()
        self.enable(folder=str(folder))
        native=Path.lstat
        def reparse(path,*args,**kwargs):
            info=native(path,*args,**kwargs)
            if path==folder:
                return SimpleNamespace(st_mode=info.st_mode,st_file_attributes=0x400,
                                       st_dev=info.st_dev,st_ino=info.st_ino)
            return info
        with mock.patch.object(Path,'lstat',reparse):
            self.assertEqual(self.run_auto().status,'failed')
        original=backup._auto_directory
        copied=backup._auto_copy
        changed=[False]
        def copy(*args,**kwargs):
            value=copied(*args,**kwargs)
            changed[0]=True
            return value
        def identity(path):
            value=original(path)
            return value+((0,0),) if changed[0] and path==folder else value
        with mock.patch.object(backup,'_auto_copy',copy),mock.patch.object(backup,'_auto_directory',identity):
            result=self.run_auto()
        self.assertEqual(result.status,'failed')
        self.assertIn('backup.cleanup',result.warnings)
        self.assertFalse(list(folder.glob('*.pecunia')))

    def test_profile_identity_change_before_publication_does_not_write_outcomes(self):
        self.enable()
        native_copy=backup._auto_copy
        native_signature=backup._signature
        database=self.lock.profiles_dir/(self.entry.id+'.db')
        changed=[False]
        def copy(*args,**kwargs):
            result=native_copy(*args,**kwargs)
            changed[0]=True
            return result
        def signature(path):
            value=native_signature(path)
            if changed[0] and path==database:return (value[0],value[1]+1,*value[2:])
            return value
        before=rows(self.connection)
        with mock.patch.object(backup,'_auto_copy',copy),mock.patch.object(backup,'_signature',signature):
            self.assertEqual(self.run_auto().status,'failed_unrecorded')
        self.assertEqual(rows(self.connection),before)
        self.assertFalse(list(self.default().glob('*.pecunia')))

    def test_published_archive_changed_during_update_rolls_back_register_only(self):
        self.enable()
        native=self.connection
        class Changed:
            def __getattr__(self,name):return getattr(native,name)
            def execute(self,sql,*args):
                result=native.execute(sql,*args)
                if sql.startswith('UPDATE backup_settings'):
                    path=next(self.default.glob('*.pecunia'))
                    with path.open('ab') as file:file.write(b'changed')
                return result
        wrapper=Changed();wrapper.default=self.default()
        before=rows(native)
        with mock.patch.object(backup,'_auto_now',return_value=self.instant):
            result=backup.run_auto_backup(self.lock,self.entry.id,wrapper)
        self.assertEqual(result.status,'published_unrecorded')
        self.assertEqual(rows(native),before)
        self.assertEqual(len(list(self.default().glob('*.pecunia'))),1)

    def test_native_two_process_rename_has_one_winner(self):
        first=self.root/'first';second=self.root/'second';final=self.root/'final'
        first.write_bytes(b'A'*1500000);second.write_bytes(b'B'*1500000)
        children=[]
        try:
            for file in (first,second):
                child=subprocess.Popen([sys.executable,'-B',__file__,'race',str(file),str(final)],
                                       stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                children.append(child)
                checkpoint(child,'ready')
            for child in children:child.stdin.write('go\n');child.stdin.flush()
            results=[child.communicate(timeout=15) for child in children]
            self.assertEqual(sorted(child.returncode for child in children),[0,17])
            print('[automatic backup NTFS race] exits=0,17; one complete winner; loser retained')
            self.assertIn(final.read_bytes(),(b'A'*1500000,b'B'*1500000))
            self.assertEqual(sum(p.exists() for p in (first,second)),1)
        finally:
            for child in children:
                if child.poll() is None:child.kill()
                child.communicate(timeout=15)

    def test_real_crashes_preserve_atomic_outcomes_and_unregistered_files(self):
        for protected,stage in [(False,'copy'),(False,'published'),(False,'transaction'),(False,'committed'),
                                (True,'published'),(True,'committed')]:
            with self.subTest(protected=protected,stage=stage):
                root=self.root/('crash-'+stage+str(protected))
                password='SyntheticPassword73' if protected else None
                with profiles.acquire_instance_lock(root) as lock:
                    entry=profiles.create_profile(lock,'Crash synthetic',password,'EUR')
                    with closing(profiles.open_profile(lock,entry.id,password)) as connection:
                        backup.save_backup_settings(connection,auto_enabled=True,frequency='daily',copies=1,folder=None)
                        before=rows(connection)
                child=subprocess.run([sys.executable,'-B',__file__,'crash',str(root),entry.id,stage,str(int(protected))],
                                     capture_output=True,text=True,timeout=30)
                self.assertEqual(child.returncode,73,child.stderr)
                self.assertIn('checkpoint '+stage,child.stdout)
                print(f'[automatic backup crash] protected={protected}; checkpoint={stage}; exit=73')
                with profiles.acquire_instance_lock(root) as lock:
                    with closing(profiles.open_profile(lock,entry.id,password)) as connection:
                        self.assertEqual(connection.execute('PRAGMA integrity_check').fetchone(),('ok',))
                        self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(),[])
                        self.assertEqual(connection.execute('PRAGMA cipher_integrity_check').fetchall(),[])
                        after=rows(connection)
                        for table in before:
                            if stage!='committed' or table not in ('backup_settings','auto_backup_copies'):
                                self.assertEqual(before[table],after[table],table)
                        folder=root/'backups'/entry.id
                        copies=list(folder.glob('*.pecunia'))
                        self.assertEqual(len(copies),0 if stage=='copy' else 1)
                        old={p:hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}
                        if stage=='copy':self.assertTrue(list(folder.glob('*.tmp-*')))
                        if stage=='transaction':
                            # No database page was flushed before this crash. SQLite leaves its cold
                            # journal; the backup refuses to start while any sidecar exists, and leaves it unchanged.
                            self.assertTrue(backup.is_auto_backup_due(backup.read_backup_settings(connection),now=datetime.now(UTC)))
                            with self.assertRaises(storage.StorageError) as caught:
                                backup.run_auto_backup(lock,entry.id,connection)
                            self.assertEqual(caught.exception.code,'storage.journal_present')
                            self.assertEqual(rows(connection),before)
                        elif stage!='committed':
                            self.assertEqual(backup.run_auto_backup(lock,entry.id,connection).status,'completed')
                        else:
                            self.assertEqual(backup.run_auto_backup(lock,entry.id,connection).status,'not_due')
                        for p,digest in old.items():self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(),digest)


def classic_path_limit(root):
    """Independent environment oracle: does the classic Windows full-path limit apply here?

    It tries to create one file whose full path is 260 UTF-16 units inside the test's own
    private folder. True means such a path fails (the classic limit of 259 usable units applies);
    False means this system accepts it (long paths enabled, or not Windows).
    """
    if os.name != 'nt':
        return False
    folder = Path(os.path.realpath(root)) / 'limit-probe'
    folder.mkdir()
    path = folder / ('p' * (260 - len(str(folder)) - 1))
    assert len(str(path)) == 260
    try:
        path.open('xb').close()
    except FileNotFoundError:
        return True
    path.unlink()
    return False


def folder_of_length(base, length, *, create=True):
    """A synthetic folder path of exactly `length` characters (ASCII components of at most 101)."""
    folder = Path(os.path.realpath(base))
    if create:
        folder.mkdir()
    while length - len(str(folder)) > 102:
        folder = folder / ('d' * 100)
        if create:
            folder.mkdir()
    folder = folder / ('e' * (length - len(str(folder)) - 1))
    if create:
        folder.mkdir()
    assert len(str(folder)) == length
    return folder


class AutoBackupPathLengthTests(unittest.TestCase):
    """The temporary name never makes the path longer than the final one; too-long destinations are refused explicitly.

    The boundary is always placed at 259/260 UTF-16 units. Where the classic Windows limit applies
    (measured by classic_path_limit, not assumed), 260 must be refused with
    backup.destination_too_long; where it does not, the same destination must simply work.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = profiles.acquire_instance_lock(self.root / 'private')
        self.addCleanup(self.lock.release)
        self.instant = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
        self.classic = classic_path_limit(self.root)

    def profile(self, name, password=None):
        entry = profiles.create_profile(self.lock, name, password, 'EUR')
        connection = profiles.open_profile(self.lock, entry.id, password)
        self.addCleanup(connection.close)
        first, second = '3' * 32, '4' * 32
        def seed(db):
            db.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'cash',0)", (first, 'First', 'first'))
            db.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'checking',1)", (second, 'Second', 'second'))
        storage.write(connection, storage.read_revision(connection), seed)
        ledger.save_movement(connection, storage.read_revision(connection), product_id=first, kind='expense',
                             amount_minor=4321, date='2026-11-26', description='Synthetic long-path expense')
        ledger.save_transfer(connection, storage.read_revision(connection), from_product_id=first, to_product_id=second,
                             amount_minor=700, date='2026-11-26', description='Synthetic long-path transfer')
        return entry, connection

    def final_length(self, name):
        return len(backup._suggested_name(name, self.instant))

    def run_auto(self, entry, connection):
        with mock.patch.object(backup, '_auto_now', return_value=self.instant):
            return backup.run_auto_backup(self.lock, entry.id, connection)

    def test_temporary_name_is_independent_unique_and_shorter_than_any_final_name(self):
        names = {backup._auto_temporary_name() for _ in range(64)}
        self.assertEqual(len(names), 64)
        for name in names:
            self.assertRegex(name, r'\A\.tmp-[a-z2-7]{26}\Z')
            self.assertEqual(len(base64.b32decode(name[5:].upper() + '======')), 16)  # 128 random bits
            self.assertFalse(name.endswith('.pecunia'))
        # The shortest final name has a one-letter slug; the longest a 60-character slug.
        self.assertEqual(len(backup._suggested_name('A', self.instant)), 32)
        self.assertEqual(len(backup._suggested_name('x' * 200, self.instant)), 91)
        self.assertLess(len(next(iter(names))), 32)

    def test_deep_destination_that_failed_with_the_old_temporary_name_now_publishes(self):
        for index, password in enumerate((None, 'SyntheticPassword83')):
            with self.subTest(protected=password is not None):
                name = 'Deep ' + ('protected' if password else 'plain')
                entry, connection = self.profile(name, password)
                # The final archive path is exactly 259 units: the longest the classic limit allows.
                folder = folder_of_length(self.root / f'deep-{index}', 259 - 1 - self.final_length(name))
                if self.classic:
                    # Independent proof that the former name (final name + ".tmp-" + 32 hex) could not exist here.
                    old = folder / (backup._suggested_name(name, self.instant) + '.tmp-' + 'f' * 32)
                    with self.assertRaises(FileNotFoundError):
                        old.open('xb').close()
                backup.save_profile_backup_settings(self.lock, entry.id, connection, auto_enabled=True,
                                                    frequency='daily', copies=1, folder=str(folder))
                before = rows(connection)
                result = self.run_auto(entry, connection)
                self.assertEqual((result.status, result.error_code), ('completed', None))
                stored_folder, file_name, size, digest, created = connection.execute(
                    'SELECT * FROM auto_backup_copies').fetchone()
                published = Path(stored_folder) / file_name
                self.assertEqual(len(str(published)), 259)
                self.assertRegex(file_name, r'\Abackup_deep_(plain|protected)_\d{8}_\d{6}\.pecunia\Z')
                self.assertEqual([path.name for path in folder.iterdir()], [file_name])  # no temporary left
                raw = published.read_bytes()
                self.assertEqual((size, digest), (len(raw), hashlib.sha256(raw).hexdigest()))
                with zipfile.ZipFile(published) as archive:
                    manifest = json.loads(archive.read('manifest.json'))
                    database = archive.read(manifest['database_file'])
                self.assertEqual(created, manifest['created_at'])
                # Confidentiality: the protected copy carries no plaintext; the plain one proves the probe works.
                self.assertEqual(b'Synthetic long-path expense' in database, password is None)
                self.assertEqual(backup.inspect_backup(self.lock, published).protected, password is not None)
                other = profiles.acquire_instance_lock(self.root / f'restore-{index}')
                self.addCleanup(other.release)
                restored = backup.restore_profile(other, published, name='Restored long path', password=password)
                with closing(profiles.open_profile(other, restored.id, password)) as opened:
                    recovered = rows(opened)
                for table, contents in before.items():
                    if table not in ('backup_settings', 'auto_backup_copies'):
                        self.assertEqual(recovered[table], contents, table)

    def test_destination_beyond_the_limit_is_refused_explicitly_and_preserves_files(self):
        name = 'Deep beyond'
        entry, connection = self.profile(name)
        folder = folder_of_length(self.root / 'beyond', 260 - 1 - self.final_length(name))
        foreign = {folder / 'foreign.txt': b'foreign', folder / 'backup_previous_20261126_120000.pecunia': b'previous'}
        for path, content in foreign.items():
            path.write_bytes(content)
        # Saved without the configuration pre-check: a destination may become unusable after saving.
        backup.save_backup_settings(connection, auto_enabled=True, frequency='daily', copies=3, folder=str(folder))
        before = rows(connection)
        result = self.run_auto(entry, connection)
        for path, content in foreign.items():
            self.assertEqual(path.read_bytes(), content)
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [])
        after = rows(connection)
        for table in before:
            if table not in ('backup_settings', 'auto_backup_copies'):
                self.assertEqual(after[table], before[table], table)
        if self.classic:
            self.assertEqual((result.status, result.error_code), ('failed', 'backup.destination_too_long'))
            self.assertEqual(set(folder.iterdir()), set(foreign))
            settings = backup.read_backup_settings(connection)
            self.assertEqual((settings.last_error_code, settings.last_success_at),
                             ('backup.destination_too_long', None))
            self.assertEqual(after['auto_backup_copies'], [])
        else:
            # A system without the classic limit must use this valid destination beyond 259 units.
            self.assertEqual((result.status, result.error_code), ('completed', None))
            self.assertEqual(len(set(folder.iterdir()) - set(foreign)), 1)

    def test_collision_suffix_beyond_the_limit_keeps_existing_and_leaves_no_temporary(self):
        name = 'backup_deep_collision_20261127_120000.pecunia'
        entry, connection = self.profile('Deep collision')
        folder = folder_of_length(self.root / 'collision', 259 - 1 - len(name))
        existing = folder / name
        existing.write_bytes(b'existing archive')
        backup.save_backup_settings(connection, auto_enabled=True, frequency='daily', copies=1, folder=str(folder))
        with mock.patch.object(backup, '_suggested_name', return_value=name):
            result = self.run_auto(entry, connection)
        self.assertEqual(existing.read_bytes(), b'existing archive')
        if self.classic:
            # "_2" makes the next name two units too long: refused, and the temporary was removed.
            self.assertEqual((result.status, result.error_code), ('failed', 'backup.destination_too_long'))
            self.assertEqual(list(folder.iterdir()), [existing])
        else:
            self.assertEqual((result.status, result.error_code), ('completed', None))
            self.assertEqual(sorted(path.name for path in folder.iterdir()), sorted([name, name[:-8] + '_2.pecunia']))

    def test_configuration_refuses_only_an_enabled_destination_whose_file_cannot_exist(self):
        name = 'Deep settings'
        entry, connection = self.profile(name)
        length = 259 - 1 - self.final_length(name)
        fits = folder_of_length(self.root / 'cfg-fits', length, create=False)
        beyond = folder_of_length(self.root / 'cfg-beyond', length + 1, create=False)
        # One astral character is two UTF-16 units: same character count as `fits`, one unit more.
        astral = folder_of_length(self.root / 'cfg-astral', length, create=False)
        astral = astral.with_name(astral.name[:-1] + '\U0001d11e')
        self.assertEqual((len(str(astral)), len(str(astral).encode('utf-16-le')) // 2), (length, length + 1))
        def save(folder, enabled=True):
            return backup.save_profile_backup_settings(self.lock, entry.id, connection, auto_enabled=enabled,
                                                       frequency='weekly', copies=2, folder=None if folder is None else str(folder))
        save(None)
        self.assertEqual(save(fits).folder, str(fits))  # lexical: the folder does not even exist
        for refused in (beyond, astral):
            with self.subTest(folder=refused.name[-3:]):
                before = rows(connection)
                if self.classic:
                    with self.assertRaises(storage.StorageError) as caught:
                        save(refused)
                    self.assertEqual(caught.exception.code, 'backup.destination_too_long')
                    self.assertEqual(rows(connection), before)
                else:
                    self.assertEqual(save(refused).folder, str(refused))
                    save(fits)
        self.assertEqual(save(beyond, enabled=False).folder, str(beyond))  # disabled: never refused
        for base in ('cfg-fits', 'cfg-beyond', 'cfg-astral'):
            self.assertFalse((self.root / base).exists())  # neither destination was accessed or created

    def test_utf16_units_of_the_check_match_the_system(self):
        folder = Path(os.path.realpath(self.root)) / 'astral-\U0001d11e'
        folder.mkdir()
        units = len(str(folder).encode('utf-16-le')) // 2
        for total, fits in ((259, True), (260, not self.classic)):
            with self.subTest(units=total):
                path = folder / ('u' * (total - units - 1))
                self.assertEqual(len(str(path).encode('utf-16-le')) // 2, total)
                if fits:
                    backup._require_auto_path_fits(path)
                    path.open('xb').close()
                    path.unlink()
                else:
                    with self.assertRaises(storage.StorageError) as caught:
                        backup._require_auto_path_fits(path)
                    self.assertEqual(caught.exception.code, 'backup.destination_too_long')
                    with self.assertRaises(FileNotFoundError):
                        path.open('xb').close()


def worker():
    if sys.argv[1]=='race':
        print('ready',flush=True);sys.stdin.readline()
        try:os.rename(sys.argv[2],sys.argv[3])
        except FileExistsError:sys.exit(17)
        sys.exit(0)
    root,identifier,stage=Path(sys.argv[2]),sys.argv[3],sys.argv[4]
    password='SyntheticPassword73' if sys.argv[5]=='1' else None
    def stop():
        print('checkpoint '+stage,flush=True)
        os._exit(73)
    with profiles.acquire_instance_lock(root) as lock:
        connection=profiles.open_profile(lock,identifier,password)
        if stage=='copy':
            native_open=Path.open
            class InterruptedWriter:
                def __init__(self,file):self.file=file
                def __getattr__(self,name):return getattr(self.file,name)
                def __enter__(self):return self
                def __exit__(self,*args):self.file.close()
                def write(self,data):
                    self.file.write(data[:max(1,len(data)//2)])
                    self.file.flush()
                    os.fsync(self.file.fileno())
                    stop()
            def interrupted(path,*args,**kwargs):
                file=native_open(path,*args,**kwargs)
                return InterruptedWriter(file) if '.tmp-' in path.name else file
            Path.open=interrupted
        if stage=='published':
            rename=os.rename
            def published(source,target):rename(source,target);stop()
            backup.os.rename=published
        class Connection:
            def __getattr__(self,name):return getattr(connection,name)
            def execute(self,sql,*args):
                result=connection.execute(sql,*args)
                if stage=='transaction' and sql.startswith('UPDATE backup_settings'):
                    journal=root/'profiles'/(identifier+'.db-journal')
                    assert journal.stat().st_size>0
                    stop()
                if stage=='committed' and sql=='COMMIT':stop()
                return result
        backup.run_auto_backup(lock,identifier,Connection())
    raise AssertionError('checkpoint not reached')


if __name__ == '__main__':
    if len(sys.argv)>1 and sys.argv[1] in ('race','crash'):
        worker()
    else:
        unittest.main()
