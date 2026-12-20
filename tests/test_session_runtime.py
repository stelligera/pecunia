"""Admission of requests by the SessionManager: accepted work completes, queued work never runs after a stop."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from pecunia import profiles,session,storage
from pecunia.storage import StorageError


class RuntimeAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lock=profiles.acquire_instance_lock(Path(self.temp.name)/'private')
        self.addCleanup(self.lock.release)
        self.stop=threading.Event()
        self.manager=session.SessionManager(self.lock,stop_requested=self.stop)
        self.addCleanup(self.manager.shutdown)

    def refused(self,code,operation):
        with self.assertRaises(StorageError) as caught: operation()
        self.assertEqual(caught.exception.code,code)

    def test_stop_blocks_public_and_session_entries_but_permits_terminal_release(self):
        created=self.manager.create_and_open('Synthetic',None,'EUR')
        token=created.session.session_id
        self.stop.set()
        for operation in (self.manager.public_bootstrap,self.manager.state,self.manager.expire,
                          lambda:self.manager.activity(token),lambda:self.manager.close(token),
                          lambda:self.manager.create_and_open('Other',None,'EUR')):
            self.refused('instance.stopping',operation)
        self.assertFalse(self.manager.terminal_resources_closed())
        self.manager.shutdown()
        self.assertTrue(self.manager.terminal_resources_closed())
        self.assertTrue(self.lock.held)

    def test_waiting_public_and_session_requests_recheck_stop_under_same_lock(self):
        created=self.manager.create_and_open('Synthetic',None,'EUR')
        token=created.session.session_id
        errors=[]
        class ObservedLock:
            def __init__(self):
                self.lock=threading.Lock()
                self.attempts=threading.Barrier(3)
            def __enter__(self):
                if self.attempts is not None: self.attempts.wait(30)
                self.lock.acquire()
            def __exit__(self,*args): self.lock.release()
        observed=ObservedLock()
        self.manager._engine_lock=observed
        def waiting(operation):
            try: operation()
            except StorageError as error: errors.append(error.code)
        observed.lock.acquire()
        workers=[threading.Thread(target=waiting,args=(op,)) for op in
                 (self.manager.public_bootstrap,lambda:self.manager.execute(token,storage.read_revision))]
        try:
            for worker in workers: worker.start()
            observed.attempts.wait(30)  # both actually attempted the same admission lock
            self.stop.set()
        finally:
            observed.lock.release()
            for worker in workers:
                worker.join(30)
                self.assertFalse(worker.is_alive())
            observed.attempts=None
        self.assertEqual(errors,['instance.stopping','instance.stopping'])

    def test_try_expire_never_waits_or_reenters_and_does_not_renew(self):
        clock=[0.0]
        manager=session.SessionManager(self.lock,clock=lambda:clock[0],stop_requested=self.stop)
        self.addCleanup(manager.shutdown)
        access=manager.create_and_open('Protected','Synthetic-Password42!','EUR')
        with manager._engine_lock:
            self.assertFalse(manager.try_expire())
        clock[0]=900
        self.assertTrue(manager.try_expire())
        self.refused('session.expired',lambda:manager.activity(access.session.session_id))
        self.assertTrue(manager.terminal_resources_closed())

    def test_bootstrap_is_public_materialized_readonly_and_never_opens_sqlite(self):
        self.manager.create_and_open('Synthetic',None,'CHF')
        before={p.name:p.read_bytes() for p in self.lock.profiles_dir.iterdir()}
        with patch.object(storage,'open_database',side_effect=AssertionError('bootstrap opened SQLite')):
            data=self.manager.public_bootstrap()
        self.assertEqual(data['preferences'],{'theme':'system','language':'system', "sidebar_collapsed": False})
        self.assertEqual(data['profiles'][0]['currency_code'],'CHF')
        self.assertEqual(set(data['profiles'][0]),{'id','name','status','currency_code','created_at','protected','has_avatar'})
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.lock.profiles_dir.iterdir()})
        json.dumps(data,allow_nan=False)

    def test_preferences_read_only_valid_invalid_missing_and_unreadable(self):
        path=self.lock.data_dir/'preferences.json'
        for raw,expected in [(b'{bad',{'theme':'system','language':'system', "sidebar_collapsed": False}),
            (json.dumps(dict(format='pecunia-preferences',format_version=1,theme='dark',language='en-GB')).encode(),
             {'theme':'dark','language':'en-GB', "sidebar_collapsed": False}),
            (b'{"format":"pecunia-preferences","format_version":true}',{'theme':'system','language':'system', "sidebar_collapsed": False})]:
            path.write_bytes(raw)
            self.assertEqual(self.manager.public_bootstrap()['preferences'],expected)
            self.assertEqual(path.read_bytes(),raw)
        with patch.object(profiles,'_read_plain_file',side_effect=PermissionError('Synthetic private path')):
            self.refused('storage.io',self.manager.public_bootstrap)


if __name__=='__main__': unittest.main()
