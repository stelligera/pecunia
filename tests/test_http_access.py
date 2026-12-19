"""Real loopback HTTP access with the pinned SQLCipher, and transport races made deterministic."""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import secrets
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from contextlib import closing
from unittest.mock import patch

from pecunia import app, backup, api, ledger, profiles, session, settings, storage
from pecunia.storage import StorageError
from pecunia.version import APP_VERSION

WAIT = 30
PASSWORD = "SyntheticHttp-42!"


class Clock:
    value = 100.0

    def __call__(self):
        return self.value


class HttpAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lock = profiles.acquire_instance_lock(Path(self.temp.name)/"private")
        self.addCleanup(self.lock.release)
        self.clock = Clock()
        self.stop = threading.Event()
        self.manager = session.SessionManager(self.lock, clock=self.clock, stop_requested=self.stop)
        self.addCleanup(self.manager.shutdown)
        self.token = secrets.token_hex(32)
        self.context = api.ApiContext(self.manager, self.stop, self.token, clock=self.clock)
        self.server = app._bind_loopback_server(self.context)
        self.server.timeout = 0.05
        self.port = self.server.server_address[1]
        self.worker_errors = []
        def serve():
            try:
                while not self.stop.is_set():
                    self.server.handle_request()
            except BaseException as error:
                self.worker_errors.append(type(error).__name__)
            finally:
                self.server.server_close()
        self.thread = threading.Thread(target=serve)
        self.thread.start()
        self.addCleanup(self.finish)

    def finish(self):
        self.stop.set()
        self.thread.join(WAIT)
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(self.worker_errors, [])

    def call(self, path, body=None, *, method="POST", token=True, session_id=None, headers=None):
        request_headers = {}
        if token: request_headers["X-Pecunia-Token"] = self.token
        if method == "POST":
            request_headers.update({"Origin":f"http://127.0.0.1:{self.port}","Content-Type":"application/json"})
        if session_id is not None: request_headers["X-Pecunia-Session"] = session_id
        if headers: request_headers.update(headers)
        raw = None if body is None and method=="GET" else body if isinstance(body,bytes) else json.dumps({} if body is None else body).encode()
        connection = http.client.HTTPConnection("127.0.0.1",self.port,timeout=5)
        try:
            connection.request(method,path,body=raw,headers=request_headers)
            response=connection.getresponse()
            data=response.read()
            return response.status,dict(response.getheaders()),data
        finally: connection.close()

    def parsed(self,*args,**kwargs):
        status,headers,body=self.call(*args,**kwargs)
        return status,headers,json.loads(body)

    def raw(self, headers, body=b"", path="/api/presence", method="POST", *, truncate=False):
        data=(f"{method} {path} HTTP/1.1\r\n"+"\r\n".join(headers)+"\r\n\r\n").encode('latin-1')+body
        with socket.create_connection(("127.0.0.1",self.port),timeout=5) as connection:
            connection.sendall(data)
            if truncate: connection.shutdown(socket.SHUT_WR)
            chunks=[]
            while True:
                piece=connection.recv(65536)
                if not piece: break
                chunks.append(piece)
        response=b"".join(chunks)
        return int(response.split(b" ",2)[1]),response

    def raw_headers(self):
        return [f"Host: 127.0.0.1:{self.port}",f"Origin: http://127.0.0.1:{self.port}",
                f"X-Pecunia-Token: {self.token}","Content-Type: application/json","Content-Length: 2"]

    def create(self,name="Synthetic",password=None,currency="EUR"):
        status,_,response=self.parsed('/api/public/profiles/create',{'name':name,'password':password,'currency_code':currency})
        self.assertEqual(status,200)
        access=response['access']
        self.assertTrue(access['created'] and access['opened'])
        return access

    def test_idle_only_open_preserves_existing_session_without_disclosure(self):
        access = self.create()
        status, _, result = self.parsed('/api/public/open', {
            'profile_id': access['profile_id'], 'password': None, 'only_if_idle': True})
        self.assertEqual(status, 200)
        self.assertEqual(result, {'access': None})
        self.manager.execute(access['session']['session_id'], storage.read_revision)
        self.manager.close(access['session']['session_id'])
        status, _, result = self.parsed('/api/public/open', {
            'profile_id': access['profile_id'], 'password': None, 'only_if_idle': True})
        self.assertEqual(status, 200)
        self.assertTrue(result['access']['opened'])
        self.assertNotEqual(result['access']['session']['session_id'], access['session']['session_id'])

    def test_idle_only_open_flag_has_strict_type_and_still_rejects_unknown_fields(self):
        access = self.create()
        for extra in ({'only_if_idle': 1}, {'only_if_idle': None}, {'only_if_idle': 'true'},
                      {'only_if_idle': True, 'another': False}):
            status, _, result = self.parsed('/api/public/open', {
                'profile_id': access['profile_id'], 'password': None, **extra})
            self.assertEqual(status, 400)
            self.assertEqual(result['error']['code'], 'request.invalid')
        self.manager.execute(access['session']['session_id'], storage.read_revision)

    def fingerprint(self):
        return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.lock.profiles_dir.iterdir()}

    def test_root_and_closed_static_allowlist_and_security_headers(self):
        status,headers,body=self.call('/',method='GET',token=False)
        self.assertEqual(status,200)
        self.assertTrue(headers['Content-Type'].startswith('text/html'))
        self.assertEqual(int(headers['Content-Length']),len(body))
        self.assertNotIn(self.token.encode(),body)
        self.assertEqual(re.findall(rb'<script[^>]*>',body),[b'<script type="module" src="/app.js">'])
        self.assertEqual(body, (api._WEB / "index.html").read_bytes())
        self.assertNotIn(b'__TOKEN__',body)
        self.assertNotIn(b'gui-preview.js',body)
        for name,value in api.SECURITY_HEADERS.items(): self.assertEqual(headers[name],value)
        self.assertNotIn('Set-Cookie',headers)
        for path in ('/instance.json','/.local/x','/web/index.html','/pecunia/app.py','/../README.md','/%2e%2e/x','/?q=x','http://example.invalid/'):
            status,_,response=self.parsed(path,method='GET',token=False,headers={'Host':f'127.0.0.1:{self.port}'})
            self.assertEqual(status,404)
            self.assertEqual(response['error']['code'],'request.invalid')

    def test_runtime_assets_are_closed_public_and_do_not_grant_authority(self):
        for path, (_, mime) in api.STATIC_FILES.items():
            with self.subTest(path=path):
                status, headers, body = self.call(path, method="GET", token=False)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], mime)
                self.assertEqual(int(headers["Content-Length"]), len(body))
                self.assertNotIn(self.token.encode(), body)
                for name, value in api.SECURITY_HEADERS.items():
                    self.assertEqual(headers[name], value)
                # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
                # from the request line and headers, so no late body can race the server's close; a server that read the body
                # first would wait for it and the 5 s client timeout would fail the test.
                self.assertEqual(self.call(path, b"", token=False, headers={"Content-Length": "2"})[0], 405)
        for path in ("/img/arrow-down-s-line.svg", "/img/favicon.svg", "/assets/missing.svg", "/assets/database-2-line.svg", "/assets/focus-3-line.svg", "/assets/../README.md", "/assets/%2e%2e/README.md", "/select-chevron.svg", "/gui-preview.js", "/gui-preview.html", "/locales/fr.json",
                     # the unused PDF icon is removed with direct PDF export; printing uses the system dialog.
                     "/assets/file-pdf-2-line.svg",
                     "/engine-ui.js", "/engine-state.js", "/engine-accounting.js", "/engine-files.js",
                     "/locales.js", "/api.js?token=synthetic", "/_old/app.py",
                     # the former single style sheet is gone; style sheets are served only by their exact names.
                     "/style.css", "/style.css/x", "/css", "/css/", "/css/style.css", "/css/missing.css",
                     "/css/layout.css/x", "/css/LAYOUT.css", "/css/%2e%2e/index.html", "/css/..%2fapi.js", "/web/css/layout.css",
                     # modules are served only by their exact names at the root.
                     "/layout.js/x", "/LAYOUT.js", "/Layout.js", "/web/layout.js", "/css/layout.js", "/layout.mjs",
                     "/.git/config", "/new/", "/tests/gui_runtime_worker.py",
                     # only the registry and the registered catalogues are served.
                     "/locales/es.json", "/locales/de.json", "/locales/IT.json", "/locales/it.JSON", "/locales/",
                     "/locales", "/locales/languages.json/", "/locales/%2e%2e/style.css", "/locales/..%2fapi.js",
                     "/locales/it.json?x=1", "/web/locales/languages.json",
                     # Old short catalogue names are gone (no alias); wrong case and unregistered tags are not served.
                     "/locales/it.json", "/locales/en.json", "/locales/it-it.json", "/locales/IT-IT.json",
                     "/locales/fi-FI.json", "/locales/en-US.json", "/locales/it-IT.JSON", "/locales/it-IT.json/",
                     "/locales/it-IT", "/locales/%69t-IT.json", "/locales/..%2fit-IT.json"):
            with self.subTest(path=path):
                self.assertEqual(self.call(path, method="GET", token=False)[0], 404)
        self.assertEqual(self.call("/api/public/bootstrap", method="GET", token=False)[0], 403)
        self.assertEqual(self.call("/api/state?year=2026", method="GET", token=False)[0], 403)

    def test_real_one_use_handshake_and_no_session_delivery(self):
        code=self.context.issue_launch_code()
        status,_,data=self.parsed('/api/public/handshake',{'code':code},token=False)
        self.assertEqual(status,200)
        self.assertEqual(set(data),{'token'})
        self.assertTrue(data['token']==self.token and data['token']!=code)
        for wrong in (code,'0'*64,'\u00e9'*64,''):
            status,_,data=self.parsed('/api/public/handshake',{'code':wrong},token=False)
            self.assertEqual(status,403)
            self.assertEqual(data['error']['code'],'auth.launch_code')

    def test_simultaneous_handshakes_deliver_at_most_once(self):
        code=self.context.issue_launch_code(); barrier=threading.Barrier(3);results=[]
        def request():
            barrier.wait(WAIT)
            results.append(self.parsed('/api/public/handshake',{'code':code},token=False)[0])
        workers=[threading.Thread(target=request) for _ in range(2)]
        for worker in workers:worker.start()
        barrier.wait(WAIT)
        for worker in workers:worker.join(WAIT);self.assertFalse(worker.is_alive())
        self.assertEqual(sorted(results),[200,403])

    def test_code_expiry_capacity_and_stop_barriers(self):
        first=self.context.issue_launch_code();self.clock.value+=59
        self.assertEqual(self.parsed('/api/public/handshake',{'code':first},token=False)[0],200)
        expired=self.context.issue_launch_code();self.clock.value+=60
        self.assertEqual(self.parsed('/api/public/handshake',{'code':expired},token=False)[0],403)
        for _ in range(api.CODE_LIMIT):self.context.issue_launch_code()
        with self.assertRaises(StorageError) as full:self.context.issue_launch_code()
        self.assertEqual(full.exception.code,'auth.launch_code')
        self.clock.value+=60
        unused=self.context.issue_launch_code()
        self.assertTrue(api.valid_credential(unused))
        self.context.request_stop()
        with self.assertRaises(StorageError) as stopping:self.context.issue_launch_code()
        self.assertEqual(stopping.exception.code,'instance.stopping')
        with self.assertRaises(StorageError) as exchange:self.context.handshake(unused)
        self.assertEqual(exchange.exception.code,'instance.stopping')
        self.context.revoke()
        self.assertEqual(self.context._codes,{})

    def test_host_origin_token_and_duplicate_headers_refuse_without_contact(self):
        original=self.context._last_contact; self.clock.value+=1
        base=self.raw_headers()
        cases=[base[1:],['Host: localhost:'+str(self.port),*base[1:]],base+[base[0]],
               ['Host: 127.0.0.1:'+str(self.port+1),*base[1:]],
               [base[0],*base[2:]], [base[0],'Origin: null',*base[2:]],base+[base[1]],
               [base[0],'Origin: http://foreign.invalid',*base[2:]],
               [*base[:2],'X-Pecunia-Token: invalid',*base[3:]], [*base[:2],*base[3:]],base+[base[2]],
               [*base[:2],'X-Pecunia-Token: '+('\u00e9'*64),*base[3:]],
               base+['X-Pecunia-Session: x','X-Pecunia-Session: y']]
        for index,headers in enumerate(cases):
            with self.subTest(case=index):
                status,response=self.raw(headers)  # body declared, never sent (TEST-HTTP-EARLY-REJECT-10053)
                self.assertEqual(status,400 if index==len(cases)-1 else 403)
                self.assertTrue(self.token.encode() not in response)
                self.assertEqual(self.context._last_contact,original)

    def test_framing_media_type_limits_and_truncated_body(self):
        base=self.raw_headers();original=self.context._last_contact;self.clock.value+=1
        cases=[(base+['Content-Length: 2'],400),(base[:-1]+['Content-Length: -1'],400),
               (base[:-1]+['Content-Length: x'],400),(base[:-1],400),
               (base[:-1]+['Content-Length: 1048577'],413),
               (base+['Transfer-Encoding: chunked'],400),(base+['Content-Encoding: gzip'],400),
               (base+['Expect: 100-continue'],400),
               ([*base[:3],'Content-Type: text/plain',base[-1]],415)]
        # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
        # from the request line and headers, so no late body can race the server's close; a server that read the body
        # first would wait for it and the 5 s client timeout would fail the test.
        for index,(headers,expected) in enumerate(cases):
            with self.subTest(case=index):self.assertEqual(self.raw(headers)[0],expected)
        self.assertEqual(self.raw(base[:-1]+['Content-Length: 5'],b'{}',truncate=True)[0],400)
        self.assertEqual(self.context._last_contact,original)

    def test_json_strict_schema_utf8_nested_duplicates_and_nonfinite(self):
        for body in (b'[]',b'{',b'{"a":1,"a":2}',b'{"nested":{"a":1,"a":2}}',b'{"a":NaN}',
                     b'{"a":Infinity}',b'\xff',b'{"x":1}',b'{"name":false,"password":null,"currency_code":"EUR"}',
                     b'{"name":"x","password":null}',b'{"name":"\\ud800","password":null,"currency_code":"EUR"}'):
            status,_,data=self.parsed('/api/public/profiles/create',body)
            self.assertEqual(status,400)
            self.assertEqual(data['error']['code'],'request.invalid')
        self.assertEqual(profiles.list_profiles(self.lock),[])

    def test_actual_json_limit_and_deep_json_refusal(self):
        payload=b'{}'+b' '*(api.MAX_JSON_BYTES-2)
        self.assertEqual(self.parsed('/api/presence',payload)[0],200)
        nested=b'{"x":'+b'['*2000+b'0'+b']'*2000+b'}'
        status,_,response=self.parsed('/api/presence',nested)
        self.assertEqual(status,400)
        self.assertEqual(response['error']['code'],'request.invalid')

    def test_get_bodies_foreign_origin_unsupported_methods_and_parser_errors(self):
        # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
        # from the request line and headers, so no late body can race the server's close; a server that read the body
        # first would wait for it and the 5 s client timeout would fail the test.
        status,_,_=self.call('/api/public/bootstrap',b'',method='GET',headers={'Content-Length':'1'})
        self.assertEqual(status,400)
        status,_,_=self.call('/',method='GET',token=False,headers={'Origin':'http://foreign.invalid'})
        self.assertEqual(status,403)
        status,headers,body=self.call('/',method='HEAD',token=False)
        self.assertEqual(status,405);self.assertEqual(body,b'')
        self.assertEqual(self.raw([f'Host: 127.0.0.1:{self.port}'],path='/',method='PUT')[0],405)
        self.assertEqual(self.raw([f'Host: 127.0.0.1:{self.port}'],path='//',method='GET')[0],404)
        self.assertEqual(self.raw(self.raw_headers(),path='//api/presence')[0],404)  # body declared, never sent
        with socket.create_connection(('127.0.0.1',self.port),timeout=5) as connection:
            connection.sendall(b'bad request\r\n\r\n')
            raw=connection.recv(65536)
        self.assertTrue(b'<!DOCTYPE HTML>' not in raw and b'bad request' not in raw)

    def test_native_plain_and_protected_access_all_currencies_and_bootstrap(self):
        sessions=[]
        for index,currency in enumerate(('EUR','USD','GBP','CHF')):
            access=self.create('Profile '+str(index),PASSWORD if index%2 else None,currency)
            sessions.append(access['session']['session_id'])
            self.assertEqual(access['backup_due'],False)
            self.assertEqual(self.manager.execute(sessions[-1],storage.read_revision),0)
        status,_,data=self.parsed('/api/public/bootstrap',method='GET')
        self.assertEqual(status,200);self.assertEqual(len(data['profiles']),4)
        self.assertEqual(APP_VERSION, '1.0.0')
        self.assertEqual(data['app_version'], APP_VERSION)
        self.assertEqual(set(data), {'profiles','preferences','app_version','about'})
        self.assertEqual(set(data['about']), {'distribution','donation_url','website_url','update_check_automatic'})
        self.assertEqual(data['about']['website_url'], 'https://stelligera.eu/')
        self.assertIs(data['about']['update_check_automatic'], False)
        self.assertTrue(all(token not in json.dumps(data) for token in sessions))
        self.assertEqual({p['currency_code'] for p in data['profiles']},{'EUR','USD','GBP','CHF'})
        self.assertTrue(all('path' not in p for p in data['profiles']))

    def test_native_wrong_password_and_failed_switch_preserve_profile_files(self):
        access=self.create(password=PASSWORD);before=self.fingerprint()
        self.clock.value+=5
        status,_,data=self.parsed('/api/public/open',{'profile_id':access['profile_id'],'password':'WrongSynthetic-42!'})
        self.assertEqual(status,403);self.assertEqual(data['error']['code'],'profile.credentials')
        self.assertEqual(self.fingerprint(),before)
        self.assertEqual(self.context._last_contact,self.clock.value)
        self.assertIsNone(self.manager.state().profile_id)

    def test_native_session_switch_required_stale_close_and_activity(self):
        first=self.create();second=self.create('Other')
        token=second['session']['session_id']
        for invalid,code in ((None,'session.required'),(first['session']['session_id'],'session.stale'),('x','session.stale')):
            for path in ('/api/session/activity','/api/session/close'):
                status,_,data=self.parsed(path,session_id=invalid)
                self.assertEqual(status,409);self.assertEqual(data['error']['code'],code)
        self.assertEqual(self.parsed('/api/session/activity',session_id=token)[0],200)
        self.assertEqual(self.parsed('/api/session/close',session_id=token)[0],200)
        self.assertIsNone(self.manager.state().profile_id)

    def test_domain_refusals_and_problem_profile_bootstrap_preserve_files(self):
        self.create('Existing')
        before=self.fingerprint()
        cases=[('/api/public/profiles/create',{'name':'Other','password':'bad password','currency_code':'EUR'},'password.policy'),
               ('/api/public/profiles/create',{'name':'Existing','password':None,'currency_code':'EUR'},'profile.name_conflict'),
               ('/api/public/open',{'profile_id':'0'*32,'password':None},'profile.unavailable')]
        for path,body,code in cases:
            status,_,response=self.parsed(path,body)
            self.assertEqual(status,400);self.assertEqual(response['error']['code'],code)
            self.assertEqual(self.fingerprint(),before)
        incompatible=profiles.create_profile(self.lock,'Incompatible',None,'EUR')
        with closing(profiles.open_profile(self.lock,incompatible.id,None)) as c:c.execute('PRAGMA user_version=2')
        before=self.fingerprint()
        status,_,response=self.parsed('/api/public/open',{'profile_id':incompatible.id,'password':None})
        self.assertEqual(status,400);self.assertEqual(response['error']['code'],'profile.incompatible')
        self.assertEqual(self.fingerprint(),before)
        unavailable=profiles.create_profile(self.lock,'Unavailable',None,'EUR')
        (self.lock.profiles_dir/(unavailable.id+'.db')).unlink()  # own synthetic missing-file fixture
        damaged=profiles.create_profile(self.lock,'Damaged JSON',None,'EUR')
        (self.lock.profiles_dir/(damaged.id+'.json')).write_bytes(b'not JSON')
        before=self.fingerprint()
        status,_,response=self.parsed('/api/public/bootstrap',method='GET')
        self.assertEqual(status,200)
        states={p['id']:p['status'] for p in response['profiles']}
        self.assertEqual(states[unavailable.id],'unavailable')
        self.assertEqual(states[damaged.id],'damaged')
        self.assertEqual(self.fingerprint(),before)

    def test_partial_confirmed_create_is_not_hidden_or_retried(self):
        with patch.object(self.manager,'_open',side_effect=StorageError('storage.io','Synthetic opening failure')):
            status,_,data=self.parsed('/api/public/profiles/create',{'name':'Created','password':None,'currency_code':'EUR'})
        access=data['access']
        self.assertEqual(status,409)
        self.assertTrue(access['created'] and not access['opened'])
        self.assertIsNone(access['session']);self.assertEqual(access['error_code'],'storage.io')
        self.assertEqual([p.id for p in profiles.list_profiles(self.lock)],[access['profile_id']])

    def test_due_information_and_unknown_consultation_never_run_backup(self):
        access=self.create();token=access['session']['session_id']
        absent=Path(self.temp.name)/'not-created'
        self.manager.execute(token,lambda c:backup.save_backup_settings(c,auto_enabled=True,
            frequency='daily',copies=3,folder=str(absent)),user_activity=False)
        with patch.object(backup,'run_auto_backup',side_effect=AssertionError('Opening must not run backup')):
            status,_,response=self.parsed('/api/public/open',{'profile_id':access['profile_id'],'password':None})
        self.assertEqual(status,200);self.assertIs(response['access']['backup_due'],True)
        self.manager.execute(response['access']['session']['session_id'],lambda c:c.execute(
            'UPDATE backup_settings SET last_success_at=?',
            (backup._auto_now().strftime('%Y-%m-%dT%H:%M:%SZ'),)).rowcount,user_activity=False)
        status,_,response=self.parsed('/api/public/open',{'profile_id':access['profile_id'],'password':None})
        self.assertEqual(status,200);self.assertIs(response['access']['backup_due'],False)
        with patch.object(backup,'is_auto_backup_due',side_effect=StorageError('internal','Synthetic consultation failure')):
            status,_,response=self.parsed('/api/public/open',{'profile_id':access['profile_id'],'password':None})
        self.assertEqual(status,409)
        self.assertTrue(response['access']['opened'])
        self.assertIsNone(response['access']['backup_due'])
        self.assertIsNotNone(response['access']['session'])
        self.assertFalse(absent.exists())
        self.assertEqual(self.manager.execute(response['access']['session']['session_id'],storage.read_revision),0)

    def test_opened_then_revoked_access_never_transports_old_token(self):
        access=self.create();read=backup.read_backup_settings
        def close_after_read(connection):
            result=read(connection)
            connection.close()
            return result
        with patch.object(backup,'read_backup_settings',side_effect=close_after_read):
            status,_,response=self.parsed('/api/public/open',{'profile_id':access['profile_id'],'password':None})
        self.assertEqual(status,409)
        self.assertTrue(response['access']['opened'])
        self.assertIsNone(response['access']['session'])
        self.assertIsNone(self.manager.state().profile_id)

    def test_lost_socket_after_confirmed_create_never_compensates_or_retries(self):
        native_send=api.RequestHandler._send
        def disconnect(handler,status,body,content_type):
            if status==200 and b'"created":true' in body:
                handler.connection.shutdown(socket.SHUT_RDWR)
            native_send(handler,status,body,content_type)
        with patch.object(api.RequestHandler,'_send',disconnect):
            with self.assertRaises((http.client.RemoteDisconnected,ConnectionResetError)):
                self.call('/api/public/profiles/create',{'name':'Lost response','password':None,'currency_code':'EUR'})
        entries=profiles.list_profiles(self.lock)
        self.assertEqual(len(entries),1)
        self.assertEqual(self.manager.state().profile_id,entries[0].id)
        self.assertEqual(self.manager.execute(self.manager._token,storage.read_revision),0)

    def test_bootstrap_is_public_metadata_without_database_open(self):
        access=self.create();self.manager.close(access['session']['session_id'])
        with patch.object(storage,'open_database',side_effect=AssertionError('Bootstrap must not open DB')):
            status, _, data = self.parsed('/api/public/bootstrap',method='GET')
            self.assertEqual(status, 200)
            self.assertEqual(data['app_version'], APP_VERSION)

    def test_presence_and_bootstrap_do_not_renew_protected_activity(self):
        access=self.create(password=PASSWORD);token=access['session']['session_id'];admitted=self.manager._last_activity
        for _ in range(9):
            self.clock.value+=100
            self.assertEqual(self.parsed('/api/presence')[0],200)
            self.assertEqual(self.parsed('/api/public/bootstrap',method='GET')[0],200)
            self.context.check_timers()
        self.assertFalse(self.stop.is_set())
        self.assertEqual(self.manager._last_activity,admitted)
        status,_,data=self.parsed('/api/session/activity',session_id=token)
        self.assertEqual(status,409);self.assertEqual(data['error']['code'],'session.expired')

    def test_absence_threshold_and_suspension_restart_only_absence(self):
        access=self.create(password=PASSWORD);token=access['session']['session_id']
        code=self.context.issue_launch_code()
        self.clock.value+=901
        self.context.check_timers()
        self.assertFalse(self.stop.is_set())
        self.assertIsNone(self.manager.state().profile_id)
        self.assertEqual(self.parsed('/api/public/handshake',{'code':code},token=False)[0],403)
        last=self.context._last_contact
        for _ in range(5):
            self.clock.value+=100;self.context.check_timers()
        self.clock.value=last+599;self.context.check_timers();self.assertFalse(self.stop.is_set())
        self.clock.value=last+600;self.context.check_timers();self.assertTrue(self.stop.is_set())

    def test_presence_while_native_engine_lock_held_and_nonblocking_timer(self):
        access=self.create();token=access['session']['session_id']
        entered,release=threading.Event(),threading.Event();errors=[]
        def work():
            try:
                def operation(c):
                    def update(db):
                        db.execute('UPDATE meta SET lock_minutes=30')
                        entered.set()
                        if not release.wait(WAIT):raise AssertionError('checkpoint release missing')
                    return storage.write(c,0,update)
                self.manager.execute(token,operation)
            except BaseException as error:errors.append(type(error).__name__)
        worker=threading.Thread(target=work);worker.start();self.assertTrue(entered.wait(WAIT))
        try:
            self.assertEqual(self.parsed('/api/presence')[0],200)
            self.context.check_timers()
            self.assertFalse(self.stop.is_set())
        finally:
            release.set();worker.join(WAIT)
        self.assertFalse(worker.is_alive());self.assertEqual(errors,[])
        self.assertEqual(self.manager.execute(token,storage.read_revision),1)

    def _queued_http_during_financial_write(self,rollback):
        access=self.create(password=PASSWORD,currency='CHF');token=access['session']['session_id']
        self.manager.execute(token,lambda c:settings.save_settings(c,0,product_layout=settings.ProductLayout(
            groups=[],ungrouped_products=[settings.ProductInput(name='Cash',type='cash')],ungrouped_position=0)))
        product_id=self.manager.execute(token,lambda c:c.execute('SELECT id FROM products').fetchone()[0])
        entered,release,queued=threading.Event(),threading.Event(),threading.Event()
        financial_results=[];errors=[];responses=[];metadata_reads=[]
        primary=StorageError('data.invalid','Synthetic financial rollback')
        write=storage.write;read=self.manager._public_bootstrap
        class ObservedLock:
            """Observe a failed native acquisition, without replacing the lock."""
            def __init__(self,native):self.native=native
            def acquire(self,blocking=True,timeout=-1):
                if not blocking:return self.native.acquire(False)
                if self.native.acquire(False):return True
                queued.set()
                return self.native.acquire(blocking,timeout)
            def release(self):self.native.release()
            def __enter__(self):self.acquire();return self
            def __exit__(self,*args):self.release()
        observed=ObservedLock(self.manager._engine_lock)
        def held_write(c,revision,operation):
            def inside(db):
                operation(db)
                entered.set()
                if not release.wait(WAIT):raise AssertionError('Financial checkpoint release missing')
                if rollback:raise primary
            return write(c,revision,inside)
        def finance():
            try:
                financial_results.append(self.manager.execute(token,lambda c:ledger.save_movement(c,1,
                    product_id=product_id,kind='expense',amount_minor=25,date='2026-11-28',description='Held expense')))
            except BaseException as error:errors.append(error)
        def metadata():
            metadata_reads.append(True)
            return read()
        def bootstrap():
            try:responses.append(self.parsed('/api/public/bootstrap',method='GET'))
            except BaseException as error:errors.append(error)
        writer=threading.Thread(target=finance);reader=threading.Thread(target=bootstrap)
        with patch.object(storage,'write',side_effect=held_write), \
             patch.object(self.manager,'_engine_lock',observed), \
             patch.object(self.manager,'_public_bootstrap',side_effect=metadata):
            writer.start()
            try:
                self.assertTrue(entered.wait(WAIT))
                reader.start();self.assertTrue(queued.wait(WAIT))
                self.assertEqual(self.parsed('/api/presence')[0],200)
                self.context.check_timers()
                self.assertEqual(self.parsed('/api/app/exit')[0],202)
                self.assertEqual(metadata_reads,[])
            finally:
                release.set();writer.join(WAIT)
                if reader.ident is not None:reader.join(WAIT)
        self.assertFalse(writer.is_alive() or reader.is_alive())
        if rollback:
            self.assertEqual(len(errors),1);self.assertIs(errors[0],primary)
            self.assertEqual(financial_results,[])
        else:
            self.assertEqual(errors,[])
            self.assertEqual(financial_results[0].revision,2)
        self.assertEqual(responses[0][0],503)
        self.assertEqual(responses[0][2]['error']['code'],'instance.stopping')
        self.assertEqual(metadata_reads,[])
        with closing(profiles.open_profile(self.lock,access['profile_id'],PASSWORD)) as c:
            self.assertEqual(c.execute('SELECT amount_minor FROM transactions').fetchall(),[] if rollback else [(-25,)])
            self.assertEqual(storage.read_revision(c),1 if rollback else 2)
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchall(),[('ok',)])
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(),[])
            self.assertEqual(c.execute('PRAGMA cipher_integrity_check').fetchall(),[])

    def test_real_http_bootstrap_queued_before_exit_cannot_enter_after_native_commit(self):
        self._queued_http_during_financial_write(False)

    def test_real_http_bootstrap_queued_before_exit_cannot_enter_after_native_rollback(self):
        self._queued_http_during_financial_write(True)

    def test_rejected_requests_never_refresh_and_silent_socket_does_not_block_presence(self):
        before=self.context._last_contact;self.clock.value+=10
        # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
        # from the request line and headers, so no late body can race the server's close; a server that read the body
        # first would wait for it and the 5 s client timeout would fail the test.
        self.assertEqual(self.parsed('/api/presence',b'',token=False,headers={'Content-Length':'2'})[0],403)
        self.assertEqual(self.context._last_contact,before)
        with socket.create_connection(('127.0.0.1',self.port),timeout=5):
            self.assertEqual(self.parsed('/api/presence')[0],200)

    def test_internal_error_sentinel_never_reflected(self):
        sentinel='PRIVATE-SYNTHETIC-HTTP-SQL-PATH'
        with patch.object(self.manager,'public_bootstrap',side_effect=RuntimeError(sentinel)):
            status,headers,body=self.call('/api/public/bootstrap',method='GET')
        self.assertEqual(status,500)
        self.assertTrue(sentinel.encode() not in body and self.token.encode() not in body)
        self.assertEqual(json.loads(body)['error'],{'code':'internal','field':None,'params':{}})

    def test_confirmed_create_response_survives_stop_after_admission(self):
        native=self.manager.create_and_open
        def create(*args,**kwargs):
            result=native(*args,**kwargs)
            self.stop.set()
            return result
        with patch.object(self.manager,'create_and_open',side_effect=create):
            status,_,response=self.parsed('/api/public/profiles/create',{'name':'Confirmed','password':None,'currency_code':'EUR'})
        self.assertEqual(status,200);self.assertTrue(response['access']['created'])


    def test_backup_settings_refuse_a_destination_whose_backup_file_cannot_exist(self):
        from tests.test_auto_backup import classic_path_limit, folder_of_length
        session_id = self.create('Synthetic')['session']['session_id']
        def save(folder):
            return self.parsed('/api/backups/settings', {'auto_enabled': True, 'frequency': 'daily', 'copies': 3,
                                                         'folder': folder}, session_id=session_id)
        status, _, data = save(None)
        self.assertEqual(status, 200)
        before = self.manager.execute(session_id, backup.read_backup_settings)
        # "backup_synthetic_<date>_<time>.pecunia" is 40 characters: this folder puts its path at 260.
        beyond = folder_of_length(Path(self.temp.name) / 'too-long', 260 - 1 - 40, create=False)
        status, _, data = save(str(beyond))
        if classic_path_limit(Path(self.temp.name)):
            self.assertEqual((status, data['error']['code']), (400, 'backup.destination_too_long'))
            self.assertNotIn(str(beyond), json.dumps(data))
            self.assertEqual(self.manager.execute(session_id, backup.read_backup_settings), before)
        else:
            self.assertEqual((status, data['backup_settings']['folder']), (200, str(beyond)))
        self.assertFalse((Path(self.temp.name) / 'too-long').exists())

    def test_listen_backlog_holds_a_burst_of_pending_loopback_connections(self):
        # A page opens bursts of connections (every POST closes its own). The real
        # bound server is deliberately not serving here: nothing accepts, so the result depends only
        # on the listen backlog, not on how fast this PC runs. With the library default of 5,
        # connections beyond the queue are refused.
        server = app._bind_loopback_server(self.context)
        self.addCleanup(server.server_close)
        self.assertEqual(server.request_queue_size, 128)
        host, port = server.server_address
        burst = 32  # well above the old default, well below the requested queue
        clients = []
        try:
            for _ in range(burst):
                clients.append(socket.create_connection((host, port), timeout=WAIT))
            server.socket.settimeout(WAIT)
            for _ in range(burst):
                accepted, _address = server.socket.accept()
                accepted.close()
        finally:
            for client in clients:
                client.close()
        self.assertEqual(len(clients), burst)

    def test_served_style_sheets_are_exactly_the_sheets_index_links(self):
        sheets = {path.name for path in (api._WEB / "css").glob("*.css")}
        routes = {path for path, (_, mime) in api.STATIC_FILES.items() if mime.startswith("text/css")}
        self.assertEqual(routes, {"/css/" + name for name in sheets})
        self.assertTrue(all(api.STATIC_FILES[route][0] == route.removeprefix("/") for route in routes))
        html = (api._WEB / "index.html").read_text(encoding="utf-8")
        linked = re.findall(r'<link rel="stylesheet" href="([^"]+)">', html)
        self.assertEqual(sorted(linked), sorted(routes))
        self.assertEqual(len(linked), len(set(linked)))

    def test_served_modules_are_exactly_the_modules_of_the_web_folder(self):
        modules = {path.name for path in api._WEB.glob("*.js")}
        routes = {path for path, (_, mime) in api.STATIC_FILES.items() if mime.startswith("text/javascript")}
        self.assertEqual(routes, {"/" + name for name in modules})
        self.assertTrue(all(api.STATIC_FILES[route][0] == route.removeprefix("/") for route in routes))

    def test_the_windows_icon_is_a_build_input_and_is_not_served(self):
        self.assertTrue((api._WEB / 'assets' / 'pecunia.ico').is_file())
        self.assertNotIn('/assets/pecunia.ico', api.STATIC_FILES)
        status, _, _ = self.call('/assets/pecunia.ico', method='GET', token=False)
        self.assertEqual(status, 404)

    def test_selected_remix_icons_are_pinned_inert_svg_bytes(self):
        from xml.etree import ElementTree
        assets = {path.name for path in (api._WEB / 'assets').glob('*.svg')}
        allowed = {path.removeprefix('/assets/') for path in api.STATIC_FILES if path.startswith('/assets/')}
        self.assertEqual(allowed, assets)
        notices = (api._WEB.parent / 'licenses' / 'README.md').read_text(encoding='utf-8')
        attributed = {name + '.svg' for name in re.findall(r'^\| ([a-z0-9-]+) \| icons/', notices, re.M)}
        self.assertEqual(attributed, assets - {'favicon.svg', 'logo-light.svg', 'logo-dark.svg', 'eu-flag.svg'})
        expected = {
            "search-line.svg":"e36fd9d602a25425c6c2288005ef5a413eec710f9718bd01dbfd81cb4d6b5c19",
            "bank-line.svg":"c364343ceb9e8a497c00f917eff89c50d205a167bd425b5aa3ce005b841866ea",
            "cash-line.svg":"9969f972d291e211a48a9d4096c10ab67adddf39d8b31ce7dce8d045776473d9",
            "list-view.svg":"819f78d394601fa5b060fe541d05d02e66d73cb8a6f878b4397d453230a2cf33",
        }
        for name, digest in expected.items():
            with self.subTest(name=name):
                status, headers, body = self.call('/assets/' + name, method='GET', token=False)
                self.assertEqual(status, 200)
                self.assertEqual(headers['Content-Type'], 'image/svg+xml')
                self.assertEqual(hashlib.sha256(body).hexdigest(), digest)
                self.assertNotIn(b'<!', body)
                root = ElementTree.fromstring(body)
                self.assertEqual(root.get('viewBox'), '0 0 24 24')
                self.assertEqual(root.get('fill'), 'currentColor')
                for node in root.iter():
                    self.assertIn(node.tag, {'{http://www.w3.org/2000/svg}svg', '{http://www.w3.org/2000/svg}path'})
                    self.assertFalse(any(key.lower().startswith('on') or key.endswith('href') for key in node.attrib))


    def test_local_typefaces_and_owner_logos_are_exact_closed_public_assets(self):
        expected = {
            '/fonts/InterVariable.woff2': ('font/woff2', '693b77d4f32ee9b8bfc995589b5fad5e99adf2832738661f5402f9978429a8e3'),
            '/fonts/Literata[opsz,wght].woff2': ('font/woff2', '5e50643479bee69e0204164602f830502b0db42bbc29da83edc9980df17e34df'),
            '/assets/logo-light.svg': ('image/svg+xml', 'e8d9925eebdec7a774814576644dde08c317b0bb1bfa8ecb6d675389ba9345c2'),
            '/assets/logo-dark.svg': ('image/svg+xml', '22202891ff71e40e135618f7e7094b7cc2d404eb6c1231367c26c008b3eb237e'),
        }
        before = self.fingerprint()
        for path, (mime, digest) in expected.items():
            with self.subTest(path=path):
                status, headers, body = self.call(path, method='GET', token=False)
                self.assertEqual(status, 200)
                self.assertEqual(headers['Content-Type'], mime)
                self.assertEqual(int(headers['Content-Length']), len(body))
                self.assertEqual(hashlib.sha256(body).hexdigest(), digest)
                if mime == 'font/woff2': self.assertEqual(body[:4], b'wOF2')
                for name, value in api.SECURITY_HEADERS.items(): self.assertEqual(headers[name], value)
                self.assertIn("font-src 'self'", headers['Content-Security-Policy'])
                self.assertNotIn(self.token.encode(), body)
                # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
                # from the request line and headers, so no late body can race the server's close; a server that read the body
                # first would wait for it and the 5 s client timeout would fail the test.
                self.assertEqual(self.call(path, b'', method='POST', token=False, headers={'Content-Length': '2'})[0], 405)
        directives = dict(item.strip().split(' ', 1) for item in api.SECURITY_HEADERS['Content-Security-Policy'].split(';') if item.strip())
        self.assertEqual(directives['font-src'], "'self'")
        for path in ('/fonts/absent.woff2', '/fonts/../pecunia/api.py', '/fonts/%2e%2e/README.md',
                     '/fonts/%252e%252e/README.md', '/fonts/InterVariable.woff2/extra',
                     '/fonts/InterVariable.woff2?download=1', '/fonts/LICENSE.txt', '/fonts/.local/private.db'):
            with self.subTest(path=path):
                self.assertEqual(self.call(path, method='GET', token=False)[0], 404)
        self.assertEqual(self.parsed('/api/state?year=2026', method='GET', token=False)[0], 403)
        self.assertEqual(self.fingerprint(), before)


if __name__=='__main__':unittest.main()
