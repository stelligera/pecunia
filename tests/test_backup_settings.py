"""Backup settings stored in the profile. All databases and paths are synthetic."""
from contextlib import closing
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone, tzinfo, date
import hashlib
import os
import json
import subprocess
import sys
import traceback
import zipfile
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import sqlcipher3
from pecunia import backup, storage, profiles


def rows(connection):
    """Independent logical oracle, including every column of every application table."""
    names = connection.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
    return {name: connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall() for (name,) in names}


class BackupSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def database(self, protected=False, name='profile'):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        path = self.root / (name + '.db')
        password = 'SyntheticPassword71' if protected else None
        storage.create_database(path, password, 'CHF', owner=temporary_connections)
        connection = storage.open_database(path, password, owner=temporary_connections)
        self.addCleanup(connection.close)
        return path, password, connection

    def save(self, connection, **changes):
        values = dict(auto_enabled=True, frequency='weekly', copies=3, folder=None)
        values.update(changes)
        return backup.save_backup_settings(connection, **values)

    def test_defaults_and_immutable_read_without_writes(self):
        for protected in (False, True):
            with self.subTest(protected=protected):
                path, password, connection = self.database(protected, str(protected))
                before = rows(connection)
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                result = backup.read_backup_settings(connection)
                self.assertIs(type(result.auto_enabled), bool)
                self.assertEqual((result.auto_enabled, result.frequency, result.copies, result.folder,
                                  result.last_attempt_at, result.last_success_at, result.last_error_code),
                                 (False, 'weekly', 3, None, None, None, None))
                with self.assertRaises(FrozenInstanceError):
                    result.copies = 8
                self.assertEqual(backup.read_backup_settings(connection), result)
                self.assertEqual(rows(connection), before)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)

    def test_save_reopen_exact_choices_and_revision(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for protected in (False, True):
            path, password, connection = self.database(protected, str(protected))
            before = rows(connection)
            for frequency in ('daily', 'weekly', 'monthly'):
                for copies in (1, 30):
                    result = self.save(connection, frequency=frequency, copies=copies,
                                       folder=str(self.root / 'Unicode è space' / frequency))
                    self.assertEqual((result.frequency, result.copies), (frequency, copies))
                    with closing(storage.open_database(path, password, owner=temporary_connections)) as opened:
                        self.assertEqual(backup.read_backup_settings(opened), result)
                        for table, contents in before.items():
                            if table != 'backup_settings':
                                self.assertEqual(rows(opened)[table], contents)

    def test_invalid_choices_leave_all_rows_unchanged(self):
        path, password, connection = self.database()
        before = rows(connection)
        invalid = [('auto_enabled', v) for v in (0, 1, 'true', None)]
        invalid += [('copies', v) for v in (False, True, 0, 31, 3.0, '3', None)]
        invalid += [('frequency', v) for v in ('', 'Weekly', 'yearly', None, 1)]
        invalid += [('folder', v) for v in ('', ' ', 'relative', 'C:dir', '\\dir',
                    'x'*1025, 'C:\\a\x00b', 'C:\\a\ud800', 'https://example.invalid',
                    '\\\\?\\C:\\folder', 'C:\\wild*', 'C:\\CON', 3)]
        for field, value in invalid:
            with self.subTest(field=field, value=repr(value)):
                with self.assertRaises(storage.StorageError) as caught:
                    self.save(connection, **{field: value})
                self.assertEqual(caught.exception.code, 'data.invalid')
                self.assertEqual(rows(connection), before)

    def test_current_transaction_is_preserved(self):
        path, password, connection = self.database()
        connection.execute('BEGIN')
        connection.execute("INSERT INTO categories(id,name,name_key) VALUES (?, 'Pending', 'pending')",('a'*32,))
        before=rows(connection)
        for action in (lambda: backup.read_backup_settings(connection), lambda: self.save(connection)):
            with self.assertRaises(storage.StorageError):
                action()
            self.assertTrue(connection.in_transaction)
            self.assertEqual(rows(connection),before)
        connection.rollback()

    def test_registry_requires_pecunia_suffix(self):
        path, password, connection = self.database()
        sql = 'INSERT INTO auto_backup_copies VALUES (?, ?, 1, ?, ?)'
        connection.execute(sql, ('synthetic', 'backup_example_20261127_120000.pecunia', 'a'*64, '2026-11-27T12:00:00Z'))
        with self.assertRaises(sqlcipher3.IntegrityError):
            connection.execute(sql, ('synthetic', 'backup_old.zip', 'a'*64, '2026-11-27T12:00:00Z'))

    def seed(self, connection, folder=None, count=2):
        self.save(connection, folder=folder)
        connection.execute("UPDATE backup_settings SET last_attempt_at=?,last_success_at=?,last_error_code='backup.io'",
                           ('2026-11-27T12:00:00Z', '2026-11-26T12:00:00Z'))
        connection.executemany('INSERT INTO auto_backup_copies VALUES (?, ?, 1, ?, ?)',
            [(folder or 'default', f'backup_{i}.pecunia', 'a'*64, '2026-11-27T12:00:00Z') for i in range(count)])

    def test_same_destination_preserves_register_outcomes_and_noop_has_no_writes(self):
        path, password, connection = self.database()
        self.seed(connection)
        before = rows(connection)
        for changes in (dict(auto_enabled=False), dict(frequency='daily'), dict(copies=1)):
            self.save(connection, **changes)
            after = rows(connection)
            self.assertEqual(after['auto_backup_copies'], before['auto_backup_copies'])
            self.assertEqual(after['backup_settings'][0][5:], before['backup_settings'][0][5:])
            for table in before:
                if table != 'backup_settings': self.assertEqual(after[table], before[table])
        current = backup.read_backup_settings(connection)
        changes = connection.total_changes
        self.save(connection, auto_enabled=current.auto_enabled, frequency=current.frequency, copies=current.copies)
        self.assertEqual(connection.total_changes, changes)

    def test_destination_changes_revoke_only_database_authority_and_reset_each_outcome(self):
        path, password, connection = self.database()
        files = [self.root / n for n in ('manual.pecunia', 'other-profile.pecunia', 'unregistered.pecunia')]
        for p in files: p.write_bytes(b'Synthetic archive sentinel')
        signatures = {p: p.read_bytes() for p in files}
        for start, end in ((None, str(self.root/'A')), (str(self.root/'A'), str(self.root/'B')),
                           (str(self.root/'B'), None), (str(self.root/'A'), str(self.root/'a'))):
            connection.execute('DELETE FROM auto_backup_copies')
            self.seed(connection, start)
            before = rows(connection)
            result = self.save(connection, folder=end)
            self.assertEqual(result.folder, end)
            self.assertEqual((result.last_attempt_at, result.last_success_at, result.last_error_code), (None,None,None))
            self.assertEqual(connection.execute('SELECT * FROM auto_backup_copies').fetchall(), [])
            for table, contents in before.items():
                if table not in ('backup_settings','auto_backup_copies'): self.assertEqual(rows(connection)[table],contents)
            self.assertEqual({p:p.read_bytes() for p in files}, signatures)

    def test_lexical_destinations_never_contact_the_filesystem(self):
        path, password, connection = self.database()
        destinations = ['Z:\\Synthetic disconnected\\Unicode è', '\\\\synthetic-host.invalid\\share\\folder',
                        'C:\\' + 'a'*1021, str(self.root/' Not created' / 'significant space')]
        for folder in destinations:
            with mock.patch.object(Path, 'stat', side_effect=AssertionError('destination stat')), \
                 mock.patch.object(Path, 'resolve', side_effect=AssertionError('destination resolve')), \
                 mock.patch.object(Path, 'mkdir', side_effect=AssertionError('destination mkdir')), \
                 mock.patch('builtins.open', side_effect=AssertionError('destination open')), \
                 mock.patch.object(os, 'stat', side_effect=AssertionError('destination stat')), \
                 mock.patch.object(os, 'scandir', side_effect=AssertionError('destination enumeration')):
                self.assertEqual(self.save(connection, folder=folder).folder, folder)

    def test_profiles_are_isolated(self):
        p1, k1, one = self.database(False, 'one')
        p2, k2, two = self.database(True, 'two')
        folder = str(self.root/'shared')
        self.seed(one, folder); self.seed(two, folder)
        before = rows(two)
        self.save(one, folder=None)
        self.assertEqual(rows(two), before)

    def test_failures_between_changes_and_before_commit_are_atomic(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for protected in (False, True):
            for point in ('UPDATE backup_settings', 'COMMIT'):
                path, password, connection = self.database(protected, str(protected)+point.split()[0])
                self.seed(connection)
                before = rows(connection)
                class Fault:
                    def __getattr__(self, name): return getattr(connection,name)
                    def execute(self, sql, *args):
                        if sql.startswith(point): raise sqlcipher3.OperationalError('SYNTHETIC_PRIVATE_DRIVER')
                        return connection.execute(sql,*args)
                with self.assertRaises(storage.StorageError) as caught:
                    self.save(Fault(), folder=str(self.root/'new'))
                self.assertEqual(caught.exception.code, 'internal')
                self.assertFalse(connection.in_transaction)
                self.assertEqual(rows(connection), before)
                with closing(storage.open_database(path,password, owner=temporary_connections)) as reopened:
                    self.assertEqual(rows(reopened),before)

    def test_commit_applied_then_error_is_not_claimed_as_rollback_success(self):
        path, password, connection = self.database()
        self.seed(connection)
        class Applied:
            def __getattr__(self, name): return getattr(connection,name)
            def execute(self,sql,*args):
                result = connection.execute(sql,*args)
                if sql == 'COMMIT': raise sqlcipher3.OperationalError('SYNTHETIC_PRIVATE_DRIVER')
                return result
        with self.assertRaises(storage.StorageError) as caught: self.save(Applied(),folder=str(self.root/'new'))
        self.assertFalse(getattr(caught.exception,'__notes__',()))
        self.assertEqual(backup.read_backup_settings(connection).folder,str(self.root/'new'))
        self.assertEqual(connection.execute('SELECT count(*) FROM auto_backup_copies').fetchone(),(0,))

    def test_failed_rollback_uses_the_qualified_shared_close_contract(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for close_fails in (False, True):
            path, password, connection = self.database(False, str(close_fails))
            self.seed(connection); before=rows(connection); events=[]
            class Fault:
                def __getattr__(self,name): return getattr(connection,name)
                def execute(self,sql,*args):
                    if sql.startswith('UPDATE backup_settings') or sql=='ROLLBACK':
                        events.append(sql); raise sqlcipher3.OperationalError('SYNTHETIC_PRIVATE_DRIVER')
                    return connection.execute(sql,*args)
                def close(self):
                    events.append('close')
                    if close_fails: raise sqlcipher3.OperationalError('SYNTHETIC_PRIVATE_CLOSE')
                    connection.close()
            try:
                self.save(Fault(),folder=str(self.root/'new'))
            except storage.StorageError as error:
                actual=error
            else: self.fail('Expected controlled refusal')
            note = ('ROLLBACK failed; closing the connection also failed.' if close_fails else
                    'ROLLBACK failed; the connection was closed.')
            self.assertEqual(actual.__notes__,[note]);self.assertIn('ROLLBACK',events);self.assertEqual(events[-1],'close')
            self.assert_private(actual)
            if not close_fails:
                with self.assertRaises(sqlcipher3.ProgrammingError):connection.execute('SELECT 1')
            connection.close()  # fixture cleanup only; never reuse an uncertain handle
            with closing(storage.open_database(path,password, owner=temporary_connections)) as reopened:self.assertEqual(rows(reopened),before)

    def assert_private(self, error):
        visited=set();pending=[error]
        while pending:
            item=pending.pop()
            if id(item) in visited:continue
            visited.add(id(item))
            text=repr((str(item),repr(item),item.args,getattr(item,'__notes__',())))+''.join(traceback.format_exception(item,chain=True))
            self.assertNotIn('SYNTHETIC_PRIVATE_DRIVER',text)
            self.assertNotIn('SYNTHETIC_PRIVATE_CLOSE',text)
            self.assertNotIn('PRIVATE_TEXT_BYTES',text)
            pending.extend(x for x in (item.__cause__,item.__context__) if x is not None)

    def test_invalid_native_text_restores_factory_and_has_safe_error(self):
        for protected in (False,True):
            path,password,connection=self.database(protected,str(protected))
            connection.execute('UPDATE backup_settings SET folder=CAST(? AS TEXT)',(b'PRIVATE_TEXT_BYTES\xff',))
            self.assertEqual(connection.execute('SELECT typeof(folder),hex(folder) FROM backup_settings').fetchone(),
                             ('text',b'PRIVATE_TEXT_BYTES\xff'.hex().upper()))
            connection.text_factory=bytes
            for action in (lambda:backup.read_backup_settings(connection),lambda:self.save(connection)):
                try:action()
                except storage.StorageError as error:
                    self.assertEqual(error.code,'profile.damaged');self.assert_private(error)
                else:self.fail('Invalid TEXT accepted')
                self.assertIs(connection.text_factory,bytes);self.assertFalse(connection.in_transaction)

    def test_missing_singleton_readonly_and_contention_are_controlled(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        path,password,connection=self.database()
        with closing(sqlcipher3.connect('file:'+path.as_posix()+'?mode=ro',uri=True,isolation_level=None)) as readonly:
            with self.assertRaises(storage.StorageError) as caught:self.save(readonly)
            self.assertEqual(caught.exception.code,'storage.io')
        with closing(storage.open_database(path,password, owner=temporary_connections)) as writer:
            writer.execute('BEGIN IMMEDIATE');connection.execute('PRAGMA busy_timeout=0')
            with self.assertRaises(storage.StorageError) as caught:self.save(connection)
            self.assertEqual(caught.exception.code,'storage.io');writer.rollback()
        connection.execute('DELETE FROM backup_settings')
        for action in (lambda:backup.read_backup_settings(connection),lambda:self.save(connection)):
            with self.assertRaises(storage.StorageError) as caught:action()
            self.assertEqual(caught.exception.code,'profile.damaged')
            self.assertEqual(connection.execute('SELECT count(*) FROM backup_settings').fetchone(),(0,))

    def test_driver_failures_at_execute_and_fetch_are_private_and_classified(self):
        path,password,connection=self.database()
        for stage in ('execute','fetch'):
            for code,expected in ((None,'internal'),(sqlcipher3.SQLITE_IOERR,'storage.io'),
                                  (sqlcipher3.SQLITE_CORRUPT,'profile.damaged')):
                class Fault:
                    def __getattr__(self,name):return getattr(connection,name)
                    def execute(self,sql,*args):
                        def fail():
                            error=sqlcipher3.OperationalError('SYNTHETIC_PRIVATE_DRIVER')
                            if code is not None:error.sqlite_errorcode=code
                            raise error
                        if sql.startswith('SELECT auto_enabled'):
                            if stage=='execute':fail()
                            class Cursor:
                                def fetchone(self):fail()
                            return Cursor()
                        return connection.execute(sql,*args)
                    @property
                    def text_factory(self):return connection.text_factory
                    @text_factory.setter
                    def text_factory(self,value):connection.text_factory=value
                for action in (lambda:backup.read_backup_settings(Fault()),lambda:self.save(Fault())):
                    try:action()
                    except storage.StorageError as error:
                        self.assertEqual(error.code,expected);self.assert_private(error)
                    else:self.fail('Driver error was accepted')
                    self.assertIs(connection.text_factory,str);self.assertFalse(connection.in_transaction)

    def old_database(self,path,password):
        # Faithful immediately preceding v1 DDL, not an alternative product reader or migration.
        ddl=storage.SCHEMA_FILE.read_text(encoding='utf8')
        self.assertEqual(ddl.count("file_name GLOB 'backup_*.pecunia'"),1)
        ddl=ddl.replace("file_name GLOB 'backup_*.pecunia'","file_name GLOB 'backup_*.zip'")
        with closing(sqlcipher3.connect(str(path),isolation_level=None)) as db:
            if password:db.execute("PRAGMA key='"+password+"'")
            db.executescript(ddl)
            db.execute("INSERT INTO meta(singleton,currency_code,data_revision,ungrouped_position,created_at) "
                       "VALUES (1,'CHF',0,0,'2026-11-27T12:00:00Z')")
            db.execute('INSERT INTO backup_settings(singleton) VALUES (1)')

    def test_previous_schema_is_refused_unchanged_plain_and_encrypted(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        for password in (None,'SyntheticPassword71'):
            path=self.root/('old-'+str(password is None)+'.db')
            self.old_database(path,password)
            before=path.read_bytes()
            with self.assertRaises(storage.StorageError) as caught:storage.open_database(path,password, owner=temporary_connections)
            self.assertEqual(caught.exception.code,'profile.incompatible')
            self.assertEqual(path.read_bytes(),before)
            self.assertFalse(Path(str(path)+'-journal').exists())

    def test_old_archive_is_inspectable_but_restore_refuses_before_new_copy(self):
        with profiles.acquire_instance_lock(self.root/'private') as lock:
            for password in (None,'SyntheticPassword71'):
                path=self.root/('old-archive-'+str(password is None)+'.db');self.old_database(path,password)
                data=path.read_bytes();archive=self.root/(path.stem+'.pecunia');member='a'*32+'.db'
                manifest=dict(format='pecunia-backup',format_version=1,name='Synthetic old',currency_code='CHF',
                    protected=password is not None,created_at='2026-11-27T12:00:00Z',database_file=member,
                    database_size=len(data),database_sha256=hashlib.sha256(data).hexdigest(),avatar=False)
                with zipfile.ZipFile(archive,'w') as z:
                    z.writestr('manifest.json',json.dumps(manifest),compress_type=zipfile.ZIP_DEFLATED)
                    z.writestr(member,data,compress_type=zipfile.ZIP_STORED if password else zipfile.ZIP_DEFLATED)
                before=archive.read_bytes();backup.inspect_backup(lock,archive)
                with mock.patch.object(backup,'_restore_reset',side_effect=AssertionError('N must not be reached')):
                    with self.assertRaises(storage.StorageError) as caught:
                        backup.restore_profile(lock,archive,name='Restored',password=password)
                self.assertEqual(caught.exception.code,'profile.incompatible')
                self.assertEqual(archive.read_bytes(),before);self.assertEqual(list(lock.profiles_dir.iterdir()),[])

    def test_native_registry_constraints_remain_strict(self):
        path,password,connection=self.database()
        good=['folder','backup_valid.pecunia',1,'a'*64,'2026-11-27T12:00:00Z']
        invalid=[(1,'backup_bad.zip'),(1,'backup_bad.PECUNIA'),(1,'backup_bad.pecunia/'),
                 (1,'backup_'+ 'x'*120+'.pecunia'),(1,'backup_a\\b.pecunia'),
                 (0,''),(2,0),(2,'not an integer'),(3,'A'*64),(3,'a'*63),(4,'invalid')]
        for index,value in invalid:
            values=good.copy();values[index]=value
            with self.subTest(index=index,value=value),self.assertRaises(sqlcipher3.IntegrityError):
                connection.execute('INSERT INTO auto_backup_copies VALUES (?,?,?,?,?)',values)

    def test_new_settings_round_trip_and_reset_are_independent(self):
        with profiles.acquire_instance_lock(self.root/'private') as lock:
            for protected in (False,True):
                password='SyntheticPassword71' if protected else None
                profile=profiles.create_profile(lock,'Source '+str(protected),password,'USD')
                with closing(profiles.open_profile(lock,profile.id,password)) as db:
                    self.seed(db,str(self.root/'disconnected'))
                    before=rows(db)
                    with backup.create_profile_backup(lock,profile.id,db) as created:
                        archive=self.root/(str(protected)+'.pecunia');archive.write_bytes(created.path.read_bytes())
                    backup.inspect_backup(lock,archive)
                    restored=backup.restore_profile(lock,archive,name='Restored '+str(protected),password=password)
                    self.assertEqual(rows(db),before)
                with closing(profiles.open_profile(lock,restored.id,password)) as db:
                    after=rows(db)
                    self.assertEqual(backup.read_backup_settings(db),backup.BackupSettings(False,'weekly',3,None,None,None,None))
                    self.assertEqual(after['auto_backup_copies'],[])
                    for table,values in before.items():
                        if table not in ('backup_settings','auto_backup_copies'):self.assertEqual(after[table],values)

    def test_real_process_interruptions_before_and_after_commit(self):
        for stage in ('before','after'):
            private=self.root/(stage+'-private')
            with profiles.acquire_instance_lock(private) as lock:
                profile=profiles.create_profile(lock,'Crash synthetic',None,'CHF')
                path=lock.profiles_dir/(profile.id+'.db')
                with closing(profiles.open_profile(lock,profile.id,None)) as connection:
                    self.seed(connection,count=500);before=rows(connection)
            checkpoint=self.root/(stage+'.json')
            command=[sys.executable,'-B','-E','-s','-m','tests.test_backup_settings','--crash',str(path),stage,str(checkpoint)]
            child=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            try:out,err=child.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                child.kill();out,err=child.communicate(timeout=10);self.fail('Backup settings crash child timed out')
            self.assertEqual(child.returncode,71 if stage=='before' else 72,(out,err))
            observed=json.loads(checkpoint.read_text(encoding='utf8'))
            if stage=='before':self.assertGreater(observed['journal_size'],0)
            with profiles.acquire_instance_lock(private) as lock, \
                 closing(profiles.open_profile(lock,profile.id,None)) as reopened:
                after=rows(reopened)
                if stage=='before':self.assertEqual(after,before)
                else:
                    self.assertEqual(after['auto_backup_copies'],[])
                    self.assertEqual(after['backup_settings'],[(1,1,'daily',1,str(path.parent/'new'),None,None,None)])
                    for table,values in before.items():
                        if table not in ('backup_settings','auto_backup_copies'):self.assertEqual(after[table],values)
                self.assertEqual(reopened.execute('PRAGMA integrity_check').fetchall(),[('ok',)])
                self.assertEqual(reopened.execute('PRAGMA foreign_key_check').fetchall(),[])


def crash_worker(path, stage, checkpoint):
    lock=profiles.acquire_instance_lock(path.parent.parent)
    connection=profiles.open_profile(lock,path.stem,None)
    connection.execute('PRAGMA cache_size=1')
    class StopAtCommit:
        def __getattr__(self,name):return getattr(connection,name)
        def execute(self,sql,*args):
            if sql=='COMMIT':
                if stage=='after':connection.execute(sql,*args)
                journal=Path(str(path)+'-journal')
                checkpoint.write_text(json.dumps({'journal_size':journal.stat().st_size if journal.exists() else 0}),encoding='utf8')
                os._exit(71 if stage=='before' else 72)
            return connection.execute(sql,*args)
    backup.save_backup_settings(StopAtCommit(),auto_enabled=True,frequency='daily',copies=1,folder=str(path.parent/'new'))
    raise AssertionError('Checkpoint not reached')


class AutoBackupDueTests(unittest.TestCase):
    def snapshot(self, frequency='daily', success='2026-11-20T10:00:00Z', enabled=True, **changes):
        return replace(backup.BackupSettings(enabled,frequency,3,None,None,success,None),**changes)

    def instant(self, text):
        return datetime.fromisoformat(text)

    def due(self, settings, text):
        result=backup.is_auto_backup_due(settings,now=self.instant(text))
        self.assertIs(type(result),bool)
        return result

    def test_disabled_and_first_success_are_explicit(self):
        for frequency in ('daily','weekly','monthly'):
            for success in (None,'2026-11-01T12:00:00Z','2026-12-01T12:00:00Z'):
                self.assertFalse(self.due(self.snapshot(frequency,success,False),'2026-11-27T12:00:00Z'))
            self.assertTrue(self.due(self.snapshot(frequency,None),'2026-11-27T12:00:00Z'))

    def test_daily_and_weekly_thresholds_are_inclusive_elapsed_time(self):
        cases=[('daily','2026-12-31T23:17:42Z','2027-01-01T23:17:42Z'),
               ('weekly','2026-11-20T10:00:00Z','2026-11-27T10:00:00Z'),
               ('weekly','2026-12-29T04:03:02Z','2027-01-05T04:03:02Z')]
        for frequency,last,due in cases:
            settings=self.snapshot(frequency,last);threshold=self.instant(due)
            for delta,expected in ((-1,False),(0,True),(1,True)):
                self.assertIs(backup.is_auto_backup_due(settings,now=threshold+timedelta(microseconds=delta)),expected)
            self.assertFalse(self.due(settings,last))

    def test_monthly_gregorian_oracles_preserve_time_and_clamp(self):
        cases=[('2026-01-31','2026-02-28'),('2028-01-31','2028-02-29'),
               ('2100-01-31','2100-02-28'),('2000-01-31','2000-02-29'),
               ('2026-02-28','2026-03-28'),('2028-02-29','2028-03-29'),
               ('2026-03-31','2026-04-30'),('2026-04-30','2026-05-30'),
               ('2026-12-31','2027-01-31'),('2026-07-15','2026-08-15')]
        for last,deadline in cases:
            settings=self.snapshot('monthly',last+'T10:17:42Z');threshold=self.instant(deadline+'T10:17:42Z')
            for delta,expected in ((-1,False),(0,True),(1,True)):
                self.assertIs(backup.is_auto_backup_due(settings,now=threshold+timedelta(microseconds=delta)),expected)

    def test_new_success_is_the_only_anchor_and_old_backlog_is_one_boolean(self):
        self.assertTrue(self.due(self.snapshot('monthly','2026-02-28T10:00:00Z'),'2026-03-28T10:00:00Z'))
        self.assertIs(self.due(self.snapshot('monthly','2020-01-31T10:00:00Z'),'2026-11-27T10:00:00Z'),True)

    def test_offsets_and_dst_are_instant_equivalent_without_local_truncation(self):
        settings=self.snapshot('daily','2026-03-28T01:30:00Z')
        for text in ('2026-03-29T01:30:00Z','2026-03-29T03:30:00+02:00',
                     '2026-03-28T20:30:00-05:00'):
            self.assertTrue(self.due(settings,text))
        self.assertFalse(self.due(settings,'2026-03-29T03:29:59.999999+02:00'))
        settings=self.snapshot('daily','2026-10-24T01:30:00Z')
        self.assertTrue(self.due(settings,'2026-10-25T02:30:00+01:00'))

    def test_future_success_and_representable_datetime_limits(self):
        for frequency in ('daily','weekly','monthly'):
            self.assertTrue(self.due(self.snapshot(frequency,'2026-11-27T10:00:01Z'),'2026-11-27T10:00:00Z'))
            self.assertTrue(self.due(self.snapshot(frequency,'9999-12-31T23:59:59Z'),'2026-11-27T10:00:00Z'))
            self.assertFalse(self.due(self.snapshot(frequency,'9999-12-31T23:59:59Z'),'9999-12-31T23:59:59.999999Z'))
        self.assertTrue(self.due(self.snapshot('monthly','0001-01-31T00:00:00Z'),'0001-02-28T00:00:00Z'))

    def assert_invalid(self, settings, now):
        try:backup.is_auto_backup_due(settings,now=now)
        except storage.StorageError as error:
            self.assertEqual(error.code,'data.invalid')
            self.assertIsNone(error.__cause__);self.assertIsNone(error.__context__)
            self.assertNotIn('PRIVATE_TIMESTAMP',str(error)+repr(error)+repr(error.args)+''.join(traceback.format_exception(error,chain=True)))
        else:self.fail('Invalid input accepted')

    def test_invalid_timestamps_are_rejected_even_when_disabled_without_private_causes(self):
        invalid=['PRIVATE_TIMESTAMP','',12,False,'2026-02-29T10:00:00Z','2026-01-01T24:00:00Z',
                 '2026-01-01T10:00:60Z','2026-1-01T10:00:00Z','2026-01-01T10:00:00+00:00',
                 '2026-01-01T10:00:00.0Z','２０２６-01-01T10:00:00Z','0000-01-01T00:00:00Z']
        for value in invalid:
            for enabled in (True,False):self.assert_invalid(self.snapshot(success=value,enabled=enabled),self.instant('2026-11-27T10:00:00Z'))

    def test_invalid_now_types_offsets_and_settings_are_controlled(self):
        settings=self.snapshot()
        for value in (None,'PRIVATE_TIMESTAMP',0,date(2026,11,27),datetime(2026,11,27),
                      datetime(1,1,1,tzinfo=timezone(timedelta(hours=1))),
                      datetime(9999,12,31,23,59,59,tzinfo=timezone(-timedelta(hours=1)))):
            self.assert_invalid(settings,value)
        now=self.instant('2026-11-27T10:00:00Z')
        for settings in (None,{},object(),self.snapshot(enabled=1),self.snapshot(enabled='false'),
                         self.snapshot(frequency='Daily'),self.snapshot(frequency='yearly')):
            self.assert_invalid(settings,now)
        class InvalidOffset(tzinfo):
            def utcoffset(self,dt):return None
        self.assert_invalid(self.snapshot(),datetime(2026,1,1,tzinfo=InvalidOffset()))

    def test_unused_fields_cannot_move_the_success_threshold(self):
        for now,expected in (('2026-11-20T10:00:01Z',False),('2026-11-27T10:00:00Z',True)):
            settings=self.snapshot('weekly',copies=object(),folder=object(),
                last_attempt_at='PRIVATE_TIMESTAMP',last_error_code=object())
            self.assertIs(self.due(settings,now),expected)

    def test_purity_repeatability_and_input_immutability(self):
        class NoClock(datetime):
            @classmethod
            def now(cls,*args,**kwargs):raise AssertionError('wall clock forbidden')
            @classmethod
            def utcnow(cls):raise AssertionError('wall clock forbidden')
        settings=self.snapshot();before=settings;now=NoClock(2026,11,27,10,tzinfo=UTC)
        with mock.patch.object(sqlcipher3,'connect',side_effect=AssertionError('SQL forbidden')), \
             mock.patch.object(backup,'datetime',NoClock), \
             mock.patch('builtins.open',side_effect=AssertionError('file forbidden')), \
             mock.patch.object(os,'stat',side_effect=AssertionError('stat forbidden')), \
             mock.patch.object(os,'scandir',side_effect=AssertionError('list forbidden')), \
             mock.patch('socket.socket',side_effect=AssertionError('network forbidden')):
            for _ in range(5):self.assertTrue(backup.is_auto_backup_due(settings,now=now))
        self.assertIs(settings,before)
        self.assertEqual(settings,self.snapshot())

    def test_backup_settings_snapshots_frequency_toggles_and_destination_reset(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for protected in (False,True):
                path=root/(str(protected)+'.db');password='SyntheticPassword72' if protected else None
                storage.create_database(path,password,'USD', owner=temporary_connections)
                with closing(storage.open_database(path,password, owner=temporary_connections)) as connection:
                    now=self.instant('2026-11-27T10:00:00Z')
                    self.assertFalse(backup.is_auto_backup_due(backup.read_backup_settings(connection),now=now))
                    backup.save_backup_settings(connection,auto_enabled=True,frequency='daily',copies=3,folder=None)
                    self.assertTrue(backup.is_auto_backup_due(backup.read_backup_settings(connection),now=now))
                    connection.execute("UPDATE backup_settings SET last_success_at='2026-11-26T10:00:00Z'")
                    for enabled,frequency,copies,expected in ((True,'weekly',1,False),(False,'daily',30,False),(True,'daily',1,True)):
                        snapshot=backup.save_backup_settings(connection,auto_enabled=enabled,frequency=frequency,copies=copies,folder=None)
                        before=rows(connection);self.assertIs(backup.is_auto_backup_due(snapshot,now=now),expected)
                        self.assertEqual(rows(connection),before);self.assertEqual(storage.read_revision(connection),0)
                    snapshot=backup.save_backup_settings(connection,auto_enabled=True,frequency='weekly',copies=1,folder=str(root/'new'))
                    self.assertIsNone(snapshot.last_success_at);self.assertTrue(backup.is_auto_backup_due(snapshot,now=now))

    def test_manual_backup_and_restored_snapshot_do_not_share_due_state(self):
        with tempfile.TemporaryDirectory() as directory, profiles.acquire_instance_lock(Path(directory)/'private') as lock:
            source=profiles.create_profile(lock,'Source72',None,'EUR')
            now=self.instant('2026-11-27T10:00:00Z')
            with closing(profiles.open_profile(lock,source.id,None)) as connection:
                backup.save_backup_settings(connection,auto_enabled=True,frequency='weekly',copies=3,folder=None)
                connection.execute("UPDATE backup_settings SET last_success_at='2026-11-26T10:00:00Z'")
                before=rows(connection);snapshot=backup.read_backup_settings(connection)
                with backup.create_profile_backup(lock,source.id,connection) as result:
                    archive=Path(directory)/'synthetic.pecunia';archive.write_bytes(result.path.read_bytes())
                self.assertEqual(rows(connection),before);self.assertFalse(backup.is_auto_backup_due(snapshot,now=now))
                backup.inspect_backup(lock,archive)
                restored=backup.restore_profile(lock,archive,name='Restored72',password=None)
                self.assertEqual(rows(connection),before)
            with closing(profiles.open_profile(lock,restored.id,None)) as connection:
                snapshot=backup.read_backup_settings(connection)
                self.assertFalse(backup.is_auto_backup_due(snapshot,now=now))
                snapshot=backup.save_backup_settings(connection,auto_enabled=True,frequency='weekly',copies=3,folder=None)
                self.assertTrue(backup.is_auto_backup_due(snapshot,now=now))


if __name__=='__main__':
    if len(sys.argv)==5 and sys.argv[1]=='--crash':crash_worker(Path(sys.argv[2]),sys.argv[3],Path(sys.argv[4]))
    else:unittest.main()
