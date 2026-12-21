/* Editor boundary contracts use the real engine. Synthetic profiles only. */
'use strict';
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {visit,api,assertClean}=require('./gui_preview/runtime.cjs');
let browser;before(async()=>{browser=await chromium.launch();});after(async()=>{await browser?.close();});
test('Positive goal boundaries agree with native preview without changing data',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  await page.locator('[data-view=settings]').click();const before=await runtime.control('ORACLE','oracle');
  await page.locator('[data-rename-badge=accounts]').first().click();
  await page.locator('#product-savings-enabled').check();
  await page.selectOption('#settings-target-mode','percentage');
  await page.locator('#settings-target').fill('0');
  await page.locator('#save-badge').click();
  await expect(page.locator('#badge-error')).toBeVisible();
  await expect(page.locator('#settings-target')).toHaveAttribute('aria-invalid','true');
  await expect(page.locator('#settings-target')).toBeFocused();
  await page.keyboard.press('Escape');
  for(const mode of ['fixed','percentage'])for(const value of ['0','0.01',mode==='fixed'?'100000000000':'100',mode==='fixed'?'100000000000.01':'100.01']){
   const valid=value!=='0'&&!value.endsWith('.01')||value==='0.01';
   const result=await page.evaluate(async({mode,value})=>{
    const {readProductGoal}=await import('/settings.js');document.getElementById('product-savings-enabled').checked=true;document.getElementById('settings-target-mode').value=mode;
    document.getElementById(mode==='fixed'?'settings-target-fixed':'settings-target').value=mode==='fixed'?value.replace('.',','):value;
    let rejected=false;try{readProductGoal({});}catch{rejected=true;}
    const {native}=await import('/state.js');
    const layout=structuredClone(native.settings.product_layout);
    const product=layout.groups[0].products[0];
    product.savings_mode=mode;
    product.savings_bps=mode==='percentage'?Math.round(Number(value)*100):0;
    product.savings_fixed_minor=mode==='fixed'?Math.round(Number(value)*100):0;
    return {rejected,body:{expected_revision:native.revision,product_layout:layout}};
   },{mode,value});
   if(!valid)observed.expectHttpFailure('/api/settings/preview',400);
   const native=await api(page,observed.credentials,'/api/settings/preview',result.body);
   assert.equal(result.rejected,!valid,mode+'/'+value);assert.equal(native.status,valid?200:400,mode+'/'+value);
  }
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await assertClean(page,observed);
 }finally{await v.close();}
});
test('Description/note Unicode boundaries preserve refused drafts and native data',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  await page.locator('[data-view=transactions]').click();await page.locator('#new-movement').click();
  const before=await runtime.control('ORACLE','oracle');
  for(const [id,limit,strip]of [['edit-description',500,true],['edit-note',2000,false]]){
   for(const length of [limit-1,limit,limit+1]){
    const text='\u{1f600}'.repeat(length).replaceAll('\\u{1f600}','\u{1f600}');
    await page.locator('#edit-description').fill('Synthetic');await page.locator('#edit-note').fill('');await page.locator('#'+id).fill(text);
    const rejected=await page.evaluate(async()=>{try{const {validateEditorText}=await import('/ui.js');validateEditorText(document.getElementById('edit-description'),document.getElementById('edit-note'));return false;}catch{return true;}});
    assert.equal(rejected,length>limit);await expect(page.locator('#'+id)).toHaveValue(text);
   }
  }
  const lengths=await page.evaluate(async()=>{const {nativeLength,nativeTrim}=await import('/ui.js');return [nativeLength('e\u0301'.repeat(500),true),nativeLength('  a  ',false),nativeTrim('\u001ca\u0085'),nativeTrim('\ufeffa\ufeff')];});
  assert.deepEqual(lengths,[500,5,'a','\ufeffa\ufeff']);assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await assertClean(page,observed);
 }finally{await v.close();}
});


test('Native avatar editor is local, cancellable and exports the actual centered square PNG',async()=>{
 for(const [language,width,theme,mode="plain"]of [['it-IT',1440,'light'],['en-GB',390,'dark'],['it-IT',320,'dark','empty']]){
  const v=await visit(browser,{scenario:mode,language,width,theme,hasTouch:language==='en-GB'}),{page,runtime,observed}=v;let uploaded=null,writes=0;
  page.on('request',request=>{if(request.method()==='POST'&&new URL(request.url()).pathname==='/api/profile/avatar')writes++;});
  try{
   const before=mode==='empty'?null:await runtime.control('ORACLE','oracle');
   if(mode==='empty')await page.locator('input[name=name]').fill('Synthetic cropped profile');else await page.locator('[data-view=settings]').click();
   const image=await page.evaluate(()=>{const c=document.createElement('canvas');c.width=800;c.height=400;const ctx=c.getContext('2d');for(const [color,x,w]of [['red',0,300],['lime',300,200],['blue',500,300]]){ctx.fillStyle=color;ctx.fillRect(x,0,w,400);}return c.toDataURL().split(',')[1];});
   const choose=async()=>page.locator('input[name=avatar]').setInputFiles({name:'synthetic.png',mimeType:'image/png',buffer:Buffer.from(image,'base64')});
   await choose();let dialog=page.locator('dialog[open]');await expect(dialog.locator('.avatar-crop')).toBeVisible();
   await dialog.locator('[name=avatar_zoom]').fill('2');await dialog.locator('.avatar-crop').press('ArrowRight');
   await page.keyboard.press('Escape');assert.equal(writes,0);if(before)assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
   await choose();dialog=page.locator('dialog[open]');await expect(dialog.locator('.avatar-crop')).toBeVisible();
   if(language==='en-GB'){
    const crop=dialog.locator('.avatar-crop'),original=await crop.evaluate(c=>c.toDataURL()),box=await crop.boundingBox(),cdp=await v.context.newCDPSession(page);
    await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:box.x+100,y:box.y+100}]});
    await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:box.x+125,y:box.y+100}]});await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
    assert.notEqual(await crop.evaluate(c=>c.toDataURL()),original);assert.equal(writes,0);
    await dialog.getByRole('button',{name:'Reset crop',exact:true}).click();assert.equal(await crop.evaluate(c=>c.toDataURL()),original);await cdp.detach();
   }

   await dialog.locator('[name=avatar_zoom]').fill('2');
   await dialog.locator('.avatar-crop').press('ArrowLeft');
   assert.equal(await dialog.locator('.avatar-crop').evaluate(c=>getComputedStyle(c).outlineStyle),'solid');
   await dialog.getByRole('button',{name:language==='it-IT'?'Ripristina inquadratura':'Reset crop',exact:true}).click();await expect(dialog.locator('[name=avatar_zoom]')).toHaveValue('1');
   if(language==='en-GB'){await dialog.locator('[name=avatar_zoom]').fill('2');await dialog.locator('.avatar-crop').press('ArrowRight');}
   await page.screenshot({path:require('node:path').join(require('node:path').dirname(runtime.directory),'avatar-'+language+'-'+width+'.png')});
   const response=page.waitForResponse(r=>r.url().endsWith('/api/profile/avatar')&&r.request().method()==='POST');
   await dialog.getByRole('button',{name:language==='it-IT'?'Applica':'Apply',exact:true}).click();
   if(mode==='empty'){assert.equal(writes,0);await page.locator('.definitive-access button.primary').click();}
   assert.equal((await response).status(),200);
   await page.locator('[data-view=settings]').click();
   await expect(page.locator('.profile-settings-avatar img')).toBeVisible();
   assert.equal(writes,1);
   const id=await page.evaluate(async()=>(await import('/state.js')).native.profile.id);
   const png=await page.request.get(new URL('/api/public/avatar?profile_id='+id,page.url()).href,{headers:{'X-Pecunia-Token':observed.credentials.instance,'X-Pecunia-Interface':observed.credentials.interface}});
   assert.equal(png.status(),200);
   uploaded=await png.body();
   assert.ok(uploaded.length<=2*1024*1024);
   const chunks=[];for(let offset=8;offset<uploaded.length;){const length=uploaded.readUInt32BE(offset),type=uploaded.toString('ascii',offset+4,offset+8);chunks.push(type);offset+=12+length;}
   assert.ok(chunks.every(type=>['IHDR','IDAT','IEND','sRGB'].includes(type)),chunks);
   const pixels=await page.evaluate(async data=>{const bitmap=await createImageBitmap(new Blob([Uint8Array.from(atob(data),c=>c.charCodeAt(0))],{type:'image/png'}));const c=new OffscreenCanvas(bitmap.width,bitmap.height),ctx=c.getContext('2d');ctx.drawImage(bitmap,0,0);const result={width:bitmap.width,height:bitmap.height,center:[...ctx.getImageData(Math.floor(bitmap.width/2),Math.floor(bitmap.height/2),1,1).data],left:[...ctx.getImageData(0,Math.floor(bitmap.height/2),1,1).data],right:[...ctx.getImageData(bitmap.width-1,Math.floor(bitmap.height/2),1,1).data]};bitmap.close();return result;},uploaded.toString('base64'));
   assert.deepEqual(pixels,{width:language==='en-GB'?200:400,height:language==='en-GB'?200:400,center:[0,255,0,255],left:[255,0,0,255],right:language==='en-GB'?[0,255,0,255]:[0,0,255,255]});
   if(before)assert.deepEqual(await runtime.control('ORACLE','oracle'),before);else assert.equal((await runtime.control('ORACLE','oracle')).transactions.length,0);await assertClean(page,observed);
  }finally{await v.close();}
 }
});


test('Checkpoint 1/2: Unicode names, native casefold, exact model headers and correctable refused settings',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  const initial=await runtime.control('ORACLE','oracle');await page.locator('[data-view=settings]').click();
  await page.locator('[data-add-badge=categories]').click();await page.locator('#badge-name').fill(initial.categories[0].name);
  observed.expectHttpFailure('/api/settings/preview',400);
  await page.locator('#save-badge').click();
  await expect(page.locator('#badge-error')).toBeVisible();
  await expect(page.locator('#badge-dialog')).toBeVisible();
  assert.deepEqual(await runtime.control('ORACLE','oracle'),initial);await expect(page.locator('#badge-name')).toHaveValue(initial.categories[0].name);
  await page.locator('#badge-name').fill('Cafe');await page.locator('#save-badge').click();await expect(page.locator('#badge-dialog')).not.toBeVisible();
  await page.locator('[data-add-badge=categories]').click();
  await page.locator('#badge-name').fill('Caf\u00e9');
  await page.locator('#save-badge').click();
  await expect(page.locator('#badge-dialog')).not.toBeVisible();
  const saved=await runtime.control('ORACLE','oracle');
  assert.ok(saved.categories.some(row=>row.name==='Cafe'));
  assert.ok(saved.categories.some(row=>row.name==='Caf\u00e9'));
  assert.equal(saved.categories.length,initial.categories.length+2);
  const model={name:'\u{1f600}'.repeat(80),columns:{date:' Da\u0301te ',amount:'Amount'},description_headers:['Description'],currency_headers:['Currency'],sheet_names:[' Fe\u0301uille '],header_row:1,amount_mode:'signed',delimiter:';',decimal:'dot',date_format:'ymd'};
  const validate=templates=>api(page,observed.credentials,'/api/models/import-preview',{format:'pecunia-import-templates',format_version:1,templates});
  const response=await validate([model]);
  assert.equal(response.status,200);
  assert.equal(response.body.models[0].name,model.name);
  assert.equal(response.body.models[0].columns.date,model.columns.date);
  assert.deepEqual(response.body.models[0].sheet_names,model.sheet_names);
  const exported=await api(page,observed.credentials,'/api/models/export',{models:[model]});
  assert.equal(exported.status,200);
  assert.equal(exported.body.templates[0].columns.date,model.columns.date);
  const roundtrip=await api(page,observed.credentials,'/api/models/import-preview',exported.body);
  assert.equal(roundtrip.status,200);
  assert.deepEqual(roundtrip.body.models[0].sheet_names,model.sheet_names);
  observed.expectHttpFailure('/api/models/import-preview',400);
  for(const names of [['Stra\u00dfe','STRASSE'],['e\u0301','\u00e9'],['x'.repeat(81)]])assert.equal((await validate(names.map(name=>({...model,name})))).status,400);
  for(const length of [512,513]){const answer=await validate([{...model,columns:{date:'x'.repeat(length),amount:'Amount'}}]);assert.equal(answer.status,length===512?200:400);}
  assert.deepEqual(await runtime.control('ORACLE','oracle'),saved);await assertClean(page,observed);
 }finally{await v.close();}
});

test('Native Unicode text round trips retain notes spaces and reject over-limit writes atomically',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  let previous=await runtime.control('ORACLE','oracle');const product=previous.products[0];
  for(const [field,limit]of [['description',500],['note',2000]])for(const size of [limit-1,limit,limit+1]){
   const value='\u{1f600}'.repeat(size),body={expected_revision:previous.revision,product_id:product.id,kind:'income',amount_minor:1,date:'2026-11-20',description:'Synthetic text boundary',note:'',category_id:null,[field]:value};
   if(size>limit)observed.expectHttpFailure('/api/transactions/save',400);
   const answer=await api(page,observed.credentials,'/api/transactions/save',body),after=await runtime.control('ORACLE','oracle');assert.equal(answer.status,size>limit?400:200);
   if(size>limit)assert.deepEqual(after,previous);else{assert.equal(after.revision,previous.revision+1);assert.ok(after.transactions.some(row=>row[field]===value));}
   previous=after;
  }
  const text='  e\u0301  ',note='  e\u0301  \n';
  const answer=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:previous.revision,product_id:product.id,kind:'income',amount_minor:1,date:'2026-11-20',description:text,note,category_id:null});
  assert.equal(answer.status,200);
  const after=await runtime.control('ORACLE','oracle');assert.ok(after.transactions.some(row=>row.description==='\u00e9'&&row.note==='  \u00e9  \n'));await assertClean(page,observed);
 }finally{await v.close();}
});

test('Compact license access, transfer label and UTC import timestamps use existing data',async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language,width:390,hasTouch:true,theme:language==='it-IT'?'light':'dark',timezone:'America/Los_Angeles'}),{page,observed}=v;
  try{
   await expect(page.locator('.sidebar-bottom')).toBeVisible();
   await expect(page.locator('.sidebar-bottom a')).toHaveAttribute('href','https://github.com/stelligera/pecunia');
   await page.locator('.sidebar-bottom a').focus();
   await expect(page.locator('.sidebar-bottom a')).toBeFocused();
   await expect(page.locator('.sidebar-bottom')).not.toContainText('Remix Icon');
   await expect(page.locator('.sidebar-bottom')).toContainText('© 2026 Flactarus');
   await expect(page.locator('.sidebar-bottom a strong')).toHaveText(language==='it-IT'?'GNU GPL v3 o successiva':'GNU GPL v3 or later');
   // Prove a trusted touch reaches the real link without opening a remote site.
   await page.locator('.sidebar-bottom a').evaluate(link=>link.addEventListener('click',event=>{globalThis.__licenseTouch=event.isTrusted;event.preventDefault();},{once:true}));
   await page.locator('.sidebar-bottom a').tap();assert.equal(await page.evaluate(()=>globalThis.__licenseTouch),true);
   await page.evaluate(async()=>{const {state}=await import('/state.js'),{renderBalances}=await import('/dashboard.js');state.balances[0].last_import_at='2026-11-28T00:30:00Z';renderBalances();});
   await expect(page.locator('#account-balances')).toContainText(language==='it-IT'?'Ultima importazione':'Last import');
   await expect(page.locator('#account-balances')).toContainText(language==='it-IT'?'27/11/26':'27/11/2026');
   await page.screenshot({path:require('node:path').join(require('node:path').dirname(v.runtime.directory),'license-'+language+'-390.png')});
   await page.setViewportSize({width:320,height:800});
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
   await page.setViewportSize({width:1440,height:1000});
   await expect(page.locator('.compact-remix-credit')).toHaveCount(0);
   await assertClean(page,observed);
  }finally{await v.close();}
 }
});


test('One native minor-unit income legitimately produces a rounded zero target',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,observed}=v;
 try{
  const settings=await page.evaluate(async()=>{const {native}=await import('/state.js');return {revision:native.revision,layout:structuredClone(native.settings.product_layout)};});
  settings.layout.ungrouped_products.push({id:null,name:'Synthetic cent goal',type:'cash',opening_date:null,opening_balance_minor:null,savings_mode:'percentage',savings_bps:1,savings_fixed_minor:0});
  const saved=await api(page,observed.credentials,'/api/settings/save',{expected_revision:settings.revision,product_layout:settings.layout});assert.equal(saved.status,200);
  const snapshot=await api(page,observed.credentials,'/api/state?year=2026');
  const state=snapshot.body.state,id=state.settings.product_layout.ungrouped_products.find(p=>p.name==='Synthetic cent goal').id;
  const movement=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:state.revision,product_id:id,kind:'income',amount_minor:1,date:'2026-11-20',description:'Synthetic minor income',note:'',category_id:null});
  assert.equal(movement.status,200);
  const result=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  const report=result.savings_reports.find(report=>report.product_id===id);
  assert.equal(report.goal.bps,1);
  assert.equal(report.year_actual.flows.income_minor,1);
  assert.equal(report.year_actual.target_minor,0);
  const month=report.months.find(row=>row.month===11).actual;
  assert.equal(month.flows.income_minor,1);
  assert.equal(month.target_minor,0);
  assert.equal(month.status,'on_track');
  await assertClean(page,observed);
 }finally{await v.close();}
});


test('Rule NFC/code-point boundaries stay correctable and save through the native validator',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  await page.locator('[data-view=settings]').click();
  await page.locator('#add-rule').click();
  const row=page.locator('.rule-row').last();
  await row.locator('.rule-category').selectOption({label:'Synthetic Category'});
  const before=await runtime.control('ORACLE','oracle');
  await row.locator('.rule-contains').fill('\u{1f600}'.repeat(201));
  await row.locator('[data-save-rule]').click();
  await expect(row.locator('.rule-error')).toBeVisible();
  await expect(row.locator('.rule-contains')).toHaveAttribute('aria-invalid','true');
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
  const typed='\u001c'+('e\u0301'.repeat(200))+'\u0085';
  await row.locator('.rule-contains').fill(typed);
  await row.locator('[data-save-rule]').click();
  await expect(row.locator('[data-save-rule]')).not.toBeVisible();
  const after=await runtime.control('ORACLE','oracle');
  assert.equal(after.rules.length,1);
  assert.equal(after.rules[0].pattern,'\u00e9'.repeat(200));
  assert.deepEqual(after.transactions,before.transactions);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Native transfer-only card value and last-import disappearance after deleting its batch',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  let before=await runtime.control('ORACLE','oracle');
  const card=before.products.find(row=>row.type==='prepaid_card');
  const added=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:before.revision,product_id:card.id,kind:'income',amount_minor:1234,date:'2026-11-20',description:'Synthetic ordinary income',note:'',category_id:null});
  assert.equal(added.status,200);
  await page.evaluate(async()=>{await(await import('/state.js')).refresh();});await page.locator('#annual-account').selectOption(card.id);
  const line=page.locator('#annual-table tr').filter({hasText:'Trasferimenti ricevuti'});
  await expect(line).toBeVisible();
  await expect(line).toContainText('500,00');
  await expect(line).not.toContainText('512,34');
  await page.locator('[data-view=import]').click();
  await page.locator('#import-file').setInputFiles({name:'synthetic-last.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Description;Amount;Currency\n2026-11-20;Synthetic last import;1.00;EUR\n')});
  await expect(page.locator('#custom-mapping-panel')).toBeVisible();
  await page.selectOption('#custom-date-format','ymd');
  await page.selectOption('#custom-decimal','dot');
  for(const [key,value]of Object.entries({date:'1',description:'2',amount:'3',currency:'4'}))await page.selectOption('#custom-map-'+key,value);
  await page.locator('#custom-preview').click();
  await expect(page.locator('#preview-panel')).toBeVisible();
  await page.locator('#confirm-import').click();
  await expect(page.locator('#delete-confirm-dialog')).toBeVisible();
  await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#import-done')).toBeVisible();
  const native=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  assert.ok(native.last_imports.some(row=>row.last_import_at));
  await page.locator('#import-another').click();
  await page.locator('[data-view=dashboard]').click();
  await expect(page.locator('#account-balances')).toContainText('Ultima importazione');
  const batch=(await runtime.control('ORACLE','oracle')).batches[0];const preview=(await api(page,observed.credentials,'/api/imports/delete/preview',{batch_id:batch.id})).body.preview;
  assert.equal((await api(page,observed.credentials,'/api/imports/delete/confirm',{expected_revision:preview.effects.revision,as_of_date:preview.effects.as_of_date,batch_id:batch.id,confirm_modified:false})).status,200);
  await page.evaluate(async()=>{await(await import('/state.js')).refresh();});
  await expect(page.locator('#account-balances')).not.toContainText('Ultima importazione');
  const after=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  assert.ok(after.last_imports.every(row=>row.last_import_at===null));
  await page.locator('[data-view=settings]').click();await page.selectOption('#settings-language','en-GB');await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  // The language reload keeps the authorized session (no access screen) and restores the Settings route.
  await expect(page.locator('.definitive-access')).toHaveCount(0);
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  await page.locator('[data-view=dashboard]').click();
  await page.locator('#annual-account').selectOption(card.id);
  await expect(page.locator('#annual-table tr').filter({hasText:'Transfers received'})).toContainText('500.00');
  await assertClean(page,observed);
 }finally{await v.close();}
});


test('A combined transfer rejects long text locally and commits one corrected native operation',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  const before=await runtime.control('ORACLE','oracle'),out=before.transactions.find(row=>row.transfer_leg==='out'),peer=before.transactions.find(row=>row.transfer_id===out.transfer_id&&row.id!==out.id),cash=before.products.find(row=>row.type==='cash');
  await page.locator('[data-view=transactions]').click();
  await page.locator('#transactions-body [data-edit="'+out.id+'"]').click();
  await page.locator('#edit-account').selectOption({label:cash.name});
  await page.locator('#edit-amount').fill('12,34');
  await page.locator('#edit-description').fill('\u{1f600}'.repeat(501));
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-error')).toBeVisible();
  await expect(page.locator('#edit-description')).toHaveAttribute('aria-invalid','true');
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
  assert.equal(observed.calls.filter(call=>call.method==='POST'&&call.path==='/api/transfers/save').length,0);
  await page.locator('#edit-description').fill('\u{1f600}'.repeat(500));
  await page.locator('#edit-note').fill('  e\u0301  ');
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-dialog')).not.toBeVisible();
  const after=await runtime.control('ORACLE','oracle'),saved=after.transactions.find(row=>row.id===out.id),opposite=after.transactions.find(row=>row.id===peer.id);
  assert.equal(after.revision,before.revision+1);
  assert.equal(saved.product_id,cash.id);
  assert.equal(saved.amount_minor,-1234);
  assert.equal(opposite.amount_minor,1234);
  assert.equal(saved.description,'\u{1f600}'.repeat(500));
  assert.equal(saved.note,'  \u00e9  ');
  assert.equal(opposite.description,peer.description);
  assert.equal(observed.calls.filter(call=>call.method==='POST'&&call.path==='/api/transfers/save').length,1);
  assert.equal(after.integrity,'ok');
  assert.deepEqual(after.foreign_keys,[]);
  await assertClean(page,observed);
 }finally{await v.close();}
});


test('Native revocation closes an unapplied editor; reopening keeps the same financial data',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  const before=await runtime.control('ORACLE','oracle');
  await page.locator('[data-view=settings]').click();
  const png=await page.evaluate(()=>{const c=document.createElement('canvas');c.width=40;c.height=20;c.getContext('2d').fillRect(0,0,40,20);return c.toDataURL().split(',')[1];});
  await page.locator('input[name=avatar]').setInputFiles({name:'synthetic.png',mimeType:'image/png',buffer:Buffer.from(png,'base64')});await expect(page.locator('.avatar-crop')).toBeVisible();
  assert.equal((await api(page,observed.credentials,'/api/session/close',{})).status,200);observed.expectHttpFailure('/api/state',409);
  const rejected=await page.evaluate(async()=>{try{await(await import('/state.js')).refresh();return null;}catch(error){return error.code;}});assert.equal(rejected,'session.stale');
  await expect(page.locator('.definitive-access')).toBeVisible();
  await expect(page.locator('.avatar-crop')).toHaveCount(0);
  assert.equal(observed.calls.some(call=>call.path==='/api/profile/avatar'&&call.method==='POST'),false);
  await page.locator('.definitive-access button.primary').click();
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Model exchange keeps native names and refuses a casefold collision without a partial save', async () => {
 const v = await visit(browser, {scenario:'plain'}), {page,runtime,observed} = v;
 try {
  await page.locator('[data-view=settings]').click();
  const initial = await runtime.control('ORACLE','oracle');
  const model = {name:'Stra\u00dfe',columns:{date:' Date ',amount:'Amount'},description_headers:['Description'],currency_headers:['Currency'],sheet_names:[' Fe\u0301uille '],header_row:1,amount_mode:'signed',delimiter:';',decimal:'dot',date_format:'ymd'};
  const choose = async name => {
   const envelope = {format:'pecunia-import-templates',format_version:1,templates:[{...model,name}]};
   await page.locator('#model-json-file').setInputFiles({name:'synthetic.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(envelope))});
   await expect(page.locator('#model-exchange-dialog')).toBeVisible();
  };
  await choose(model.name);
  await page.locator('#apply-model-exchange').click();
  await expect(page.locator('#model-exchange-dialog')).not.toBeVisible();
  const saved = await runtime.control('ORACLE','oracle');
  assert.equal(saved.models.length,1);
  assert.equal(saved.revision,initial.revision+1);
  await choose('STRASSE');
  await expect(page.locator('[data-exchange-name]')).toHaveValue('STRASSE');
  observed.expectHttpFailure('/api/models/import-preview',400);
  await page.locator('#apply-model-exchange').click();
  await expect(page.locator('#model-exchange-error')).toBeVisible();
  assert.deepEqual(await runtime.control('ORACLE','oracle'),saved);
  const corrected = '\ufeffSynthetic model\ufeff';
  await page.locator('[data-exchange-name]').fill(corrected);
  await page.locator('#apply-model-exchange').click();
  await expect(page.locator('#model-exchange-dialog')).not.toBeVisible();
  const after = await runtime.control('ORACLE','oracle');
  assert.equal(after.models.length,2);
  assert.equal(after.revision,saved.revision+1);
  assert.ok(after.models.some(row=>row.name===corrected));
  assert.deepEqual(after.transactions,initial.transactions);
  await assertClean(page,observed);
 } finally { await v.close(); }
});

test('Planned editors preserve over-limit text and save normalized Unicode through native APIs', async () => {
 const v = await visit(browser, {scenario:'plain'}), {page,runtime,observed} = v;
 try {
  const initial = await runtime.control('ORACLE','oracle');
  for (const kind of ['expense','transfer']) {
   await page.locator('#new-plan').click();
   await page.selectOption('#edit-kind',kind);
   await page.locator('#edit-date').fill('2026-12-15');
   await page.locator('#edit-amount').fill('1,00');
   if (kind==='transfer') await page.selectOption('#edit-destination',{label:'Synthetic Cash'});
   const before = await runtime.control('ORACLE','oracle');
   const refused = '\u{1f600}'.repeat(501);
   await page.locator('#edit-description').fill(refused);
   await page.locator('#edit-form [type=submit]').click();
   await expect(page.locator('#edit-error')).toBeVisible();
   await expect(page.locator('#edit-description')).toHaveValue(refused);
   await expect(page.locator('#edit-description')).toBeFocused();
   await expect(page.locator('#edit-description')).toHaveAttribute('aria-invalid','true');
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
   await page.locator('#edit-description').fill('  '+'e\u0301'.repeat(500)+'  ');
   await page.locator('#edit-form [type=submit]').click();
   await expect(page.locator('#edit-dialog')).not.toBeVisible();
   const after = await runtime.control('ORACLE','oracle');
   assert.equal(after.revision,before.revision+1);
   const inserted = after.planned.filter(row=>!before.planned.some(old=>old.id===row.id));
   assert.equal(inserted.length,kind==='transfer'?2:1);
   assert.ok(inserted.every(row=>row.description==='\u00e9'.repeat(500)));
   assert.deepEqual(after.transactions,initial.transactions);
  }
  await assertClean(page,observed);
 } finally { await v.close(); }
});

test('Creating a planned transaction keeps common draft fields and saves through the planned route',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 const editor=page.locator('#edit-dialog'), mode=editor.locator('#edit-planned');
 const amount=editor.locator('#edit-amount'), note=editor.locator('#edit-note');
 try{
  const before=await runtime.control('ORACLE','oracle');
  const view=page.locator('[data-view=dashboard]');
  await view.click();
  await page.locator('#dashboard-new-movement').click();
  await expect(mode).not.toBeChecked();
  assert.equal(await mode.evaluate(control=>{
    const row=control.closest('label');
    return row.previousElementSibling.id==='edit-intro'&&row.nextElementSibling.id==='edit-error'&&
      Boolean(row.compareDocumentPosition(control.form.querySelector('#edit-kind'))&Node.DOCUMENT_POSITION_FOLLOWING);
  }),true);
  await expect(editor.getByRole('checkbox',{name:'Suggerisci abbinamenti con i movimenti effettivi'})).toHaveCount(0);
  await page.keyboard.press('Escape');
  await page.locator('[data-view=transactions]').click();
  await page.locator('#new-movement').click();
  await expect(mode).not.toBeChecked();
  await editor.locator('#edit-kind').selectOption('expense');
  await editor.locator('#edit-date').fill('2026-12-15');
  await editor.locator('#edit-description').fill('Synthetic shared draft');
  await amount.fill('12,');
  await note.fill('Discarded actual note');
  const account=editor.locator('#edit-account'), product=await account.inputValue();
  const category=editor.locator('#edit-category');
  await category.selectOption({index:1});
  const selectedCategory=await category.inputValue();

  await mode.press('Space');
  await expect(mode).toBeFocused();
  await expect(mode).toBeChecked();
  await expect(editor).toHaveAccessibleName('Nuovo movimento previsto');
  await expect(editor.locator('[type=submit]')).toHaveText('Salva previsione');
  await expect(amount).toHaveValue('12,');
  await expect(note).toBeDisabled();
  await expect(note).toHaveValue('');
  await mode.press('Space');
  await expect(mode).toBeFocused();
  await expect(note).toBeEnabled();
  await expect(note).toHaveValue('');
  await mode.press('Space');
  await expect(account).toHaveValue(product);
  await expect(category).toHaveValue(selectedCategory);
  await expect(editor.locator('#edit-date')).toHaveValue('2026-12-15');
  await expect(editor.locator('#edit-description')).toHaveValue('Synthetic shared draft');
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
  await amount.fill('12,34');
  await editor.locator('[type=submit]').press('Enter');
  await expect(editor).toBeHidden();
  const after=await runtime.control('ORACLE','oracle');
  assert.equal(after.revision,before.revision+1);
  assert.deepEqual(after.transactions,before.transactions);
  const added=after.planned.find(row=>row.description==='Synthetic shared draft');
  assert.ok(added);
  assert.deepEqual([added.product_id,added.amount_minor,added.date],[product,-1234,'2026-12-15']);
  const writes=observed.calls.filter(call=>call.method==='POST'&&/^\/api\/(plans|transactions)\/save$/.test(call.path));
  assert.deepEqual(writes.map(call=>call.path),['/api/plans/save']);

  await view.click();
  await page.locator('#new-plan').click();
  await expect(mode).toBeChecked();
  await page.keyboard.press('Escape');
  await page.locator('#planned-body tr').filter({hasText:'Synthetic shared draft'}).locator('[data-plan-edit]').click();
  await expect(mode).toBeHidden();
  await expect(mode).toBeDisabled();
  await expect(editor.locator('#edit-description')).toHaveValue('Synthetic shared draft');
  await page.keyboard.press('Escape');
  assert.deepEqual(await runtime.control('ORACLE','oracle'),after);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Crop bounds preserve pixels and cancelling pending PNG encoding never uploads', async () => {
 const v = await visit(browser, {scenario:'plain'}), {page,runtime,observed} = v;
 try {
  const initial = await runtime.control('ORACLE','oracle');
  await page.locator('[data-view=settings]').click();
  const png = await page.evaluate(()=>{
   const source=document.createElement('canvas');source.width=80;source.height=40;
   source.getContext('2d').fillRect(0,0,80,40);
   return source.toDataURL().split(',')[1];
  });
  // Delay delivery of the actual native encoder result, never replace its pixels.
  await page.evaluate(()=>{
   const original=HTMLCanvasElement.prototype.toBlob;
   globalThis.__avatarBlobReady=new Promise(ready=>{
    HTMLCanvasElement.prototype.toBlob=function(callback,...args){
     original.call(this,blob=>{globalThis.__releaseAvatarBlob=()=>callback(blob);ready();},...args);
    };
   });
   globalThis.__restoreAvatarEncoder=()=>{HTMLCanvasElement.prototype.toBlob=original;};
  });
  await page.locator('input[name=avatar]').setInputFiles({name:'synthetic.png',mimeType:'image/png',buffer:Buffer.from(png,'base64')});
  const crop=page.locator('.avatar-crop');
  await expect(crop).toBeVisible();
  const bounds=await crop.boundingBox();
  await page.mouse.move(bounds.x+bounds.width/2,bounds.y+bounds.height/2);
  await page.mouse.down();await page.mouse.move(bounds.x+bounds.width+500,bounds.y+bounds.height+500);await page.mouse.up();
  const alpha=await crop.evaluate(canvas=>[[0,0],[239,0],[0,239],[239,239]].map(([x,y])=>canvas.getContext('2d').getImageData(x,y,1,1).data[3]));
  assert.deepEqual(alpha,[255,255,255,255]);
  await page.locator('dialog[open] .primary').click();
  await page.evaluate(()=>__avatarBlobReady);
  await page.keyboard.press('Escape');
  await expect(crop).toHaveCount(0);
  await page.evaluate(()=>{__releaseAvatarBlob();__restoreAvatarEncoder();});
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(resolve)));
  assert.equal(observed.calls.some(call=>call.path==='/api/profile/avatar'&&call.method==='POST'),false);
  assert.deepEqual(await runtime.control('ORACLE','oracle'),initial);
  await assertClean(page,observed);
 } finally { await v.close(); }
});
