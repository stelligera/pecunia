"""Real loopback accounting requests, over the fixture of tests/test_http_profile_api.py."""
from __future__ import annotations

import http.client
import json
import subprocess
import threading
import unittest
from datetime import date,timedelta
from types import SimpleNamespace
from unittest.mock import patch

from pecunia import api,ledger,plans,profiles,session,settings,storage
from pecunia.storage import StorageError
from tests import test_http_profile_api as fixtures
from tests.test_profile_protection import oracle_profile
from tests.test_session import snapshot,ObservedLock

DAY=date(2026,11,28)
WAIT=30


class AccountingHttpTests(unittest.TestCase):
    setUp=fixtures.ProfileApiHttp.setUp
    finish=fixtures.ProfileApiHttp.finish
    call=fixtures.ProfileApiHttp.call
    raw=fixtures.ProfileApiHttp.raw
    raw_headers=fixtures.ProfileApiHttp.raw_headers
    parsed=fixtures.ProfileApiHttp.parsed
    create=fixtures.ProfileApiHttp.create
    open=fixtures.ProfileApiHttp.open
    state=fixtures.ProfileApiHttp.state

    def seed(self,protected=False):
        profile,token=self.create(password=fixtures.PASSWORD if protected else None)
        self.profile_id,self.sid=profile,token
        body={"expected_revision":0,"product_layout":{"groups":[{"name":"Accounts","products":[
            {"name":"A","type":"checking","opening_date":"2026-01-01","opening_balance_minor":10000},
            {"name":"B","type":"cash"}]}],"ungrouped_products":[{"name":"C","type":"wallet"}],"ungrouped_position":1},
            "categories":[{"name":"Casa"},{"name":"Coffee"}]}
        status,_,result=self.parsed('/api/settings/save',body,session_id=self.sid)
        self.assertEqual(status,200,result)
        data=self.state(self.sid)[2]['state']['settings']
        self.ids={p['name']:p['id'] for g in data['product_layout']['groups'] for p in g['products']}
        self.ids.update({p['name']:p['id'] for p in data['product_layout']['ungrouped_products']})
        self.ids.update({c['name']:c['id'] for c in data['categories']})
        return self.sid

    def execute(self,operation):
        return self.manager.execute(self.sid,operation,user_activity=False)

    def revision(self):return self.execute(storage.read_revision)
    def tables(self):return self.execute(snapshot)

    def post(self,path,**body):
        if path not in ('/api/transactions/delete/preview','/api/imports/delete/preview') and 'expected_revision' not in body:
            body['expected_revision']=self.revision()
        return self.parsed(path,body,session_id=self.sid)

    def success(self,path,**body):
        status,_,result=self.post(path,**body)
        self.assertEqual(status,200,result)
        return result

    def movement(self,product='A',amount=-100,day=None,**extra):
        return self.success('/api/transactions/save',product_id=self.ids[product],kind='income' if amount>0 else 'expense',
            amount_minor=amount,date=(day or DAY).isoformat(),description='Synthetic Ω',**extra)['id']

    def plan(self,product='A',amount=-100,day=None,**extra):
        return self.success('/api/plans/save',operation='create',product_id=self.ids[product],
            kind='income' if amount>0 else 'expense',amount_minor=amount,date=(day or DAY).isoformat(),description='Planned',**extra)['id']

    def assert_error(self,response,code,status=400):
        actual,headers,body=response
        self.assertEqual(actual,status,body)
        self.assertEqual(body['error']['code'],code,body)
        for name,value in api.SECURITY_HEADERS.items():self.assertEqual(headers[name],value)
        return body

    def test_route_inventory_and_accounting_authority_are_exact(self):
        self.seed()
        routes={('GET',p) for p in api.GET_ROUTES}|{('POST',p) for p in api.POST_ROUTES}
        self.assertEqual(routes-{('GET','/')},fixtures.ACCESS_ROUTES|fixtures.PROFILE_ROUTES|fixtures.ACCOUNTING_ROUTES|fixtures.FILE_ROUTES|fixtures.UPDATE_ROUTES)
        self.assertIn(("POST", "/api/profile/maintenance"), fixtures.PROFILE_ROUTES)
        self.assertEqual(len(routes),63)  # 62 APIs plus the inert root
        before=self.tables()
        # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
        # from the request line and headers, so no late body can race the server's close; a server that read the body
        # first would wait for it and the 5 s client timeout would fail the test.
        def declared(method):  # a POST body is declared only; a GET keeps no body
            return {'body':b'','headers':{'Content-Length':'2'}} if method=='POST' else {}
        for method,path in fixtures.ACCOUNTING_ROUTES:
            self.assert_error(self.parsed(path,method=method,token=False,**declared(method)),'auth.token',403)
            wrong='GET' if method=='POST' else 'POST'
            self.assert_error(self.parsed(path,method=wrong,**declared(wrong)),'request.invalid',405)
        self.assert_error(self.parsed('/api/imports',method='GET'),'session.required',409)
        self.assert_error(self.parsed('/api/transactions/save',dict(expected_revision=self.revision(),product_id=self.ids['A'],
            kind='expense',amount_minor=-1,date=DAY.isoformat(),description='x'),session_id='0'*64),'session.stale',409)
        for alias in ('/api/movements/save','/api/transfers/save/','/api/Transactions/save'):
            self.assert_error(self.parsed(alias,session_id=self.sid,**declared('POST')),'request.invalid',404)
        self.assertEqual(self.tables(),before)

    def test_strict_nested_bodies_types_discriminants_and_queries_do_not_refresh_activity(self):
        self.seed()
        before,activity=self.tables(),self.manager._last_activity
        self.clock.value+=10
        bad=[('/api/settings/save',dict(expected_revision=self.revision(),categories=[{'name':'X','extra':1}])),
            ('/api/settings/save',dict(expected_revision=self.revision(),product_layout={'groups':[],'ungrouped_products':[],'ungrouped_position':True})),
            ('/api/settings/save',dict(expected_revision=self.revision(),product_layout={'groups':[{'name':'G','products':[{'name':'P','type':'cash','currency_code':'USD'}]}],'ungrouped_products':[],'ungrouped_position':0})),
            ('/api/transactions/save',dict(expected_revision=0,product_id=self.ids['A'],kind='expense',amount_minor=True,date=DAY.isoformat(),description='x')),
            ('/api/transfers/save',dict(operation='unknown',expected_revision=0)),
            ('/api/plans/save',dict(operation='create',expected_revision=0,product_id=self.ids['A'],kind='expense',amount_minor=-1.0,date=DAY.isoformat(),description='x')),
            ('/api/plans/match',dict(expected_revision=0,planned_id='0'*32,transaction_id='1'*32,accept_differences=1)),
            ('/api/imports/delete/confirm',dict(expected_revision=0,batch_id='0'*32,as_of_date=DAY.isoformat(),confirm_modified=None))]
        for path,body in bad:self.assert_error(self.parsed(path,body,session_id=self.sid),'request.invalid')
        for path in ('/api/imports?x=1','/api/imports?'):
            self.assert_error(self.parsed(path,method='GET',session_id=self.sid),'request.invalid',404)
        for query in ('','planned_id=x&','planned_id=x&planned_id=y','planned_id=%30','planned_id=x&today=2026-01-01'):
            self.assert_error(self.parsed('/api/plans/candidates?'+query,method='GET',session_id=self.sid),'request.invalid')
        self.assertEqual(self.tables(),before)
        self.assertEqual(self.manager._last_activity,activity)

    def test_opening_calculation_uses_the_active_profile_without_writing(self):
        self.seed(True)
        self.movement(amount=28_000)
        path = "/api/settings/opening-balance/calculate"
        revision = self.revision()
        body = dict(product_id=self.ids["A"], start_date=DAY.isoformat(), reference_date=DAY.isoformat(),
                    reference_balance_minor=85_000, expected_revision=revision)
        before, activity = self.tables(), self.manager._last_activity
        self.clock.value += 10
        result = self.success(path, **body)
        self.assertEqual(result, dict(revision=revision, product_id=self.ids["A"], currency_code="EUR",
            start_date=DAY.isoformat(), reference_date=DAY.isoformat(), incoming_minor=28_000,
            outgoing_minor=0, net_minor=28_000, opening_balance_minor=57_000))
        for changes, code, field in (
            ({"reference_balance_minor": True}, "request.invalid", None),
            ({"reference_balance_minor": 2**53}, "request.invalid", None),
            ({"start_date": "2026-11-29"}, "data.invalid", "reference_date"),
            ({"product_id": "0"*32}, "data.invalid", None),
            ({"currency_code": "EUR"}, "request.invalid", None),
        ):
            response = self.assert_error(self.post(path, **{**body, **changes}), code)
            self.assertEqual(response["error"]["field"], field)
        self.assertEqual(self.tables(), before)
        self.assertEqual(self.manager._last_activity, activity)
        layout = self.state(self.sid)[2]["state"]["settings"]["product_layout"]
        product = layout["groups"][0]["products"][0]
        product.update(opening_date=DAY.isoformat(), opening_balance_minor=result["opening_balance_minor"])
        self.success("/api/settings/preview", product_layout=layout, expected_revision=revision)
        self.movement(amount=1)
        changed = self.tables()
        self.assert_error(self.post(path, **body), "data.conflict", 409)
        self.assert_error(self.post("/api/settings/save", product_layout=layout, expected_revision=revision),
                          "data.conflict", 409)
        self.assertEqual(self.tables(), changed)
        _, other_session = self.create(name="Another synthetic profile")
        self.assert_error(self.parsed(path, body, session_id=self.sid), "session.stale", 409)
        self.assert_error(self.parsed(path, {**body, "expected_revision": 0}, session_id=other_session),
                          "data.invalid")

    def test_settings_preview_and_multi_section_save_omission_null_and_empty(self):
        self.seed(True)
        before,revision=self.tables(),self.revision()
        self.clock.value+=17;activity=self.manager._last_activity
        data=self.state(self.sid)[2]['state']['settings']
        data['product_layout']['groups'][0]['products'][0]['opening_balance_minor']=12345
        data['rules']=[{'pattern':'caffè','category_id':self.ids['Coffee']}]
        data['import_models']=[dict(name='CSV synthetic',columns={'date':'Date','amount':'Amount'},description_headers=['Description'],
            currency_headers=[],sheet_names=[],header_row=None,amount_mode='signed',delimiter=';',decimal='comma',date_format='dmy')]
        with patch.object(api,'_civil_day',return_value=DAY):
            preview=self.success('/api/settings/preview',**data)['preview']
        self.assertTrue(preview['can_save'])
        self.assertEqual(preview['global_balance_delta_minor'],2345)
        self.assertEqual(self.tables(),before)
        self.assertEqual(self.manager._last_activity,activity)
        result=self.success('/api/settings/save',**data)
        self.assertEqual(result['revision'],revision+1)
        self.assertEqual(self.manager._last_activity,self.clock.value)
        saved=self.state(self.sid)[2]['state']['settings']
        self.assertEqual(len(saved['rules']),1);self.assertEqual(len(saved['import_models']),1)
        self.success('/api/settings/save',categories=None,rules=[])
        after=self.state(self.sid)[2]['state']['settings']
        self.assertEqual(after['categories'],saved['categories']);self.assertEqual(after['rules'],[])
        self.assertEqual(after['import_models'],saved['import_models'])
        self.assert_error(self.post('/api/settings/save'),'data.invalid')

    def test_settings_preview_opening_inclusion_and_future_date_independent_oracle(self):
        self.seed()
        first=self.movement(amount=1000,day=DAY-timedelta(days=3))
        second=self.movement(amount=-400,day=DAY-timedelta(days=2))
        third=self.movement(amount=2000)
        self.movement(amount=3000,day=DAY+timedelta(days=1))
        layout=self.state(self.sid)[2]['state']['settings']['product_layout']
        product=layout['groups'][0]['products'][0]
        product['opening_date']=(DAY-timedelta(days=2)).isoformat()
        self.success('/api/settings/save',product_layout=layout)
        before=self.tables()
        for opening,amount,expected,delta,included,excluded in [
            (None,None,2600,-9000,{first},set()),
            ((DAY+timedelta(days=1)).isoformat(),50000,0,-11600,set(),{second,third})]:
            product['opening_date'],product['opening_balance_minor']=opening,amount
            with patch.object(api,'_civil_day',return_value=DAY):
                value=self.success('/api/settings/preview',product_layout=layout)['preview']['opening_changes'][0]
            self.assertEqual((value['previous_balance_minor'],value['proposed_balance_minor'],value['balance_delta_minor']),(11600,expected,delta))
            self.assertEqual(set(value['included_transaction_ids']),included)
            self.assertEqual(set(value['excluded_transaction_ids']),excluded)
        self.assertEqual(self.tables(),before)

    def test_product_in_use_counts_and_whole_settings_rollback_and_category_set_null(self):
        self.seed()
        movement=self.movement(category_id=self.ids['Casa']);forecast=self.plan(category_id=self.ids['Casa'])
        data=self.state(self.sid)[2]['state']['settings']
        removed=self.ids['A']
        data['product_layout']['groups'][0]['products']=data['product_layout']['groups'][0]['products'][1:]
        before=self.tables()
        with patch.object(api,'_civil_day',return_value=DAY):
            preview=self.success('/api/settings/preview',product_layout=data['product_layout'],categories=[])['preview']
        self.assertFalse(preview['can_save'])
        self.assertEqual(preview['removed_products'],[dict(product_id=removed,movement_count=1,forecast_count=1)])
        error=self.assert_error(self.post('/api/settings/save',product_layout=data['product_layout'],categories=[]),'product.in_use')
        self.assertEqual(error['error']['params'],dict(product_id=removed,movement_count=1,forecast_count=1))
        self.assertEqual(self.tables(),before)
        self.success('/api/settings/save',categories=[])
        self.assertEqual(self.execute(lambda c:c.execute('SELECT category_id FROM transactions WHERE id=?',(movement,)).fetchone()),(None,))
        self.assertEqual(self.execute(lambda c:c.execute('SELECT category_id FROM planned WHERE id=?',(forecast,)).fetchone()),(None,))

    def test_exact_money_numeric_limits_unicode_and_rejected_internal_columns(self):
        self.seed()
        self.movement(amount=10**13,note='e\u0301 😀')
        output=self.state(self.sid)[2]['state']
        self.assertEqual(output['movements'][0]['amount_minor'],10**13)
        subprocess.run(['node','-e','const v=JSON.parse(require("fs").readFileSync(0,"utf8"));if(!Number.isSafeInteger(v.amount_minor)||v.amount_minor!==10000000000000)process.exit(1)'],
                       input=json.dumps(output['movements'][0]).encode(),check=True)
        before=self.tables()
        base=dict(expected_revision=self.revision(),product_id=self.ids['A'],kind='expense',amount_minor=-1,date=DAY.isoformat(),description='x')
        for value in (True,-1.0,'-1',-(2**53)):
            self.assert_error(self.parsed('/api/transactions/save',base|{'amount_minor':value},session_id=self.sid),'request.invalid')
        self.assert_error(self.parsed('/api/transactions/save',base|{'amount_minor':-(10**13+1)},session_id=self.sid),'data.invalid')
        self.assert_error(self.parsed('/api/transactions/save',base|{'amount_minor':1},session_id=self.sid),'data.invalid')
        for key,value in [('profile_id',self.profile_id),('import_batch_id','0'*32),('change_count',0),('import_key','0'*64),('path','PRIVATE')]:
            self.assert_error(self.parsed('/api/transactions/save',base|{key:value},session_id=self.sid),'request.invalid')
        self.assertEqual(self.tables(),before)

    def test_transfer_create_update_change_product_reverse_and_category_link_unlink(self):
        self.seed(True)
        a=self.movement(amount=-120,category_id=self.ids['Casa']);b=self.movement(product='B',amount=120,category_id=self.ids['Coffee'])
        balances=self.state(self.sid)[2]['state']['balances']['product_balances']
        pair=self.success('/api/transfers/link',a_id=a,b_id=b)
        self.assertEqual((pair['out_id'],pair['in_id']),(a,b))
        self.assertEqual(self.state(self.sid)[2]['state']['balances']['product_balances'],balances)
        self.success('/api/transfers/unlink',transfer_id=pair['transfer_id'])
        self.assertEqual(self.execute(lambda c:c.execute('SELECT category_id FROM transactions WHERE id=?',(a,)).fetchone()),(self.ids['Casa'],))
        pair=self.success('/api/transfers/save',operation='create',from_product_id=self.ids['A'],to_product_id=self.ids['B'],amount_minor=300,date=DAY.isoformat(),description='Transfer')
        self.success('/api/transfers/save',operation='update',transfer_id=pair['transfer_id'],amount_minor=400,in_date=(DAY+timedelta(days=1)).isoformat(),out_note='out',in_note='in')
        self.success('/api/transfers/save',operation='change_product',transfer_id=pair['transfer_id'],leg='in',new_product_id=self.ids['C'])
        revision=self.execute(storage.read_revision)
        self.success('/api/transfers/save',operation='update',transfer_id=pair['transfer_id'],leg='in',new_product_id=self.ids['B'],amount_minor=450,out_note='Combined')
        self.assertEqual(self.execute(storage.read_revision),revision+1)
        self.assertEqual(self.execute(lambda c:c.execute('SELECT product_id,amount_minor FROM transactions WHERE id=?',(pair['in_id'],)).fetchone()),(self.ids['B'],450))
        reversed_pair=self.success('/api/transfers/save',operation='reverse',transfer_id=pair['transfer_id'])
        self.assertNotEqual(reversed_pair['transfer_id'],pair['transfer_id'])
        self.assertEqual((reversed_pair['out_id'],reversed_pair['in_id']),(pair['in_id'],pair['out_id']))
        self.assertEqual(self.execute(lambda c:c.execute('SELECT sum(amount_minor) FROM transactions WHERE transfer_id=?',(reversed_pair['transfer_id'],)).fetchone()),(0,))

    def test_transfer_incompatibilities_and_injected_native_write_rollback(self):
        self.seed()
        first=self.movement(amount=-100,deduction_minor=10);second=self.movement(product='B',amount=100)
        before=self.tables()
        self.assert_error(self.post('/api/transfers/link',a_id=first,b_id=second),'transfer.has_deduction')
        self.assertEqual(self.tables(),before)
        self.success('/api/transactions/save',transaction_id=first,product_id=self.ids['A'],kind='expense',amount_minor=-100,date=DAY.isoformat(),description='x',deduction_minor=None)
        same=self.movement(amount=100)
        self.assert_error(self.post('/api/transfers/link',a_id=first,b_id=same),'transfer.same_product')
        unequal=self.movement(product='B',amount=101)
        self.assert_error(self.post('/api/transfers/link',a_id=first,b_id=unequal),'transfer.incompatible')
        original=ledger._insert_transfer_sides
        def failure(*args,**kwargs):
            original(*args,**kwargs)
            raise StorageError('data.invalid','PRIVATE injected transaction failure')
        before=self.tables()
        with patch.object(ledger,'_insert_transfer_sides',side_effect=failure):
            self.assert_error(self.post('/api/transfers/save',operation='create',from_product_id=self.ids['A'],to_product_id=self.ids['B'],amount_minor=15,date=DAY.isoformat(),description='x'),
                              'data.invalid')
        self.assertEqual(self.tables(),before)
        self.assertEqual(self.execute(lambda c:c.execute('PRAGMA foreign_key_check').fetchall()),[])

    def test_delete_preview_and_confirm_keep_surviving_side_and_reject_midnight_or_revision_change(self):
        self.seed()
        pair=self.success('/api/transfers/save',operation='create',from_product_id=self.ids['A'],to_product_id=self.ids['B'],amount_minor=25,date=DAY.isoformat(),description='x')
        before=self.tables()
        with patch.object(api,'_civil_day',return_value=DAY):preview=self.success('/api/transactions/delete/preview',ids=[pair['out_id']])['preview']
        self.assertEqual(self.tables(),before)
        self.assertEqual([r['id'] for r in preview['surviving_counterparts']],[pair['in_id']])
        body=dict(ids=[pair['out_id']],expected_revision=preview['revision'],as_of_date=preview['as_of_date'])
        with patch.object(api,'_civil_day',return_value=DAY+timedelta(days=1)):
            self.assert_error(self.post('/api/transactions/delete/confirm',**body),'data.conflict',409)
        self.assertEqual(self.tables(),before)
        self.assert_error(self.post('/api/transactions/delete/confirm',**(body|{'expected_revision':preview['revision']-1})),'data.conflict',409)
        with patch.object(api,'_civil_day',return_value=DAY):self.success('/api/transactions/delete/confirm',**body)
        self.assertEqual(self.execute(lambda c:c.execute('SELECT id,kind,transfer_id FROM transactions').fetchall()),[(pair['in_id'],'income',None)])
        row=self.movement(amount=-50)
        with patch.object(api,'_civil_day',return_value=DAY):
            preview=self.success('/api/transactions/delete/preview',ids=[row,pair['in_id']])['preview']
            self.success('/api/transactions/delete/confirm',ids=[row,pair['in_id']],expected_revision=preview['revision'],as_of_date=preview['as_of_date'])
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM transactions').fetchone()),(0,))

    def test_plans_candidates_manual_differences_match_update_unmatch_and_delete(self):
        self.seed()
        actual=self.movement(amount=-121,day=DAY-timedelta(days=30));other=self.movement(amount=-100)
        opposite=self.movement(amount=100);different_product=self.movement(product='B',amount=-100)
        planned=self.plan(amount=-100)
        before=self.tables();activity=self.manager._last_activity;self.clock.value+=9
        status,_,candidates=self.parsed('/api/plans/candidates?planned_id='+planned,method='GET',session_id=self.sid)
        self.assertEqual(status,200,candidates)
        self.assertEqual({r['id'] for r in candidates['candidates']},{actual,other})
        self.assertEqual(self.tables(),before);self.assertEqual(self.manager._last_activity,activity)
        self.assert_error(self.post('/api/plans/match',planned_id=planned,transaction_id=actual,accept_differences=False),'plan.match_differences')
        self.assert_error(self.post('/api/plans/match',planned_id=planned,transaction_id=opposite,accept_differences=True),'data.invalid')
        self.assert_error(self.post('/api/plans/match',planned_id=planned,transaction_id=different_product,accept_differences=True),'data.invalid')
        self.success('/api/plans/match',planned_id=planned,transaction_id=actual,accept_differences=True)
        self.success('/api/plans/save',operation='update',planned_id=planned,product_id=self.ids['A'],kind='expense',amount_minor=-99,date=DAY.isoformat(),description='Edited')
        self.assert_error(self.post('/api/plans/save',operation='update',planned_id=planned,product_id=self.ids['B'],kind='expense',amount_minor=-99,date=DAY.isoformat(),description='x'),
                          'data.invalid')
        self.success('/api/plans/unmatch',planned_id=planned)
        self.success('/api/plans/delete',planned_id=planned)
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM transactions').fetchone()),(4,))

    def test_ordinary_and_transfer_plan_confirmations_and_blocked_matched_products(self):
        self.seed(True)
        planned=self.plan(amount=200)
        result=self.success('/api/plans/confirm',operation='ordinary',planned_id=planned,date=DAY.isoformat(),amount_minor=201,description='Confirmed')
        self.assert_error(self.post('/api/plans/confirm',operation='ordinary',planned_id=planned,date=DAY.isoformat(),amount_minor=201,description='x'),'data.invalid')
        args=dict(from_product_id=self.ids['A'],to_product_id=self.ids['B'],amount_minor=33,out_date=DAY.isoformat(),
                  in_date=(DAY+timedelta(days=1)).isoformat(),out_description='Out',in_description='In')
        pair=self.success('/api/plans/save',operation='create_transfer',**args)
        self.success('/api/plans/save',operation='update_transfer',planned_id=pair['out_planned_id'],**(args|{'amount_minor':34}))
        actual=self.success('/api/plans/confirm',operation='transfer',planned_id=pair['in_planned_id'],date=DAY.isoformat(),amount_minor=34,description='Real')
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM plan_matches').fetchone()),(3,))
        self.assert_error(self.post('/api/plans/save',operation='update_transfer',planned_id=pair['out_planned_id'],**(args|{'from_product_id':self.ids['C']})),'data.invalid')
        self.success('/api/plans/unmatch',planned_id=pair['out_planned_id'])
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM plan_matches').fetchone()),(2,))
        self.success('/api/plans/delete',planned_id=pair['in_planned_id'])
        state=self.state(self.sid)[2]['state']
        self.assertEqual(len(state['movements']),3)
        self.assertEqual({r['id'] for r in state['movements']},{result['id'],actual['out_id'],actual['in_id']})
        self.assertEqual(state['balances']['global_balance_minor'],10201)

    def test_existing_movement_match_requires_explicit_drop_and_keeps_ids(self):
        self.seed()
        actual=self.movement(amount=-100);planned=self.plan(amount=-100)
        self.success('/api/plans/match',planned_id=planned,transaction_id=actual,accept_differences=False)
        base=dict(transaction_id=actual,product_id=self.ids['B'],kind='expense',amount_minor=-101,date=DAY.isoformat(),description='Changed')
        before=self.tables()
        self.assert_error(self.post('/api/transactions/save',**base),'movement.plan_match_conflict')
        self.assertEqual(self.tables(),before)
        saved=self.success('/api/transactions/save',**base,drop_plan_match=True)
        self.assertEqual(saved['id'],actual)
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM plan_matches').fetchone()),(0,))

    def test_import_batches_real_origin_modified_confirmation_and_selective_deletion(self):
        self.seed()
        entry,ids=oracle_profile(SimpleNamespace(lock_object=self.lock))
        self.sid=self.open(entry.id)
        status,_,data=self.parsed('/api/imports',method='GET',session_id=self.sid)
        self.assertEqual(status,200,data);self.assertEqual(len(data['batches']),1)
        batch=data['batches'][0];self.assertEqual((batch['remaining_count'],batch['modified_count']),(2,0))
        actual=self.execute(lambda c:c.execute('SELECT id,product_id,amount_minor,source_row,import_key FROM transactions WHERE import_batch_id=? ORDER BY source_row',(batch['id'],)).fetchone())
        saved=self.success('/api/transactions/save',transaction_id=actual[0],product_id=actual[1],kind='expense',amount_minor=actual[2]-1,date=DAY.isoformat(),description='Edited import')
        self.assertEqual(saved['id'],actual[0])
        self.assertEqual(self.execute(lambda c:c.execute('SELECT import_batch_id,source_row,import_key,change_count FROM transactions WHERE id=?',(actual[0],)).fetchone()),
                         (batch['id'],actual[3],actual[4],1))
        before=self.tables()
        with patch.object(api,'_civil_day',return_value=DAY):preview=self.success('/api/imports/delete/preview',batch_id=batch['id'])['preview']
        self.assertEqual(self.tables(),before)
        self.assertTrue(preview['needs_second_confirmation']);self.assertEqual(len(preview['modified_movements']),1)
        body=dict(batch_id=batch['id'],expected_revision=preview['effects']['revision'],as_of_date=preview['effects']['as_of_date'])
        with patch.object(api,'_civil_day',return_value=DAY):
            self.assert_error(self.post('/api/imports/delete/confirm',**body),'import.confirmation_required')
            self.assert_error(self.post('/api/imports/delete/confirm',**body,confirm_modified=False),'import.confirmation_required')
        with patch.object(api,'_civil_day',return_value=DAY+timedelta(days=1)):
            self.assert_error(self.post('/api/imports/delete/confirm',**body,confirm_modified=True),'data.conflict',409)
        self.assertEqual(self.tables(),before)
        with patch.object(api,'_civil_day',return_value=DAY):self.success('/api/imports/delete/confirm',**body,confirm_modified=True)
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM transactions').fetchone()),(7,))
        self.assertEqual(self.parsed('/api/imports',method='GET',session_id=self.sid)[2]['batches'],[])
        self.assert_error(self.post('/api/imports/delete/preview',batch_id=batch['id']),'import.batch_not_found')

    def test_two_clients_same_revision_allow_only_one_write(self):
        self.seed()
        revision=self.revision();responses=[];errors=[]
        def request(amount):
            try:responses.append(self.post('/api/transactions/save',expected_revision=revision,product_id=self.ids['A'],kind='income',amount_minor=amount,date=DAY.isoformat(),description='Race'))
            except BaseException as error:errors.append(error)
        jobs=[threading.Thread(target=request,args=(n,)) for n in (11,22)]
        for t in jobs:t.start()
        for t in jobs:t.join(WAIT);self.assertFalse(t.is_alive())
        self.assertEqual(errors,[])
        self.assertEqual(sorted(r[0] for r in responses),[200,409])
        self.assertEqual(next(r[2]['error']['code'] for r in responses if r[0]==409),'data.conflict')
        self.assertEqual(self.revision(),revision+1)
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM transactions').fetchone()),(1,))

    def test_queued_accounting_write_is_rejected_after_stop_without_database_effects(self):
        self.seed()
        before=self.tables();revision=self.revision()
        self.manager._engine_lock=observed=ObservedLock()
        result=[];errors=[]
        def request():
            try:result.append(self.parsed('/api/transactions/save',
                                          dict(expected_revision=revision,product_id=self.ids['A'],kind='income',amount_minor=1,date=DAY.isoformat(),description='Queued'),
                                          session_id=self.sid))
            except BaseException as error:errors.append(error)
        with observed:
            observed.attempted.clear();job=threading.Thread(target=request);job.start()
            self.assertTrue(observed.attempted.wait(WAIT));self.stop.set()
        job.join(WAIT);self.assertFalse(job.is_alive());self.assertEqual(errors,[])
        self.assert_error(result[0],'instance.stopping',503)
        self.assertEqual(snapshot(self.manager._connection),before)

    def test_confirmed_commit_survives_lost_response_and_final_session_boundary(self):
        self.seed()
        body=dict(expected_revision=self.revision(),product_id=self.ids['A'],kind='income',amount_minor=7,date=DAY.isoformat(),description='Lost response')
        original=api.RequestHandler._send
        def lost(handler,status,data,content_type):
            if handler.route=='/api/transactions/save' and status==200:
                handler.close_connection=True
                return  # inject connection loss after dispatch, not a physical crash
            return original(handler,status,data,content_type)
        with patch.object(api.RequestHandler,'_send',lost):
            with self.assertRaises((http.client.RemoteDisconnected,ConnectionError)):
                self.parsed('/api/transactions/save',body,session_id=self.sid)
        self.assertEqual(self.revision(),body['expected_revision']+1)
        self.assertEqual(len(self.state(self.sid)[2]['state']['movements']),1)
        self.assert_error(self.parsed('/api/transactions/save',body,session_id=self.sid),'data.conflict',409)
        original_authority=profiles._require_lock;calls=[]
        connection=self.manager._connection
        def authority(*args,**kwargs):
            calls.append(True)
            if len(calls)==2:raise StorageError('internal','PRIVATE authority sentinel')
            return original_authority(*args,**kwargs)
        body['expected_revision']=self.revision()
        with patch.object(profiles,'_require_lock',side_effect=authority):
            status,_,result=self.parsed('/api/transactions/save',body,session_id=self.sid)
        self.assertEqual(status,200,result)
        self.assertEqual(result['revision'],body['expected_revision']+1)
        self.assertEqual(result['outcome'],'completed');self.assertFalse(result['session_available'])
        self.assertNotIn('PRIVATE',json.dumps(result))
        self.assertTrue(connection.closed);self.assertIsNone(self.manager._token)

    def test_mapping_failure_reports_confirmed_fact_without_partial_data_or_retry(self):
        self.seed();revision=self.revision()
        original=api._pick
        def invalid(item,names):
            if isinstance(item,ledger.SavedMovement):raise StorageError('internal','PRIVATE mapping detail')
            return original(item,names)
        with patch.object(api,'_pick',side_effect=invalid):
            status,_,result=self.post('/api/transactions/save',product_id=self.ids['A'],kind='income',amount_minor=9,date=DAY.isoformat(),description='Committed')
        self.assertEqual(status,500)
        self.assertEqual(result['outcome'],'completed');self.assertEqual(result['error']['code'],'internal')
        self.assertNotIn('id',result);self.assertNotIn('PRIVATE',json.dumps(result))
        self.assertEqual(self.revision(),revision+1)
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM transactions').fetchone()),(1,))

    def test_other_profile_ids_and_stale_session_cannot_mutate_current_profile(self):
        self.seed();old_sid,other_product=self.sid,self.ids['A']
        profile,new_sid=self.create(name='Second USD',currency='USD');self.sid=new_sid
        before=self.tables()
        self.assert_error(self.post('/api/transactions/save',product_id=other_product,kind='income',amount_minor=1,date=DAY.isoformat(),description='Foreign'),'data.invalid')
        self.assert_error(self.parsed('/api/transactions/save',dict(expected_revision=0,product_id=other_product,kind='income',amount_minor=1,date=DAY.isoformat(),description='Old token'),session_id=old_sid),
                          'session.stale',409)
        self.assertEqual(self.tables(),before)
        self.assertEqual(self.state(self.sid)[2]['state']['currency_code'],'USD')

    def test_all_17_session_guards_and_expiry_before_native_work(self):
        self.seed(True)
        revision=self.revision();a,b=self.ids['A'],self.ids['B'];missing='0'*32
        bodies={
            '/api/settings/preview':dict(expected_revision=revision,categories=[]),
            '/api/settings/save':dict(expected_revision=revision,categories=[]),
            '/api/transactions/save':dict(expected_revision=revision,product_id=a,kind='expense',amount_minor=-1,date=DAY.isoformat(),description='x'),
            '/api/transactions/delete/preview':dict(ids=[missing]),
            '/api/transactions/delete/confirm':dict(ids=[missing],expected_revision=revision,as_of_date=DAY.isoformat()),
            '/api/transfers/save':dict(operation='create',expected_revision=revision,from_product_id=a,to_product_id=b,amount_minor=1,date=DAY.isoformat(),description='x'),
            '/api/transfers/link':dict(expected_revision=revision,a_id=missing,b_id='1'*32),
            '/api/transfers/unlink':dict(expected_revision=revision,transfer_id=missing),
            '/api/plans/save':dict(operation='create',expected_revision=revision,product_id=a,kind='expense',amount_minor=-1,date=DAY.isoformat(),description='x'),
            '/api/plans/delete':dict(expected_revision=revision,planned_id=missing),
            '/api/plans/confirm':dict(operation='ordinary',expected_revision=revision,planned_id=missing,date=DAY.isoformat(),amount_minor=-1,description='x'),
            '/api/plans/match':dict(expected_revision=revision,planned_id=missing,transaction_id=missing,accept_differences=False),
            '/api/plans/unmatch':dict(expected_revision=revision,planned_id=missing),
            '/api/imports/delete/preview':dict(batch_id=missing),
            '/api/imports/delete/confirm':dict(batch_id=missing,expected_revision=revision,as_of_date=DAY.isoformat())}
        calls=[(path,'POST',body) for path,body in bodies.items()]+[
            ('/api/plans/candidates?planned_id='+missing,'GET',None),('/api/imports','GET',None)]
        before=self.tables();activity=self.manager._last_activity
        for token,code in [(None,'session.required'),('0'*64,'session.stale')]:
            for path,method,body in calls:
                self.assert_error(self.parsed(path,body,method=method,session_id=token),code,409)
        self.assertEqual(self.manager._last_activity,activity)
        self.clock.value+=900
        for path,method,body in calls:
            self.assert_error(self.parsed(path,body,method=method,session_id=self.sid),'session.expired',409)
        self.sid=self.open(self.profile_id,fixtures.PASSWORD)
        self.assertEqual(self.tables(),before)

    def test_same_file_batches_external_counterpart_and_plan_are_kept_or_detached_exactly(self):
        from tests import test_last_imports as batch_fixture
        self.seed()
        def imported(c):
            first=batch_fixture.LastImportsTestCase.import_rows(c,self.ids['A'],'2026-11-01T10:00:00Z',
                '01/11/2026;First;-1,00','02/11/2026;Second;-2,00')
            second=batch_fixture.LastImportsTestCase.import_rows(c,self.ids['B'],'2026-11-02T10:00:00Z',
                '01/11/2026;First;-1,00','02/11/2026;Second;-2,00')
            return first,second
        first,second=self.execute(imported)
        external=self.movement(product='C',amount=100,category_id=self.ids['Coffee'])
        self.success('/api/transfers/link',a_id=first[0],b_id=external)
        planned=self.plan(amount=-100)
        self.success('/api/plans/match',planned_id=planned,transaction_id=first[0],accept_differences=True)
        listed=self.parsed('/api/imports',method='GET',session_id=self.sid)[2]['batches']
        self.assertEqual(len(listed),2)
        self.assertEqual(listed[0]['created_at'],'2026-11-02T10:00:00Z')
        self.assertEqual({b['file_name'] for b in listed},{'estratto.csv'})
        batch=self.execute(lambda c:c.execute('SELECT import_batch_id FROM transactions WHERE id=?',(first[0],)).fetchone()[0])
        other_before=self.execute(lambda c:c.execute('SELECT * FROM transactions WHERE id IN (?,?) ORDER BY id',second).fetchall())
        before=self.tables()
        with patch.object(api,'_civil_day',return_value=DAY):
            preview=self.success('/api/imports/delete/preview',batch_id=batch)['preview']
            self.assertEqual(self.tables(),before)
            self.assertEqual([c['id'] for c in preview['effects']['surviving_counterparts']],[external])
            self.assertEqual([p['id'] for p in preview['effects']['affected_plans']],[planned])
            self.assertTrue(preview['needs_second_confirmation'])
            self.success('/api/imports/delete/confirm',batch_id=batch,expected_revision=preview['effects']['revision'],
                         as_of_date=preview['effects']['as_of_date'],confirm_modified=True)
        self.assertEqual(self.execute(lambda c:c.execute('SELECT * FROM transactions WHERE id IN (?,?) ORDER BY id',second).fetchall()),other_before)
        self.assertEqual(self.execute(lambda c:c.execute('SELECT kind,category_id,transfer_id FROM transactions WHERE id=?',(external,)).fetchone()),('income',self.ids['Coffee'],None))
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM plan_matches').fetchone()),(0,))
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM planned WHERE id=?',(planned,)).fetchone()),(1,))
        self.assertEqual(self.execute(lambda c:c.execute('SELECT count(*) FROM transactions').fetchone()),(3,))
        remaining=self.parsed('/api/imports',method='GET',session_id=self.sid)[2]['batches']
        self.assertEqual([b['id'] for b in remaining],[listed[0]['id']])
        self.assertEqual(self.execute(lambda c:c.execute('PRAGMA integrity_check').fetchall()),[('ok',)])
        self.assertEqual(self.execute(lambda c:c.execute('PRAGMA foreign_key_check').fetchall()),[])

    def test_new_api_headers_and_mapping_are_outside_engine_lock_and_never_open_connections(self):
        self.seed();revision=self.revision()
        body=dict(expected_revision=revision,product_id=self.ids['A'],kind='income',amount_minor=1,date=DAY.isoformat(),description='x')
        # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
        # from the request line and headers, so no late body can race the server's close; a server that read the body
        # first would wait for it and the 5 s client timeout would fail the test.
        length=str(len(json.dumps(body).encode()))
        self.assert_error(self.parsed('/api/transactions/save',b'',session_id=self.sid,headers={'Origin':'http://example.invalid','Content-Length':length}),'request.origin',403)
        self.assert_error(self.parsed('/api/transactions/save',b'',session_id=self.sid,headers={'Host':'example.invalid','Content-Length':length}),'request.host',403)
        original=api.RequestHandler._send;observed=[]
        def sending(handler,*args):
            observed.append(self.manager._engine_lock.locked())
            return original(handler,*args)
        with patch.object(api.RequestHandler,'_send',sending), \
             patch.object(storage,'open_database',side_effect=AssertionError('new connection')):
            status,headers,result=self.parsed('/api/transactions/save',body,session_id=self.sid)
        self.assertEqual(status,200,result);self.assertEqual(observed,[False])
        for key,value in api.SECURITY_HEADERS.items():self.assertEqual(headers[key],value)
        self.assertEqual(self.revision(),revision+1)


    def test_bulk_category_empty_list_requires_authority_and_original_revision(self):
        self.seed()
        original = self.revision()
        body = {"expected_revision": original, "categories": []}
        before = self.tables()
        length = str(len(json.dumps(body).encode()))  # the token refusal gets the body declared only (10053)
        for path in ("/api/settings/preview", "/api/settings/save"):
            self.assert_error(self.parsed(path, b"", token=False, headers={"Content-Length": length}), "auth.token", 403)
            self.assert_error(self.parsed(path, body), "session.required", 409)
            self.assert_error(self.parsed(path, body, session_id="0" * 64), "session.stale", 409)
        preview = self.success("/api/settings/preview", **body)["preview"]
        self.assertEqual(preview["revision"], original)
        self.assertEqual({row["category_id"] for row in preview["removed_categories"]}, {self.ids["Casa"], self.ids["Coffee"]})
        self.assertEqual(self.tables(), before)
        data = self.state(self.sid)[2]["state"]["settings"]["categories"]
        self.success("/api/settings/save", categories=[*data, {"name":"Concurrent synthetic"}])
        concurrent = self.tables()
        self.assert_error(self.parsed("/api/settings/save", body, session_id=self.sid), "data.conflict", 409)
        self.assertEqual(self.tables(), concurrent)
