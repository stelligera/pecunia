"""A real, isolated Pecunia runtime for the browser tests. Only synthetic profiles; the test controls it via stdin."""
import argparse,json,sys,threading,time
from pathlib import Path
from datetime import UTC, datetime
from fractions import Fraction
from pecunia import app,backup,api,import_commit,import_preview,languages,ledger,plans,profiles,session,settings,state,storage

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('directory',type=Path)
    parser.add_argument('--seed',action='store_true')
    parser.add_argument('--accounting',action='store_true')
    parser.add_argument('--accounting-protected',action='store_true')
    parser.add_argument('--second',action='store_true')
    parser.add_argument('--missing',action='store_true')
    parser.add_argument('--gui-scenario')
    parser.add_argument('--gui-language',choices=languages.CODES,default=languages.DEFAULT)
    parser.add_argument('--gui-theme',choices=('light','dark','system'),default='system')
    parser.add_argument('--gui-updates',
                        choices=('available-portable','available-installed','available-shared','current','unreachable'))
    args=parser.parse_args()
    # Browser fixtures must never inherit the product's public release channel, including second-instance runs.
    if args.gui_updates:synthetic_updates(args.gui_updates)
    else:
        from pecunia import updates
        updates.product_channel=lambda:None
    def opened(url):
        print(json.dumps({'url':url}),flush=True);return True  # private pipe to Playwright, never a log
    if args.second:
        return app.main(['--data-dir',str(args.directory)],browser_open=opened)
    if args.gui_scenario is not None:
        from tests.gui_preview.scenarios import prepare
        prepare(args.directory,args.gui_scenario,args.gui_language,args.gui_theme)
    if args.seed or args.accounting:
        with profiles.acquire_instance_lock(args.directory) as lock:
            if not profiles.list_profiles(lock):
                password='Synthetic-Accounting-Pass1!' if args.accounting_protected else None
                p=profiles.create_profile(lock,'Synthetic USD',password,'USD')
                connection=profiles.open_profile(lock,p.id,password)
                try:
                    settings.save_settings(connection,0,product_layout=settings.ProductLayout(groups=[],ungrouped_products=[
                        settings.ProductInput(name='Synthetic Account',type='checking',opening_date='2026-01-01',opening_balance_minor=10000,savings_mode='percentage',savings_bps=3000),
                        settings.ProductInput(name='Synthetic Cash',type='cash',savings_mode='percentage',savings_bps=3000)],ungrouped_position=0),categories=[settings.CategoryInput(name='Synthetic Category')])
                    snapshot=settings.read_settings(connection);a,b=snapshot.product_layout.ungrouped_products;category=snapshot.categories[0].id
                    saved=ledger.save_movement(connection,storage.read_revision(connection),product_id=a.id,kind='income',amount_minor=100001,date='2026-11-01',description='Synthetic Income')
                    ledger.save_movement(connection,saved.revision,product_id=a.id,kind='expense',amount_minor=30000,
                                         date='2026-11-02',description='Synthetic Expense',category_id=category,
                                         deduction_minor=1000)
                    ledger.save_transfer(connection,storage.read_revision(connection),from_product_id=a.id,to_product_id=b.id,amount_minor=10000,date='2026-11-03',description='Synthetic Transfer')
                    plans.save_plan(connection,storage.read_revision(connection),product_id=a.id,kind='expense',amount_minor=-2500,date='2026-12-15',description='Synthetic Forecast')
                    plans.save_plan(connection,storage.read_revision(connection),product_id=a.id,kind='expense',amount_minor=-500,date='2026-11-01',description='Synthetic Overdue')
                    matched=plans.save_plan(connection,storage.read_revision(connection),product_id=a.id,kind='income',amount_minor=100001,date='2026-11-01',description='Synthetic Matched')
                    plans.match_plan(connection,storage.read_revision(connection),planned_id=matched.id,transaction_id=saved.id,accept_differences=False)
                    ledger.save_transfer(connection,storage.read_revision(connection),from_product_id=a.id,to_product_id=b.id,amount_minor=1,date='2026-10-01',description='Synthetic One Cent')
                    if args.accounting:
                        saved_settings=settings.read_settings(connection)
                        product_inputs=[settings.ProductInput(**{name:getattr(item,name) for name in settings.ProductInput.__dataclass_fields__}) for item in saved_settings.product_layout.ungrouped_products]
                        product_inputs.append(settings.ProductInput(name='Synthetic Third',type='wallet'))
                        model=settings.ImportModelInput(name='Synthetic saved model',
                                                        columns={'date':'Date','amount':'Amount'},
                                                        description_headers=['Description'],
                                                        currency_headers=['Currency'],sheet_names=[],header_row=None,
                                                        amount_mode='signed',delimiter=';',decimal='dot',
                                                        date_format='dmy')
                        settings.save_settings(connection,storage.read_revision(connection),
                                               product_layout=settings.ProductLayout(groups=[],ungrouped_products=product_inputs,ungrouped_position=0),
                                               rules=[settings.RuleInput(pattern='Synthetic rule',category_id=category)],
                                               import_models=[model])
                        for index in range(105):
                            ledger.save_movement(connection,storage.read_revision(connection),product_id=a.id,kind='income',amount_minor=1,date='2026-11-20',description=f'Pagination {index:03}')
                        data=b'Date;Description;Amount;Currency\n25/11/2026;Imported side;-30.00;USD\n'
                        preview=import_preview.preview_import_duplicates(connection,data,file_name='synthetic-import.csv',model=model,product_id=a.id)
                        imported=import_commit.commit_import_movements(connection,preview,data,
                                                                       file_name='synthetic-import.csv',model=model,
                                                                       product_id=a.id,sheet_name=None,
                                                                       rows=[import_commit.ImportRowChoice(source_row=2,category_id=category,confirm_possible=False,confirm_contended=False)],
                                                                       confirm_missing_currency=False)
                        imported_id=connection.execute('SELECT id FROM transactions WHERE import_batch_id=?',(imported.batch_id,)).fetchone()[0]
                        external=ledger.save_movement(connection,storage.read_revision(connection),product_id=b.id,
                                                      kind='income',amount_minor=3000,date='2026-11-25',
                                                      description='External counterpart',category_id=category)
                        linked=ledger.link_transfer(connection,storage.read_revision(connection),a_id=imported_id,b_id=external.id)
                        ledger.update_transfer(connection,storage.read_revision(connection),transfer_id=linked.transfer_id,out_note='Modified after import')
                finally:connection.close()
    if args.missing:
        with profiles.acquire_instance_lock(args.directory) as lock:
            missing=profiles.create_profile(lock,'Synthetic Missing',None,'EUR')
            (lock.profiles_dir/(missing.id+'.db')).unlink()  # only this newly created synthetic database
    # Fixed civil reference for repeatable report/forecast assertions; session monotonic time remains independent.
    civil=[datetime(2026,11,28,12,tzinfo=UTC)]
    state._now=lambda:civil[0]
    api._civil_day=lambda:civil[0].date()
    backup._auto_now=state._now
    stop=threading.Event();offset=[Fraction(0)];frozen=[None];anchor=[None];original=session.SessionManager;active=[]
    class TestManager(original):
        def __init__(self,*positional,**keywords):
            # Keep nanosecond and simulated decimal intervals exact. Float
            # anchor + seconds - last_activity can turn 839 into 839.0000000000018.
            keywords['clock']=lambda:(Fraction(time.monotonic_ns(),1_000_000_000) if frozen[0] is None else frozen[0])+offset[0]
            super().__init__(*positional,**keywords)
            active.append(self)
    def commands():
        for line in sys.stdin:
            if line.strip()=='STOP':stop.set();return
            if line.strip()=='SESSION_STATUS':
                manager=active[0]
                with manager._engine_lock:
                    value={'active':manager._token is not None,'elapsed':float(manager._clock()-manager._last_activity) if manager._token else None,'lock_minutes':manager._lock_minutes}
                print(json.dumps({'control':'session_status','value':value}),flush=True)
            if line.strip()=='ORACLE':
                def read(db):
                    def rows(table):
                        cursor=db.execute('SELECT * FROM '+table)
                        names=[column[0] for column in cursor.description]
                        return [dict(zip(names,row)) for row in cursor.fetchall()]
                    # Independent SQL effects oracle, serialized through the one real manager.
                    return {'revision':storage.read_revision(db),'meta':rows('meta'),
                            'transactions':rows('transactions'),'products':rows('products'),
                            'groups':rows('product_groups'),'categories':rows('categories'),'rules':rows('rules'),
                            'models':rows('import_models'),'planned':rows('planned'),'matches':rows('plan_matches'),
                            'batches':rows('import_batches'),
                            'integrity':db.execute('PRAGMA integrity_check').fetchone()[0],
                            'foreign_keys':db.execute('PRAGMA foreign_key_check').fetchall()}
                print(json.dumps({'control':'oracle','value':active[0].execute(active[0]._token,read,user_activity=False)}),flush=True)
            if line.startswith('DAY '):
                civil[0]=datetime.fromisoformat(line.split()[1]+'T12:00:00+00:00')
                print(json.dumps({'control':'day'}),flush=True)
            if line.startswith('SESSION_ELAPSED '):
                manager=active[0]
                with manager._engine_lock:
                    if anchor[0] is None:anchor[0]=manager._last_activity
                    frozen[0]=anchor[0]+Fraction(line.split()[1]);offset[0]=Fraction(0)
                    unchanged=manager._last_activity==anchor[0]
                print(json.dumps({'control':'elapsed','value':unchanged}),flush=True)
            if line.startswith('ADVANCE '):
                offset[0]+=Fraction(line.split()[1])
                print(json.dumps({'control':'advanced'}),flush=True)
        stop.set()
    threading.Thread(target=commands,daemon=True).start();session.SessionManager=TestManager;app.SessionManager=TestManager
    try:app.run(args.directory,stop,browser_open=opened)
    finally:session.SessionManager=original;app.SessionManager=original
    return 0
def synthetic_updates(kind):
    """Test-only update channel: a synthetic release served in process, a stand-in verifier, no network."""
    from pecunia import distribution,updates
    from tests.test_updates import FakeTransport,SyntheticRelease,channel
    release=SyntheticRelease('1.2.0',notes='ADD: synthetic feature\nFIX: synthetic defect\n<script>alert(1)</script>',
                             published_at='2026-11-25T23:30:00Z')
    answers={} if kind=='unreachable' else SyntheticRelease('1.0.0').answers() if kind=='current' else release.answers()
    original=updates.UpdateService.__init__
    def init(service,manager,data_dir,stop_requested,**options):
        original(service,manager,data_dir,stop_requested,channel=channel(),transport=FakeTransport(answers),
                 kind=distribution.INSTALLED if kind in ('available-installed','available-shared') else distribution.PORTABLE,
                 running_version='1.0.0',
                 installation_scope=lambda:distribution.ALL_USERS if kind=='available-shared' else distribution.CURRENT_USER,
                 launch=lambda arguments,**ignored:None)
    updates.UpdateService.__init__=init
if __name__=='__main__':raise SystemExit(main())
