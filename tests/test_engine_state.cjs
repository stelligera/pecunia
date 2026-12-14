"use strict";
const assert=require('node:assert/strict');
const {test}=require('node:test');
let presentation,ui;
require('node:test').before(async()=>{const m=await require('./gui_preview/unit.cjs').load();presentation=m.state;ui=m.ui;});
function fixture(){
 const product={id:'p',name:'Synthetic',type:'checking',opening_date:'2026-01-01',opening_balance_minor:0,savings_mode:'percentage',savings_bps:1,savings_fixed_minor:0};
 const flows={income_minor:101,expense_minor:99,ordinary_net_minor:2,transfer_in_minor:0,transfer_out_minor:0,deduction_minor:0,total_in_minor:101,total_out_minor:99,total_net_minor:2};
 const goal={flows,activity_count:2,status:'on_track',target_minor:0,spending_budget_minor:101,remaining_budget_minor:2,savings_rate:'2.0'};
 const months=Array.from({length:12},(_,i)=>({month:i+1,actual:flows,scenario:flows}));
 return {global_deduction_minor:0,revision:0,currency_code:'USD',profile:{id:'profile'},settings:{product_layout:{groups:[],ungrouped_products:[product],ungrouped_position:0},categories:[],rules:[],import_models:[]},
  year:2026,month:null,as_of_date:'2026-11-28',include_planned:false,annual_report:{months,year_actual:flows,year_scenario:flows},savings_reports:[{product_id:'p',goal:{mode:'percentage',fixed_minor:0,bps:1},months:months.map(m=>({...m,actual:goal,scenario:goal})),year_actual:goal,year_scenario:goal}],
  movements:[],plans:[],balances:{as_of_date:'2026-11-28',product_balances:[{product_id:'p',balance_minor:null}]},projected_balances:null};
}
test('Global fiscal response requires an exact nonnegative scalar and preserves zero',()=>{
 for(const value of [undefined,null,-1,1.5,Number.MAX_SAFE_INTEGER+1]){
  const s=fixture();s.global_deduction_minor=value;
  assert.throws(()=>presentation.mapState(s,[],x=>x));
 }
 for(const value of [0,1,Number.MAX_SAFE_INTEGER]){
  const s=fixture();s.global_deduction_minor=value;
  assert.equal(presentation.mapState(s,[],x=>x).global_deduction_minor,value);
 }
});

test('Dashboard year membership uses whole-profile actual dates and only eligible native plans',()=>{
 const s=fixture();
 s.settings.product_layout.ungrouped_products[0].opening_date='1998-01-01';
 assert.deepEqual(presentation.dashboardYears(s),['2026']);
 s.movements=[{date:'1900-01-01',kind:'expense'},{date:'2199-12-31',kind:'income'},
  {date:'2041-01-01',kind:'transfer'},{date:'2041-01-01',kind:'transfer'}];
 s.plans=[{date:'2090-01-01',status:'matched'},{date:'1999-01-01',status:'expired'},
  {date:'2020-01-01',status:'pending'},{date:s.as_of_date,status:'pending'},
  {date:'2042-01-01',kind:'transfer',status:'pending'},{date:'2043-01-01',kind:'transfer',status:'pending'}];
 assert.deepEqual(presentation.dashboardYears(s),['2199','2041','2026','1900']);
 s.include_planned=true;
 assert.deepEqual(presentation.dashboardYears(s),['2199','2043','2042','2041','2026','1900']);
});
test('Dashboard period defaults are explicit and a past horizon uses actual mode',()=>{
 assert.deepEqual(presentation.dashboardPeriod(2001,'2026-11','2026-11-28',true),{year:2001,month:null,include_planned:false,horizon_date:null});
 assert.deepEqual(presentation.dashboardPeriod(2026,'2001-02','2026-11-28',false),{year:2026,month:11,include_planned:false,horizon_date:null});
 assert.deepEqual(presentation.dashboardPeriod(2028,'2028-02','2026-11-28',true),{year:2028,month:2,include_planned:true,horizon_date:'2028-02-29'});
 assert.deepEqual(presentation.dashboardPeriod(2026,'all','2026-11-28',false),{year:2026,month:null,include_planned:false,horizon_date:null});
});
test('Native zero, null, canonical rates and independently supplied totals survive mapping',()=>{
 const s=fixture(),mapped=presentation.mapState(s,[],k=>k);
 assert.equal(mapped.balances[0].balance_minor,null);
 assert.equal(mapped.account_reports.Synthetic.total.savings_target,0);
 assert.equal(mapped.account_reports.Synthetic.total.savings_rate,'2.0');
 assert.equal(mapped.report.total.net,2);
 s.savings_reports[0].year_actual.remaining_budget_minor=-9001;
 assert.equal(presentation.mapState(s,[],k=>k).account_reports.Synthetic.total.remaining_budget,-9001,'Never recompute a financial oracle in the frontend');
});
test('Projected balance and its date come from their native fields',()=>{
 const s=fixture();s.include_planned=true;s.projected_balances={horizon_date:'2026-12-31',product_balances:[{product_id:'p',real_balance_minor:99,projected_balance_minor:-10000000000000}]};
 const mapped=presentation.mapState(s,[],k=>k);assert.equal(mapped.balances[0].balance_minor,-10000000000000);assert.equal(mapped.balances[0].as_of,'2026-12-31');
});
test('Native product order, filtered row counts and future actual movements remain intact',()=>{
 const s=fixture(),p=s.settings.product_layout.ungrouped_products[0];
 s.settings.product_layout.groups=[{id:'g',name:'Group',products:[{...p,id:'q',name:'Other'}]}];
 s.settings.product_layout.ungrouped_position=0;
 s.movements=[{id:'a',product_id:'p',date:'2026-12-30',description:'Synthetic'},{id:'b',product_id:'q',date:'2026-11-01',description:'Other'}];s.product_id='p';
 const mapped=presentation.mapState(s,[],k=>k);
 assert.equal(mapped.config.products[0].id,'p');
 assert.equal(mapped.config.product_ungrouped_position,0);
 assert.equal(mapped.report.total.count,1);
 assert.equal(mapped.report.months[11].count,1);
});
test('Invalid currency and invalid revision never receive an implicit default',()=>{
 const s=fixture();
 delete s.currency_code;
 assert.throws(()=>presentation.mapState(s,[],k=>k));
 s.currency_code='JPY';
 assert.throws(()=>presentation.mapState(s,[],k=>k));
 s.currency_code='EUR';
 s.revision=Number.MAX_SAFE_INTEGER+1;
 assert.throws(()=>presentation.mapState(s,[],k=>k));
});


test('Shared money formatter keeps the last minor unit at the JSON safe-integer boundary',()=>{
 const context=ui;
 assert.equal(context.money(Number.MAX_SAFE_INTEGER),'US$90,071,992,547,409.91');
 assert.equal(context.money(-Number.MAX_SAFE_INTEGER),'-US$90,071,992,547,409.91');
 assert.equal(context.money(-1),'-US$0.01');
 assert.equal(context.money(0),'US$0.00');
 assert.equal(context.formatMinor(10010000000000007n),'US$100,100,000,000,000.07');
 assert.throws(()=>context.money(Number.MAX_SAFE_INTEGER+1));
});
