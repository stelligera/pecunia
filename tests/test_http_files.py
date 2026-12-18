"""Real loopback file transfers, over the fixture of tests/test_http_accounting.py."""
from __future__ import annotations

import hashlib
import http.client
import io
import json
import socket
import threading
import unittest
import urllib.parse
import zipfile
from contextlib import closing
from datetime import date
from unittest.mock import patch

import openpyxl
import sqlcipher3

from pecunia import backup, file_backups, file_imports, api, import_commit, import_inspect, profiles, session, storage
from pecunia.storage import StorageError
from tests import test_http_accounting as accounting
from tests.test_avatar import png
from tests.test_import_mapping import model, csv_file
from tests.test_import_inspect import rewrite_part, workbook_bytes
from tests.test_exports import edit_catalog, synthetic_locales

WAIT = 20
DAY = date(2026, 11, 28).isoformat()


class FileHttpTests(unittest.TestCase):
    setUp = accounting.AccountingHttpTests.setUp
    finish = accounting.AccountingHttpTests.finish
    call = accounting.AccountingHttpTests.call
    raw = accounting.AccountingHttpTests.raw
    raw_headers = accounting.AccountingHttpTests.raw_headers
    parsed = accounting.AccountingHttpTests.parsed
    open = accounting.AccountingHttpTests.open
    state = accounting.AccountingHttpTests.state
    seed = accounting.AccountingHttpTests.seed
    execute = accounting.AccountingHttpTests.execute
    revision = accounting.AccountingHttpTests.revision
    tables = accounting.AccountingHttpTests.tables
    post = accounting.AccountingHttpTests.post
    success = accounting.AccountingHttpTests.success
    movement = accounting.AccountingHttpTests.movement
    plan = accounting.AccountingHttpTests.plan

    def create(self, name='Synthetic', password=None, currency='EUR'):
        count = getattr(self, '_created', 0)
        self._created = count + 1
        if count and name == 'Synthetic':
            name += ' ' + str(count)
        return accounting.AccountingHttpTests.create(self, name, password, currency)

    def configuration(self, **changes):
        value = model(date_format='ymd', **changes)
        return {name: getattr(value, name) for name in file_imports.MODEL_REQUIRED_FIELDS | file_imports.MODEL_OPTIONAL_FIELDS}

    def statement(self, currency=False):
        suffix = ';Currency' if currency else ''
        value = ';EUR' if currency else ''
        return csv_file('Data;Importo;Descrizione' + suffix, f'{DAY};-12.34;Coffee' + value,
                        f'{DAY};20.00;Income' + value)

    def upload(self, data=None, name='statement.csv'):
        status, _, result = self.parsed('/api/files', self.statement() if data is None else data,
            session_id=self.sid, headers={'Content-Type': 'application/octet-stream',
                                         'X-Pecunia-File-Name': urllib.parse.quote(name, safe='')})
        self.assertEqual(status, 200, result)
        return result['file_id']

    def preview(self, file_id, **changes):
        body = {'file_id': file_id, 'product_id': self.ids['A'], 'model': self.configuration(), **changes}
        status, _, value = self.parsed('/api/import/preview', body, session_id=self.sid)
        self.assertEqual(status, 200, value)
        return value

    def choices(self, preview):
        return [{'source_row': row['source_row'], 'category_id': None,
                 'confirm_possible': row['classification'] == 'possible',
                 'confirm_contended': row['matching_contended']} for row in preview['rows']
                if row['classification'] != 'existing']

    def commit(self, preview, **changes):
        return self.parsed('/api/import/commit', {'preview_id': preview['preview_id'],
            'expected_revision': preview['revision'], 'rows': self.choices(preview),
            'confirm_missing_currency': True, **changes}, session_id=self.sid)

    def backup_bytes(self):
        status, headers, content = self.call('/api/backups/download', {}, session_id=self.sid)
        self.assertEqual(status, 200, content[:100])
        self.assertEqual(headers['Content-Type'], 'application/octet-stream')
        self.assertEqual(int(headers['Content-Length']), len(content))
        self.assertIn('.pecunia', headers['Content-Disposition'])
        return content

    def inspect_backup(self, data):
        return self.parsed('/api/public/backups/inspect', data, headers={'Content-Type': 'application/octet-stream'})

    def test_csv_inspect_preview_commit_and_independent_database_oracle(self):
        for protected in (False, True):
            with self.subTest(protected=protected):
                self.seed(protected)
                file_id = self.upload(name='estratto \u20ac.csv')
                status, _, result = self.parsed('/api/import/inspect', {'file_id': file_id}, session_id=self.sid)
                self.assertEqual(status, 200, result)
                self.assertEqual(result['inspection']['file_name'], 'estratto \u20ac.csv')
                preview = self.preview(file_id)
                self.assertEqual([r['candidate']['amount_minor'] for r in preview['rows']], [1234, 2000])
                status, _, committed = self.commit(preview)
                self.assertEqual(status, 200, committed)
                self.assertEqual((committed['created_count'], committed['revision'], committed['outcome']), (2, 2, 'completed'))
                password = accounting.fixtures.PASSWORD if protected else None
                with closing(profiles.open_profile(self.lock, self.profile_id, password)) as connection:
                    self.assertEqual(connection.execute('SELECT amount_minor FROM transactions ORDER BY amount_minor').fetchall(), [(-1234,), (2000,)])
                    self.assertEqual(connection.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                    self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
                    if protected:
                        self.assertEqual(connection.execute('PRAGMA cipher_integrity_check').fetchall(), [])
                self.assertEqual(self.commit(preview)[2]['error']['code'], 'data.conflict')
                self.assertEqual(self.parsed('/api/import/inspect', {'file_id': file_id}, session_id=self.sid)[0], 409)

    def test_model_name_resolution_uses_native_snapshot_and_updates_only_same_id(self):
        self.seed()
        original=self.tables()
        model=self.configuration();model['name']='Straße';model['header_row']=19
        def resolve(value, **extra):
            return self.parsed('/api/models/validate',dict(model=value,resolve_name=True,**extra),session_id=self.sid)
        status,_,value=resolve(model)
        self.assertEqual(status,200,value);self.assertIsNone(value['matching_model'])
        self.assertEqual(value['revision'],self.revision());self.assertEqual(self.tables(),original)
        activity=self.manager._last_activity;self.clock.value+=5
        self.assertEqual(resolve(model)[0],200);self.assertEqual(self.manager._last_activity,activity)
        for flag in ('true',1,None):
            self.assertEqual(self.parsed('/api/models/validate',dict(model=model,resolve_name=flag),session_id=self.sid)[0],400)
        self.assertEqual(resolve(model,unknown=True)[0],400)
        self.assertEqual(self.parsed('/api/models/validate',dict(model=model,resolve_name=True),session_id='0'*64)[0],409)
        self.success('/api/settings/save',import_models=[model])
        saved=self.state(self.sid)[2]['state']['settings']['import_models'][0]
        proposed={**model,'name':' STRASSE ','decimal':'comma'}
        status,_,value=resolve(proposed)
        self.assertEqual(status,200,value);self.assertEqual(value['matching_model'],{'id':saved['id'],'name':'Straße'})
        revision=self.revision();before=self.tables()
        update={**value['models'][0],'id':saved['id'],'name':value['matching_model']['name']}
        self.assertEqual(self.parsed('/api/settings/preview',dict(expected_revision=revision,import_models=[update]),session_id=self.sid)[0],200)
        self.assertEqual(self.tables(),before)
        self.success('/api/settings/save',import_models=[update])
        self.assertEqual(self.revision(),revision+1)
        self.assertEqual(self.state(self.sid)[2]['state']['settings']['import_models'][0]['id'],saved['id'])
        self.assertEqual(self.execute(lambda db:db.execute('SELECT name, name_key FROM import_models').fetchall()),[('Straße','strasse')])
        self.assertEqual(self.execute(lambda db:db.execute('SELECT count(*) FROM transactions').fetchone()[0]),0)
        self.assertEqual(self.execute(lambda db:db.execute('SELECT count(*) FROM import_batches').fetchone()[0]),0)
        # Deletion after resolution cannot become an implicit recreation or a stale update.
        expected=self.revision();self.success('/api/settings/save',import_models=[]);before=self.tables()
        self.assertEqual(self.parsed('/api/settings/save',dict(expected_revision=expected,import_models=[update]),session_id=self.sid)[0],409)
        self.assertEqual(self.parsed('/api/settings/save',dict(expected_revision=self.revision(),import_models=[update]),session_id=self.sid)[0],400)
        self.assertEqual(self.tables(),before)
        # A new-name collision between resolve and write remains a native refusal.
        self.success('/api/settings/save',import_models=[model]);before=self.tables()
        current=self.state(self.sid)[2]['state']['settings']['import_models'][0]
        self.assertEqual(self.parsed('/api/settings/save',dict(expected_revision=self.revision(),import_models=[current,{**model,'name':'STRASSE'}]),session_id=self.sid)[0],400)
        self.assertEqual(self.tables(),before)
        accent={**model,'name':'Café'};self.success('/api/settings/save',import_models=[current,accent])
        status,_,resolved=resolve({**accent,'name':' Cafe\u0301 '})
        self.assertEqual(status,200,resolved);self.assertEqual(resolved['matching_model']['name'],'Café')
        before=self.tables();self.assertEqual(resolve({**model,'name':'x'*81})[0],400);self.assertEqual(self.tables(),before)

    def test_model_envelope_and_five_row_test_never_persist(self):
        self.seed()
        before = self.tables()
        configuration = self.configuration()
        response = self.parsed('/api/models/validate', {'model': configuration}, session_id=self.sid)
        self.assertEqual(response[0], 200, response)
        data = csv_file('Data;Importo;Descrizione', *[f'{DAY};1.00;row{i}' for i in range(9)])
        file_id = self.upload(data)
        response = self.parsed('/api/models/test', {'file_id': file_id, 'model': configuration}, session_id=self.sid)
        self.assertEqual(response[0], 200, response)
        self.assertEqual(len(response[2]['application']['candidates']), 5)
        status, headers, raw = self.call('/api/models/export', {'models': [configuration]}, session_id=self.sid)
        self.assertEqual(status, 200, raw)
        envelope = json.loads(raw)
        self.assertEqual(set(envelope), {'format', 'format_version', 'templates'})
        self.assertNotIn('id', envelope['templates'][0])
        self.assertNotIn('format_version', envelope['templates'][0])
        response = self.parsed('/api/models/import-preview', raw, session_id=self.sid)
        self.assertEqual(response[0], 200, response)
        self.assertEqual(response[2]['models'][0]['columns'], configuration['columns'])
        self.assertEqual(self.tables(), before)
        response = self.parsed('/api/models/export', {'models': [configuration] * 201}, session_id=self.sid)
        self.assertEqual(response[0], 400, response)
        invalid = raw[:-2] + b',"format_version":1}'
        self.assertEqual(self.parsed('/api/models/import-preview', invalid, session_id=self.sid)[0], 400)

    def test_import_settings_the_file_cannot_decide_are_named_in_the_error_field(self):
        """A preview or model test refused because the file gives no single answer for one import setting names that
        setting in `field`; the code, the refusal and the stored data are unchanged, a choice in that setting is
        accepted, and a refusal that concerns no single setting keeps `field` null."""
        self.seed(True)
        base = {**self.configuration(), 'date_format': 'dmy', 'delimiter': ';'}
        book = workbook_bytes({name: [['Data', 'Importo', 'Descrizione'], ['01/11/2026', -1, 'Spesa']]
                               for name in ('Conto', 'Carta', 'Note')})
        cases = (  # (file, name, refused settings, sheet, field, accepted settings or None, accepted sheet)
            (csv_file('Data;Importo;Descrizione', '01/11/2026;-1.00;A', '02/03/2026;-1.00;B'), 'dates.csv',
             {'date_format': 'auto'}, None, 'model.date_format', {'date_format': 'dmy'}, None),
            (csv_file('Data;Descrizione,Importo', '01/11/2026;Spesa,-1', '02/11/2026;Spesa,-2'), 'separator.csv',
             {'delimiter': 'auto'}, None, 'model.delimiter', None, None),
            (csv_file('Data;Importo;Descrizione', '01/11/2026;1.234;A'), 'decimal.csv',
             {'decimal': 'auto'}, None, 'model.decimal', {'decimal': 'dot'}, None),
            (csv_file('Data;Importo;Descrizione', '01/11/2026;-1;S', 'Data;Importo;Descrizione'), 'headers.csv',
             {'header_row': None}, None, 'model.header_row', {'header_row': 1}, None),
            (book, 'sheets.xlsx', {}, None, 'sheet_name', {}, 'Carta'),
            (csv_file('Data,Importo,Descrizione', '01/11/2026,-1,S'), 'commas.csv', {}, None, None, None, None))
        before = self.tables()
        for data, name, refused_settings, sheet, field, accepted_settings, accepted_sheet in cases:
            file_id = self.upload(data, name)
            for path in ('/api/models/test', '/api/import/preview'):
                def body(settings, sheet_name):
                    value = {'file_id': file_id, 'model': {**base, **settings}, 'sheet_name': sheet_name}
                    return {**value, 'product_id': self.ids['A']} if path.endswith('preview') else value
                with self.subTest(file=name, path=path):
                    status, _, refused = self.parsed(path, body(refused_settings, sheet), session_id=self.sid)
                    self.assertEqual(status, 400, refused)
                    self.assertEqual(refused, {'error': {'code': 'data.invalid', 'field': field, 'params': {}}})
                    self.assertNotIn('Invalid field', json.dumps(refused))  # the engine's own text stays inside
                    if accepted_settings is not None:
                        status, _, accepted = self.parsed(path, body(accepted_settings, accepted_sheet),
                                                          session_id=self.sid)
                        self.assertEqual(status, 200, accepted)
        self.assertEqual(self.tables(), before)  # previews and tests write nothing

    def test_month_name_dates_through_model_test_preview_and_commit_of_a_protected_profile(self):
        self.seed(True)
        configuration = {**self.configuration(), 'date_format': 'auto', 'delimiter': ';'}  # dates hold commas
        ambiguous = self.upload(csv_file('Data;Importo;Descrizione', '12 dicembre 2026;-1.00;A', '01/11/2026;-1.00;B',
                                         '02/03/2026;-1.00;C'), 'ambiguous.csv')
        before = self.tables()
        for path in ('/api/models/test', '/api/import/preview'):
            with self.subTest(path=path):
                status, _, refused = self.parsed(path, {'file_id': ambiguous, 'product_id': self.ids['A'],
                                                        'model': configuration} if path.endswith('preview') else
                                                 {'file_id': ambiguous, 'model': configuration}, session_id=self.sid)
                self.assertEqual((status, refused['error']['code']), (400, 'data.invalid'))
        self.assertEqual(self.tables(), before)
        data = csv_file('Data;Importo;Descrizione', '12 dicembre 2026;-12.34;Italian',
                        'December 13th, 2026;20.00;English', '14 Dec. 2026;-1.00;Abbreviated')
        file_id = self.upload(data, 'named.csv')
        status, _, tested = self.parsed('/api/models/test', {'file_id': file_id, 'model': configuration},
                                        session_id=self.sid)
        self.assertEqual(status, 200, tested)
        self.assertIsNone(tested['application']['date_format'])  # nothing numeric needed an order
        expected = [[2, '2026-12-12', -1234], [3, '2026-12-13', 2000], [4, '2026-12-14', -100]]
        signed = lambda c: c['amount_minor'] if c['kind'] == 'income' else -c['amount_minor']
        candidates = tested['application']['candidates']
        self.assertEqual([[c['source_row'], c['date'], signed(c)] for c in candidates], expected)
        self.assertEqual(self.tables(), before)
        preview = self.preview(file_id, model=configuration)
        self.assertEqual([[r['source_row'], r['candidate']['date'], signed(r['candidate'])] for r in preview['rows']],
                         expected)
        status, _, committed = self.commit(preview)
        self.assertEqual((status, committed['created_count']), (200, 3), committed)
        with closing(profiles.open_profile(self.lock, self.profile_id, accounting.fixtures.PASSWORD)) as connection:
            self.assertEqual([list(row) for row in connection.execute(
                'SELECT source_row, date, amount_minor FROM transactions WHERE import_batch_id = ? ORDER BY source_row',
                (committed['batch_id'],))], expected)
            self.assertEqual(connection.execute('PRAGMA cipher_integrity_check').fetchall(), [])
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_separate_negative_expenses_only_for_the_current_import_of_a_protected_profile(self):
        self.seed(True)
        configuration = {**self.configuration(), 'columns': {'date': 'Data', 'income': 'Entrate', 'expense': 'Uscite'},
                         'amount_mode': 'split_negative_expense', 'delimiter': ';'}
        data = csv_file('Data;Entrate;Uscite;Descrizione', f'{DAY};100.00;;Income', f'{DAY};0;-12.34;Expense',
                        f'{DAY};;12.34;Wrong sign')
        file_id = self.upload(data, 'separate.csv')
        before, revision = self.tables(), self.revision()
        # Validating for saving, saving and exchanging refuse the mode in the engine, whatever the interface does.
        portable = {key: value for key, value in configuration.items() if key != 'id'}
        envelope = json.dumps({'format': file_imports.MODEL_FORMAT, 'format_version': 1,
                               'templates': [portable]}).encode('utf-8')
        for path, body in (('/api/models/validate', {'model': configuration, 'resolve_name': True}),
                           ('/api/models/export', {'models': [configuration]}),
                           ('/api/models/import-preview', envelope),
                           ('/api/settings/save', {'expected_revision': revision, 'import_models': [configuration]})):
            with self.subTest(path=path):
                status, _, refused = self.parsed(path, body, session_id=self.sid)
                self.assertEqual((status, refused['error']['code']), (400, 'data.invalid'), refused)
        self.assertEqual((self.tables(), self.revision()), (before, revision))
        signed = lambda c: c['amount_minor'] if c['kind'] == 'income' else -c['amount_minor']
        expected = [[2, 10000], [3, -1234]]
        status, _, tested = self.parsed('/api/models/test', {'file_id': file_id, 'model': configuration},
                                        session_id=self.sid)
        self.assertEqual(status, 200, tested)
        self.assertEqual([[c['source_row'], signed(c)] for c in tested['application']['candidates']], expected)
        self.assertEqual(tested['application']['row_issues'],
                         [{'source_row': 4, 'field': 'expense', 'problem': 'amount.expense_not_negative'}])
        self.assertEqual((self.tables(), self.revision()), (before, revision))
        # A preview made before the mode changed cannot be committed; nothing is written.
        stale = self.preview(file_id, model=configuration)
        legacy = self.preview(file_id, model={**configuration, 'amount_mode': 'split'})
        self.assertEqual(legacy['application']['row_issues'],
                         [{'source_row': 3, 'field': 'expense', 'problem': 'amount.negative_in_split'}])
        status, _, conflict = self.commit(stale)
        self.assertEqual((status, conflict['error']['code']), (409, 'data.conflict'), conflict)
        self.assertEqual((self.tables(), self.revision()), (before, revision))
        preview = self.preview(file_id, model=configuration)
        self.assertEqual([[r['source_row'], signed(r['candidate'])] for r in preview['rows']], expected)
        status, _, committed = self.commit(preview)
        self.assertEqual((status, committed['created_count'], committed['revision']), (200, 2, revision + 1), committed)
        with closing(profiles.open_profile(self.lock, self.profile_id, accounting.fixtures.PASSWORD)) as connection:
            self.assertEqual([list(row) for row in connection.execute(
                'SELECT source_row, amount_minor FROM transactions WHERE import_batch_id = ? ORDER BY source_row',
                (committed['batch_id'],))], expected)
            self.assertEqual(connection.execute('SELECT file_name, created_count FROM import_batches').fetchall(),
                             [('separate.csv', 2)])
            self.assertEqual(connection.execute('SELECT count(*) FROM import_models').fetchone(), (0,))
            self.assertEqual(connection.execute('PRAGMA cipher_integrity_check').fetchall(), [])
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_xlsx_preserves_numeric_cell_semantics(self):
        self.seed()
        data = workbook_bytes({'Sheet': [['Data', 'Importo', 'Descrizione'], [DAY, -12.34, 'Numeric']]})
        file_id = self.upload(data, 'bank.xlsx')
        response = self.parsed('/api/import/inspect', {'file_id': file_id}, session_id=self.sid)
        self.assertEqual(response[0], 200, response)
        cell = response[2]['inspection']['tables'][0]['sample'][1]['values'][1]
        self.assertEqual(cell, {'type': 'number', 'text': '-12.34'})
        preview = self.preview(file_id, model=self.configuration(decimal='comma'))
        self.assertEqual(preview['rows'][0]['candidate']['amount_minor'], 1234)
        self.assertEqual(self.commit(preview)[0], 200)

    def test_xlsx_number_cells_too_large_or_not_finite_are_row_problems_not_internal(self):
        self.seed()
        rows = [['Data', 'Importo', 'Descrizione'], [DAY, -12.34, 'Valid'], [DAY, 9001, 'Huge'], [DAY, 9002, 'Infinite']]
        # Number cells openpyxl cannot write: placeholders replaced in the sheet XML, still number cells.
        data = rewrite_part(workbook_bytes({'Sheet': rows}), 'xl/worksheets/sheet1.xml',
                            lambda text: text.replace('<v>9001</v>', '<v>1E+300</v>').replace('<v>9002</v>', '<v>1E+999</v>'))
        self.assertIn(b'1E+300', zipfile.ZipFile(io.BytesIO(data)).read('xl/worksheets/sheet1.xml'))
        file_id = self.upload(data, 'bank.xlsx')
        before, revision = self.tables(), self.revision()
        configuration = self.configuration(decimal='comma')
        expected_issues = [{'source_row': 3, 'field': 'amount', 'problem': 'amount.out_of_range'},
                           {'source_row': 4, 'field': 'amount', 'problem': 'amount.invalid'}]
        for path, body in (('/api/models/test', {'file_id': file_id, 'model': configuration}),
                           ('/api/import/preview', {'file_id': file_id, 'product_id': self.ids['A'], 'model': configuration})):
            with self.subTest(path=path):
                status, _, value = self.parsed(path, body, session_id=self.sid)
                self.assertEqual(status, 200, value)  # never 500 internal (engine.uncertain in the GUI)
                self.assertEqual([(row['source_row'], row['amount_minor']) for row in value['application']['candidates']],
                                 [(2, 1234)])
                self.assertEqual(value['application']['row_issues'], expected_issues)
        self.assertEqual((self.tables(), self.revision()), (before, revision))  # read-only: nothing written
        status, _, committed = self.commit(value)  # same session, still admitted: only the valid row
        self.assertEqual(status, 200, committed)
        self.assertEqual((committed['created_count'], committed['revision']), (1, revision + 1))

    def test_category_creation_authority_closed_bodies_and_plain_encrypted_oracle(self):
        for protected in (False,True):
            with self.subTest(protected=protected):
                self.seed(protected)
                data=csv_file('Data;Importo;Descrizione;Categoria',f'{DAY};-1.23;One;New',f'{DAY};-2.00;Two;NEW',f'{DAY};3.00;Other;Unused')
                file_id=self.upload(data)
                configuration=self.configuration(columns={'date':'Data','amount':'Importo','category':'Categoria'})
                before=self.tables();revision=self.revision()
                for invalid in (1,'true',None):
                    result=self.parsed('/api/import/preview',dict(file_id=file_id,model=configuration,product_id=self.ids['A'],auto_create_categories=invalid),session_id=self.sid)
                    self.assertEqual(result[0],400,result)
                for auto in (False,True):
                    preview=self.preview(file_id,model=configuration,auto_create_categories=auto)
                    self.assertEqual(self.tables(),before)
                    reference=preview['rows'][0]['category_group']
                    self.assertEqual(reference,preview['rows'][1]['category_group'])
                    for extra in ({'create_category_group':'invented'},{'create_category_group':True},
                                  {'create_category_group':reference,'category_id':self.ids['Coffee']},
                                  {'create_category_group':preview['rows'][2]['category_group']}):
                        selected=[{**self.choices(preview)[0],**extra}]
                        result=self.commit(preview,rows=selected)
                        self.assertEqual(result[0],400,result);self.assertEqual(self.tables(),before)
                    if not auto:
                        self.assertEqual(self.commit(preview,rows=[{**self.choices(preview)[0],'create_category_group':reference}])[0],400)
                selected=[{**row,'create_category_group':reference} for row in self.choices(preview)[:2]]
                result=self.commit(preview,rows=selected)
                self.assertEqual(result[0],200,result)
                password=accounting.fixtures.PASSWORD if protected else None
                with closing(profiles.open_profile(self.lock,self.profile_id,password)) as connection:
                    identifier,name,key=connection.execute("SELECT id,name,name_key FROM categories WHERE name_key='new'").fetchone()
                    self.assertEqual((name,key),('New','new'))
                    self.assertEqual(connection.execute("SELECT count(*) FROM categories WHERE name='Unused'").fetchone()[0],0)
                    self.assertEqual(connection.execute('SELECT source_row,category_id,bank_category,amount_minor FROM transactions ORDER BY source_row').fetchall(),
                                     [(2,identifier,'New',-123),(3,identifier,'NEW',-200)])
                    self.assertEqual(connection.execute('SELECT sum(amount_minor) FROM transactions').fetchone()[0],-323)
                    self.assertEqual(connection.execute('SELECT created_count FROM import_batches').fetchall(),[(2,)])
                    self.assertEqual(storage.read_revision(connection),revision+1)
                    self.assertEqual(connection.execute('PRAGMA integrity_check').fetchall(),[('ok',)])
                    if protected:self.assertEqual(connection.execute('PRAGMA cipher_integrity_check').fetchall(),[])
                self.assertEqual(self.commit(preview,rows=selected)[0],409)

    def test_targeted_inspect_closed_body_and_failed_reread_revoke_only_current_file(self):
        self.seed()
        before = self.tables()
        file_id = self.upload()
        # Transport rejects malformed bodies before dispatch. No import workspace is touched.
        preview = self.preview(file_id)
        for invalid in ({'header_row': True}, {'header_row': '19'}, {'header_row': 1.0},
                        {'sheet_name': 3}, {'unknown': 1}, {'sheet_name': ['Sheet']}):
            response = self.parsed('/api/import/inspect', {'file_id': file_id, **invalid}, session_id=self.sid)
            self.assertEqual(response[0], 400, response)
            self.assertEqual(response[2]['error']['code'], 'request.invalid')
            self.assertEqual(self.tables(), before)
        # A stale file or session cannot revoke another file's preview.
        self.assertEqual(self.parsed('/api/import/inspect', {'file_id': '0'*64}, session_id=self.sid)[0], 409)
        self.assertEqual(self.parsed('/api/import/inspect', {'file_id': file_id}, session_id='0'*64)[0], 409)
        self.assertEqual(self.commit(preview)[0], 200)
        file_id = self.upload()
        before = self.tables()
        for options in ({'header_row': 1}, {'header_row': 0}, {'header_row': 10001},
                        {'header_row': 20}, {'sheet_name': 'Not CSV'}, {'delimiter': '|'}):
            preview = self.preview(file_id)
            response = self.parsed('/api/import/inspect', {'file_id': file_id, **options}, session_id=self.sid)
            self.assertEqual(response[0], 200 if options == {'header_row': 1} else 400, response)
            self.assertEqual(self.commit(preview)[0], 409)
            self.assertEqual(self.tables(), before)

    def test_targeted_xlsx_row_nineteen_native_commit_independent_oracle(self):
        self.seed()
        before = self.tables()
        revision = self.revision()
        data = workbook_bytes({'Intro': [['PF']], ' Exact ': [['PF'], []] + [[]]*16 + [
            ['Data', 'Importo', 'Descrizione', 'Currency'],
            ['2026-11-26', -12.34, 'Synthetic expense', 'EUR'],
            ['2026-11-27', 20.01, 'Synthetic income', 'EUR']]})
        file_id = self.upload(data, 'synthetic.xlsx')
        for options, status in [({'sheet_name': ' Exact ', 'header_row': 19}, 200),
                                ({'sheet_name': 'Exact', 'header_row': 19}, 400),
                                ({'sheet_name': ' Exact ', 'header_row': 2}, 400),
                                ({'sheet_name': ' Exact ', 'header_row': 19, 'delimiter': ';'}, 400)]:
            response = self.parsed('/api/import/inspect', {'file_id': file_id, **options}, session_id=self.sid)
            self.assertEqual(response[0], status, response)
            if status == 200:
                sample = response[2]['inspection']['tables'][1]['sample']
                self.assertEqual([row['row'] for row in sample], [19, 20, 21])
                self.assertEqual(sample[0]['values'], ['Data', 'Importo', 'Descrizione', 'Currency'])
            self.assertEqual(self.tables(), before)
        preview = self.preview(file_id, sheet_name=' Exact ', model=self.configuration(
            header_row=19, currency_headers=['Currency'], sheet_names=[' Exact ']))
        self.assertEqual([(row['source_row'], row['candidate']['amount_minor']) for row in preview['rows']], [(20, 1234), (21, 2001)])
        self.assertEqual(self.tables(), before)
        status, _, result = self.commit(preview, rows=[self.choices(preview)[0]], confirm_missing_currency=False)
        self.assertEqual(status, 200, result)
        self.assertEqual((result['created_count'], result['revision']), (1, revision+1))
        # Fresh connection reads persisted rows, independently of inspector and HTTP serialization.
        with closing(profiles.open_profile(self.lock, self.profile_id, None)) as connection:
            self.assertEqual(connection.execute('SELECT source_row, date, description, amount_minor FROM transactions').fetchall(),
                             [(20, '2026-11-26', 'Synthetic expense', -1234)])
            batches = connection.execute('SELECT id FROM import_batches').fetchall()
            self.assertEqual(len(batches), 1)
            self.assertEqual(connection.execute('SELECT import_batch_id FROM transactions').fetchone()[0], batches[0][0])
            total = connection.execute('SELECT sum(amount_minor) FROM transactions').fetchone()[0]
            opening = connection.execute('SELECT opening_balance_minor FROM products WHERE id=?', (self.ids['A'],)).fetchone()[0]
            self.assertEqual(opening+total, 8766)
            self.assertEqual(connection.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_file_preview_revision_and_session_identities(self):
        self.seed()
        old = self.upload()
        preview = self.preview(old)
        current = self.upload()
        self.assertEqual(self.commit(preview)[0], 409)
        self.assertEqual(self.parsed('/api/import/inspect', {'file_id': old}, session_id=self.sid)[0], 409)
        preview = self.preview(current)
        self.movement()
        self.assertEqual(self.commit(preview)[0], 409)
        self.assertEqual(self.commit(preview)[0], 409)
        self.assertEqual(self.parsed('/api/import/inspect', {'file_id': current}, session_id=self.sid)[0], 200)
        stale = self.sid
        self.parsed('/api/session/close', {}, session_id=stale)
        self.sid = self.open(self.profile_id)
        self.assertEqual(self.parsed('/api/import/inspect', {'file_id': current}, session_id=self.sid)[0], 409)
        self.assertEqual(self.parsed('/api/import/inspect', {'file_id': current}, session_id=stale)[0], 409)

    def test_consents_currency_and_backend_rollback(self):
        self.seed()
        preview = self.preview(self.upload())
        before = self.tables()
        self.assertEqual(self.commit(preview, confirm_missing_currency=False)[0], 400)
        self.assertEqual(self.tables(), before)
        with patch.object(storage, 'write', side_effect=StorageError('data.conflict', 'synthetic revision')):
            self.assertEqual(self.commit(preview)[0], 409)
        self.assertEqual(self.tables(), before)
        configuration = self.configuration(currency_headers=['Currency'])
        file_id = self.upload(csv_file('Data;Importo;Descrizione;Currency', f'{DAY};1.00;FX;USD'))
        response = self.parsed('/api/import/preview', {'file_id': file_id, 'product_id': self.ids['A'], 'model': configuration}, session_id=self.sid)
        self.assertEqual(response[2]['error']['code'], 'import.currency_mismatch')

    def test_export_exact_selection_empty_and_formula_text(self):
        self.seed()
        identifier = self.success('/api/transactions/save', product_id=self.ids['A'], kind='expense',
            amount_minor=-100, date=DAY, description='=SUM(1,2)', note='https://example.invalid')['id']
        for ids in ([], [identifier]):
            status, headers, data = self.call('/api/export', {'ids': ids, 'expected_revision': self.revision(), 'language': 'en-GB'}, session_id=self.sid)
            self.assertEqual(status, 200, data[:100])
            self.assertRegex(headers['Content-Disposition'], r"^attachment; filename\*=UTF-8''movements_\d{8}_\d{6}\.xlsx$")
            self.assertEqual(headers['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=False)
            try:
                cells = list(workbook.active.iter_rows())
                self.assertEqual(len(cells), len(ids) + 1)
                if ids:
                    match = next(cell for cell in cells[1] if cell.value == '=SUM(1,2)')
                    self.assertEqual(match.data_type, 's')
                    self.assertFalse(any(cell.hyperlink for cell in cells[1]))
            finally:
                workbook.close()

    def test_print_snapshot_has_exact_signed_values_and_requires_a_current_session(self):
        self.seed(protected=True)
        identifier = self.success('/api/transactions/save', product_id=self.ids['A'], kind='expense',
            amount_minor=-101, date=DAY, description='Synthetic € <script>', note='Line one\nLine two')['id']
        body = {'ids': [identifier], 'expected_revision': self.revision()}
        before = self.tables()
        status, headers, result = self.parsed('/api/transactions/print', body, session_id=self.sid)
        self.assertEqual(status, 200)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual((result['money_in_minor'], result['money_out_minor'], result['deduction_minor']), ('0', '101', '0'))
        self.assertEqual((result['rows'][0]['amount_minor'], result['rows'][0]['description']), (-101, 'Synthetic € <script>'))
        self.assertEqual(self.tables(), before)
        self.assertEqual(self.parsed('/api/transactions/print', body, session_id=None)[2]['error']['code'], 'session.required')
        self.assertEqual(self.parsed('/api/transactions/print', body, session_id=self.sid, token=False)[2]['error']['code'], 'auth.token')
        self.assertEqual(self.parsed('/api/transactions/print', {**body, 'expected_revision': body['expected_revision'] - 1},
                                     session_id=self.sid)[2]['error']['code'], 'data.conflict')
        self.assertEqual(self.parsed('/api/transactions/print', {**body, 'ids': [identifier, identifier]},
                                     session_id=self.sid)[2]['error']['code'], 'data.invalid')

    def test_export_file_name_is_localized_and_delivered_percent_encoded(self):
        # The prefix comes from the catalogue of the requested language; the timestamp is the engine's. A
        # non-ASCII prefix (synthetic resource copy, no Python change) travels as RFC 5987 UTF-8 percent-encoding.
        self.seed()
        names = {}
        for language in ('it-IT', 'en-GB'):
            status, headers, _ = self.call('/api/export', {'ids': [], 'expected_revision': self.revision(), 'language': language}, session_id=self.sid)
            self.assertEqual(status, 200)
            names[language] = headers['Content-Disposition']
        self.assertRegex(names['it-IT'], r"^attachment; filename\*=UTF-8''movimenti_\d{8}_\d{6}\.xlsx$")
        self.assertRegex(names['en-GB'], r"^attachment; filename\*=UTF-8''movements_\d{8}_\d{6}\.xlsx$")
        prefix = '\u0434\u0432\u0438\u0436\u0435\u043d\u0438\u044f-\u00dcbersicht'  # Cyrillic and Latin letters
        with synthetic_locales(lambda folder: edit_catalog(folder, 'en-GB', {'exports.xlsx.file_name_prefix': prefix})):
            status, headers, _ = self.call('/api/export', {'ids': [], 'expected_revision': self.revision(), 'language': 'en-GB'}, session_id=self.sid)
        self.assertEqual(status, 200)
        encoded = headers['Content-Disposition'].removeprefix("attachment; filename*=UTF-8''")
        self.assertTrue(encoded.isascii())
        self.assertRegex(urllib.parse.unquote(encoded, errors='strict'), '^' + prefix + r'_\d{8}_\d{6}\.xlsx$')
        # Old short identifiers and unregistered tags are refused like any invalid value; nothing is exported.
        for language in ('it', 'en', 'fi-FI', 'it-it'):
            status, _, response = self.parsed('/api/export', {'ids': [], 'expected_revision': self.revision(), 'language': language}, session_id=self.sid)
            self.assertEqual((status, response['error']['code']), (400, 'data.invalid'), language)

    def test_export_has_its_own_request_limit_and_other_routes_keep_one_mib(self):
        # The export carries the explicit id selection, so only POST /api/export accepts 4 MiB of JSON.
        self.seed()
        prefix = json.dumps({'ids': [], 'expected_revision': self.revision(), 'language': 'en-GB'}).encode()
        at_limit = prefix + b' ' * (api.EXPORT_JSON_BYTES - len(prefix))  # exact limit: the transport accepts it
        status, headers, data = self.call('/api/export', at_limit, session_id=self.sid)
        self.assertEqual(status, 200, data[:100])
        self.assertEqual(headers['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        invalid = b'{"ids":[1],"expected_revision":0,"language":"en-GB"}'
        invalid += b' ' * (api.EXPORT_JSON_BYTES - len(invalid))  # accepted size, refused content
        status, _, response = self.parsed('/api/export', invalid, session_id=self.sid)
        self.assertEqual((status, response['error']['code']), (400, 'request.invalid'))

        def declared(path, length, session=True):  # the length is refused before any body byte is read
            headers = [f'Host: 127.0.0.1:{self.port}', f'Origin: http://127.0.0.1:{self.port}',
                       f'X-Pecunia-Token: {self.token}', 'Content-Type: application/json', f'Content-Length: {length}']
            if session:
                headers.append(f'X-Pecunia-Session: {self.sid}')
            status, raw = self.raw(headers, path=path)
            return status, json.loads(raw.split(b'\r\n\r\n', 1)[1])['error']['code']

        self.assertEqual(declared('/api/export', api.EXPORT_JSON_BYTES + 1), (413, 'request.too_large'))
        for path in ('/api/transactions/save', '/api/presence', '/api/plans/confirm'):
            self.assertEqual(declared(path, api.MAX_JSON_BYTES + 1), (413, 'request.too_large'), path)
        self.assertEqual(self.parsed('/api/export', at_limit, session_id=None)[2]['error']['code'], 'session.required')
        # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
        # from the request line and headers, so no late body can race the server's close; a server that read the body
        # first would wait for it and the 5 s client timeout would fail the test.
        self.assertEqual(self.parsed('/api/export', b'', token=False, session_id=self.sid,
                                     headers={'Content-Length': '10'})[2]['error']['code'], 'auth.token')
        self.assertEqual(self.call('/api/export', b'', method='GET', session_id=self.sid,
                                   headers={'Content-Length': '2'})[0], 405)

    def test_import_commit_has_its_own_request_limit_sized_for_a_whole_file(self):
        # IMPORT-COMMIT-BODY-LIMIT: the GUI sends one choice object per selected row and a file may hold
        # import_inspect.ROWS_MAX rows, so the general 1 MiB refused commits above about 8,600 categorized rows
        # (12,000 rows = 1,441,043 bytes from the real GUI). Only POST /api/import/commit gets the larger limit.
        worst_row = {'source_row': 1_048_576, 'category_id': 'a' * 32, 'confirm_possible': False,
                     'confirm_contended': False, 'link_transaction_id': 'b' * 32, 'match_planned_id': 'c' * 32,
                     'accept_differences': True, 'create_category_group': '1048576'}
        envelope = {'preview_id': 'd' * 32, 'expected_revision': 2 ** 53, 'rows': [], 'confirm_missing_currency': False}
        # A whole file of the largest valid rows fits, even with Python's default separators.
        whole_file = len(json.dumps(envelope)) + import_inspect.ROWS_MAX * (len(json.dumps(worst_row)) + 2)
        self.assertLessEqual(whole_file, api.IMPORT_COMMIT_JSON_BYTES)
        self.seed()
        file_id = self.upload()
        self.assertEqual(self.parsed('/api/import/inspect', {'file_id': file_id}, session_id=self.sid)[0], 200)
        preview = self.preview(file_id)
        revision = self.revision()

        # More choices than a file can hold are refused before any engine work, inside the accepted size.
        too_many = [{'source_row': n, 'category_id': None, 'confirm_possible': False, 'confirm_contended': False}
                    for n in range(2, import_inspect.ROWS_MAX + 3)]
        encoded = json.dumps({'preview_id': preview['preview_id'], 'expected_revision': preview['revision'],
                              'rows': too_many, 'confirm_missing_currency': True}, separators=(',', ':')).encode()
        self.assertTrue(api.MAX_JSON_BYTES < len(encoded) < api.IMPORT_COMMIT_JSON_BYTES)
        status, _, response = self.parsed('/api/import/commit', encoded, session_id=self.sid)
        self.assertEqual((status, response['error']['code']), (400, 'request.invalid'))
        self.assertEqual(self.revision(), revision)

        # The real commit, padded with spaces up to the exact limit: the transport accepts it and the import completes.
        body = json.dumps({'preview_id': preview['preview_id'], 'expected_revision': preview['revision'],
                           'rows': self.choices(preview), 'confirm_missing_currency': True}).encode()
        at_limit = body + b' ' * (api.IMPORT_COMMIT_JSON_BYTES - len(body))
        status, _, committed = self.parsed('/api/import/commit', at_limit, session_id=self.sid)
        self.assertEqual(status, 200, committed)
        self.assertEqual((committed['created_count'], committed['outcome']), (2, 'completed'))

        def declared(path, length):  # the length is refused before any body byte is read
            headers = [f'Host: 127.0.0.1:{self.port}', f'Origin: http://127.0.0.1:{self.port}',
                       f'X-Pecunia-Token: {self.token}', 'Content-Type: application/json', f'Content-Length: {length}',
                       f'X-Pecunia-Session: {self.sid}']
            status, raw = self.raw(headers, path=path)
            return status, json.loads(raw.split(b'\r\n\r\n', 1)[1])['error']['code']

        self.assertEqual(declared('/api/import/commit', api.IMPORT_COMMIT_JSON_BYTES + 1), (413, 'request.too_large'))
        # The other import routes keep the general limit.
        for path in ('/api/import/inspect', '/api/import/preview', '/api/models/validate'):
            self.assertEqual(declared(path, api.MAX_JSON_BYTES + 1), (413, 'request.too_large'), path)

    def test_backup_download_inspect_restore_plain_and_protected(self):
        for protected in (False, True):
            with self.subTest(protected=protected):
                self.seed(protected)
                self.movement()
                original = profiles._profile_paths(self.lock, self.profile_id)[0].read_bytes()
                data = self.backup_bytes()
                status, _, inspection = self.inspect_backup(data)
                self.assertEqual(status, 200, inspection)
                self.assertFalse(inspection['authenticated'])
                upload_id = inspection['upload_id']
                password = accounting.fixtures.PASSWORD if protected else None
                if protected:
                    wrong = self.parsed('/api/public/backups/restore', {'upload_id': upload_id, 'name': 'Restored', 'password': 'WrongPassword!1'})
                    self.assertEqual(wrong[2]['error_code'], 'backup.password')
                    self.assertTrue(wrong[2]['upload_available'])
                response = self.parsed('/api/public/backups/restore', {'upload_id': upload_id, 'name': 'Restored ' + str(protected), 'password': password})
                self.assertEqual(response[0], 200, response)
                restored = response[2]['profile']['id']
                self.assertNotEqual(restored, self.profile_id)
                self.assertEqual(self.manager.state().profile_id, self.profile_id)
                self.assertEqual(profiles._profile_paths(self.lock, self.profile_id)[0].read_bytes(), original)
                with closing(profiles.open_profile(self.lock, restored, password)) as connection:
                    self.assertEqual(connection.execute('SELECT amount_minor FROM transactions').fetchall(), [(-100,)])
                    self.assertEqual(connection.execute('SELECT auto_enabled,last_attempt_at,last_success_at,last_error_code FROM backup_settings').fetchone(), (0, None, None, None))
                    self.assertEqual(connection.execute('SELECT count(*) FROM auto_backup_copies').fetchone(), (0,))
                self.assertEqual(self.parsed('/api/public/backups/restore', {'upload_id': upload_id, 'name': 'Again', 'password': password})[0], 409)

    def test_restore_collision_and_ambiguous_cleanup_are_truthful(self):
        self.seed()
        upload_id = self.inspect_backup(self.backup_bytes())[2]['upload_id']
        collision = self.parsed('/api/public/backups/restore', {'upload_id': upload_id, 'name': 'Synthetic', 'password': None})
        self.assertEqual(collision[2]['error_code'], 'profile.name_conflict')
        self.assertTrue(collision[2]['upload_available'])
        native = backup.restore_profile
        def published_then_failed(*args, **kwargs):
            native(*args, **kwargs)
            raise StorageError('storage.io', 'Synthetic post-publication failure')
        with patch.object(backup, 'restore_profile', side_effect=published_then_failed):
            response = self.parsed('/api/public/backups/restore', {'upload_id': upload_id, 'name': 'Created despite error', 'password': None})
        self.assertEqual(response[2]['outcome'], 'unconfirmed')
        self.assertIsNone(response[2]['profile'])
        self.assertFalse(response[2]['upload_available'])
        self.assertIn('Created despite error', [entry.name for entry in profiles.list_profiles(self.lock)])

    def test_avatar_png_and_explicit_removal_do_not_change_revision(self):
        self.seed()
        endpoint = '/api/public/avatar?profile_id=' + self.profile_id
        self.assertEqual(self.call(endpoint, method='GET')[0], 204)
        image = png()
        result = self.parsed('/api/profile/avatar', image, session_id=self.sid, headers={'Content-Type': 'image/png'})
        self.assertEqual(result[0], 200, result)
        status, headers, content = self.call(endpoint, method='GET')
        self.assertEqual((status, headers['Content-Type'], content), (200, 'image/png', image))
        self.assertEqual(self.parsed('/api/profile/avatar', {}, session_id=self.sid)[0], 400)
        self.assertEqual(self.parsed('/api/profile/avatar', b'', session_id=self.sid, headers={'Content-Type': 'image/png'})[0], 400)
        result = self.parsed('/api/profile/avatar', {'remove': True}, session_id=self.sid)
        self.assertEqual(result[0], 200, result)
        self.assertEqual(self.call(endpoint, method='GET')[0], 204)
        self.assertEqual(self.revision(), 1)

    def test_binary_security_limits_and_no_partial_publication(self):
        self.seed()
        file_id = self.upload()
        for path, media, length in (('/api/files', 'application/octet-stream', 15 * 1024**2 + 1),
                ('/api/profile/avatar', 'image/png', 2 * 1024**2 + 1),
                ('/api/public/backups/inspect', 'application/octet-stream', file_backups.MAX_BACKUP_UPLOAD + 1)):
            response = self.call(path, b'', session_id=self.sid,
                headers={'Content-Type': media, 'Content-Length': str(length)})
            self.assertEqual(response[0], 413, response)
        # TEST-HTTP-EARLY-REJECT-10053: the body is only declared (Content-Length) and never sent. The refusal is decided
        # from the request line and headers, so no late body can race the server's close; a server that read the body
        # first would wait for it and the 5 s client timeout would fail the test.
        declared = {'Content-Type': 'application/octet-stream', 'Content-Length': str(len(self.statement()))}
        for headers in ({'X-Pecunia-File-Name': '../evil.csv'}, {'X-Pecunia-File-Name': 'bad%xx.csv'}):
            response = self.parsed('/api/files', b'', session_id=self.sid, headers={**declared, **headers})
            self.assertEqual(response[0], 400, response)
        self.assertEqual(self.parsed('/api/files', b'', headers={**declared, 'X-Pecunia-File-Name': 'x.csv'})[0], 409)
        self.assertEqual(self.inspect_backup(b'not a backup')[0], 400)
        self.assertEqual(self.parsed('/api/import/inspect', {'file_id': file_id}, session_id=self.sid)[0], 200)

    def test_upload_reservations_release_on_truncation_and_stop_after_io(self):
        self.seed()
        initial = self.upload()
        headers = [f'Host: 127.0.0.1:{self.port}', f'Origin: http://127.0.0.1:{self.port}',
                   f'X-Pecunia-Token: {self.token}', f'X-Pecunia-Session: {self.sid}',
                   'Content-Type: application/octet-stream', 'X-Pecunia-File-Name: bank.csv', 'Content-Length: 100']
        self.assertEqual(self.raw(headers, b'partial', path='/api/files', truncate=True)[0], 400)
        self.assertFalse(self.context._uploads['import'])
        entered, release = threading.Event(), threading.Event()
        native = self.manager.file_operation
        def before_publication(token, action, **arguments):
            if action == 'upload':
                entered.set()
                self.assertTrue(release.wait(WAIT))
            return native(token, action, **arguments)
        responses = []
        with patch.object(self.manager, 'file_operation', side_effect=before_publication):
            thread = threading.Thread(target=lambda: responses.append(self.call('/api/files', self.statement(), session_id=self.sid,
                headers={'Content-Type': 'application/octet-stream', 'X-Pecunia-File-Name': 'bank.csv'})))
            thread.start()
            try:
                self.assertTrue(entered.wait(WAIT))
                # Refused by the held reservation before any body read: the body is declared only (10053).
                second = self.call('/api/files', b'', session_id=self.sid,
                    headers={'Content-Type': 'application/octet-stream', 'X-Pecunia-File-Name': 'bank.csv',
                             'Content-Length': str(len(self.statement()))})
                self.assertEqual(second[0], 409)
                self.assertEqual(self.parsed('/api/presence')[0], 200)
                self.assertEqual(self.parsed('/api/app/exit')[0], 202)
            finally:
                release.set();thread.join(WAIT)
        self.assertFalse(thread.is_alive())
        self.assertEqual(responses[0][0], 503)
        self.assertFalse(self.context._uploads['import'])
        self.assertEqual(self.manager._import_workspace._file.id, initial)

    def test_inspect_and_upload_do_not_refresh_activity_or_presence(self):
        self.seed(True)
        before_activity = self.manager._last_activity
        before_contact = self.context._last_contact
        self.clock.value += 10
        identifier = self.upload()
        self.parsed('/api/import/inspect', {'file_id': identifier}, session_id=self.sid)
        self.assertEqual(self.manager._last_activity, before_activity)
        self.assertEqual(self.context._last_contact, before_contact)
        self.clock.value += 900
        response = self.parsed('/api/import/inspect', {'file_id': identifier}, session_id=self.sid)
        self.assertEqual(response[2]['error']['code'], 'session.expired')
        self.assertIsNone(self.manager._import_workspace._file)

    def test_restore_upload_is_bounded_and_disconnect_preserves_previous(self):
        self.seed()
        data = self.backup_bytes()
        old = self.inspect_backup(data)[2]['upload_id']
        entered, finished = threading.Event(), threading.Event()
        original_begin = self.manager.begin_backup_upload
        original_release = self.context.release_upload
        def begin():
            resource = original_begin()
            entered.set()
            return resource
        def release(kind):
            original_release(kind)
            if kind == 'restore':
                finished.set()
        with patch.object(self.manager, 'begin_backup_upload', side_effect=begin), \
             patch.object(self.context, 'release_upload', side_effect=release):
            client = socket.create_connection(('127.0.0.1', self.port), timeout=5)
            try:
                request = (f'POST /api/public/backups/inspect HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
                    f'Origin: http://127.0.0.1:{self.port}\r\nX-Pecunia-Token: {self.token}\r\n'
                    f'Content-Type: application/octet-stream\r\nContent-Length: {len(data)}\r\n\r\n').encode()
                client.sendall(request + data[:10])
                self.assertTrue(entered.wait(WAIT))
                # Refused by the held reservation before any body read: the body is declared only (10053).
                self.assertEqual(self.parsed('/api/public/backups/inspect', b'', headers={
                    'Content-Type': 'application/octet-stream', 'Content-Length': str(len(data))})[0], 409)
                self.assertEqual(self.parsed('/api/presence')[0], 200)
            finally:
                client.close()
            self.assertTrue(finished.wait(WAIT))
        self.assertEqual(self.manager._restore_upload[0], old)
        self.assertEqual(len(list(self.lock.staging_dir.glob('pecunia-upload-*'))), 1)

    def test_backup_delivery_outlives_session_close_and_stop_without_engine_lock(self):
        self.seed()
        entered, release = threading.Event(), threading.Event()
        stream = api.RequestHandler._stream
        paths, responses = [], []
        def paused(handler, reader, *args, **kwargs):
            paths.append(reader.name)
            entered.set()
            if not release.wait(WAIT):
                raise AssertionError('Download checkpoint not released')
            return stream(handler, reader, *args, **kwargs)
        with patch.object(api.RequestHandler, '_stream', paused):
            client = threading.Thread(target=lambda: responses.append(self.call('/api/backups/download', {}, session_id=self.sid)))
            client.start()
            try:
                self.assertTrue(entered.wait(WAIT))
                self.assertTrue(self.manager._engine_lock.acquire(False))
                self.manager._engine_lock.release()
                self.assertFalse(self.manager._connection.in_transaction)
                self.assertEqual(self.parsed('/api/session/close', {}, session_id=self.sid)[0], 200)
                self.assertEqual(self.parsed('/api/app/exit')[0], 202)
                from pathlib import Path
                self.assertTrue(Path(paths[0]).exists())
                self.assertTrue(self.thread.is_alive())
            finally:
                release.set();client.join(WAIT)
        self.thread.join(WAIT)
        self.assertFalse(client.is_alive() or self.thread.is_alive())
        self.assertEqual(responses[0][0], 200)
        self.assertFalse(Path(paths[0]).exists())

    def test_download_disconnect_cleans_only_its_own_file(self):
        self.seed()
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        native = api.RequestHandler._stream
        cleanup = self.manager.discard_file_transfer
        resources = []
        def paused(handler, *args, **kwargs):
            entered.set()
            if not release.wait(WAIT):
                raise AssertionError('Download release missing')
            return native(handler, *args, **kwargs)
        def cleaned(resource):
            resources.append(resource)
            try:
                return cleanup(resource)
            finally:
                finished.set()
        with patch.object(api.RequestHandler, '_stream', paused), \
             patch.object(self.manager, 'discard_file_transfer', side_effect=cleaned):
            client = socket.create_connection(('127.0.0.1', self.port), timeout=5)
            headers = (f'POST /api/backups/download HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
                f'Origin: http://127.0.0.1:{self.port}\r\nX-Pecunia-Token: {self.token}\r\n'
                f'X-Pecunia-Session: {self.sid}\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n').encode()
            try:
                client.sendall(headers + b'{}')
                self.assertTrue(entered.wait(WAIT))
            finally:
                client.close();release.set()
            self.assertTrue(finished.wait(WAIT))
        self.assertFalse(resources[0].path.exists())
        self.assertEqual(self.parsed('/api/presence')[0], 200)
        self.assertEqual(self.revision(), 1)

    def test_confirmed_commit_survives_response_failure_and_consumes_authority(self):
        self.seed()
        preview = self.preview(self.upload())
        original = api._pick
        def refuse_mapping(value, names):
            if isinstance(value, import_commit.ImportCommitResult):
                raise StorageError('internal', 'Synthetic mapping error')
            return original(value, names)
        with patch.object(api, '_pick', side_effect=refuse_mapping):
            response = self.commit(preview)
        self.assertEqual(response[0], 500)
        self.assertEqual(response[2]['outcome'], 'completed')
        self.assertEqual(self.revision(), 2)
        self.assertEqual(self.commit(preview)[0], 409)
        self.assertIsNone(self.manager._import_workspace._file)

    def test_confirmed_restore_survives_mapping_failure(self):
        self.seed()
        upload = self.inspect_backup(self.backup_bytes())[2]['upload_id']
        with patch.object(api, '_profile_entry', side_effect=StorageError('internal', 'Synthetic map error')):
            response = self.parsed('/api/public/backups/restore', {'upload_id': upload, 'name': 'Mapped', 'password': None})
        self.assertEqual(response[0], 500)
        self.assertEqual(response[2]['outcome'], 'completed')
        self.assertIn(response[2]['profile_id'], [entry.id for entry in profiles.list_profiles(self.lock)])
        self.assertFalse(response[2]['upload_available'])

    def test_model_envelope_requires_session_before_receiving_body(self):
        self.seed()
        endpoint = '/api/models/import-preview'
        response = self.parsed(endpoint, b'', headers={'Content-Length': str(file_imports.MAX_MODEL_BYTES)})
        self.assertEqual(response[0], 409, response)
        self.assertFalse(self.context._uploads['import'])
        with self.assertRaises(StorageError):
            self.context.reserve_upload('import');self.context.reserve_upload('import')
        try:
            # Refused by the held reservation before any body read: the body is declared only (10053).
            response = self.parsed(endpoint, b'', session_id=self.sid, headers={'Content-Length': '2'})
            self.assertEqual(response[0], 409, response)
        finally:
            self.context.release_upload('import')

    def test_transfer_and_planned_choices_use_native_atomic_commit(self):
        self.seed()
        counterpart = self.movement(product='B', amount=1000)
        planned = self.plan(amount=-500)
        file_id = self.upload(csv_file('Data;Importo;Descrizione', f'{DAY};-10.00;Transfer', f'{DAY};-5.00;Plan'))
        preview = self.preview(file_id)
        choices = self.choices(preview)
        choices[0]['link_transaction_id'] = counterpart
        choices[1]['match_planned_id'] = planned
        response = self.commit(preview, rows=choices)
        self.assertEqual(response[0], 200, response)
        self.assertEqual(self.execute(lambda c: c.execute("SELECT count(*) FROM transactions WHERE kind='transfer'").fetchone()[0]), 2)
        self.assertEqual(self.execute(lambda c: c.execute('SELECT planned_id FROM plan_matches').fetchall()), [(planned,)])
        self.assertEqual(self.execute(lambda c: c.execute('PRAGMA foreign_key_check').fetchall()), [])

    def test_possible_duplicate_requires_explicit_consent_without_suppression(self):
        self.seed()
        self.success('/api/transactions/save', product_id=self.ids['A'], kind='expense', amount_minor=-1234,
                     date=DAY, description='Coffee')
        preview = self.preview(self.upload())
        self.assertEqual(preview['rows'][0]['classification'], 'possible')
        choices = self.choices(preview)
        choices[0]['confirm_possible'] = False
        before = self.tables()
        self.assertEqual(self.commit(preview, rows=choices)[0], 400)
        self.assertEqual(self.tables(), before)
        choices[0]['confirm_possible'] = True
        self.assertEqual(self.commit(preview, rows=choices)[0], 200)
        self.assertEqual(self.execute(lambda c: c.execute('SELECT count(*) FROM transactions').fetchone()[0]), 3)

    def test_confirmed_import_lost_socket_is_not_retried(self):
        self.seed()
        preview = self.preview(self.upload())
        entered, release, sent = threading.Event(), threading.Event(), threading.Event()
        native = api.RequestHandler._json
        def paused(handler, *args):
            if handler.route == '/api/import/commit':
                entered.set()
                if not release.wait(WAIT):
                    raise AssertionError('Commit response release missing')
                try:
                    return native(handler, *args)
                finally:
                    sent.set()
            return native(handler, *args)
        body = json.dumps({'preview_id': preview['preview_id'], 'expected_revision': preview['revision'],
            'rows': self.choices(preview), 'confirm_missing_currency': True}).encode()
        with patch.object(api.RequestHandler, '_json', paused):
            client = socket.create_connection(('127.0.0.1', self.port), timeout=5)
            headers = (f'POST /api/import/commit HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
                f'Origin: http://127.0.0.1:{self.port}\r\nX-Pecunia-Token: {self.token}\r\n'
                f'X-Pecunia-Session: {self.sid}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
            try:
                client.sendall(headers + body)
                self.assertTrue(entered.wait(WAIT))
            finally:
                client.close();release.set()
            self.assertTrue(sent.wait(WAIT))
        self.assertEqual(self.revision(), 2)
        self.assertIsNone(self.manager._import_workspace._file)
        self.assertEqual(self.commit(preview)[0], 409)

    # HTTP-DOWNLOAD-RESPONSE-FINALIZATION (2026-12-07): once a response has started, a later failure of the same
    # request never adds a second response; the connection closes instead. The oracle reads the raw socket up to the
    # server's close and parses the framing (status line, Content-Length, then any residual bytes), because a client
    # library stops after the first body and would never see what follows it.
    def raw_backup_download(self, wrap=None, refuse=None):
        """POST /api/backups/download on a raw socket, read to EOF; returns (framing, oracle bytes, transfer path)."""
        native = file_backups.BackupDownload.open_reader
        seen = {}
        def opened(download):
            seen['path'] = download.path
            if refuse:
                raise StorageError(refuse, 'Synthetic refusal before the response')
            seen['bytes'] = download.path.read_bytes()  # independent oracle: the prepared file on disk
            handle = native(download)
            return wrap(handle) if wrap else handle
        with patch.object(file_backups.BackupDownload, 'open_reader', opened):
            client = socket.create_connection(('127.0.0.1', self.port), timeout=WAIT)
            request = (f'POST /api/backups/download HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
                f'Origin: http://127.0.0.1:{self.port}\r\nX-Pecunia-Token: {self.token}\r\n'
                f'X-Pecunia-Session: {self.sid}\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{{}}').encode()
            chunks = []
            try:
                client.sendall(request)
                while chunk := client.recv(65536):
                    chunks.append(chunk)
            finally:
                client.close()
        raw = b''.join(chunks)
        head, separator, rest = raw.partition(b'\r\n\r\n')
        self.assertEqual(separator, b'\r\n\r\n', raw[:200])
        lines = head.decode('latin-1').split('\r\n')
        headers = {name.strip().lower(): value.strip() for name, _, value in (line.partition(':') for line in lines[1:])}
        length = int(headers['content-length'])
        framing = {'status': lines[0], 'headers': headers, 'body': rest[:length], 'residual': rest[length:]}
        return framing, seen.get('bytes'), seen['path']

    def test_download_reader_close_failure_after_complete_body_sends_no_second_response(self):
        self.seed()
        class FailingClose:  # the real reader; closing really closes the file, then fails
            def __init__(self, handle): self.handle = handle
            def read(self, size): return self.handle.read(size)
            def __enter__(self): return self
            def __exit__(self, *exc):
                self.handle.close()
                raise OSError('Synthetic reader close failure after delivery')
        framing, oracle, path = self.raw_backup_download(FailingClose)
        self.assertEqual(framing['status'], 'HTTP/1.1 200 OK')
        self.assertEqual(framing['headers']['connection'], 'close')
        self.assertEqual(framing['residual'], b'', 'No byte, and so no second response, after the declared body')
        self.assertEqual(hashlib.sha256(framing['body']).hexdigest(), hashlib.sha256(oracle).hexdigest())
        with zipfile.ZipFile(io.BytesIO(framing['body'])) as archive:
            self.assertIsNone(archive.testzip())
        self.assertFalse(path.exists())
        self.assertEqual(self.parsed('/api/presence')[0], 200)

    def test_download_failure_mid_body_is_a_visible_truncation_without_second_response(self):
        self.seed()
        class FailingMidBody:  # hands over half of the file, then fails with a non-OSError exception
            def __init__(self, handle): self.handle, self.calls = handle, 0
            def read(self, size):
                self.calls += 1
                if self.calls > 1:
                    raise RuntimeError('Synthetic failure in the middle of the body')
                return self.handle.read(max(1, size // 2))
            def __enter__(self): return self
            def __exit__(self, *exc): self.handle.close()
        framing, oracle, path = self.raw_backup_download(FailingMidBody)
        self.assertEqual(framing['status'], 'HTTP/1.1 200 OK')
        declared = int(framing['headers']['content-length'])
        self.assertEqual(declared, len(oracle))
        # The client receives a prefix of the file and then the close: fewer bytes than declared, so the
        # truncation is detectable; nothing is appended to pass for the rest of the body.
        self.assertEqual(framing['body'], oracle[:max(1, declared // 2)])
        self.assertLess(len(framing['body']), declared)
        self.assertEqual(framing['residual'], b'')
        self.assertFalse(path.exists())
        self.assertEqual(self.parsed('/api/presence')[0], 200)

    def test_download_refused_before_the_response_keeps_one_error_response(self):
        self.seed()
        framing, _, path = self.raw_backup_download(refuse='storage.io')
        self.assertEqual(framing['status'].split(' ')[1], '400')  # _error_status('storage.io')
        self.assertEqual(json.loads(framing['body'])['error']['code'], 'storage.io')
        self.assertEqual(framing['residual'], b'')
        self.assertFalse(path.exists())
        self.assertEqual(self.parsed('/api/presence')[0], 200)

    def test_stop_after_backup_receipt_does_not_publish_new_upload(self):
        self.seed()
        data = self.backup_bytes()
        old = self.inspect_backup(data)[2]['upload_id']
        entered, release = threading.Event(), threading.Event()
        native = self.manager.publish_backup_upload
        responses = []
        def paused(upload):
            entered.set()
            if not release.wait(WAIT):
                raise AssertionError('Upload release missing')
            return native(upload)
        with patch.object(self.manager, 'publish_backup_upload', side_effect=paused):
            worker = threading.Thread(target=lambda: responses.append(self.inspect_backup(data)))
            worker.start()
            try:
                self.assertTrue(entered.wait(WAIT))
                self.assertEqual(self.parsed('/api/app/exit')[0], 202)
            finally:
                release.set();worker.join(WAIT)
        self.assertFalse(worker.is_alive())
        self.assertEqual(responses[0][0], 503)
        self.assertEqual(self.manager._restore_upload[0], old)
        self.assertEqual(len(list(self.lock.staging_dir.glob('pecunia-upload-*'))), 1)

    def test_actual_scaled_upload_boundaries_and_native_currency_diagnostic(self):
        self.seed()
        statement = self.statement()
        with patch.object(api.import_inspect, 'FILE_MAX_BYTES', len(statement)):
            self.upload(statement)
            # The declared length alone exceeds the limit: the body is declared only (10053).
            response = self.call('/api/files', b'', session_id=self.sid,
                headers={'Content-Type': 'application/octet-stream', 'X-Pecunia-File-Name': 'bank.csv',
                         'Content-Length': str(len(statement) + 1)})
            self.assertEqual(response[0], 413)
        data = self.backup_bytes()
        with patch.object(file_backups, 'MAX_BACKUP_UPLOAD', len(data)):
            self.assertEqual(self.inspect_backup(data)[0], 200)
            self.assertEqual(self.parsed('/api/public/backups/inspect', b'', headers={  # declared only (10053)
                'Content-Type': 'application/octet-stream', 'Content-Length': str(len(data) + 1)})[0], 413)
        identifier = self.upload(csv_file('Data;Importo;Descrizione;Currency', f'{DAY};1.00;Wrong column;{DAY}'))
        response = self.parsed('/api/models/test', {'file_id': identifier,
            'model': self.configuration(currency_headers=['Currency'])}, session_id=self.sid)
        self.assertEqual(response[2]['error']['code'], 'import.currency_column_dates')

    def test_every_new_route_requires_instance_authority(self):
        for method, path in accounting.fixtures.FILE_ROUTES:
            media = 'application/octet-stream' if path in ('/api/files', '/api/public/backups/inspect') else 'application/json'
            # A POST body is declared only: the token is refused before any body read (10053).
            sent = {'body': b'', 'headers': {'Content-Type': media, 'Content-Length': '2'}} if method == 'POST' \
                else {'headers': {'Content-Type': media}}
            response = self.call(path, method=method, token=False, **sent)
            self.assertEqual(response[0], 403, (path, response))


if __name__ == '__main__':
    unittest.main()
