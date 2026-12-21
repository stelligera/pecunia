'use strict';
// The Movements combined view of actual and planned transactions, over the real engine and the synthetic
// "combined-view" scenario (civil reference day 2026-11-28). Every expected row comes from the SQL oracle.
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {expect}=require('playwright/test');
const {assertClean,overflow}=require('./gui_preview/runtime.cjs');
const suite=require('./gui_preview/contract.cjs').createSuite('combined-view');
const {open,view,shot}=suite;
const TODAY='2026-11-28';
const SHARED='c0ffee'.padStart(32,'0');
const catalogue=language=>require('../web/locales/'+language+'.json');
const oracle=page=>page.runtime.control('ORACLE','oracle');
// Pending plans: no match and dated on or after the reference day (the documented plan status rule).
const pendingPlans=db=>db.planned.filter(plan=>!db.matches.some(match=>match.planned_id===plan.id)&&plan.date>=TODAY);
const plural=(entry,count)=>(count===1?entry.one:entry.other).replace('{count}',String(count));
const toggle=page=>page.locator('#filter-include-planned');
// The summary expected for the given actual and planned rows of the oracle, by the documented rules: income adds
// incomes and incoming transfer sides (a refund is an ordinary income), net expenses add expenses and outgoing transfer
// sides, tax deductions come from actual expenses only. `planned` is null when plans are not included. The app's own
// money formatter renders the amounts, so only the arithmetic and the wording are checked independently.
async function expectedSummary(page,c,actual,planned){
 const rows=[...actual,...(planned||[])],sum=list=>list.reduce((total,row)=>total+BigInt(row.amount_minor),0n);
 const income=sum(rows.filter(row=>row.kind==='income'||row.kind==='transfer'&&row.amount_minor>0));
 const expenses=-sum(rows.filter(row=>row.kind==='expense'||row.kind==='transfer'&&row.amount_minor<0));
 const deductions=actual.filter(row=>row.kind==='expense').reduce((total,row)=>total+BigInt(row.deduction_minor||0),0n);
 const [i,e,d]=await page.evaluate(async values=>{const {formatMinor}=await import('/ui.js');return values.map(value=>formatMinor(BigInt(value)));},
  [income,expenses,deductions].map(String));
 const amounts=template=>template.replace('{income}',i).replace('{expenses}',e).replace('{deductions}',d);
 if(planned===null)return amounts(plural(c['transactions.list.totals'],actual.length));
 const count=planned.length?plural(c['transactions.list.planned_count'],planned.length):c['transactions.list.planned_count_none'];
 return amounts(plural(c['transactions.list.totals_with_planned'],actual.length+planned.length)).replace('{planned}',count);
}

// Every listed row of every page, in display order, with its record type.
async function listed(page){
 while(await page.locator('#previous-page').isEnabled())await page.locator('#previous-page').click();
 const rows=[];
 for(;;){
  rows.push(...await page.locator('#transactions-body tr').evaluateAll(lines=>lines.filter(line=>line.querySelector('[data-edit],[data-plan-edit]')).map(line=>{
   const plan=line.querySelector('[data-plan-edit]');
   return {planned:Boolean(plan),id:plan?plan.dataset.planEdit:line.querySelector('[data-edit]').dataset.edit,
    badge:Boolean(line.querySelector('.planned-row-badge')),checkbox:Boolean(line.querySelector('[data-bulk-id]')),
    actualActions:Boolean(line.querySelector('[data-edit],[data-delete]')),planActions:Boolean(line.querySelector('[data-plan-edit],[data-plan-delete]'))};
  })));
  if(await page.locator('#next-page').isDisabled())break;
  await page.locator('#next-page').click();
 }
 return rows;
}
const ids=(rows,planned)=>rows.filter(row=>row.planned===planned).map(row=>row.id).sort();

for(const [language,theme,width,height] of [['it-IT','light',1440,1000],['en-GB','dark',390,844]])
test('Combined view lists pending plans only, totals the whole filtered result and writes nothing '+language,{timeout:120000},async()=>{
 const c=catalogue(language),page=await open('combined-view',{language,theme});
 try{
  await page.setViewportSize({width,height});
  const db=await oracle(page),pending=pendingPlans(db);
  assert.equal(pending.length,7,'the scenario has seven pending plans');
  // Expired and matched plans exist, so their exclusion from rows and totals is observable.
  assert.ok(db.planned.some(plan=>plan.date<TODAY)&&db.matches.length>0);
  assert.ok(pending.some(plan=>plan.kind==='income')&&pending.some(plan=>plan.kind==='transfer'));
  await view(page,'transactions');
  await expect(toggle(page)).not.toBeChecked();
  await expect(toggle(page)).toHaveAccessibleName(c['transactions.filters.include_planned']);
  await expect(page.locator('#transactions-actual-note')).toHaveText(c['transactions.filters.actual_only']);
  const actualOnly=await listed(page),summaryOff=await expectedSummary(page,c,db.transactions,null);
  await expect(page.locator('#filtered-summary')).toHaveText(summaryOff);
  assert.deepEqual(ids(actualOnly,false),db.transactions.map(row=>row.id).sort());
  assert.equal(actualOnly.filter(row=>row.planned).length,0);
  await shot(page,language+'-'+theme+'-off');

  let stateReads=0;
  page.on('request',request=>{if(new URL(request.url()).pathname==='/api/state')stateReads++;});
  await toggle(page).check();
  await expect(page.locator('#transactions-actual-note')).toHaveText(c['transactions.filters.combined_note']);
  const summaryOn=await expectedSummary(page,c,db.transactions,pending);
  assert.notEqual(summaryOn,summaryOff);
  await expect(page.locator('#filtered-summary')).toHaveText(summaryOn);
  await shot(page,language+'-'+theme+'-on');
  const combined=await listed(page);
  assert.deepEqual(ids(combined,false),ids(actualOnly,false),'every actual movement is still listed across the pages');
  assert.deepEqual(ids(combined,true),pending.map(row=>row.id).sort(),'matched and expired plans are never listed');
  for(const row of combined){
   assert.equal(row.badge,row.planned);
   assert.equal(row.checkbox,!row.planned,'only an actual row has a bulk checkbox');
   assert.equal(row.actualActions,!row.planned,'a plan row never carries the actual actions');
   assert.equal(row.planActions,row.planned);
  }
  // Newest day first; on one day the actual movements precede the plans.
  const dated=combined.map(row=>({...row,date:(row.planned?db.planned:db.transactions).find(item=>item.id===row.id).date}));
  for(let i=1;i<dated.length;i++){
   assert.ok(dated[i-1].date>=dated[i].date,'date order');
   if(dated[i-1].date===dated[i].date)assert.ok(!dated[i-1].planned||dated[i].planned,'actual before planned on one day');
  }
  assert.equal(await page.locator('#page-label').textContent(),c['common.pagination.page_of'].replace('{page}','2').replace('{total}','2'));
  await expect(page.locator('#filtered-summary')).toHaveText(summaryOn,{message:'the summary does not depend on the page'});
  await page.locator('#previous-page').click();
  await expect(page.locator('#filtered-summary')).toHaveText(summaryOn);
  const badge=page.locator('.planned-row-badge').first();
  await expect(badge).toHaveAttribute('title',c['transactions.list.planned_hint']);
  await expect(badge.locator('[aria-hidden=true]')).toHaveText(c['plans.status.planned']);
  await expect(badge.locator('.sr-only')).toHaveText(c['transactions.list.planned_hint']);

  // Filters apply to both types; "Tax deductions only" never keeps a plan.
  await page.locator('#filter-deduction').check();
  assert.deepEqual(ids(await listed(page),true),[]);
  const deductible=db.transactions.filter(row=>row.kind==='expense'&&row.deduction_minor>0);
  await expect(page.locator('#filtered-summary')).toHaveText(await expectedSummary(page,c,deductible,[]));
  await page.locator('#filter-deduction').uncheck();
  await page.selectOption('#filter-kind','transfer');
  assert.deepEqual(ids(await listed(page),true),pending.filter(row=>row.kind==='transfer').map(row=>row.id).sort());
  await expect(page.locator('#filtered-summary')).toHaveText(await expectedSummary(page,c,
   db.transactions.filter(row=>row.kind==='transfer'),pending.filter(row=>row.kind==='transfer')));
  await page.selectOption('#filter-kind','income');
  await expect(page.locator('#filtered-summary')).toHaveText(await expectedSummary(page,c,
   db.transactions.filter(row=>row.kind==='income'),pending.filter(row=>row.kind==='income')));
  await page.selectOption('#filter-kind','');
  const forecastOnly=db.categories.find(row=>row.name==='Synthetic Forecast Only').id;
  await page.selectOption('#filter-category',forecastOnly);
  const only=await listed(page);
  assert.deepEqual(only.map(row=>row.planned),[true],'a category with forecasts only lists its plan');
  await expect(page.locator('#filtered-summary')).toHaveText(await expectedSummary(page,c,[],pending.filter(row=>row.category_id===forecastOnly)));
  await page.selectOption('#filter-category','');
  await page.locator('#filter-search').fill('Shared');await page.locator('#filter-search').press('Tab');
  const shared=await listed(page);
  assert.deepEqual(shared.map(row=>[row.planned,row.id]).sort(),[[false,SHARED],[true,SHARED]]);
  await page.locator('#reset-filters').click();
  await expect(toggle(page)).toBeChecked();

  // Sorting is shared and keeps both types.
  await page.locator('#view-transactions [data-table-sort=amount]').click();
  const sorted=await listed(page);
  const amount=row=>BigInt((row.planned?db.planned:db.transactions).find(item=>item.id===row.id).amount_minor);
  for(let i=1;i<sorted.length;i++)assert.ok(amount(sorted[i-1])<=amount(sorted[i]),'amount order');
  assert.equal(sorted.filter(row=>row.planned).length,7);

  assert.equal(stateReads,0,'showing, filtering and sorting plans reads nothing from the engine');
  // Volatile state: kept across views, independent of the Dashboard control, cleared by a new start.
  await view(page,'dashboard');
  await expect(page.locator('#include-planned')).not.toBeChecked();
  await view(page,'transactions');
  await expect(toggle(page)).toBeChecked();
  await expect(page.locator('#filtered-summary')).toHaveText(summaryOn);
  await toggle(page).uncheck();
  await expect(page.locator('#filtered-summary')).toHaveText(summaryOff);
  await expect(page.locator('#transactions-actual-note')).toHaveText(c['transactions.filters.actual_only']);
  await toggle(page).check();
  assert.deepEqual(await oracle(page),db,'viewing, filtering and sorting write nothing');
  // A reload starts the interface again on the current view; the planned view starts unchecked.
  await page.reload();
  await expect(page.locator('#view-transactions')).toBeVisible();
  await expect(page.locator('#transactions-body tr').first()).toBeVisible();
  await expect(toggle(page)).not.toBeChecked();
  assert.equal(await page.locator('#transactions-body [data-plan-edit]').count(),0);
  await overflow(page);
 }finally{await page.close();}
});

test('Rows sharing an identifier keep their record type in every action',{timeout:120000},async()=>{
 const c=catalogue('it-IT'),page=await open('combined-view',{language:'it-IT',theme:'light'});
 try{
  await page.setViewportSize({width:1440,height:1000});
  const start=await oracle(page);
  assert.ok(start.transactions.some(row=>row.id===SHARED)&&start.planned.some(row=>row.id===SHARED));
  await view(page,'transactions');
  await toggle(page).check();
  await page.locator('#filter-search').fill('Shared');await page.locator('#filter-search').press('Tab');
  const editor=page.locator('#edit-dialog');

  // The plan edit opens the planned editor on the plan, and saves the plan only.
  await page.locator('#transactions-body [data-plan-edit="'+SHARED+'"]').click();
  await expect(editor).toBeVisible();
  await expect(page.locator('#edit-title')).toHaveText(c['plans.editor.edit_title']);
  await expect(page.locator('#edit-description')).toHaveValue('Synthetic Shared Planned');
  await page.locator('#edit-description').fill('Synthetic Shared Planned edited');
  await page.locator('#edit-form [type=submit]').click();
  await expect(editor).toBeHidden();
  let db=await oracle(page);
  assert.equal(db.planned.find(row=>row.id===SHARED).description,'Synthetic Shared Planned edited');
  assert.deepEqual(db.transactions,start.transactions,'the actual movement with the same identifier is unchanged');
  assert.equal(db.revision,start.revision+1);

  // The actual edit opens the actual editor on the movement; closing writes nothing.
  await page.locator('#transactions-body [data-edit="'+SHARED+'"]').click();
  await expect(page.locator('#edit-title')).toHaveText(c['transactions.editor.edit_title']);
  await expect(page.locator('#edit-description')).toHaveValue('Synthetic Shared Actual');
  await page.locator('#close-edit').click();await expect(editor).toBeHidden();
  assert.deepEqual(await oracle(page),db);

  // Bulk selection, its deletion preview, export and print never receive a plan.
  await page.locator('#reset-filters').click();
  await page.locator('#toggle-bulk').click();
  await page.locator('#bulk-select-page').check();
  const pageActual=await page.locator('#transactions-body [data-edit]').count();
  await expect(page.locator('#bulk-selection-count')).toContainText(String(pageActual));
  assert.ok(await page.locator('#transactions-body [data-plan-edit]').count()>0,'page one shows plans');
  const preview=page.waitForRequest(request=>new URL(request.url()).pathname==='/api/transactions/delete/preview');
  await page.locator('#bulk-preview').click();
  const previewIds=(await preview).postDataJSON().ids;
  const actualOnPage=await page.locator('#transactions-body [data-edit]').evaluateAll(nodes=>nodes.map(node=>node.dataset.edit));
  assert.deepEqual([...previewIds].sort(),[...actualOnPage].sort());
  await page.locator('dialog[open]').last().press('Escape');
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  await page.locator('#toggle-bulk').click();
  const filtered=await page.evaluate(async()=>(await import('/transactions.js')).getFiltered().map(row=>row.id).sort());
  assert.deepEqual(filtered,db.transactions.map(row=>row.id).sort());
  await page.locator('#export').click();await page.selectOption('[name=export_scope]','filtered');
  const exported=page.waitForRequest(request=>new URL(request.url()).pathname==='/api/export'),download=page.waitForEvent('download');
  await page.locator('dialog[open] button.primary').click();
  assert.deepEqual((await exported).postDataJSON().ids.sort(),filtered);await download;
  await page.evaluate(()=>{window.print=()=>{};});
  await page.locator('#print-movements').click();
  await page.locator('.movements-print-dialog [name=print_scope]').selectOption('filtered');
  const printed=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/transactions/print');
  await page.locator('.movements-print-dialog .dialog-footer .primary').click();
  const printData=await (await printed).json();
  // The printed rows are exactly the actual movements: no plan description appears.
  assert.deepEqual(printData.rows.map(row=>row.description).sort(),db.transactions.map(row=>row.description).sort());
  await page.locator('.movements-print-dialog').press('Escape');

  // Deleting the plan removes the plan only.
  await page.locator('#filter-search').fill('Shared');await page.locator('#filter-search').press('Tab');
  await page.locator('#transactions-body [data-plan-delete="'+SHARED+'"]').click();
  await expect(page.locator('#delete-confirm-message')).toHaveText(c['plans.delete.question']);
  await page.locator('#cancel-delete-confirm').click();
  assert.deepEqual(await oracle(page),db,'cancelling writes nothing');
  await page.locator('#transactions-body [data-plan-delete="'+SHARED+'"]').click();
  await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#transactions-body [data-plan-edit]')).toHaveCount(0);
  const after=await oracle(page);
  assert.equal(after.planned.some(row=>row.id===SHARED),false);
  assert.deepEqual(after.transactions,db.transactions);
  assert.equal(after.planned.length,db.planned.length-1);
  await expect(page.locator('#transactions-body [data-edit="'+SHARED+'"]')).toHaveCount(1);
  await assertClean(page,page.observed);
 }finally{await page.close();}
});

for(const [language,theme,origin] of [['it-IT','dark','transactions'],['en-GB','light','dashboard']])
test('Deleting a planned transfer states that both planned sides go '+language+' from '+origin,{timeout:120000},async()=>{
 const c=catalogue(language),page=await open('combined-view',{language,theme});
 try{
  const start=await oracle(page),pair=start.planned.filter(row=>row.transfer_id!==null).map(row=>row.id).sort();
  assert.equal(pair.length,2);
  const body=origin==='transactions'?'#transactions-body':'#planned-body';
  if(origin==='transactions'){await view(page,'transactions');await toggle(page).check();}
  const row=page.locator(body+' tr').filter({hasText:'Synthetic Planned Transfer'});
  await expect(row).toHaveCount(2);
  await row.first().locator('[data-plan-delete]').click();
  const message=page.locator('#delete-confirm-message');
  await expect(message).toHaveText(c['plans.delete.question']+'\n\n'+c['plans.delete.transfer_pair']);
  await shot(page.locator('#delete-confirm-dialog'),language+'-'+theme+'-transfer-consent-'+origin);
  await page.locator('#cancel-delete-confirm').click();
  assert.deepEqual(await oracle(page),start,'cancelling writes nothing');
  await row.first().locator('[data-plan-delete]').click();
  await page.locator('#accept-delete-confirm').click();
  await expect(row).toHaveCount(0);
  const after=await oracle(page);
  assert.deepEqual(start.planned.filter(plan=>!after.planned.some(other=>other.id===plan.id)).map(plan=>plan.id).sort(),pair);
  assert.deepEqual(after.transactions,start.transactions);
  assert.equal(after.revision,start.revision+1);
  await assertClean(page,page.observed);
 }finally{await page.close();}
});

test('A profile change turns the planned view off',{timeout:120000},async()=>{
 const c=catalogue('it-IT'),page=await open('combined-view',{language:'it-IT',theme:'light'});
 try{
  await view(page,'transactions');
  await toggle(page).check();
  await expect(page.locator('#transactions-body [data-plan-edit]').first()).toBeVisible();
  await page.locator('[data-view=settings]').click();
  await page.locator('#definitive-profile').getByRole('button',{name:'Nuovo profilo',exact:true}).click();
  await page.locator('dialog[open] input[name=name]').fill('Synthetic Second');
  await page.selectOption('dialog[open] select[name=currency]','EUR');
  await page.locator('dialog[open] button.primary').click();
  await expect(page.locator('#definitive-profile .definitive-profile-name')).toHaveText('Synthetic Second');
  await view(page,'transactions');
  await expect(toggle(page)).not.toBeChecked();
  await expect(page.locator('#transactions-actual-note')).toHaveText(c['transactions.filters.actual_only']);
  assert.equal(await page.locator('#transactions-body [data-plan-edit]').count(),0);
  await assertClean(page,page.observed);
 }finally{await page.close();}
});

for(const theme of ['light','dark'])
test('Actual and planned rows share the row highlight '+theme,{timeout:120000},async()=>{
 const page=await open('combined-view',{language:'en-GB',theme});
 try{
  await page.setViewportSize({width:1440,height:1000});
  await view(page,'transactions');
  await toggle(page).check();
  const actual=page.locator('#transactions-body tr:has([data-edit])').first(),planned=page.locator('#transactions-body tr[data-planned-row]').first();
  const background=row=>row.evaluate(node=>getComputedStyle(node).backgroundColor);
  // The highlight colour is the shared row-hover token of the current theme.
  const token=await page.evaluate(()=>{const probe=document.createElement('div');probe.style.background='var(--row-hover-bg)';document.body.append(probe);
   const value=getComputedStyle(probe).backgroundColor;probe.remove();return value;});
  await page.mouse.move(0,0);
  const resting=await background(planned);
  assert.equal(resting,await background(actual),'both rows rest alike');
  assert.notEqual(resting,token);
  for(const row of [actual,planned]){
   await row.locator('td.date-cell').hover();
   await expect.poll(()=>background(row)).toBe(token);
  }
  // Keyboard focus inside a row highlights it in the same way.
  await page.mouse.move(0,0);
  await planned.locator('[data-plan-edit]').focus();
  await expect.poll(()=>background(planned)).toBe(token);
  await expect(planned.locator('.planned-row-badge')).toBeVisible();
  await assertClean(page,page.observed);
 }finally{await page.close();}
});
