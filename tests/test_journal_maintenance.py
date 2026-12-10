"""Explicit journal maintenance: real crash scenarios and bounded injected failures."""
import hashlib
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sqlcipher3
from pecunia import backup, profiles, session, storage
from tests.test_backup import checkpoint, stop_child
from tests.test_avatar import png
from tests.test_profile_protection import oracle_profile
from tests.test_storage_recovery import start_child
from tests import test_http_profile_api as http


def snapshot(c):
    """All persistent tables, including internal tables, with explicit value types."""
    result = {'schema': c.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name').fetchall(),
              'pragmas': tuple(c.execute('PRAGMA '+key).fetchone()[0] for key in ('user_version','application_id'))}
    for (name,) in c.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"):
        quoted = '"'+name.replace('"','""')+'"'
        cursor = c.execute('SELECT * FROM '+quoted)
        result[name] = ([col[0] for col in cursor.description], sorted(
            [tuple((type(v).__name__,v) for v in row) for row in cursor], key=repr))
    return result


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        base = os.environ.get('PECUNIA_JOURNAL_EVIDENCE')
        self.root = Path(tempfile.mkdtemp(prefix='native-', dir=base))
        self.manager = None
        self.lock = None
        self.addCleanup(self.release)

    def release(self):
        if self.manager is not None:
            self.manager.shutdown()
        if self.lock is not None:
            self.lock.release()

    def prepare(self, protected=False, cold=False, avatar=False):
        self.root.mkdir(parents=True,exist_ok=True)
        self.folder = self.root / ('protected' if protected else 'plain')
        self.lock = profiles.acquire_instance_lock(self.folder)
        self.profile, _ = oracle_profile(SimpleNamespace(lock_object=self.lock))
        if avatar:
            profiles.set_profile_avatar(self.lock,self.profile.id,png(3,3))
        self.password = secrets.token_hex(16) if protected else None
        if protected:
            profiles.protect_profile(self.lock, self.profile.id, self.password)
        self.path = self.lock.profiles_dir / (self.profile.id+'.db')
        self.journal = Path(str(self.path)+'-journal')
        c = profiles.open_profile(self.lock, self.profile.id, self.password)
        try:
            backup.save_backup_settings(c, auto_enabled=True, frequency='daily', copies=3, folder=None)
            self.assertEqual(backup.run_auto_backup(self.lock,self.profile.id,c).status,'completed')
            # Setup only: retain a real registry row, while making the next access due.
            c.execute("UPDATE backup_settings SET last_success_at='2000-01-01T00:00:00Z'")
            self.expected = snapshot(c)
        finally:
            c.close()
        if cold:
            self.lock.release();self.lock=None
            process=start_child('cold-before-flush',self.folder,self.profile.id,password=self.password or '')
            try:
                checkpoint(process,'COLD-READY');process.terminate();process.wait(timeout=30)
                self.assertNotEqual(process.returncode,0)
            finally:
                stop_child(process)
            self.assertTrue(self.journal.exists())
            self.lock=profiles.acquire_instance_lock(self.folder)
        self.manager=session.SessionManager(self.lock)
        self.token=self.manager.open(self.profile.id,self.password).session_id

    def read(self):
        return self.manager.execute(self.token,snapshot,user_activity=False)

    def files(self):
        return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.lock.profiles_dir.iterdir() if p.is_file()}

    def test_native_plain_encrypted_logical_identity_backup_restore(self):
        for protected in (False,True):
            self.prepare(protected,cold=True,avatar=True)
            self.assertEqual(profiles.read_journal_status(self.lock,self.profile.id),'present')
            for operation in (lambda c: backup.create_profile_backup(self.lock,self.profile.id,c).__enter__(),
                              lambda c: backup.run_auto_backup(self.lock,self.profile.id,c)):
                with self.assertRaises(storage.StorageError) as error:
                    self.manager.execute(self.token,operation,user_activity=False)
                self.assertEqual(error.exception.code,'storage.journal_present')
            before=self.read();external={k:v for k,v in self.files().items() if k.endswith(('.json','.png'))}
            result=self.manager.maintain_journal(self.token,consent=True)
            self.assertEqual(result,dict(outcome='completed',committed=True,error_code=None,session_available=True))
            self.assertEqual(self.read(),before);self.assertFalse(self.journal.exists())
            self.assertEqual(external,{k:v for k,v in self.files().items() if k.endswith(('.json','.png'))})
            archive=self.root / ('manual-'+str(protected)+'.pecunia')
            def make(c):
                with backup.create_profile_backup(self.lock,self.profile.id,c) as made:
                    with archive.open('xb') as out:out.write(made.path.read_bytes())
            self.manager.execute(self.token,make,user_activity=False)
            self.assertEqual(self.read(),before)
            self.manager.close(self.token)
            restored=backup.restore_profile(self.lock,archive,name='Restored',password=self.password)
            self.assertNotEqual(restored.id,self.profile.id)
            self.assertEqual(profiles.read_profile_avatar(self.lock,restored.id),self.path.with_suffix('.png').read_bytes())
            self.assertEqual(backup.inspect_backup(self.lock,archive).protected,protected)
            c=profiles.open_profile(self.lock,restored.id,self.password)
            try:
                storage._validate(c,encrypted=protected,expected_currency='EUR',full_integrity=True)
                actual=snapshot(c)
                for table,rows in before.items():
                    if table not in ('backup_settings','auto_backup_copies'):self.assertEqual(actual[table],rows)
                self.assertEqual(c.execute('SELECT * FROM backup_settings').fetchall(),[(1,0,'weekly',3,None,None,None,None)])
                self.assertEqual(c.execute('SELECT count(*) FROM auto_backup_copies').fetchone()[0],0)
            finally:c.close()
            self.token=self.manager.open(self.profile.id,self.password).session_id
            self.assertEqual(self.read(),before)
            self.assertEqual({k:v for k,v in self.files().items() if k in external},external)
            self.assertEqual(self.manager.run_auto_backup(self.token).backup_result.status,'completed')
            after=self.read()
            for key,rows in before.items():
                if key not in ('backup_settings','auto_backup_copies'):self.assertEqual(after[key],rows)
            self.release();self.manager=None;self.lock=None

    def test_noop_and_consent_have_no_write(self):
        self.prepare();before=self.files()
        for consent in (False,None,1,'true'):
            with self.assertRaises(storage.StorageError):self.manager.maintain_journal(self.token,consent=consent)
        with patch.object(profiles,'maintain_profile_journal',wraps=profiles.maintain_profile_journal) as primitive:
            self.assertEqual(self.manager.maintain_journal(self.token,consent=True)['outcome'],'not_needed')
            self.assertEqual(primitive.call_count,1)
        self.assertEqual(self.files(),before)

    def test_unknown_and_anomalous_sidecars_never_write(self):
        self.prepare();before=self.files()
        with patch.object(profiles,'_path_kind',side_effect=storage.StorageError('storage.io','synthetic')):
            self.assertEqual(profiles.read_journal_status(self.lock,self.profile.id),'unknown')
            result=self.manager.maintain_journal(self.token,consent=True)
        self.assertEqual(result['outcome'],'rejected');self.assertFalse(result['session_available'])
        self.assertEqual(self.files(),before)

    def test_reparse_parent_is_not_traversed_by_maintenance(self):
        self.prepare();before=self.files();lstat=Path.lstat
        def parent(path,*args,**kwargs):
            if path==self.lock.profiles_dir:
                return SimpleNamespace(st_mode=stat.S_IFDIR,st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return lstat(path,*args,**kwargs)
        with patch.object(Path,'lstat',parent),patch.object(profiles,'_read_metadata_strict') as read:
            self.assertEqual(profiles.read_journal_status(self.lock,self.profile.id),'unknown')
            result=self.manager.maintain_journal(self.token,consent=True)
            read.assert_not_called()
        self.assertEqual(result['outcome'],'rejected');self.assertFalse(result['session_available'])
        self.assertEqual(self.files(),before)

    def test_two_serialized_requests_write_only_once(self):
        self.prepare(cold=True);results=[];errors=[]
        def call():
            try:results.append(self.manager.maintain_journal(self.token,consent=True)['outcome'])
            except Exception as e:errors.append(type(e).__name__)
        # The session connection is bound to one thread; use the same check_same_thread setting
        # as the HTTP manager does for real requests.
        threads=[threading.Thread(target=call) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(timeout=30);self.assertFalse(t.is_alive())
        self.assertEqual(errors,[]);self.assertCountEqual(results,['completed','not_needed'])

    def test_real_precommit_interruption_preserves_every_table(self):
        for protected in (False,True):
            self.prepare(protected,cold=True,avatar=True)
            before=self.read()
            external={k:v for k,v in self.files().items() if k.endswith(('.json','.png'))}
            self.release();self.manager=None;self.lock=None
            child=subprocess.Popen([sys.executable,'-B','-E','-s','-m','tests.test_journal_maintenance',
                                    'child',str(self.folder),self.profile.id],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            try:
                child.stdin.write((self.password or '')+'\n');child.stdin.flush()
                checkpoint(child,'MAINTENANCE-BEFORE-COMMIT')
                child.terminate();child.wait(timeout=30);self.assertNotEqual(child.returncode,0)
            finally:stop_child(child)
            self.lock=profiles.acquire_instance_lock(self.folder)
            self.manager=session.SessionManager(self.lock)
            self.token=self.manager.open(self.profile.id,self.password).session_id
            self.assertEqual(self.read(),before)
            self.assertEqual({k:v for k,v in self.files().items() if k in external},external)
            self.manager.execute(self.token,lambda c:storage._validate(c,encrypted=protected,expected_currency='EUR',full_integrity=True),user_activity=False)
            with self.assertRaises(storage.StorageError) as error:
                self.manager.execute(self.token,lambda c:backup.create_profile_backup(self.lock,self.profile.id,c).__enter__(),user_activity=False)
            self.assertEqual(error.exception.code,'storage.journal_present')
            self.release();self.manager=None;self.lock=None

    def test_injected_transaction_failures_never_report_success_or_retry(self):
        base=self.root
        for fault,expected in (('pragma','rejected'),('commit-before','unconfirmed'),('commit-after','unconfirmed'),('rollback','unconfirmed')):
            with self.subTest(fault=fault):
                self.root=base/fault;self.prepare(cold=True);before=self.read();calls=[]
                execute=session._SessionConnection.execute
                def injected(c,sql,parameters=()):
                    calls.append(sql)
                    if sql=='PRAGMA user_version = 1' and fault in ('pragma','rollback'):
                        raise sqlcipher3.OperationalError('synthetic write failure')
                    if sql=='ROLLBACK' and fault=='rollback':
                        c.unreliable=True
                        raise sqlcipher3.OperationalError('synthetic rollback failure')
                    if sql=='COMMIT' and fault=='commit-before':
                        raise sqlcipher3.OperationalError('synthetic commit failure')
                    value=execute(c,sql,parameters)
                    if sql=='COMMIT' and fault=='commit-after':
                        raise sqlcipher3.OperationalError('synthetic lost commit acknowledgement')
                    return value
                with patch.object(session._SessionConnection,'execute',injected):
                    result=self.manager.maintain_journal(self.token,consent=True)
                self.assertEqual(result['outcome'],expected);self.assertFalse(result['session_available'])
                self.assertLessEqual(calls.count('COMMIT'),1)
                if fault=='commit-after':self.assertNotIn('ROLLBACK',calls)
                self.token=self.manager.open(self.profile.id,self.password).session_id
                self.assertEqual(self.read(),before)
                self.release();self.manager=None;self.lock=None

    def test_injected_postconditions_keep_commit_fact_and_revoke_invalid_connection(self):
        self.prepare(cold=True)
        with patch.object(profiles,'read_journal_status',return_value='present'):
            result=self.manager.maintain_journal(self.token,consent=True)
        self.assertEqual(result['outcome'],'postcondition_failed');self.assertTrue(result['committed'])
        self.assertTrue(result['session_available'])
        # Simulated postvalidation failure after a confirmed commit; never compensated.
        validate=storage._validate;calls=[]
        def injected(*args,**kwargs):
            calls.append(True)
            if len(calls)==2:raise storage.StorageError('profile.damaged','synthetic postvalidation failure')
            return validate(*args,**kwargs)
        with patch.object(profiles,'read_journal_status',return_value='present'),patch.object(storage,'_validate',side_effect=injected):
            result=self.manager.maintain_journal(self.token,consent=True)
        self.assertEqual(result['outcome'],'postcondition_failed');self.assertTrue(result['committed'])
        self.assertFalse(result['session_available'])

    def test_rollback_and_close_uncertainty_retains_quarantined_owner(self):
        self.prepare(cold=True)
        c=self.manager._connection;execute=session._SessionConnection.execute
        def failed_execute(connection,sql,parameters=()):
            if sql in ('PRAGMA user_version = 1','ROLLBACK'):
                connection.unreliable=True
                raise sqlcipher3.OperationalError('synthetic failure')
            return execute(connection,sql,parameters)
        def failed_close(connection):
            connection.close_attempted=True;connection.unreliable=True
            raise sqlcipher3.OperationalError('synthetic close failure')
        with patch.object(session._SessionConnection,'execute',failed_execute),patch.object(session._SessionConnection,'close',failed_close):
            result=self.manager.maintain_journal(self.token,consent=True)
        self.assertEqual(result['outcome'],'unconfirmed');self.assertIsNone(result['committed'])
        self.assertFalse(result['session_available']);self.assertIs(self.manager._quarantined,c)
        with self.assertRaises(storage.StorageError):self.manager.maintain_journal(self.token,consent=True)
        self.manager.shutdown();self.assertTrue(c.closed)

    def test_backup_waits_for_admitted_maintenance(self):
        self.prepare(cold=True)
        entered,release,backup_requested=threading.Event(),threading.Event(),threading.Event()
        execute=session._SessionConnection.execute;results={};errors=[]
        def held(c,sql,parameters=()):
            result=execute(c,sql,parameters)
            if sql=='PRAGMA user_version = 1':
                entered.set();self.assertTrue(release.wait(30))
            return result
        def maintain():
            try:results['maintenance']=self.manager.maintain_journal(self.token,consent=True)
            except Exception as e:errors.append(type(e).__name__)
        def auto():
            backup_requested.set()
            try:results['backup']=self.manager.run_auto_backup(self.token)
            except Exception as e:errors.append(type(e).__name__)
        jobs=[threading.Thread(target=maintain),threading.Thread(target=auto)]
        with patch.object(session._SessionConnection,'execute',held):
            try:
                jobs[0].start();self.assertTrue(entered.wait(30));jobs[1].start()
                self.assertTrue(backup_requested.wait(30));self.assertTrue(self.manager._engine_lock.locked())
                self.assertNotIn('backup',results)
            finally:
                release.set()
                for job in jobs:
                    if job.ident is not None:job.join(timeout=30);self.assertFalse(job.is_alive())
        self.assertEqual(errors,[]);self.assertEqual(results['maintenance']['outcome'],'completed')
        self.assertEqual(results['backup'].backup_result.status,'completed')

    def test_session_expiry_stop_and_incompatible_version_never_write(self):
        self.prepare(protected=True)
        before=self.files()
        with patch.object(profiles,'maintain_profile_journal',wraps=profiles.maintain_profile_journal) as operation:
            for token in (None,'wrong','0'*64):
                with self.assertRaises(storage.StorageError):self.manager.maintain_journal(token,consent=True)
            self.manager._last_activity-=36000
            with self.assertRaises(storage.StorageError) as error:self.manager.maintain_journal(self.token,consent=True)
            self.assertEqual(error.exception.code,'session.expired');self.assertEqual(operation.call_count,0)
        self.assertEqual(self.files(),before)
        self.token=self.manager.open(self.profile.id,self.password).session_id
        stop=threading.Event();stop.set();self.manager._stop_requested=stop
        with patch.object(profiles,'maintain_profile_journal') as operation:
            with self.assertRaises(storage.StorageError):self.manager.maintain_journal(self.token,consent=True)
            operation.assert_not_called()
        stop.clear();self.assertEqual(self.files(),before)
        # Negative fixture mutation only; the product must never normalize it.
        self.manager.execute(self.token,lambda c:c.execute('PRAGMA user_version = 2').fetchall())
        before=self.files();execute=session._SessionConnection.execute;writes=[]
        def tracked(c,sql,parameters=()):
            if sql=='PRAGMA user_version = 1':writes.append(True)
            return execute(c,sql,parameters)
        with patch.object(session._SessionConnection,'execute',tracked):
            result=self.manager.maintain_journal(self.token,consent=True)
        self.assertEqual(result['outcome'],'rejected');self.assertEqual(result['error_code'],'profile.incompatible')
        self.assertEqual(writes,[]);self.assertEqual(self.files(),before)


class MaintenanceHttp(http.ProfileApiHttp):
    def test_closed_body_consent_authority_and_noop(self):
        _,token=self.create()
        before=self.files()
        for body in ({},{'consent':False},{'consent':1},{'consent':'true'},{'consent':True,'sql':'PRAGMA user_version=1'}):
            self.assertEqual(self.parsed('/api/profile/maintenance',body,session_id=token)[0],400)
        self.assertEqual(self.files(),before)
        self.assertNotEqual(self.parsed('/api/profile/maintenance',{'consent':True})[0],200)
        code,_,value=self.parsed('/api/profile/maintenance',{'consent':True},session_id=token)
        self.assertEqual(code,200);self.assertEqual(value['result']['outcome'],'not_needed')
        self.assertEqual(self.files(),before)
        self.assertEqual(self.state(token)[2]['state']['journal_status'],'absent')


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='child':
        folder,profile_id=Path(sys.argv[2]),sys.argv[3]
        password=sys.stdin.readline().rstrip('\r\n') or None
        with profiles.acquire_instance_lock(folder) as lock:
            manager=session.SessionManager(lock)
            token=manager.open(profile_id,password).session_id
            execute=session._SessionConnection.execute
            def pause(c,sql,parameters=()):
                value=execute(c,sql,parameters)
                if sql=='PRAGMA user_version = 1':
                    print('MAINTENANCE-BEFORE-COMMIT',flush=True);sys.stdin.readline()
                return value
            try:
                with patch.object(session._SessionConnection,'execute',pause):manager.maintain_journal(token,consent=True)
            finally:manager.shutdown()
    else:unittest.main()
