'use strict';
const {settleMotion}=require('./gui_preview/motion.cjs');
const assert=require('node:assert/strict'),{test}=require('node:test');
const {expect}=require('playwright/test');
const suite=require('./gui_preview/contract.cjs').createSuite('interaction-contracts');
const {open,view,results}=suite;
test('Native controls, row spacing and shared password frame',async()=>{
 const page=await open('plain');try{
  const row=await page.locator('.recent-row').first().evaluate(e=>({left:parseFloat(getComputedStyle(e).paddingLeft),right:parseFloat(getComputedStyle(e).paddingRight)}));
  await view(page,'settings');await page.getByRole('button',{name:'Nuovo profilo',exact:true}).click();await page.locator('dialog[open] input[name=protect]').check();
  await settleMotion(page);
  const geometry=await page.locator('dialog[open] .password-control').first().evaluate(e=>{const input=e.querySelector('input').getBoundingClientRect(),button=e.querySelector('button').getBoundingClientRect(),frame=e.getBoundingClientRect();return {left:button.left-input.right,right:frame.right-button.right,width:button.width,height:button.height};});
  results.controls={row,geometry};
  assert.ok(row.left>=8&&row.right===row.left,'Symmetric row padding');
  assert.ok(geometry.right>=0&&geometry.left>=0,'Eye follows the input inside the shared frame');
  assert.ok(geometry.width>=32&&geometry.height>=32);
 }finally{await page.close();}
});

const {api,ready,assertClean}=require('./gui_preview/runtime.cjs');
const oracle=page=>page.runtime.control('ORACLE','oracle');
const calls=(page,path)=>page.observed.calls.filter(call=>call.path===path).length;
// Playwright's 'networkidle' never comes while a page holds the single operational interface: its claim request stays
// open by design. apiSettled waits instead until no other API request of the page is in flight, on two consecutive
// checks separated by two rendering frames, so a request started by a just-finished reply is still awaited.
function apiActivity(page){
 const open=new Set(),path=request=>new URL(request.url()).pathname;
 page.on('request',request=>{if(path(request).startsWith('/api/')&&path(request)!=='/api/public/interface')open.add(request);});
 for(const event of ['requestfinished','requestfailed'])page.on(event,request=>open.delete(request));
 return async()=>{for(let i=0;i<2;i++){await expect.poll(()=>open.size).toBe(0);await page.evaluate(()=>new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(ok))));}await expect.poll(()=>open.size).toBe(0);};
}
async function snapshot(page){return page.evaluate(async()=>(await import('/state.js')).native);}
async function seedSettings(page,sections){const before=await snapshot(page);const result=await api(page,page.observed.credentials,'/api/settings/save',{expected_revision:before.revision,...sections});assert.equal(result.status,200);await page.evaluate(async()=>{await(await import('/state.js')).refresh();(await import('/settings.js')).renderSettings(true);});}
async function previewFile(page,rows=['2026-11-28;-1.23;Synthetic import;EUR']){
 await view(page,'import');await page.locator('#import-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n'+rows.join('\n')+'\n')});
 await expect(page.locator('#custom-mapping-panel')).toBeVisible();await page.selectOption('#custom-date-format','ymd');await page.selectOption('#custom-decimal','dot');
 for(const [field,column]of Object.entries({date:'1',amount:'2',description:'3',currency:'4'}))await page.selectOption('#custom-map-'+field,column);
 await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(Math.min(rows.length,50));
}
async function confirmOpening(page){const confirm=page.locator('dialog[open]:visible');await expect(confirm).toHaveCount(1);await expect(confirm.locator('table')).toHaveCount(2);await confirm.locator('[name=consent]').check();await confirm.locator('button.primary').click();await expect(page.locator('#opening-dialog')).not.toHaveAttribute('open','');}
test('Opening absence, zero, semantic no-op, preview, back and removal',async()=>{
 const page=await open('plain');try{
  await view(page,'settings');
  const layout=structuredClone((await snapshot(page)).settings.product_layout);
  layout.groups[0].products[0].opening_date=null;
  layout.groups[0].products[0].opening_balance_minor=null;
  await seedSettings(page,{product_layout:layout});
  const initial=await oracle(page);
  const native=await snapshot(page);
  const product=native.settings.product_layout.groups[0].products[0];
  assert.equal(product.opening_date,null,'Fixture starts absent');const trigger=page.locator('[data-open-opening="'+product.id+'"]');
  const previews=calls(page,'/api/settings/preview'),writes=calls(page,'/api/settings/save');
  await trigger.click();
  await expect(page.locator('.opening-enabled')).not.toBeChecked();
  await expect(page.locator('.opening-date')).toBeDisabled();
  await expect(page.locator('.opening-amount')).toHaveValue('');
  await page.locator('#opening-form [type=submit]').click();
  await expect(page.locator('#opening-dialog')).not.toBeVisible();
  assert.equal(calls(page,'/api/settings/preview'),previews);
  assert.deepEqual(await oracle(page),initial);
  await trigger.click();
  await page.locator('.opening-enabled').check();
  await expect(page.locator('.opening-amount')).toHaveValue('0,00');
  await expect(page.locator('.opening-date')).toHaveValue('2026-11-28');
  await page.locator('.opening-amount').fill('');await page.locator('#opening-form [type=submit]').click();assert.equal(calls(page,'/api/settings/preview'),previews);
  await page.locator('.opening-date').fill('2026-11-28');
  await page.locator('.opening-amount').fill('0');
  const previewReply=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/settings/preview');
  await page.locator('#opening-form [type=submit]').click();
  const openingEffect=(await(await previewReply).json()).preview.opening_changes[0];
  assert.ok(openingEffect.excluded_transaction_ids.length>0,'Date change excludes real fixture movements');
  await expect(page.locator('#opening-dialog')).not.toBeVisible();await expect(page.locator('dialog[open]:visible')).toHaveCount(1);await page.keyboard.press('Escape');
  await expect(page.locator('#opening-dialog')).toBeVisible();
  await expect(page.locator('.opening-amount')).toHaveValue('0');
  await expect(page.locator('.opening-enabled')).toBeChecked();
  await expect(page.locator('#opening-form [type=submit]')).toBeFocused();
  assert.deepEqual(await oracle(page),initial);
  await page.locator('#opening-form [type=submit]').click();await confirmOpening(page);
  let after=await oracle(page);
  assert.equal(after.revision,initial.revision+1);
  let current=(await snapshot(page)).settings.product_layout.groups[0].products[0];
  assert.equal(current.opening_balance_minor,0);
  assert.equal(current.opening_date,'2026-11-28');
  const unchanged=await oracle(page),noOpPreviews=calls(page,'/api/settings/preview');
  await trigger.click();
  await page.locator('.opening-amount').fill('0');
  await page.locator('#opening-form [type=submit]').click();
  await expect(page.locator('#opening-dialog')).not.toBeVisible();
  assert.equal(calls(page,'/api/settings/preview'),noOpPreviews);
  assert.deepEqual(await oracle(page),unchanged);
  await trigger.click();
  await page.locator('.opening-date').fill('2026-10-01');
  await page.locator('#opening-form [type=submit]').click();
  await confirmOpening(page);
  assert.equal((await oracle(page)).revision,unchanged.revision+1);
  await trigger.click();
  await page.locator('.opening-amount').fill('12,34');
  await page.locator('#opening-form [type=submit]').click();
  await confirmOpening(page);
  assert.equal((await snapshot(page)).settings.product_layout.groups[0].products[0].opening_balance_minor,1234);
  await trigger.click();
  await page.locator('.opening-amount').fill('invalid synthetic amount');
  await page.locator('.opening-enabled').uncheck();
  await expect(page.locator('[data-opening-calendar]')).toBeDisabled();
  await page.locator('#opening-form [type=submit]').click();
  await confirmOpening(page);
  assert.equal((await snapshot(page)).settings.product_layout.groups[0].products[0].opening_date,null);
  assert.equal(calls(page,'/api/settings/save')-writes,4);assert.deepEqual((await oracle(page)).transactions,initial.transactions,'Opening changes never rewrite movements');
  await trigger.click();
  const beforeConflict=await snapshot(page);
  await seedSettings(page,{categories:[...beforeConflict.settings.categories,{id:null,name:'Synthetic concurrent'}]});
  await page.locator('#opening-form [type=submit]').click();
  await expect(page.locator('#opening-error')).toBeVisible();
  assert.equal(calls(page,'/api/settings/save')-writes,5,'Only the deliberate concurrent seed writes');
  await page.keyboard.press('Escape');results.opening={no_op_without_preview:true,real_commits:4,back_preserves:true,stale_rejected:true};
 }finally{await page.close();}
});

test('Active import blocks language, completed import permits System and explicit language',async()=>{
 const page=await open('plain');try{
  await previewFile(page);await expect(page.locator('#preview-body .status-badge')).toHaveCount(1);
  await view(page,'settings');
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('#settings-language')).toHaveValue('it-IT');
  await expect(page.locator('#settings-save-error')).toBeVisible();
  await view(page,'import');
  await page.locator('#confirm-import').click();
  await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#import-done')).toBeVisible();
  const committed=await oracle(page);
  await view(page,'settings');
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await ready(page);
  await view(page,'settings');
  await expect(page.locator('#settings-language')).toHaveValue('en-GB');
  await page.selectOption('#settings-language','system');
  await expect.poll(async()=>{try{return await page.evaluate(async()=>(await import('/i18n.js')).I18n.preference);}catch{return null;}}).toBe('system');
  await ready(page);
  await view(page,'settings');
  await expect(page.locator('#settings-language')).toHaveValue('system');
  await expect(page.locator('html')).toHaveAttribute('lang','it-IT');
  assert.deepEqual(await oracle(page),committed);
  const saved=await api(page,page.observed.credentials,'/api/public/bootstrap',undefined,{publicCall:true});assert.equal(saved.body.preferences.language,'system');
  results.import_language={active_blocked:true,completed_allowed:true,system_persisted:true};
 }finally{await page.close();}
});

test('Dashboard products preserve configured order and selected group',async()=>{
 const page=await open('plain');try{
  const before=await snapshot(page),layout=structuredClone(before.settings.product_layout);
  layout.groups[0].products.reverse();
  layout.groups[1].products.push(layout.groups[0].products.pop());
  layout.groups.push({id:null,name:'Synthetic empty',products:[]});
  await seedSettings(page,{product_layout:layout});
  await view(page,'dashboard');
  const ordered=()=>page.evaluate(async()=>(await import('/ui.js')).productsForConfig().map(p=>p.id));
  const check=async ids=>{await expect.poll(()=>page.locator('#annual-account option').evaluateAll(options=>options.map(o=>o.value))).toEqual(ids);await expect(page.locator('#account-balances .balance-card')).toHaveCount(ids.length);const native=await snapshot(page);const scopedProducts=[...native.settings.product_layout.groups.flatMap(g=>g.products),...native.settings.product_layout.ungrouped_products].filter(p=>ids.includes(p.id));const goals=scopedProducts.filter(p=>p.savings_mode!=='none');await expect(page.locator('.goal-pagination button')).toHaveCount(goals.length>1?goals.length:0);if(goals.length===0)await expect(page.locator('#savings-panel')).toHaveCount(0);const values=await page.locator('#account-balances .balance-value').allTextContents();const expected=await page.evaluate(async ids=>{const {native}=await import('/state.js'),{money}=await import('/ui.js');const rows=native.include_planned?native.projected_balances.product_balances:native.balances.product_balances;return ids.map(id=>{const row=rows.find(p=>p.product_id===id);return money(native.include_planned?row.projected_balance_minor:row.balance_minor);});},ids);assert.deepEqual(values,expected);};
  await check(await ordered());let state=await snapshot(page);
  for(const group of state.settings.product_layout.groups){await page.selectOption('#dashboard-group',group.id);await expect.poll(async()=>(await snapshot(page)).group_id).toBe(group.id);await check(group.products.map(p=>p.id));}
  page.observed.expectHttpFailure('/api/state',400);
  const removedLayout=structuredClone((await snapshot(page)).settings.product_layout);
  removedLayout.groups.pop();
  await seedSettings(page,{product_layout:removedLayout});
  await expect(page.locator('#dashboard-group')).toHaveValue('');
  await expect.poll(async()=>(await snapshot(page)).group_id).toBe(null);
  await page.selectOption('#dashboard-group','');
  await expect.poll(async()=>(await snapshot(page)).group_id).toBe(null);
  await check(await ordered());
  await page.locator('#include-planned').check();
  await expect.poll(async()=>(await snapshot(page)).include_planned).toBe(true);
  await check(await ordered());
  results.dashboard={ordered:true,group_empty:true,forecast:true,authoritative_balances:true};
 }finally{await page.close();}
});

const {watch,PASSWORD}=require('./gui_preview/runtime.cjs');

test('Ungrouped: native scope, selectors, stale/error guards and authoritative disappearance',async()=>{
 const page=await open('plain');let release=()=>{};try{
  const initial=await snapshot(page),before=await oracle(page),ungrouped=initial.settings.product_layout.ungrouped_products;
  assert.ok(ungrouped.length>0);
  await expect(page.locator('#dashboard-group option').last()).toHaveAttribute('value','ungrouped');
  await page.selectOption('#dashboard-group','ungrouped');await expect.poll(async()=>(await snapshot(page)).group_id).toBe('ungrouped');
  const ids=ungrouped.map(product=>product.id);
  await expect.poll(()=>page.locator('#annual-account option').evaluateAll(nodes=>nodes.map(node=>node.value))).toEqual(ids);
  await expect(page.locator('#account-balances .balance-card')).toHaveCount(ids.length);
  const values=await page.locator('#account-balances .balance-value').allTextContents();
  const expected=await page.evaluate(async ids=>{const {native}=await import('/state.js'),{money}=await import('/ui.js');return ids.map(id=>money(native.balances.product_balances.find(row=>row.product_id===id).balance_minor));},ids);
  assert.deepEqual(values,expected);assert.deepEqual(await oracle(page),before,'Filtering does not write or create groups');
  const scoped=await snapshot(page),query=new URLSearchParams({year:String(scoped.year),group_id:'ungrouped',include_planned:String(scoped.include_planned)});
  if(scoped.month!==null)query.set('month',String(scoped.month));
  const direct=await api(page,page.observed.credentials,'/api/state?'+query);assert.equal(direct.status,200);
  for(const key of ['annual_report','category_report','balances']){assert.ok(scoped[key]&&direct.body.state[key]);assert.deepEqual(scoped[key],direct.body.state[key]);}
  await page.locator('#include-planned').check();await expect.poll(async()=>(await snapshot(page)).include_planned).toBe(true);
  assert.equal((await snapshot(page)).group_id,'ungrouped');
  const projected=await page.evaluate(async ids=>{const {native}=await import('/state.js'),{money}=await import('/ui.js');return ids.map(id=>money(native.projected_balances.product_balances.find(row=>row.product_id===id).projected_balance_minor));},ids);
  assert.deepEqual(await page.locator('#account-balances .balance-value').allTextContents(),projected);
  await expect.poll(()=>page.locator('#annual-account option').evaluateAll(nodes=>nodes.map(node=>node.value))).toEqual(ids);
  await page.locator('#include-planned').uncheck();await expect.poll(async()=>(await snapshot(page)).include_planned).toBe(false);
  page.observed.expectHttpFailure('/api/state',400);
  await page.route('**/api/state?*',route=>route.fulfill({status:400,json:{error:{code:'data.invalid'}}}));
  assert.equal(await page.evaluate(async()=>{try{await(await import('/state.js')).refresh();}catch(error){return error.code;}}),'data.invalid');
  assert.equal((await snapshot(page)).group_id,'ungrouped');await expect(page.locator('#dashboard-group')).toHaveValue('ungrouped');await page.unroute('**/api/state?*');
  let arrived;const admitted=new Promise(resolve=>arrived=resolve),held=new Promise(resolve=>release=resolve);
  await page.route('**/api/state?*',async route=>{if(new URL(route.request().url()).searchParams.get('group_id')==='ungrouped'){const response=await route.fetch();arrived();await held;await route.fulfill({response});}else await route.continue();});
  const pending=page.evaluate(async()=>{try{await(await import('/state.js')).refresh();}catch(error){return error.code;}});
  await admitted;const group=initial.settings.product_layout.groups[0];await page.selectOption('#dashboard-group',group.id);await expect.poll(async()=>(await snapshot(page)).group_id).toBe(group.id);
  release();assert.equal(await pending,'view.superseded');await page.unroute('**/api/state?*');assert.equal((await snapshot(page)).group_id,group.id);
  assert.deepEqual(await oracle(page),before);
  await page.selectOption('#dashboard-group','ungrouped');await expect.poll(async()=>(await snapshot(page)).group_id).toBe('ungrouped');
  const layout=structuredClone(initial.settings.product_layout);layout.groups[0].products.push(...layout.ungrouped_products);layout.ungrouped_products=[];
  await seedSettings(page,{product_layout:layout});await expect(page.locator('#dashboard-group')).toHaveValue('');await expect.poll(async()=>(await snapshot(page)).group_id).toBe(null);
  await expect(page.locator('#dashboard-group option[value=ungrouped]')).toHaveCount(0);
  const after=await oracle(page);assert.deepEqual(after.groups,before.groups);for(const key of ['transactions','planned','matches','batches'])assert.deepEqual(after[key],before[key]);
  assert.equal(after.revision,before.revision+1);assert.equal(after.integrity,'ok');assert.deepEqual(after.foreign_keys,[]);
 }finally{release();await page.close();}
});

// A second tab of the instance is refused the single operational interface before it reads anything; the exit ends
// Pecunia on the operating page and leaves the refused page on its explanation.
test('One exit notice, cancel, acknowledged goodbye, a refused second tab left refused and unavailable errors',async()=>{
 const page=await open('plain');let tab;try{
  const initial=await oracle(page);const record=await page.evaluate(()=>JSON.parse(sessionStorage.getItem('pecunia.session')));
  tab=await page.context().newPage();
  const observed=watch(tab);
  await tab.addInitScript(instance=>sessionStorage.setItem('pecunia.instance',instance),record.instance);
  await tab.goto(new URL('/#dashboard',page.url()).href);
  // The refusal is the claim's 409 interface.busy answer, logged by the browser as a failed resource.
  observed.expectHttpFailure('/api/public/interface',409);
  const refused=tab.locator('.definitive-single-interface h1');
  await expect(refused).toHaveText('Pecunia è già aperto');
  const exit=async()=>{await page.locator('#definitive-profile-trigger').click();await page.getByRole('button',{name:'Esci da Pecunia',exact:true}).click();};
  await exit();
  const dialog=page.locator('dialog[open]:visible');
  assert.equal(await dialog.getByText('Questa operazione chiude Pecunia. Eventuali modifiche non confermate andranno perse.',{exact:true}).count(),1);
  await page.keyboard.press('Escape');
  assert.deepEqual(await oracle(page),initial);
  // Keep already installed static SVGs available while the real server shuts down.
  for(const [surface,monitor]of [[page,page.observed],[tab,observed]]){
   await surface.route('**/assets/*.svg',route=>route.fulfill({path:require('node:path').resolve('web',new URL(route.request().url()).pathname.slice(1)),contentType:'image/svg+xml'}));
   monitor.expectHttpFailure('/api/public/bootstrap',503);
   // A concurrent read after real shutdown is deterministically rejected, never retried.
   await surface.route('**/api/public/bootstrap',route=>route.fulfill({status:503,json:{error:{code:'instance.stopping'}}}));
  }
  await exit();
  await dialog.locator('[type=submit]').click();
  await expect(page.locator('.definitive-access h1')).toHaveText('A presto!');
  await expect(refused).toHaveText('Pecunia è già aperto');
  assert.equal(observed.calls.some(call=>!['/api/public/handshake','/api/public/bootstrap','/api/public/interface'].includes(call.path)),false);
  await assertClean(tab,observed);results.exit={single_notice:true,cancel:true,refused_tab_left_refused:true};
 }finally{await tab?.close();await page.close();}
 const failed=await open('plain');try{
  failed.observed.expectHttpFailure('/api/app/exit',503);await failed.route('**/api/app/exit',route=>route.fulfill({status:503,json:{error:{code:'engine.uncertain'}}}));
  await failed.locator('#definitive-profile-trigger').click();
  await failed.getByRole('button',{name:'Esci da Pecunia',exact:true}).click();
  await failed.locator('dialog[open] [type=submit]').click();
  await expect(failed.locator('.definitive-access')).toContainText('La risposta non è arrivata');
  assert.equal(await failed.getByRole('heading',{name:'A presto!',exact:true}).count(),0);
  await failed.evaluate(async()=>(await import('/profiles.js')).runtimeStopped());await expect(failed.locator('.definitive-access h1')).not.toHaveText('A presto!');
 }finally{await failed.close();}
});

test('Pending model deletion is not struck, is single-flight, preserves rule draft',async()=>{
 const page=await open('plain');let release=()=>{};try{
  const model={name:'Synthetic removable',product_type:null,columns:{date:'Date',amount:'Amount'},description_headers:['Description'],currency_headers:['Currency'],sheet_names:[],header_row:1,delimiter:'auto',amount_mode:'signed',decimal:'dot',date_format:'ymd'};
  // Use native model validation through the existing converter before a settings seed.
  const nativeModel=await page.evaluate(async model=>(await import('/imports.js')).nativeModel(model),model);await seedSettings(page,{import_models:[nativeModel]});await view(page,'settings');
  await page.locator('#add-rule').click();await page.locator('.rule-row').last().locator('.rule-contains').fill('Synthetic unsaved rule');
  await page.locator('[data-remove-model]').click();await page.locator('#cancel-delete-confirm').click();await expect(page.locator('[data-remove-model]')).toHaveCount(1);
  const badgeAppearance=()=>page.locator('[data-badge-list=models]').evaluate(e=>{const box=e.getBoundingClientRect(),name=e.querySelector('.badge-name'),style=getComputedStyle(name);return {width:box.width,height:box.height,text:e.innerText,opacity:getComputedStyle(e).opacity,nameOpacity:style.opacity,color:style.color,background:style.backgroundColor,display:getComputedStyle(e).display};});
  const appearance=await badgeAppearance();
  let admitted;const arrived=new Promise(resolve=>admitted=resolve),held=new Promise(resolve=>release=resolve);let writes=0;
  await page.route('**/api/settings/save',async route=>{writes++;admitted();await held;await route.continue();});
  await page.locator('[data-remove-model]').click();await page.locator('#accept-delete-confirm').click();await arrived;
  const pending=page.locator('[data-badge-list=models]');
  await expect(pending).not.toHaveClass(/pending-removal/);
  await expect(pending.locator('[data-remove-model]')).toBeDisabled();
  assert.equal(await pending.locator('.badge-name').evaluate(e=>getComputedStyle(e).textDecorationLine.includes('line-through')),false);
  assert.deepEqual(await badgeAppearance(),appearance,'Pending deletion preserves the badge appearance and contains no saving text');
  assert.equal(writes,1);
  release();
  await expect(page.locator('[data-badge-list=models]')).toHaveCount(0);
  assert.equal(writes,1);
  await expect(page.locator('.rule-row').last().locator('.rule-contains')).toHaveValue('Synthetic unsaved rule');
  results.model_remove={pending_not_struck:true,single_request:true,draft_preserved:true};
 }finally{release();await page.close();}
});

test('Unique authoritative transfer proposal applies only draft and commits once',async()=>{
 const page=await open('plain');try{
  let state=await snapshot(page);const a=state.settings.product_layout.groups[0].products[0],b=state.settings.product_layout.ungrouped_products[0];
  const result=await api(page,page.observed.credentials,'/api/transactions/save',{expected_revision:state.revision,product_id:b.id,kind:'income',amount_minor:12345,date:'2026-11-28',description:'Synthetic counterpart'});
  assert.equal(result.status,200);
  await page.evaluate(async()=>await(await import('/state.js')).refresh());
  await previewFile(page,['2026-11-28;-123.45;Synthetic transfer import;EUR']);const before=await oracle(page),commits=calls(page,'/api/import/commit');
  const select=page.locator('[data-file-suggestion=transfer]');await expect(select.locator('option')).toHaveCount(2);const candidate=await select.locator('option').last().getAttribute('value');
  await page.locator('#match-import-transfers').click();
  const dialog=page.locator('#import-transfer-matches');
  await expect(dialog.locator('table')).toHaveCount(1);
  await expect(dialog).toContainText('Nessun movimento è stato salvato');
  await page.keyboard.press('Escape');
  await expect(select).toHaveValue('');
  assert.deepEqual(await oracle(page),before);
  await page.locator('#match-import-transfers').click();
  await page.getByRole('button',{name:'Applica abbinamenti',exact:true}).click();
  await expect(select).toHaveValue(candidate);
  assert.deepEqual(await oracle(page),before);
  assert.equal(calls(page,'/api/import/commit'),commits);
  await page.locator('#match-import-transfers').click();await expect(page.getByRole('button',{name:'Applica abbinamenti',exact:true})).toHaveCount(0);await page.keyboard.press('Escape');
  await page.locator('#confirm-import').click();
  await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#import-done')).toBeVisible();
  const after=await oracle(page);
  assert.equal(after.revision,before.revision+1);
  assert.equal(calls(page,'/api/import/commit')-commits,1);
  const incoming=after.transactions.find(r=>r.id===candidate),outgoing=after.transactions.find(r=>r.description==='Synthetic transfer import');
  assert.equal(incoming.kind,'transfer');
  assert.equal(outgoing.kind,'transfer');
  assert.ok(incoming.transfer_id);
  assert.equal(incoming.transfer_id,outgoing.transfer_id);
  assert.notEqual(incoming.transfer_leg,outgoing.transfer_leg);
  assert.equal(after.integrity,'ok');
  assert.deepEqual(after.foreign_keys,[]);
  assert.equal(incoming.amount_minor+outgoing.amount_minor,0);
  assert.notEqual(incoming.product_id,outgoing.product_id);
  await page.locator('#open-import-batches').click();
  await page.locator('[data-view-import-batch]').first().click();
  const kept=page.locator('.batch-deletion-dialog .summary-table table');
  await expect(kept).toHaveCount(1);
  await expect(kept.locator('thead th')).toHaveCount(6);
  await expect(kept.locator('tbody tr')).toHaveCount(1);
  await expect(kept).toContainText('Synthetic counterpart');
  await expect(kept).toContainText('Entrata');
  assert.deepEqual(await oracle(page),after);
  await page.keyboard.press('Escape');
  results.transfer_real={draft_only:true,cancel:true,repeat_safe:true,one_commit:true,reciprocal_pair:true,kept_counterpart_table:true};
 }finally{await page.close();}
});

test('Native select clipping, forecast alignment, spinner and narrow password geometry',async()=>{
 for(const [language,theme]of [['it-IT','light'],['en-GB','dark']]){
  const page=await open('plain',{lang:language,theme,width:1100});try{
   await view(page,'import');
   await page.locator('#import-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;-1.23;Synthetic;EUR\n')});
   await expect(page.locator('#custom-mapping-panel')).toBeVisible();
   const dateLabels=language==='it-IT'?['Automatico','gg/mm/aaaa','mm/gg/aaaa','aaaa/mm/gg']:['Automatic','dd/mm/yyyy','mm/dd/yyyy','yyyy/mm/dd'];
   for(const prefix of ['custom','model-preview'])assert.deepEqual(await page.locator('#'+prefix+'-date-format option').evaluateAll(nodes=>nodes.map(node=>({value:node.value,text:node.textContent}))),['auto','dmy','mdy','ymd'].map((value,index)=>({value,text:dateLabels[index]})));
   const measurement=await page.locator('#custom-amount-mode').evaluate((e,old)=>{const s=getComputedStyle(e),ctx=document.createElement('canvas').getContext('2d');ctx.font=s.font;const available=e.clientWidth-parseFloat(s.paddingLeft)-parseFloat(s.paddingRight);return {available,current:ctx.measureText(e.selectedOptions[0].textContent).width,previous:ctx.measureText(old).width};},language==='it-IT'?'Positivo per entrate, negativo per uscite (1 colonna)':'Positive for income, negative for expenses (1 column)');
   assert.ok(measurement.current<=measurement.available,'Selected amount label fits its real native field');results['amount_'+language]=measurement;
   await page.locator('#custom-amount-mode').focus();await page.keyboard.press('Space');await page.keyboard.press('Escape');
   await page.selectOption('#custom-date-format','ymd');
   await page.selectOption('#custom-decimal','dot');
   for(const [field,column]of Object.entries({date:'1',amount:'2',description:'3',currency:'4'}))await page.selectOption('#custom-map-'+field,column);
   await page.locator('#custom-preview').click();
   await expect(page.locator('#preview-body tr')).toHaveCount(1);
   const alignment=await page.evaluate(()=>{const a=document.querySelector('#select-new').getBoundingClientRect(),b=document.querySelector('#selection-count').getBoundingClientRect();return Math.abs(a.y+a.height/2-b.y-b.height/2);});
   assert.ok(alignment<=2);
   await expect(page.locator('#preview-body .status-badge')).toHaveCount(1);
   results['selection_'+language]={centerDelta:alignment};
   await page.locator('#cancel-preview').click();
   await view(page,'dashboard');
   await page.locator('#include-planned').check();
   await expect(page.locator('#forecast-note')).toBeVisible();
   const aligned=await page.evaluate(()=>{const input=document.querySelector('#include-planned').getBoundingClientRect(),note=document.querySelector('#forecast-note').getBoundingClientRect();return Math.abs(input.y+input.height/2-note.y-note.height/2);});
   assert.ok(aligned<=2,'Forecast note is centered with native checkbox');
   const recent=page.locator('.recent-row').first();await recent.hover();
   const iconContrast=()=>recent.locator('.recent-icon').evaluate(e=>{const s=getComputedStyle(e),lum=c=>c.match(/[\d.]+/g).slice(0,3).map(Number).map(x=>{x/=255;return x<=.04045?x/12.92:((x+.055)/1.055)**2.4;}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);const a=lum(s.color),b=lum(s.backgroundColor);return(Math.max(a,b)+.05)/(Math.min(a,b)+.05);});
   const normalContrast=await iconContrast();
   assert.ok(normalContrast>=3);
   await page.mouse.down();
   assert.ok(await iconContrast()>=3);
   await page.mouse.up();
   await expect(page.locator('#edit-dialog')).toBeVisible();
   await page.keyboard.press('Escape');
   await page.emulateMedia({forcedColors:'active'});
   await recent.hover();
   assert.ok(await iconContrast()>=3);
   await page.emulateMedia({forcedColors:'none'});
   results['recent_'+language]={hoverRatio:normalContrast,forcedColors:true};
   await view(page,'settings');
   const cat=JSON.parse(require('node:fs').readFileSync('web/locales/'+language+'.json'));
   await page.getByRole('button',{name:cat['profiles.create.title'],exact:true}).click();
   await page.locator('dialog[open] [name=protect]').check();
   await page.setViewportSize({width:320,height:640});
   await page.evaluate(()=>{const sheet=new CSSStyleSheet();sheet.replaceSync('*{line-height:1.5!important;letter-spacing:.12em!important;word-spacing:.16em!important}p{margin-bottom:2em!important}');document.adoptedStyleSheets=[...document.adoptedStyleSheets,sheet];});
   await expect(page.locator('dialog[open] .password-control:has([name=confirmation]) button')).toHaveCount(0);
   await settleMotion(page);
   for(const forcedColors of ['none','active']){await page.emulateMedia({forcedColors});const inputs=await page.locator('dialog[open] .password-control:has(button)').evaluateAll(nodes=>nodes.map(e=>{const input=e.querySelector('input').getBoundingClientRect(),b=e.querySelector('button').getBoundingClientRect(),r=e.getBoundingClientRect();return {inside:b.x>=r.x&&b.right<=r.right&&b.y>=r.y&&b.bottom<=r.bottom,width:b.width,height:b.height,gap:b.x-input.right};}));assert.equal(inputs.length,1);for(const geometry of inputs){assert.ok(geometry.inside);assert.ok(geometry.width>=32&&geometry.height>=32);assert.ok(geometry.gap>=0);}}
  }finally{await page.close();}
 }
 const page=await open('protected');try{
  await page.locator('[name=unlock]').fill(PASSWORD);
  await page.locator('.definitive-access [type=submit]').click();
  await ready(page,'Bruno');
  await view(page,'settings');
  await page.locator('#profile-lock-settings').click();
  const field=page.locator('[name=lock_minutes]');
  await field.focus();
  await field.hover();
  await field.screenshot({path:suite.out('number-native.png')});
  results.number=await field.evaluate(e=>{const s=getComputedStyle(e);return {height:e.getBoundingClientRect().height,lineHeight:s.lineHeight,padding:s.padding,type:e.type,min:e.min,max:e.max};});
  await field.focus();
  await field.press('ArrowUp');
  await expect(field).toHaveValue('16');
  await expect(field).toHaveAttribute('min','5');
  await expect(field).toHaveAttribute('max','240');
  await page.keyboard.press('Escape');
 }finally{await page.close();}
});

test('Original-candidate uniqueness, choices on other pages, cancel and stale apply',async()=>{
 const page=await open('plain');try{
  const state=await snapshot(page),movement=state.movements.find(m=>m.kind!=='transfer'),ids=Array.from({length:8},(_,i)=>(i+1).toString(16).padStart(32,'0'));
  await page.route('**/api/import/preview',async route=>{
   const response=await route.fetch(),value=await response.json();
   for(const row of value.rows){row.transfer_suggestions=[];row.plan_suggestions=[];}
   const suggestion=id=>({transaction_id:id,product_id:movement.product_id,date:'2026-11-28',amount_minor:123,days_apart:0});
   const put=(index,candidates)=>value.rows[index].transfer_suggestions=candidates.map(suggestion);
   put(0,[ids[0]]);put(1,[ids[1],ids[2]]);put(2,[ids[3]]);put(3,[ids[3]]);
   put(4,[ids[4]]);value.rows[4].matching_contended=true;
   put(5,[ids[5]]);value.rows[5].plan_suggestions=[{planned_id:state.plans[0].id,date:'2026-11-28',amount_minor:123,has_differences:false}];
   put(6,[ids[6]]);put(50,[ids[6]]); // The last page reserves this ID manually.
   put(7,[ids[7]]);value.rows[8].selected=false;
   value.rows[9].classification='possible';value.rows[9].selected=false;value.rows[10].selectable=false;value.rows[10].selected=false;
   await route.fulfill({response,json:value});
  });
  const lines=Array.from({length:55},(_,i)=>'2026-11-28;-1.23;Synthetic proposal '+i+';EUR');await previewFile(page,lines);const before=await oracle(page);
  const pick=row=>page.locator('[data-file-suggestion=transfer][data-source-row="'+row+'"]');
  await pick(9).selectOption(ids[7]);await pick(9).selectOption(''); // Explicit refusal stays a decision.
  await page.locator('#preview-next').click();await pick(52).selectOption(ids[6]);await page.locator('[data-file-select="52"]').uncheck();await page.locator('#preview-previous').click();
  const analyze=()=>page.locator('#match-import-transfers').click();
  await analyze();
  await expect(page.locator('#import-transfer-matches table tbody tr').first()).toHaveText(/1/);
  await page.keyboard.press('Escape');
  await expect(pick(2)).toHaveValue('');
  await analyze();await page.getByRole('button',{name:'Applica abbinamenti',exact:true}).click();await expect(pick(2)).toHaveValue(ids[0]);
  for(const row of [3,4,5,6,7,8,9])await expect(pick(row)).toHaveValue('');
  await page.locator('#preview-next').click();await expect(pick(52)).toHaveValue(ids[6]);await page.locator('#preview-previous').click();
  assert.deepEqual(await oracle(page),before);assert.equal(calls(page,'/api/import/commit'),0);
  // Rebuild a fresh review, then change a real choice after its proposal was summarized.
  await page.locator('#cancel-preview').click();await previewFile(page,lines);await analyze();
  await page.locator('[data-file-select="2"]').evaluate(e=>{e.checked=false;e.dispatchEvent(new Event('change',{bubbles:true}));});
  await page.getByRole('button',{name:'Applica abbinamenti',exact:true}).click();
  await expect(page.locator('#import-transfer-matches [role=alert]')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(pick(2)).toHaveValue('');
  assert.deepEqual(await oracle(page),before);
  assert.equal(calls(page,'/api/import/commit'),0);
  results.transfer_matrix={rows:55,expected_applied_rows:[2],other_page_manual_row:52,stale_rejected:true,financial_writes:0};
 }finally{await page.close();}
});

test('No write on refused mutation, pending editor cannot close or resubmit',async()=>{
 const page=await open('plain');let release=()=>{};try{
  await view(page,'settings');const before=await oracle(page);
  const alreadyDisabled=page.locator('#delete-all-rules');await expect(alreadyDisabled).toBeDisabled();const disabledOpacity=await alreadyDisabled.evaluate(e=>getComputedStyle(e).opacity);
  await page.locator('[data-open-opening]').first().click();
  await page.locator('.opening-amount').fill('12,34');
  await page.locator('#opening-form [type=submit]').click();
  await expect(page.locator('dialog[open]:visible')).toHaveCount(1);
  let admitted;const arrived=new Promise(resolve=>admitted=resolve),held=new Promise(resolve=>release=resolve);let writes=0;page.observed.expectHttpFailure('/api/settings/save',409);
  await page.route('**/api/settings/save',async route=>{writes++;admitted();await held;await route.fulfill({status:409,json:{error:{code:'data.conflict'}}});});
  await page.locator('dialog[open]:visible [name=consent]').check();
  await page.locator('dialog[open]:visible button.primary').click();
  await arrived;
  await expect(page.locator('#opening-form [type=submit]')).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(page.locator('#opening-dialog')).toHaveAttribute('open','');
  const covered=await page.locator('#view-settings button[data-settings-operation-disabled]').evaluateAll(nodes=>nodes.map(e=>({disabled:e.disabled,opacity:getComputedStyle(e).opacity})));
  assert.ok(covered.length>0);assert.ok(covered.every(e=>e.disabled&&e.opacity==='1'));
  assert.equal(await alreadyDisabled.evaluate(e=>getComputedStyle(e).opacity),disabledOpacity);await expect(alreadyDisabled).not.toHaveAttribute('data-settings-operation-disabled','');
  release();
  await expect(page.locator('#opening-error')).toBeVisible();
  await expect(page.locator('.opening-amount')).toHaveValue('12,34');
  assert.equal(writes,1);
  assert.deepEqual(await oracle(page),before);
  await page.keyboard.press('Escape');
 }finally{release();await page.close();}
});

test('Timeout invalidates a sequential financial confirmation without restoring editor',async()=>{
 const page=await open('protected',{beforeVisit:p=>p.clock.install({time:new Date('2026-11-28T12:00:00Z')})});try{
  await page.locator('[name=unlock]').fill(PASSWORD);
  await page.locator('.definitive-access [type=submit]').click();
  await ready(page,'Bruno');
  const before=await oracle(page);
  await view(page,'settings');
  await page.locator('[data-open-opening]').first().click();
  await page.locator('.opening-amount').fill('12,34');
  await page.locator('#opening-form [type=submit]').click();
  await expect(page.locator('dialog[open]:visible')).toHaveCount(1);
  await page.runtime.control('ADVANCE 900','advanced');
  await page.clock.fastForward(900000);
  await expect(page.locator('body')).toHaveClass(/definitive-locked/);
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  assert.equal(calls(page,'/api/settings/save'),0);
  await page.locator('[name=unlock]').fill(PASSWORD);
  await page.locator('.definitive-access [type=submit]').click();
  await ready(page,'Bruno');
  assert.deepEqual(await oracle(page),before);
  await expect(page.locator('#opening-dialog')).not.toBeVisible();
  results.dialog_security={timeout_priority:true,no_commit:true,no_restore:true};
 }finally{await page.close();}
});

async function seedModel(page,name){
 const model={name,columns:{date:'Date',amount:'Amount'},description_headers:['Description'],currency_headers:['Currency'],sheet_names:[],header_row:1,delimiter:'auto',amount_mode:'signed',decimal:'dot',date_format:'ymd'};
 const native=await page.evaluate(async model=>(await import('/imports.js')).nativeModel(model),model);await seedSettings(page,{import_models:[native]});
}
test('Refused model remains usable; committed deletion with failed reread is not retried',async()=>{
 for(const committedCase of [false,true]){
  const page=await open('plain');try{
   await seedModel(page,'Synthetic failure model');await view(page,'settings');const before=await oracle(page);let writes=0,committed=false;
   page.observed.expectHttpFailure('/api/settings/save',400);page.observed.expectHttpFailure('/api/state',503);
   await page.route('**/api/settings/save',async route=>{writes++;if(!committedCase)return route.fulfill({status:400,json:{error:{code:'data.invalid'}}});const response=await route.fetch();committed=true;await route.fulfill({response});});
   await page.route('**/api/state?**',route=>committed?route.fulfill({status:503,json:{error:{code:'storage.io'}}}):route.continue());
   await page.locator('[data-remove-model]').click();await page.locator('#accept-delete-confirm').click();await expect(page.locator('#settings-models-error')).toBeVisible();
   assert.equal(writes,1);const after=await oracle(page);
   if(committedCase){assert.equal(after.models.length,0);assert.equal(after.revision,before.revision+1);await expect(page.locator('#reload-settings')).toBeVisible();}
   else{assert.deepEqual(after,before);await expect(page.locator('[data-edit-model]')).toBeEnabled();await expect(page.locator('[data-badge-list=models]')).not.toHaveClass(/pending-removal/);}
  }finally{await page.close();}
 }
});

test('Completed commit and failed reread block language until safe read and explicit reset',async()=>{
 const page=await open('plain');try{
  await previewFile(page);let committed=false,writes=0;page.observed.expectHttpFailure('/api/state',503);
  await page.route('**/api/import/commit',async route=>{writes++;const response=await route.fetch();committed=true;await route.fulfill({response});});
  await page.route('**/api/state?**',route=>committed?route.fulfill({status:503,json:{error:{code:'storage.io'}}}):route.continue());
  await page.locator('#confirm-import').click();
  await page.locator('#accept-delete-confirm').click();
  await expect.poll(async()=>page.evaluate(async()=>(await import('/ui.js')).operation.filesBusy)).toBe(false);
  assert.equal(writes,1);
  await expect(page.locator('#import-done')).not.toBeVisible();
  await view(page,'settings');
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('#settings-language')).toHaveValue('it-IT');
  await expect(page.locator('#settings-save-error')).toBeVisible();
  await page.unroute('**/api/state?**');await page.evaluate(async()=>await(await import('/state.js')).refresh());await view(page,'import');await page.locator('#cancel-preview').click();
  await view(page,'settings');await page.selectOption('#settings-language','en-GB');await expect(page.locator('html')).toHaveAttribute('lang','en-GB');assert.equal(writes,1);
 }finally{await page.close();}
});

test('System readback, browser order, theme and resolved export language',async()=>{
 const page=await open('plain',{theme:'dark',beforeVisit:p=>p.addInitScript(()=>Object.defineProperty(navigator,'languages',{get:()=>['fr-FR','it-IT']}))});try{
  const before=await oracle(page);let posts=0;page.observed.expectHttpFailure('/api/public/preferences',503);
  await page.route('**/api/public/preferences',async route=>{posts++;await route.fetch();await route.fulfill({status:503,json:{error:{code:'engine.uncertain'}}});});
  await view(page,'settings');await page.selectOption('#settings-language','system');
  await expect.poll(async()=>{try{return await page.evaluate(async()=>(await import('/i18n.js')).I18n.preference);}catch{return null;}}).toBe('system');
  await ready(page);
  await expect(page.locator('html')).toHaveAttribute('lang','it-IT');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  assert.equal(posts,1);
  await view(page,'transactions');
  await page.locator('#export').click();
  const request=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/export'),download=page.waitForEvent('download');
  await page.locator('dialog[open]:visible button.primary').click();
  assert.equal((await request).postDataJSON().language,'it-IT');
  assert.match((await download).suggestedFilename(),/^movimenti_.*\.xlsx$/);
  assert.deepEqual(await oracle(page),before);
 }finally{await page.close();}
});

test('Latest group wins, annual selection follows order and profile boundary clears scope',async()=>{
 const page=await open('plain');let release=()=>{};try{
  const apiSettled=apiActivity(page);
  const initial=await snapshot(page),a=initial.settings.product_layout.groups[0],b=initial.settings.product_layout.groups[1];
  const filters=await page.evaluate(()=>({year:document.querySelector('#dashboard-year').value,month:document.querySelector('#dashboard-month').value}));
  let admitted;const arrived=new Promise(resolve=>admitted=resolve),held=new Promise(resolve=>release=resolve);
  await page.route('**/api/state?**',async route=>{const url=new URL(route.request().url());if(url.searchParams.get('group_id')===a.id&&!url.searchParams.has('product_id')){const response=await route.fetch();admitted();await held;await route.fulfill({response});}else await route.continue();});
  await page.selectOption('#dashboard-group',a.id);
  await arrived;
  await page.selectOption('#dashboard-group',b.id);
  await expect.poll(async()=>(await snapshot(page)).group_id).toBe(b.id);
  release();
  await apiSettled();
  assert.equal((await snapshot(page)).group_id,b.id);
  await expect(page.locator('#annual-account option')).toHaveCount(0);
  await page.unroute('**/api/state?**');
  await page.selectOption('#dashboard-group',a.id);
  await expect.poll(async()=>(await snapshot(page)).group_id).toBe(a.id);
  await page.selectOption('#annual-account',a.products[1].id);
  await expect(page.locator('#annual-description')).toContainText(a.products[1].name);
  let layout=structuredClone((await snapshot(page)).settings.product_layout);
  layout.groups[0].products.reverse();
  await seedSettings(page,{product_layout:layout});
  await expect(page.locator('#annual-account')).toHaveValue(a.products[1].id);
  await expect.poll(()=>page.locator('#annual-account option').evaluateAll(nodes=>nodes.map(n=>n.value))).toEqual(layout.groups[0].products.map(p=>p.id));
  await apiSettled();
  const queries=[];
  page.on('request',request=>{const u=new URL(request.url());if(u.pathname==='/api/state')queries.push(Object.fromEntries(u.searchParams));});
  layout=structuredClone((await snapshot(page)).settings.product_layout);
  const moved=layout.groups[0].products.find(p=>p.id===a.products[1].id);
  layout.groups[0].products=layout.groups[0].products.filter(p=>p.id!==moved.id);
  layout.groups[1].products.push(moved);
  await seedSettings(page,{product_layout:layout});
  await expect(page.locator('#annual-account')).toHaveValue(layout.groups[0].products[0].id);
  await apiSettled();
  assert.ok(queries.filter(q=>q.product_id).every(q=>layout.groups[0].products.some(p=>p.id===q.product_id)));
  assert.equal((await snapshot(page)).year,Number(filters.year));
  assert.equal((await snapshot(page)).month,filters.month==='all'?null:Number(filters.month.slice(5)));
  assert.deepEqual(await page.evaluate(()=>({year:document.querySelector('#dashboard-year').value,month:document.querySelector('#dashboard-month').value})),filters);
  await view(page,'settings');
  await page.getByRole('button',{name:'Nuovo profilo',exact:true}).click();
  await page.locator('dialog[open] [name=name]').fill('Synthetic Next');
  await page.locator('dialog[open] button.primary').click();
  await ready(page,'Synthetic Next');
  await expect(page.locator('#dashboard-group')).toHaveValue('');
  await expect(page.locator('#annual-account option')).toHaveCount(0);
  await expect(page.locator('#account-balances .balance-card')).toHaveCount(0);
  results.group_races={latest_wins:true,annual_selection:true,no_outside_query:true,profile_reset:true};
 }finally{release();await page.close();}
});

test('One accessible dialog, semantic tables, Tab and Escape with reduced motion',async()=>{
 const page=await open('plain',{lang:'en-GB',theme:'dark',width:320,height:640});try{
  await page.emulateMedia({reducedMotion:'reduce'});
  await view(page,'settings');
  const before=await oracle(page);
  await page.locator('[data-open-opening]').first().click();
  await page.locator('.opening-amount').fill('12.34');
  await page.locator('#opening-form [type=submit]').click();
  await expect(page.locator('#opening-dialog')).toHaveAttribute('hidden','');
  await expect(page.getByRole('dialog')).toHaveCount(1);
  const child=page.getByRole('dialog');
  assert.equal(await child.locator('table thead th:not([scope=col]),table tbody th:not([scope=row])').count(),0);
  await expect(child.locator('table')).toHaveCount(2);
  await require('./gui_preview/runtime.cjs').overflow(page);
  for(let i=0;i<8;i++){await page.keyboard.press('Tab');const focus=await page.evaluate(()=>({tag:document.activeElement?.tagName,focused:document.hasFocus(),dialog:document.activeElement?.closest('dialog')?.id,hidden:document.activeElement?.closest('dialog')?.hidden}));
   if(focus.tag==='BODY'&&!focus.focused){await child.locator('button').first().focus();continue;} // Native browser chrome is outside the document, not background UI.
   assert.equal(focus.hidden,false);assert.notEqual(focus.dialog,'opening-dialog');
  }
  await page.keyboard.press('Escape');
  await expect(page.locator('#opening-dialog')).toBeVisible();
  await expect(page.locator('.opening-amount')).toHaveValue('12.34');
  await expect(page.locator('#opening-form [type=submit]')).toBeFocused();
  await page.keyboard.press('Escape');
  assert.deepEqual(await oracle(page),before);
  results.narrow_steps={one_accessible_dialog:true,tables:true,keyboard:true,reduced_motion:true,width:320};
 }finally{await page.close();}
});

const catalogue=language=>JSON.parse(require('node:fs').readFileSync('web/locales/'+language+'.json','utf8'));
// Waits for the engine refresh caused by a Dashboard filter, so assertions read the new state.
async function refreshed(page,action){
 const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/state'&&r.request().method()==='GET');
 await action();await response;
 await page.waitForFunction(()=>!document.querySelector('[aria-busy="true"]'));
}

for(const [language,scheme] of [['it-IT','light'],['en-GB','dark']]){
 test('Dashboard and Movements primary actions share one style, and the header stays inside the window '+language,async()=>{
  const page=await open('plain',{lang:language,scheme}),c=catalogue(language);try{
   const style=selector=>page.locator(selector).evaluate(e=>{const s=getComputedStyle(e),icon=e.querySelector('.ui-icon')?.getBoundingClientRect();
    return {font:s.fontSize,weight:s.fontWeight,line:s.lineHeight,padding:s.padding,min:s.minHeight,radius:s.borderRadius,bg:s.backgroundColor,color:s.color,gap:s.gap,icon:icon&&[icon.width,icon.height]};});
   const dashboardImport=page.locator('#view-dashboard .dashboard-sticky-controls [data-go=import]'),dashboardNew=page.locator('#dashboard-new-movement');
   await expect(dashboardNew).toHaveText(c['transactions.editor.new_title']);
   assert.deepEqual(await page.locator('#view-dashboard .header-actions > button').evaluateAll(b=>b.map(e=>e.id||e.dataset.go)),['import','dashboard-new-movement'],'Import first, then New movement');
   const shared=await style('#dashboard-new-movement');
   assert.deepEqual(await style('#view-dashboard .dashboard-sticky-controls [data-go=import]'),shared);
   await view(page,'transactions');
   assert.deepEqual(await style('#new-movement'),shared,'Same primary style on both pages');
   const descriptionHeader=page.locator('#view-transactions table thead th:visible').nth(1);
   await expect(descriptionHeader.locator('[data-i18n="common.fields.description"]')).toHaveText(c['common.fields.description']);
   await expect(descriptionHeader.locator('[data-table-sort="description"]')).toHaveAccessibleName(c['common.fields.description']+' '+c['common.sort.ascending']);
   await view(page,'dashboard');
   const heights=[];
   for(const width of [1600,1440,1280,1160,1150,1024,800,601,600,390,320]){
    await page.setViewportSize({width,height:900});
    const state=await page.evaluate(()=>{const header=document.querySelector('#view-dashboard>.dashboard-sticky-controls'),box=e=>e.getBoundingClientRect();
     const buttons=[...header.querySelectorAll('.header-actions>button')].map(box);
     return {count:buttons.length,overflow:document.documentElement.scrollWidth>innerWidth,inside:buttons.every(b=>b.left>=box(header).left-1&&b.right<=box(header).right+1),
      clipped:[...header.querySelectorAll('.header-actions>button')].some(e=>e.scrollWidth>e.clientWidth+1),heights:buttons.map(b=>Math.round(b.height))};});
    heights.push({width,...state});
    assert.equal(state.count,2,'Both primary actions are measured');
    assert.equal(state.overflow,false,'No horizontal overflow at '+width);assert.equal(state.inside,true,'Actions stay in the header at '+width);assert.equal(state.clipped,false);
    assert.equal(new Set(state.heights).size,1,'Equal action heights at '+width);
   }
   results['primaryActions_'+language]={shared,heights};
  }finally{await page.close();}
 });

 test('Forecast date is an information badge, and the fiscal deduction summary keeps its context on one line '+language,async()=>{
  const page=await open('plain',{lang:language,scheme}),c=catalogue(language);try{
   const summary=page.locator('#deduction-summary'),context=summary.locator('.deduction-summary-context');
   // Distinct line boxes of the text, independent of the computed line height (which may be `normal`).
   const contextLines=()=>context.evaluate(e=>{const range=document.createRange();range.selectNodeContents(e);return new Set([...range.getClientRects()].filter(r=>r.width).map(r=>Math.round(r.bottom))).size;});
   await expect(summary).toBeVisible();
   await expect(summary.locator('div > strong')).toHaveText(c['dashboard.deductions.title']);
   for(const width of [1440,800,390,320]){
    await page.setViewportSize({width,height:900});
    assert.equal(await contextLines(),1,'Context on one line at '+width);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
   }
   await page.setViewportSize({width:1440,height:900});
   const groups=await page.locator('#dashboard-group option').evaluateAll(options=>options.map(o=>o.value).filter(Boolean));
   await refreshed(page,()=>page.selectOption('#dashboard-group',groups[0]));
   await expect(context).toContainText(language==='it-IT'?'Tutti i prodotti':'All products');
   await expect(summary.locator('div > strong')).toHaveText(c['dashboard.deductions.title']);
   await expect(summary.locator('button')).toBeVisible();
   await refreshed(page,()=>page.selectOption('#dashboard-group',''));
   await expect(summary.locator('button')).toBeVisible();
   assert.equal(await summary.locator('button').evaluate(button=>{
    const reference=document.createElement('button');reference.className='button-with-icon secondary small';
    reference.textContent=button.textContent;button.parentElement.append(reference);
    const a=getComputedStyle(button),b=getComputedStyle(reference);
    const same=['fontSize','paddingTop','paddingBottom','minHeight','borderRadius'].every(key=>a[key]===b[key]);
    reference.remove();return same;
   }),true,'Fiscal action uses the shared compact control');
   const note=page.locator('#forecast-note');
   await expect(note).toBeHidden();
   await refreshed(page,()=>page.locator('#include-planned').check());
   await expect(note).toBeVisible();
   await expect(note).toHaveClass(/\bstatus-badge\b/);await expect(note).toHaveAttribute('data-status','info');await expect(note).toHaveAttribute('aria-live','polite');
   const badge=await note.evaluate(e=>{const s=getComputedStyle(e),rgb=v=>v.match(/[\d.]+/g).slice(0,3).map(Number),lum=v=>rgb(v).map(x=>{x/=255;return x<=.04045?x/12.92:((x+.055)/1.055)**2.4;}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
    const a=lum(s.color),b=lum(s.backgroundColor),reference=document.createElement('span');reference.className='status-badge';reference.dataset.status='info';e.parentElement.append(reference);
    const r=getComputedStyle(reference),same=[r.color,r.backgroundColor,r.borderRadius,r.fontSize].join()===[s.color,s.backgroundColor,s.borderRadius,s.fontSize].join();reference.remove();
    return {ratio:(Math.max(a,b)+.05)/(Math.min(a,b)+.05),same};});
   assert.equal(badge.same,true,'Shared information badge style');assert.ok(badge.ratio>=4.5,'Badge text contrast '+badge.ratio);
   await refreshed(page,()=>page.locator('#include-planned').uncheck());
   await expect(note).toBeHidden();
  }finally{await page.close();}
 });

 test('Movement source uses the shared chevron and the date field keeps its whole border '+language,async()=>{
  const page=await open('plain',{lang:language,scheme}),c=catalogue(language);try{
   await view(page,'transactions');
   const row=page.locator('#transactions-body tr').filter({hasText:'Synthetic Expense'}).first();
   await row.locator('[data-edit]').click();await expect(page.locator('#edit-dialog')).toBeVisible();
   const details=page.locator('#edit-provenance'),summary=details.locator('summary');
   await expect(summary).toHaveText(c['transactions.source.title']);
   const marker=await summary.evaluate(e=>({marker:getComputedStyle(e,'::marker').content,icon:e.querySelector('.ui-icon use')?.getAttribute('href'),hidden:e.querySelector('.ui-icon')?.getAttribute('aria-hidden')}));
   assert.deepEqual(marker,{marker:'""',icon:'/assets/arrow-right-s-line.svg',hidden:'true'});
   const rotation=()=>summary.locator('.ui-icon').evaluate(e=>getComputedStyle(e).transform);
   const closed=await rotation();
   await summary.focus();await page.keyboard.press('Enter');
   await expect(details).toHaveJSProperty('open',true);
   assert.notEqual(await rotation(),closed,'Chevron turns when open');
   await page.keyboard.press('Enter');await expect(details).toHaveJSProperty('open',false);
   await page.keyboard.press('Escape');await expect(page.locator('#edit-dialog')).toBeHidden();
   await page.locator('#new-movement').click();await expect(page.locator('#edit-dialog')).toBeVisible();
   // The calendar button sits inside the field without painting over its bottom border.
   const date=await page.locator('#open-edit-date').evaluate(e=>{const field=document.getElementById('edit-date'),f=field.getBoundingClientRect(),b=e.getBoundingClientRect(),border=parseFloat(getComputedStyle(field).borderBottomWidth);
    return {background:getComputedStyle(e).backgroundColor,gap:f.bottom-border-b.bottom,top:b.top-f.top-border};});
   assert.equal(date.background,'rgba(0, 0, 0, 0)','Transparent calendar button');
   assert.ok(date.gap>=0,'Button above the bottom border: '+date.gap);assert.ok(date.top>=0);
   await page.keyboard.press('Escape');
  }finally{await page.close();}
 });
}
