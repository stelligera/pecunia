"""Conservative rotation of automatic backups; all profiles, archives and destinations are synthetic."""
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import hashlib
import os
import subprocess
import sys
import tempfile
import traceback
import unittest
from unittest import mock

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sqlcipher3
from pecunia import backup, profiles, storage, ledger, plans
from tests.test_backup_settings import rows


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = profiles.acquire_instance_lock(self.root/'private')
        self.addCleanup(self.lock.release)
        self.entry = profiles.create_profile(self.lock,'Retention synthetic',None,'CHF')
        self.connection = profiles.open_profile(self.lock,self.entry.id,None)
        self.addCleanup(self.connection.close)
        self.folder = self.lock.data_dir/'backups'/self.entry.id
        self.folder.mkdir(parents=True)
        self.instant = datetime(2026,11,27,12,tzinfo=UTC)

    def configure(self, copies=3):
        return backup.save_backup_settings(self.connection,auto_enabled=True,frequency='daily',copies=copies,folder=None)

    def seed(self, count):
        with backup.create_profile_backup(self.lock,self.entry.id,self.connection) as archive:
            data=archive.path.read_bytes()
        result=[]
        for i in range(count):
            name=f'backup_seed_{i:03d}_20261101_000000.pecunia'
            path=self.folder/name;path.write_bytes(data)
            created=f'2026-11-01T00:{i//60:02d}:{i%60:02d}Z'
            self.connection.execute('INSERT INTO auto_backup_copies VALUES (?,?,?,?,?)',
                (str(self.folder),name,len(data),hashlib.sha256(data).hexdigest(),created))
            result.append(path)
        return result

    def run_auto(self, connection=None):
        with mock.patch.object(backup,'_auto_now',return_value=self.instant):
            return backup.run_auto_backup(self.lock,self.entry.id,connection or self.connection)

    def test_completed_backup_rotates_oldest_and_protects_new(self):
        self.configure(copies=1);old=self.seed(2)
        before=rows(self.connection)
        result=self.run_auto()
        self.assertEqual(result.status,'completed')
        self.assertTrue(all(not path.exists() for path in old))
        recorded=self.connection.execute('SELECT file_name FROM auto_backup_copies').fetchall()
        self.assertEqual(len(recorded),1)
        self.assertTrue((self.folder/recorded[0][0]).is_file())
        after=rows(self.connection)
        for table,values in before.items():
            if table not in ('backup_settings','auto_backup_copies'):self.assertEqual(after[table],values)

    def test_incomplete_valid_set_preserves_all_archives(self):
        self.configure(copies=3);old=self.seed(4)
        old[-1].write_bytes(b'changed');old[-2].unlink();old[-3].write_bytes(b'also changed')
        before={p:p.read_bytes() for p in old if p.exists()}
        result=self.run_auto()
        self.assertEqual(result.status,'completed')
        self.assertTrue(all(p.exists() for p in before))
        self.assertEqual({p:p.read_bytes() for p in before},before)
        self.assertIn('backup.retention_incomplete',result.warnings)

    def registered(self):
        return self.connection.execute('SELECT * FROM auto_backup_copies ORDER BY created_at,file_name').fetchall()

    def assert_completed(self, result, warning=None):
        self.assertEqual((result.status,result.error_code),('completed',None))
        settings=backup.read_backup_settings(self.connection)
        self.assertEqual((settings.last_attempt_at,settings.last_success_at,settings.last_error_code),
                         ('2026-11-27T12:00:00Z','2026-11-27T12:00:00Z',None))
        if warning:self.assertIn(warning,result.warnings)
        self.assertNotIn('PRIVATE',repr(result))

    def test_no_op_manual_or_settings_changes_never_rotate(self):
        self.configure(copies=1);old=self.seed(3)
        with mock.patch.object(backup,'_rotate_auto_backups',side_effect=AssertionError('unexpected retention')):
            self.configure(copies=2)
            with backup.create_profile_backup(self.lock,self.entry.id,self.connection):pass
            backup.save_backup_settings(self.connection,auto_enabled=False,frequency='daily',copies=1,folder=None)
            self.assertEqual(self.run_auto().status,'disabled')
            self.configure(copies=1)
            self.connection.execute("UPDATE backup_settings SET last_success_at='2026-11-27T11:59:59Z'")
            self.assertEqual(self.run_auto().status,'not_due')
            backup.save_backup_settings(self.connection,auto_enabled=True,frequency='daily',copies=1,folder=str(self.root/'unused'))
        self.assertTrue(all(p.is_file() for p in old))

    def test_unconfirmed_and_failed_publications_never_rotate(self):
        self.configure(copies=1);old=self.seed(2)
        native=self.connection
        for status in ('failed','failed_unrecorded','published_unrecorded','unconfirmed'):
            with self.subTest(status=status):
                with mock.patch.object(backup,'_auto_record',return_value=backup.AutoBackupResult(status,'storage.io')), \
                     mock.patch.object(backup,'_rotate_auto_backups',side_effect=AssertionError('unconfirmed trigger')):
                    self.assertEqual(self.run_auto(native).status,status)
        self.assertTrue(all(p.is_file() for p in old))
        self.assertEqual(len(self.registered()),2)

    def test_at_limit_does_not_hash_or_revoke_even_missing_rows(self):
        self.configure(copies=4);old=self.seed(2);old[0].unlink()
        with mock.patch.object(backup,'_retention_verify',side_effect=AssertionError('extra archive hashing')):
            self.assert_completed(self.run_auto())
            self.connection.execute('UPDATE backup_settings SET last_success_at=NULL')
            self.assert_completed(self.run_auto())
        self.assertEqual(len(self.registered()),4)

    def test_default_and_maximum_limits_multiple_excess(self):
        for limit in (3,30):
            with self.subTest(limit=limit):
                self.connection.execute('DELETE FROM auto_backup_copies')
                self.configure(copies=limit);old=self.seed(limit+2)
                self.connection.execute('UPDATE backup_settings SET last_success_at=NULL')
                self.assert_completed(self.run_auto())
                self.assertEqual(len(self.registered()),limit)
                self.assertEqual([p.exists() for p in old],[False]*3+[True]*(limit-1))

    def test_equal_timestamp_name_order_and_mtime_not_chronology(self):
        self.configure(copies=3);old=self.seed(5)
        self.connection.execute("UPDATE auto_backup_copies SET created_at='2026-11-01T00:00:00Z'")
        for i,path in enumerate(old):os.utime(path,(2000000000-i,2000000000-i))
        unlinked=[];native=Path.unlink
        def record(path,*args,**kwargs):
            if path in old:unlinked.append(path)
            return native(path,*args,**kwargs)
        with mock.patch.object(Path,'unlink',record):self.assert_completed(self.run_auto())
        self.assertEqual(unlinked,old[:3])
        self.assertTrue(all(p.exists() for p in old[3:]))

    def test_new_archive_protected_despite_backwards_clock(self):
        self.configure(copies=1);old=self.seed(2)
        self.connection.execute("UPDATE auto_backup_copies SET created_at='2027-01-01T00:00:00Z'")
        self.assert_completed(self.run_auto())
        self.assertTrue(all(not p.exists() for p in old))
        self.assertEqual(len(self.registered()),1)
        self.assertNotIn(self.registered()[0][1],[p.name for p in old])

    def test_recent_invalid_rows_not_counted_and_files_only_revoked(self):
        self.configure(copies=3);old=self.seed(6)
        # One same-size SHA change, one size change, one missing. Three older valid copies remain.
        changed=bytearray(old[5].read_bytes());changed[-1]^=1;old[5].write_bytes(changed)
        old[4].write_bytes(b'PRIVATE changed size');old[3].unlink()
        before={p:p.read_bytes() for p in (old[4],old[5])}
        self.assert_completed(self.run_auto(),'backup.retention_revoked')
        self.assertFalse(old[0].exists());self.assertTrue(all(p.exists() for p in old[1:3]))
        self.assertEqual({p:p.read_bytes() for p in before},before)
        self.assertEqual(len(self.registered()),3)

    def test_new_copy_anomalies_never_revoke_or_delete(self):
        self.configure(copies=1);old=self.seed(2)
        rotate=backup._rotate_auto_backups
        for mode in ('missing','changed','denied'):
            with self.subTest(mode=mode):
                self.connection.execute('UPDATE backup_settings SET last_success_at=NULL')
                def corrupt(*args):
                    path=args[5][0]
                    if mode=='missing':path.unlink()
                    elif mode=='changed':path.write_bytes(b'PRIVATE changed new')
                    if mode=='denied':
                        observe=backup._retention_observe
                        def denied(candidate):
                            if candidate==path:raise PermissionError('PRIVATE denied')
                            return observe(candidate)
                        with mock.patch.object(backup,'_retention_observe',denied):return rotate(*args)
                    return rotate(*args)
                count=len(self.registered())
                with mock.patch.object(backup,'_rotate_auto_backups',corrupt):
                    self.assert_completed(self.run_auto(),'backup.retention_incomplete')
                self.assertEqual(len(self.registered()),count+1)
                self.assertTrue(all(p.exists() for p in old))

    def test_ambiguous_old_read_error_preserves_row_and_stops(self):
        self.configure(copies=3);old=self.seed(4)
        native=Path.open
        def denied(path,*args,**kwargs):
            if path==old[-1]:raise PermissionError('PRIVATE path credential')
            return native(path,*args,**kwargs)
        with mock.patch.object(Path,'open',denied):
            self.assert_completed(self.run_auto(),'backup.retention_incomplete')
        self.assertEqual(len(self.registered()),5)
        self.assertTrue(all(p.exists() for p in old))

    def test_ambiguous_stat_error_is_not_missing(self):
        self.configure(copies=1);old=self.seed(2);native=Path.lstat
        def denied(path,*args,**kwargs):
            if path==old[0]:raise PermissionError('PRIVATE stat')
            return native(path,*args,**kwargs)
        with mock.patch.object(Path,'lstat',denied):
            self.assert_completed(self.run_auto(),'backup.retention_incomplete')
        self.assertEqual(len(self.registered()),3)
        self.assertTrue(all(p.exists() for p in old))

    def test_keeper_change_between_actions_stops_before_next_unlink(self):
        self.configure(copies=3);old=self.seed(5)
        native=Path.unlink;seen=[]
        def changed(path,*args,**kwargs):
            result=native(path,*args,**kwargs)
            if path in old:
                seen.append(path)
                old[-1].write_bytes(b'changed keeper')
            return result
        with mock.patch.object(Path,'unlink',changed):
            self.assert_completed(self.run_auto(),'backup.retention_incomplete')
        self.assertEqual(seen,[old[0]])
        self.assertTrue(all(p.exists() for p in old[1:]))

    def test_unregistered_other_folder_profile_and_manual_files_untouched(self):
        self.configure(copies=1);self.seed(2)
        sentinels=[self.folder/'manual.pecunia',self.folder/'backup_orphan_20261101_000000.pecunia',
                   self.folder/'temporary.tmp',self.root/'other-profile.pecunia']
        for p in sentinels:p.write_bytes(b'PRIVATE foreign sentinel')
        self.connection.execute('INSERT INTO auto_backup_copies VALUES (?,?,?,?,?)',
                                (str(self.root/'old-folder'),'backup_untrusted.pecunia',1,'a'*64,'2026-11-01T00:00:00Z'))
        with mock.patch.object(Path,'iterdir',side_effect=AssertionError('directory sweep')):
            self.assert_completed(self.run_auto())
        self.assertTrue(all(p.read_bytes()==b'PRIVATE foreign sentinel' for p in sentinels))
        self.assertEqual(len(self.registered()),2)

    def test_invalid_register_names_have_no_derived_file_access(self):
        self.configure(copies=1);old=self.seed(1)
        observe=backup._retention_observe
        for bad in ('../escape.pecunia','CON.pecunia','x:ads.pecunia',
                    'backup_name_20260230_120000.pecunia','backup_name_20261127_120000_01.pecunia'):
            with self.subTest(name=bad):
                # Schema forbids separators; direct helper validation is exercised with a read-only row proxy.
                class Invalid:
                    def __getattr__(proxy,name):return getattr(self.connection,name)
                    def execute(proxy,sql,*args):
                        cursor=self.connection.execute(sql,*args)
                        if sql.startswith('SELECT file_name,size,sha256,created_at FROM auto_backup_copies WHERE folder=? ORDER'):
                            class Result:
                                def fetchall(result):return [(bad,1,'a'*64,'2026-11-01T00:00:00Z')]+cursor.fetchall()
                            return Result()
                        return cursor
                self.connection.execute('UPDATE backup_settings SET last_success_at=NULL')
                with mock.patch.object(backup,'_retention_observe',wraps=observe) as observed:
                    self.assert_completed(self.run_auto(Invalid()),'backup.retention_incomplete')
                self.assertFalse(observed.called)
        self.assertTrue(old[0].exists())

    def test_native_hardlink_and_directory_preserved_row_revoked(self):
        self.configure(copies=1);old=self.seed(3)
        linked=self.root/'hardlink';os.link(old[0],linked)
        old[1].unlink();old[1].mkdir()
        changed=old[2].read_bytes()
        self.assert_completed(self.run_auto(),'backup.retention_revoked')
        self.assertTrue(old[0].is_file());self.assertTrue(linked.is_file())
        self.assertEqual(old[0].read_bytes(),changed)
        self.assertEqual(linked.read_bytes(),changed)
        self.assertTrue(old[1].is_dir());self.assertFalse(old[2].exists())
        self.assertEqual(len(self.registered()),1)

    def test_native_junction_is_not_followed_and_target_preserved(self):
        self.configure(copies=1);old=self.seed(1);old[0].unlink()
        target=self.root/'junction-target';target.mkdir();(target/'sentinel').write_bytes(b'PRIVATE target')
        result=subprocess.run(['cmd','/c','mklink','/J',str(old[0]),str(target)],capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assert_completed(self.run_auto(),'backup.retention_revoked')
        self.assertTrue(old[0].is_dir());self.assertEqual((target/'sentinel').read_bytes(),b'PRIVATE target')
        self.assertEqual(len(self.registered()),1)

    def test_directory_or_handle_change_is_uncertain_not_missing(self):
        self.configure(copies=1);old=self.seed(2)
        verify=backup._retention_verify
        def changed(path,row):
            if path==old[0]:
                directory=self.folder.rename(self.root/'moved-destination')
                self.folder.mkdir()
            return verify(path,row)
        with mock.patch.object(backup,'_retention_verify',changed):
            self.assert_completed(self.run_auto(),'backup.retention_incomplete')
        self.assertEqual(len(self.registered()),3)
        self.assertTrue(all((self.root/'moved-destination'/p.name).exists() for p in old))

    def test_candidate_change_after_hash_preserved_without_revocation(self):
        self.configure(copies=1);old=self.seed(2)
        verify=backup._retention_verify
        def changed(path,row):
            result=verify(path,row)
            if path==old[0]:path.write_bytes(b'PRIVATE replacement')
            return result
        with mock.patch.object(backup,'_retention_verify',changed):
            self.assert_completed(self.run_auto(),'backup.retention_incomplete')
        self.assertEqual(len(self.registered()),3)
        self.assertEqual(old[0].read_bytes(),b'PRIVATE replacement');self.assertTrue(old[1].exists())

    def test_settings_and_row_authority_rechecked_inside_transaction(self):
        self.configure(copies=1);old=self.seed(2)
        native=self.connection
        for mode in ('limit','enabled','folder','row'):
            with self.subTest(mode=mode):
                self.configure(copies=1)
                native.execute('UPDATE backup_settings SET last_success_at=NULL')
                class Changed:
                    count=0
                    def __getattr__(proxy,name):return getattr(native,name)
                    def execute(proxy,sql,*args):
                        result=native.execute(sql,*args)
                        if sql=='BEGIN IMMEDIATE':
                            proxy.count+=1
                            if proxy.count==2:
                                if mode=='limit':native.execute('UPDATE backup_settings SET copies=30')
                                elif mode=='enabled':native.execute('UPDATE backup_settings SET auto_enabled=0')
                                elif mode=='folder':native.execute("UPDATE backup_settings SET folder='PRIVATE changed'")
                                else:native.execute("UPDATE auto_backup_copies SET sha256=? WHERE file_name=?",('f'*64,old[0].name))
                        return result
                self.assert_completed(self.run_auto(Changed()),'backup.retention_incomplete')
                self.assertTrue(all(p.exists() for p in old))

    def test_lost_lock_at_retention_boundary_stops(self):
        self.configure(copies=1);old=self.seed(2)
        rotate=backup._rotate_auto_backups
        def released(*args):self.lock.release();return rotate(*args)
        with mock.patch.object(backup,'_rotate_auto_backups',released):
            self.assert_completed(self.run_auto(),'backup.retention_incomplete')
        self.assertTrue(all(p.exists() for p in old))

    def test_lock_lost_after_candidate_hash_prevents_unlink(self):
        self.configure(copies=1);old=self.seed(2);verify=backup._retention_verify
        def released(path,row):
            result=verify(path,row)
            if path==old[0]:self.lock.release()
            return result
        with mock.patch.object(backup,'_retention_verify',released):
            self.assert_completed(self.run_auto(),'backup.retention_incomplete')
        self.assertTrue(all(p.exists() for p in old));self.assertEqual(len(self.registered()),3)

    def test_cleanup_warning_preserved_while_rotation_succeeds(self):
        self.configure(copies=1);old=self.seed(2)
        create=backup.create_profile_backup
        @contextmanager
        def cleanup(*args):
            with create(*args) as archive:yield archive
            raise storage.StorageError('storage.io','PRIVATE cleanup')
        with mock.patch.object(backup,'create_profile_backup',cleanup):result=self.run_auto()
        self.assert_completed(result);self.assertIn('backup.cleanup',result.warnings)
        self.assertTrue(all(not p.exists() for p in old))

    def test_cleanup_warning_with_lost_authority_preserves_all_copies(self):
        self.configure(copies=1);old=self.seed(2);create=backup.create_profile_backup
        @contextmanager
        def lost(*args):
            with create(*args) as archive:yield archive
            self.lock.release()
            raise storage.StorageError('storage.io','PRIVATE cleanup after lock lost')
        with mock.patch.object(backup,'create_profile_backup',lost):result=self.run_auto()
        self.assert_completed(result,'backup.retention_incomplete');self.assertIn('backup.cleanup',result.warnings)
        self.assertTrue(all(p.exists() for p in old));self.assertEqual(len(self.registered()),3)

    def test_unlink_errors_stop_without_delete_retry_or_compensation(self):
        self.configure(copies=1);old=self.seed(2)
        native=Path.unlink
        for after in (False,True):
            with self.subTest(after=after):
                self.connection.execute('UPDATE backup_settings SET last_success_at=NULL')
                seen=[]
                def fail(path,*args,**kwargs):
                    if path==old[0]:
                        seen.append(path)
                        if after:native(path,*args,**kwargs)
                        raise PermissionError('PRIVATE unlink')
                    return native(path,*args,**kwargs)
                with mock.patch.object(Path,'unlink',fail):
                    self.assert_completed(self.run_auto(),'backup.retention_incomplete')
                self.assertEqual(seen,[old[0]])
                self.assertTrue(old[1].exists())
                self.assertTrue(any(r[1]==old[0].name for r in self.registered()))

    def test_delete_and_commit_faults_preserve_outcomes_and_stop(self):
        for mode in ('delete','commit-before','commit-after','commit-closed','rollback','close'):
            with self.subTest(mode=mode):
                # A separate native profile avoids cross-case outcome or journal contamination.
                entry=profiles.create_profile(self.lock,'Fault '+mode,None,'EUR')
                native=profiles.open_profile(self.lock,entry.id,None)
                self.addCleanup(native.close)
                backup.save_backup_settings(native,auto_enabled=True,frequency='daily',copies=1,folder=None)
                folder=self.lock.data_dir/'backups'/entry.id;folder.mkdir()
                with backup.create_profile_backup(self.lock,entry.id,native) as a:data=a.path.read_bytes()
                old=[]
                for i in range(2):
                    path=folder/f'backup_fault_{i}_20261101_000000.pecunia';path.write_bytes(data);old.append(path)
                    native.execute('INSERT INTO auto_backup_copies VALUES (?,?,?,?,?)',
                                   (str(folder),path.name,len(data),hashlib.sha256(data).hexdigest(),'2026-11-01T00:00:00Z'))
                class Fault:
                    deleted=False
                    closed=False
                    def __getattr__(proxy,name):return getattr(native,name)
                    def execute(proxy,sql,*args):
                        if sql.startswith('DELETE FROM auto_backup_copies'):
                            proxy.deleted=True
                            if mode in ('delete','rollback','close'):raise sqlcipher3.OperationalError('PRIVATE DELETE')
                        if sql=='COMMIT' and proxy.deleted:
                            if mode in ('commit-after','commit-closed'):native.execute(sql,*args)
                            if mode=='commit-closed':native.close()
                            raise sqlcipher3.OperationalError('PRIVATE COMMIT')
                        if sql=='ROLLBACK' and mode in ('rollback','close'):raise sqlcipher3.OperationalError('PRIVATE ROLLBACK')
                        return native.execute(sql,*args)
                    def close(proxy):
                        proxy.closed=True;native.close()
                        if mode=='close':raise sqlcipher3.OperationalError('PRIVATE CLOSE')
                fault=Fault()
                with mock.patch.object(backup,'_auto_now',return_value=self.instant):
                    result=backup.run_auto_backup(self.lock,entry.id,fault)
                self.assertEqual((result.status,result.error_code),('completed',None));self.assertNotIn('PRIVATE',repr(result))
                self.assertIn('backup.retention_unconfirmed' if mode.startswith('commit') else 'backup.retention_incomplete',result.warnings)
                self.assertFalse(old[0].exists());self.assertTrue(old[1].exists())
                if mode in ('rollback','close'):
                    self.assertTrue(fault.closed)
                    self.assertIn('ROLLBACK failed; the connection was closed.' if mode=='rollback' else
                                  'ROLLBACK failed; closing the connection also failed.',result.warnings)
                with closing(profiles.open_profile(self.lock,entry.id,None)) as observed:
                    self.assertEqual(observed.execute('SELECT COUNT(*) FROM auto_backup_copies').fetchone()[0],
                                     2 if mode in ('commit-after','commit-closed') else 3)
                    settings=backup.read_backup_settings(observed)
                    self.assertEqual((settings.last_attempt_at,settings.last_success_at,settings.last_error_code),
                                     ('2026-11-27T12:00:00Z','2026-11-27T12:00:00Z',None))

    def test_real_order_unlink_delete_commit_and_exact_row(self):
        self.configure(copies=1);old=self.seed(2);events=[]
        native=self.connection;unlink=Path.unlink
        class Ordered:
            def __getattr__(proxy,name):return getattr(native,name)
            def execute(proxy,sql,*args):
                if sql.startswith('DELETE FROM auto_backup_copies'):
                    self.assertEqual(len(args[0]),5);events.append('delete')
                elif sql=='COMMIT' and events:events.append('commit')
                return native.execute(sql,*args)
        def removed(path,*args,**kwargs):
            if path in old:
                self.assertTrue(native.in_transaction);events.append('unlink')
                self.assertTrue(any(r[1]==path.name for r in self.registered()))
            return unlink(path,*args,**kwargs)
        with mock.patch.object(Path,'unlink',removed):self.assert_completed(self.run_auto(Ordered()))
        self.assertEqual(events,['unlink','delete','commit']*2)

    def test_large_archive_streaming_hash_and_handle_rechecks(self):
        data=b'Synthetic block'*(230000);path=self.root/'large';path.write_bytes(data)
        row=(path.name,len(data),hashlib.sha256(data).hexdigest(),'2026-11-01T00:00:00Z')
        native=Path.open;requests=[]
        class Reader:
            def __init__(self,file):self.file=file
            def __enter__(self):return self
            def __exit__(self,*args):self.file.close()
            def fileno(self):return self.file.fileno()
            def read(self,size):requests.append(size);return self.file.read(size)
        with mock.patch.object(Path,'open',lambda p,*a,**kw:Reader(native(p,*a,**kw))):
            self.assertTrue(backup._retention_verify(path,row)[0])
        self.assertGreater(len(requests),3);self.assertTrue(all(0<size<=1024*1024 for size in requests))
        changed=bytearray(data);changed[-1]^=1;path.write_bytes(changed)
        self.assertFalse(backup._retention_verify(path,row)[0])
        fstat=os.fstat;active=[]
        def opened(candidate,*args,**kwargs):
            file=native(candidate,*args,**kwargs);active.append(file);return file
        def changed_handle(descriptor):
            info=fstat(descriptor)
            if active[-1].tell()==0:
                values={key:getattr(info,key) for key in ('st_dev','st_ino','st_size','st_mtime_ns','st_mode','st_nlink')}
                return SimpleNamespace(**(values|{'st_ino':info.st_ino+1,'st_file_attributes':getattr(info,'st_file_attributes',0)}))
            return info
        with mock.patch.object(Path,'open',opened),mock.patch.object(os,'fstat',changed_handle):
            with self.assertRaises(storage.StorageError):backup._retention_verify(path,row)

    def test_plain_and_encrypted_retained_archive_financial_roundtrip(self):
        for password in (None,'SyntheticPassword74'):
            with self.subTest(protected=password is not None):
                entry=profiles.create_profile(self.lock,'Round trip '+str(password is not None),password,'USD')
                with closing(profiles.open_profile(self.lock,entry.id,password)) as connection:
                    first,second='1'*32,'2'*32
                    def seed(database):
                        database.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'cash',0)",(first,'First','first'))
                        database.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?,?,?,'checking',1)",(second,'Second','second'))
                    storage.write(connection,storage.read_revision(connection),seed)
                    ledger.save_movement(connection,storage.read_revision(connection),product_id=first,kind='expense',amount_minor=3000,
                                         date='2026-11-26',description='Synthetic expense')
                    ledger.save_transfer(connection,storage.read_revision(connection),from_product_id=first,to_product_id=second,
                                         amount_minor=500,date='2026-11-26',description='Synthetic transfer')
                    plans.save_plan(connection,storage.read_revision(connection),product_id=first,kind='income',amount_minor=2000,
                                    date='2026-12-01',description='Synthetic plan')
                    backup.save_backup_settings(connection,auto_enabled=True,frequency='daily',copies=1,folder=None)
                    before=rows(connection)
                    for day in range(2):
                        with mock.patch.object(backup,'_auto_now',return_value=self.instant+timedelta(days=day)):
                            self.assertEqual(backup.run_auto_backup(self.lock,entry.id,connection).status,'completed')
                    registered=connection.execute('SELECT folder,file_name FROM auto_backup_copies').fetchall()
                    self.assertEqual(len(registered),1);path=Path(registered[0][0])/registered[0][1]
                    self.assertEqual(backup.inspect_backup(self.lock,path).protected,password is not None)
                    restored=backup.restore_profile(self.lock,path,name='Recovered '+str(password is not None),password=password)
                    with closing(profiles.open_profile(self.lock,restored.id,password)) as opened:
                        after=rows(opened);live=rows(connection)
                        for table,contents in before.items():
                            if table not in ('backup_settings','auto_backup_copies'):
                                self.assertEqual(after[table],contents,table);self.assertEqual(live[table],contents,table)
                        self.assertEqual(opened.execute('PRAGMA integrity_check').fetchone(),('ok',))
                        self.assertEqual(opened.execute('PRAGMA foreign_key_check').fetchall(),[])
                        self.assertEqual(opened.execute('PRAGMA cipher_integrity_check').fetchall(),[])

    def test_lock_profile_connection_and_directory_rechecked_at_unlink_boundary(self):
        self.configure(copies=1);old=self.seed(2)
        native=self.connection;guard=backup._auto_guard;rotate=backup._rotate_auto_backups
        for mode in ('profile','connection','directory'):
            self.connection.execute('UPDATE backup_settings SET last_success_at=NULL')
            active=False
            def started(*args):
                nonlocal active
                active=True
                return rotate(*args)
            def denied(*args,**kwargs):
                if active and native.in_transaction:
                    # The actual guard still runs. Its specific underlying primitive then refuses the boundary.
                    target={'profile':'_signature','connection':'_connection','directory':'_auto_directory'}[mode]
                    with mock.patch.object(backup,target,side_effect=storage.StorageError('data.conflict','PRIVATE identity')):
                        return guard(*args,**kwargs)
                return guard(*args,**kwargs)
            with self.subTest(mode=mode),mock.patch.object(backup,'_auto_guard',denied), \
                    mock.patch.object(backup,'_rotate_auto_backups',started):
                # The second native transaction is retention. Publication has already committed.
                result=self.run_auto()
            self.assertEqual(result.status,'completed');self.assertIn('backup.retention_incomplete',result.warnings)
            self.assertTrue(all(p.exists() for p in old))

    def test_invalid_register_values_stop_without_access(self):
        self.configure(copies=1);self.seed(1)
        native=self.connection
        for index,value in ((1,0),(1,'1'),(2,'A'*64),(2,None),(3,'2026-02-30T00:00:00Z'),(3,None)):
            self.connection.execute('UPDATE backup_settings SET last_success_at=NULL')
            class Invalid:
                def __getattr__(proxy,name):return getattr(native,name)
                def execute(proxy,sql,*args):
                    cursor=native.execute(sql,*args)
                    if sql.startswith('SELECT file_name,size,sha256,created_at FROM auto_backup_copies WHERE folder=? ORDER'):
                        result=cursor.fetchall();row=list(result[0]);row[index]=value;result[0]=tuple(row)
                        class Result:
                            def fetchall(proxy):return result
                        return Result()
                    return cursor
            with self.subTest(index=index,value=value),mock.patch.object(backup,'_retention_verify',side_effect=AssertionError('invalid path access')):
                self.assert_completed(self.run_auto(Invalid()),'backup.retention_incomplete')

    def test_reparse_flags_and_replaced_handle_never_read_or_unlink(self):
        path=self.root/'flagged';path.write_bytes(b'abc')
        row=(path.name,3,hashlib.sha256(b'abc').hexdigest(),'2026-11-01T00:00:00Z')
        signature=backup._retention_observe(path)
        for flag in (0x400,0x1000,0x40000,0x400000):
            with self.subTest(flag=flag),mock.patch.object(backup,'_retention_observe',return_value=signature[:-1]+(flag,)), \
                    mock.patch.object(Path,'open',side_effect=AssertionError('followed reparse/recall file')):
                self.assertFalse(backup._retention_verify(path,row)[0])

    def test_path_and_handle_stability_after_last_block(self):
        path=self.root/'verify';path.write_bytes(b'abc')
        row=(path.name,3,hashlib.sha256(b'abc').hexdigest(),'2026-11-01T00:00:00Z')
        signature=backup._retention_observe(path);observe=backup._retention_observe
        for boundary in ('handle-after','path-after','read'):
            native_open=Path.open;fstat=os.fstat;active=[]
            def opened(candidate,*args,**kwargs):
                file=native_open(candidate,*args,**kwargs);active.append(file);return file
            def stat_changed(descriptor):
                info=fstat(descriptor)
                if boundary=='handle-after' and active[-1].tell()>0:
                    values={key:getattr(info,key) for key in ('st_dev','st_ino','st_size','st_mtime_ns','st_mode','st_nlink')}
                    return SimpleNamespace(**(values|{'st_ino':info.st_ino+1,'st_file_attributes':getattr(info,'st_file_attributes',0)}))
                return info
            class Reader:
                def __init__(self,file):self.file=file
                def __enter__(self):return self
                def __exit__(self,*args):self.file.close()
                def fileno(self):return self.file.fileno()
                def read(self,size):raise OSError('PRIVATE read failure')
            with self.subTest(boundary=boundary),mock.patch.object(Path,'open',opened),mock.patch.object(os,'fstat',stat_changed):
                if boundary=='path-after':
                    with mock.patch.object(backup,'_retention_observe',side_effect=[signature,None]):
                        with self.assertRaises(storage.StorageError):backup._retention_verify(path,row)
                elif boundary=='read':
                    with mock.patch.object(Path,'open',lambda p,*a,**kw:Reader(native_open(p,*a,**kw))):
                        with self.assertRaises(OSError):backup._retention_verify(path,row)
                else:
                    with self.assertRaises(storage.StorageError):backup._retention_verify(path,row)

    def test_changed_keeper_register_stops_before_any_unlink(self):
        self.configure(copies=3);old=self.seed(4)
        verify=backup._retention_verify
        def changed(path,row):
            result=verify(path,row)
            if path==old[-2]:
                self.connection.execute('UPDATE auto_backup_copies SET sha256=? WHERE file_name=?',('f'*64,old[-1].name))
            return result
        with mock.patch.object(backup,'_retention_verify',changed):
            self.assert_completed(self.run_auto(),'backup.retention_incomplete')
        self.assertTrue(all(p.exists() for p in old))

    def test_exact_delete_rowcount_failure_stops(self):
        self.configure(copies=1);old=self.seed(2);native=self.connection
        class NoDelete:
            def __getattr__(proxy,name):return getattr(native,name)
            def execute(proxy,sql,*args):
                if sql.startswith('DELETE FROM auto_backup_copies'):
                    return native.execute('DELETE FROM auto_backup_copies WHERE 0')
                return native.execute(sql,*args)
        self.assert_completed(self.run_auto(NoDelete()),'backup.retention_incomplete')
        self.assertFalse(old[0].exists());self.assertTrue(old[1].exists())
        self.assertEqual(len(self.registered()),3)

    def test_real_process_crashes_and_native_reopen(self):
        cases=[(False,s) for s in ('pre-unlink','post-unlink','delete','committed','revoked')]
        cases += [(True,s) for s in ('delete','committed')]
        for protected,stage in cases:
            with self.subTest(protected=protected,stage=stage):
                root=self.root/(stage+str(protected));password='SyntheticPassword74' if protected else None
                with profiles.acquire_instance_lock(root) as lock:
                    entry=profiles.create_profile(lock,'Crash retention',password,'GBP')
                    with closing(profiles.open_profile(lock,entry.id,password)) as connection:
                        product='a'*32
                        storage.write(connection,storage.read_revision(connection),lambda db:db.execute(
                            "INSERT INTO products(id,name,name_key,type,position) VALUES (?,'Cash','cash','cash',0)",(product,)))
                        ledger.save_movement(connection,storage.read_revision(connection),product_id=product,kind='expense',
                                             amount_minor=12345,date='2026-11-20',description='Synthetic crash expense')
                        backup.save_backup_settings(connection,auto_enabled=True,frequency='daily',copies=2,folder=None)
                        folder=root/'backups'/entry.id;folder.mkdir(parents=True)
                        with backup.create_profile_backup(lock,entry.id,connection) as archive:data=archive.path.read_bytes()
                        old=[]
                        for i in range(3):
                            path=folder/f'backup_crash_{i}_20261101_000000.pecunia';path.write_bytes(data);old.append(path)
                            connection.execute('INSERT INTO auto_backup_copies VALUES (?,?,?,?,?)',
                                (str(folder),path.name,len(data),hashlib.sha256(data).hexdigest(),f'2026-11-01T00:00:0{i}Z'))
                        if stage=='revoked':old[0].write_bytes(b'PRIVATE altered file to preserve')
                        sentinel=folder/'unregistered.pecunia';sentinel.write_bytes(b'PRIVATE sentinel')
                        before=rows(connection);latest=hashlib.sha256(old[2].read_bytes()).hexdigest()
                child=subprocess.run([sys.executable,'-B',__file__,'crash',str(root),entry.id,stage,str(int(protected))],
                                     capture_output=True,text=True,timeout=40)
                self.assertEqual(child.returncode,74,child.stderr)
                self.assertIn('checkpoint '+stage,child.stdout)
                print(f'[retention crash] protected={protected}; {child.stdout.strip()}; exit=74')
                with profiles.acquire_instance_lock(root) as lock:
                    with closing(profiles.open_profile(lock,entry.id,password)) as connection:
                        for pragma,expected in (('integrity_check',[('ok',)]),('foreign_key_check',[]),('cipher_integrity_check',[])):
                            self.assertEqual(connection.execute('PRAGMA '+pragma).fetchall(),expected)
                        after=rows(connection)
                        for table,contents in before.items():
                            if table not in ('backup_settings','auto_backup_copies'):self.assertEqual(after[table],contents,table)
                        self.assertEqual(hashlib.sha256(old[2].read_bytes()).hexdigest(),latest)
                        self.assertEqual(sentinel.read_bytes(),b'PRIVATE sentinel');self.assertTrue(old[1].is_file())
                        self.assertEqual(old[0].exists(),stage in ('pre-unlink','revoked'))
                        if stage=='revoked':self.assertEqual(old[0].read_bytes(),b'PRIVATE altered file to preserve')
                        registered=connection.execute('SELECT file_name FROM auto_backup_copies').fetchall()
                        self.assertEqual((old[0].name,) in registered,stage not in ('committed','revoked'))
                        self.assertEqual(len(registered),3 if stage in ('committed','revoked') else 4)
                        new=[folder/r[0] for r in registered if r[0] not in [p.name for p in old]]
                        self.assertEqual(len(new),1);new_hash=hashlib.sha256(new[0].read_bytes()).hexdigest()
                        self.assertEqual(backup.inspect_backup(lock,new[0]).protected,protected)
                        settings=backup.read_backup_settings(connection)
                        self.assertIsNotNone(settings.last_success_at);self.assertEqual(settings.last_error_code,None)
                        due=datetime.fromisoformat(settings.last_success_at)+timedelta(days=1)
                        journal=root/'profiles'/(entry.id+'.db-journal')
                        if journal.exists():
                            journal_hash=hashlib.sha256(journal.read_bytes()).hexdigest()
                            with mock.patch.object(backup,'_auto_now',return_value=due):
                                with self.assertRaises(storage.StorageError) as caught:backup.run_auto_backup(lock,entry.id,connection)
                            self.assertEqual(caught.exception.code,'storage.journal_present')
                            self.assertEqual(hashlib.sha256(journal.read_bytes()).hexdigest(),journal_hash)
                            self.assertEqual(rows(connection),after)
                            print('[retention cold journal] preserved; next due refused with storage.journal_present')
                        else:
                            with mock.patch.object(backup,'_auto_now',return_value=due):
                                self.assertEqual(backup.run_auto_backup(lock,entry.id,connection).status,'completed')
                            self.assertNotIn((old[0].name,),connection.execute('SELECT file_name FROM auto_backup_copies').fetchall())
                        self.assertEqual(hashlib.sha256(new[0].read_bytes()).hexdigest(),new_hash)


def crash_worker():
    """Exit without finally/atexit only after a native filesystem/SQL checkpoint was reached."""
    root,identifier,stage=Path(sys.argv[2]),sys.argv[3],sys.argv[4]
    password='SyntheticPassword74' if sys.argv[5]=='1' else None
    with profiles.acquire_instance_lock(root) as lock:
        connection=profiles.open_profile(lock,identifier,password)
        def stop():
            journal=root/'profiles'/(identifier+'.db-journal')
            size=journal.stat().st_size if journal.exists() else 0
            if stage=='delete':assert size>0,'native DELETE journal required'
            print(f'checkpoint {stage}; journal_bytes={size}',flush=True)
            os._exit(74)
        unlink=Path.unlink
        def interrupted(path,*args,**kwargs):
            if path.name.startswith('backup_crash_') and stage=='pre-unlink':stop()
            result=unlink(path,*args,**kwargs)
            if path.name.startswith('backup_crash_') and stage=='post-unlink':stop()
            return result
        class Connection:
            deleted=False
            def __getattr__(self,name):return getattr(connection,name)
            def execute(self,sql,*args):
                result=connection.execute(sql,*args)
                if sql.startswith('DELETE FROM auto_backup_copies'):
                    self.deleted=True
                    if stage=='delete':stop()
                if sql=='COMMIT' and self.deleted and stage in ('committed','revoked'):stop()
                return result
        Path.unlink=interrupted
        backup.run_auto_backup(lock,identifier,Connection())
    raise AssertionError('crash checkpoint not reached')


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='crash':crash_worker()
    else:unittest.main()
