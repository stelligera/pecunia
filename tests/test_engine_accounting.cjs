"use strict";
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {fixture}=require('./gui_preview/unit.cjs');
const ordinary=(extra={})=>({expected_revision:7,id:null,account:'Account',kind:'expense',input_amount_minor:123,refund:false,date:'2026-11-01',description:'Synthetic',category:'Category',note:'Private local note',fiscal_deduction_enabled:false,...extra});
test('Ordinary signs, safe integers, deductions and exact revision reach native writer',async()=>{
 const f=await fixture();await f.transactions.saveMovement(ordinary({fiscal_deduction_enabled:true,fiscal_deduction_minor:23}));
 assert.equal(f.calls[0].path,'/api/transactions/save');
 assert.equal(f.calls[0].body.amount_minor,-123);
 assert.equal(f.calls[0].body.deduction_minor,23);
 assert.equal(f.calls[0].body.expected_revision,7);
 await f.transactions.saveMovement(ordinary({kind:'income',input_amount_minor:10000000000000}));assert.equal(f.calls[1].body.amount_minor,10000000000000);
 for(const value of [0,-1,Number.MAX_SAFE_INTEGER+1,1.5])await assert.rejects(f.transactions.saveMovement(ordinary({input_amount_minor:value})),{code:'data.invalid'});
 assert.equal(f.calls.length,2);
});
test('Stale draft, foreign product and positive-expense refund cannot write',async()=>{
 const f=await fixture();await assert.rejects(f.transactions.saveMovement(ordinary({expected_revision:6})),{code:'data.conflict'});
 await assert.rejects(f.transactions.saveMovement(ordinary({account:'Foreign profile'})),{code:'data.invalid'});
 await assert.rejects(f.transactions.saveMovement(ordinary({refund:true})),{code:'engine.unsupported_refund'});assert.equal(f.calls.length,0);
});
function pair(f){f.snapshot.movements=[{id:'out',transfer_id:'pair',transfer_leg:'out',transfer_peer_id:'in',kind:'transfer',product_id:'a',amount_minor:-123,date:'2026-11-01',description:'Synthetic',note:'Private local note'},{id:'in',transfer_id:'pair',transfer_leg:'in',transfer_peer_id:'out',kind:'transfer',product_id:'b',amount_minor:123,date:'2026-11-02',description:'Other side',note:'Other note'}];}
test('Transfer creation and per-leg update preserve the untouched side',async()=>{
 const f=await fixture();
 await f.transactions.saveMovement(ordinary({kind:'transfer',destination:'Cash'}));
 assert.equal(f.calls[0].body.operation,'create');
 assert.equal(f.calls[0].body.from_product_id,'a');
 assert.equal(f.calls[0].body.to_product_id,'b');
 pair(f);
 await f.transactions.saveMovement(ordinary({id:'out',kind:'transfer',destination:'Cash',description:'Edited'}));
 const body=f.calls[1].body;
 assert.equal(body.operation,'update');
 assert.equal(body.out_description,'Edited');
 assert.ok(!Object.hasOwn(body,'in_description'));
 assert.ok(!Object.hasOwn(body,'in_date'));
});
test('Transfer product change and reverse are one atomic native operation each',async()=>{
 const f=await fixture();
 pair(f);
 await f.transactions.saveMovement(ordinary({id:'out',kind:'transfer',destination:'Third'}));
 assert.equal(f.calls[0].body.operation,'change_product');
 assert.equal(f.calls[0].body.new_product_id,'c');
 await f.transactions.saveMovement(ordinary({id:'out',kind:'transfer',account:'Cash',destination:'Account'}));assert.equal(f.calls[1].body.operation,'reverse');
 await f.transactions.saveMovement(ordinary({id:'out',kind:'transfer',destination:'Third',description:'Combined edit'}));
 assert.equal(f.calls.length,3);assert.equal(f.calls[2].body.operation,'update');
 assert.equal(f.calls[2].body.leg,'in');assert.equal(f.calls[2].body.new_product_id,'c');
 assert.equal(f.calls[2].body.out_description,'Combined edit');assert.equal(f.calls[2].body.expected_revision,7);
});
test('Settings preview/save omit untouched sections and preserve saved rule IDs',async()=>{
 const f=await fixture();await f.settings.saveSettings({_operation:'categories',settings_revision:7,categories:['Renamed'],category_renames:{Category:'Renamed'}});
 assert.equal(f.reads[0].path,'/api/settings/preview');
 assert.equal(f.calls[0].path,'/api/settings/save');
 const body=f.calls[0].body;
 assert.deepEqual(Object.keys(body).sort(),['categories','expected_revision']);
 assert.equal(body.categories[0].id,'cat');
 assert.equal(f.snapshot.settings.import_models[0].columns.amount,'Native');
 await f.settings.saveSettings({_operation:'rules',settings_revision:7,rules:[{id:'rule-id',contains:'changed',category:'Category'}]});assert.equal(f.calls[1].body.rules[0].id,'rule-id');
});
test('Plan updates preserve opposite date and description; match candidates come from native reader',async()=>{
 const f=await fixture();
 f.snapshot.plans=[{id:'p-out',transfer_id:'pair',amount_minor:-123,date:'2026-11-01',description:'Original out'},{id:'p-in',transfer_id:'pair',amount_minor:123,date:'2026-12-02',description:'Original in'}];
 await f.plans.savePlan(ordinary({id:'p-out',kind:'transfer',account:'a',destination:'b',description:'Changed out'}));
 const body=f.calls[0].body;
 assert.equal(body.operation,'update_transfer');
 assert.equal(body.in_date,'2026-12-02');
 assert.equal(body.in_description,'Original in');
 const value=await f.plans.candidates({id:'plan',expected_revision:7});
 assert.equal(value.candidates.length,1);
 assert.equal(value.candidates[0].id,'native-candidate');
 assert.equal(value.candidates[0].amount_minor,-999);
 await f.plans.linkPlan({id:'plan',transaction_id:'native-candidate',expected_revision:7,accept_differences:false});assert.equal(f.calls[1].body.accept_differences,false);
});
test('Filtered totals retain signs, transfers, zero and deductions beyond the Number safe limit',async()=>{
 const {transactions}=await fixture();const sandbox=transactions;
 const rows=Array.from({length:1001},()=>({kind:'income',amount_minor:10000000000000}));
 rows.push({kind:'expense',account:'Account',amount_minor:-123,fiscal_deduction_minor:50,fiscal_deduction_enabled:true},{kind:'expense',amount_minor:20},{kind:'transfer',amount_minor:-7},{kind:'transfer',amount_minor:7},{kind:'income',amount_minor:0});
 const sum=sandbox.filteredTotals(rows);
 assert.equal(sum.income,10010000000000007n);
 assert.equal(sum.expenses,110n);
 assert.equal(sum.fiscal_deduction_minor,50n);
 assert.equal(sandbox.filteredTotals([]).income,0n);
 assert.equal(sandbox.filteredTotals([{kind:'expense',amount_minor:0}]).expenses,0n);
});

test('A new empty group never duplicates ungrouped products; unrelated models stay omitted',async()=>{
 const f=await fixture();
 await f.settings.saveSettings({_operation:'groups',settings_revision:7,product_groups:[{id:null,name:'New group'}]});
 const layout=f.calls[0].body.product_layout;
 assert.equal(layout.groups.length,1);
 assert.equal(layout.groups[0].products.length,0);
 assert.equal(layout.ungrouped_products.length,3);
 assert.ok(!Object.hasOwn(f.calls[0].body,'import_models'));
});

test('Rejected or superseded native previews reread state without retrying or writing',async()=>{
 for(const response of [()=>{const error=new Error('Synthetic conflict');error.code='data.conflict';throw error;},()=>({revision:8,planned:{id:'plan'},candidates:[]})]){
  const f=await fixture(response);
  await assert.rejects(f.plans.candidates({id:'plan',expected_revision:7}),{code:'data.conflict'});assert.equal(f.refreshes,1);assert.equal(f.reads.length,1);assert.equal(f.calls.length,0);
 }
});

test('A state reply that still contradicts the corrected period cannot publish a snapshot',async()=>{
 const f=await fixture(),fetchState=globalThis.fetch;
 const month=Number(f.snapshot.as_of_date.slice(5,7)),requests=[];
 f.state.clearState();
 globalThis.fetch=async (url,options)=>{
  const response=await fetchState(url,options);
  const query=new URL(url,'http://fixture.invalid').searchParams;
  requests.push(query.get('month'));
  const {state}=await response.json();
  return {ok:true,status:200,json:async()=>({state:{...state,month:null}})};
 };
 try{
  await assert.rejects(f.state.refresh(),{code:'data.conflict'});
  assert.deepEqual(requests,[null,String(month)]);
  assert.equal(f.state.native,null);
  assert.equal(f.calls.length,0);
 }finally{globalThis.fetch=fetchState;}
});
