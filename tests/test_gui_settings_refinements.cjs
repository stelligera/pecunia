/* Focused settings refinements over new synthetic native profiles. */
'use strict';
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {join,dirname,resolve}=require('node:path');
const {spawnSync}=require('node:child_process');
const {chromium,expect}=require('playwright/test');
const {visit,api,assertClean,overflow}=require('./gui_preview/runtime.cjs');
let browser;
before(async()=>{browser=await chromium.launch();});
after(async()=>{await browser?.close();});
const model=name=>({name,columns:{date:'Date',amount:'Amount'},description_headers:['Description'],currency_headers:['Currency'],sheet_names:[],header_row:1,delimiter:'auto',amount_mode:'signed',decimal:'dot',date_format:'ymd'});
const oracle=v=>v.runtime.control('ORACLE','oracle');
const shot=(v,name)=>v.page.screenshot({path:join(dirname(v.runtime.directory),name+'.png')});
async function seed(v,sections){
 const snapshot=await oracle(v),response=await api(v.page,v.observed.credentials,'/api/settings/save',{expected_revision:snapshot.revision,...sections});
 assert.equal(response.status,200);await v.page.evaluate(async()=>{await(await import('/state.js')).refresh();(await import('/settings.js')).renderSettings(true);});
}
async function settings(v){await v.page.locator('[data-view=settings]').click();}
async function importBatch(v){
 const p=v.page;
 await p.locator('[data-view=import]').click();
 await p.locator('#import-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;-1.23;Synthetic batch;EUR\n')});
 await expect(p.locator('#custom-mapping-panel')).toBeVisible();await p.selectOption('#custom-date-format','ymd');await p.selectOption('#custom-decimal','dot');
 for(const [field,column]of Object.entries({date:'1',amount:'2',description:'3',currency:'4'}))await p.selectOption('#custom-map-'+field,column);
 await p.locator('#custom-preview').click();
 await expect(p.locator('#preview-body tr')).toHaveCount(1);
 await p.locator('#confirm-import').click();
 await p.locator('#accept-delete-confirm').click();
 await expect(p.locator('#import-done')).toBeVisible();
 await p.locator('#open-import-batches').click();await p.locator('[data-view-import-batch]').first().click();await expect(p.locator('.batch-deletion-dialog')).toBeVisible();
}
test('Settings refinements: reread without sample owns persistent accessible toast and preserves model',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  await seed(v,{import_models:[model('Synthetic saved')]});await settings(v);await p.locator('[data-edit-model]').first().click();const before=await oracle(v);
  await expect(p.locator('#model-preview-sample-table')).not.toBeVisible();
  await expect(p.locator('#model-preview-mapping-panel [data-i18n="models.sample.real_file"]')).not.toBeVisible();
  await expect(p.locator('#model-preview-map-date')).toContainText('Date');
  await p.locator('#model-preview-reinspect').click();
  await expect(p.locator('#model-editor-dialog #toast')).toBeVisible();
  await expect(p.locator('#toast')).toHaveAttribute('data-type','error');
  await expect(p.locator('#model-editor-error')).not.toBeVisible();
  await expect(p.locator('#model-preview-file')).toBeFocused();
  await shot(v,'reread-missing-file-toast');
  await p.locator('#toast-close').click();
  await expect(p.locator('#model-preview-file')).toHaveAttribute('aria-describedby',/model-file-feedback/);
  await expect(p.locator('#model-file-feedback')).toHaveText(/Scegli/);
  assert.deepEqual(await oracle(v),before);
  const file=join(dirname(v.runtime.directory),'header19.xlsx'),r=spawnSync(resolve('.venv/Scripts/python.exe'),['-B','-E','-s','-m','tests.gui_file_fixtures','make-xlsx-reinspect',file],{input:'{}',encoding:'utf8',windowsHide:true});
  assert.equal(r.status,0,r.stderr);
  await p.locator('#model-preview-file').setInputFiles(file);
  await expect(p.locator('#model-preview-mapping-panel')).toBeVisible();
  await p.selectOption('#model-preview-sheet','12');
  await p.locator('#model-preview-header').fill('19');
  await p.locator('#model-preview-reinspect').click();
  await expect(p.locator('#model-preview-map-date')).toContainText('Date');
  await expect(p.locator('#toast')).not.toBeVisible();
  await expect(p.locator('#model-file-feedback')).toHaveCount(0);
  assert.deepEqual(await oracle(v),before);
  await expect(p.locator('#model-preview-sample-table')).toBeVisible();
  await expect(p.locator('#model-preview-mapping-panel [data-i18n="models.sample.real_file"]')).toBeVisible();
  await shot(v,'reread-header19');
  await p.locator('#close-model-editor').click();
  await p.locator('#new-model').click();
  await expect(p.locator('#model-preview-reinspect')).not.toBeVisible();
  await expect(p.locator('#model-preview-file')).toBeVisible();
  assert.deepEqual(await oracle(v),before);
  await p.locator('#close-model-editor').click();
  await p.locator('[data-edit-model]').first().click();
  await p.locator('#model-name').fill('Edited without sample');
  await p.locator('#apply-model-editor').click();
  await expect(p.locator('#model-editor-dialog')).not.toBeVisible();
  const edited=await oracle(v);
  assert.equal(edited.revision,before.revision+1);
  assert.equal(edited.models[0].name,'Edited without sample');
  await assertClean(p,v.observed);
 }finally{await v.close();}
});
test('Settings refinements: confirmed batch removal announces success after native dialog closes',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  await importBatch(v);
  const before=await oracle(v);
  await p.locator('.batch-deletion-dialog [name=consent]').check();
  await p.locator('.batch-deletion-dialog .primary').click();
  await expect(p.locator('.batch-deletion-dialog')).toHaveCount(0);
  await expect(p.locator('body > #toast')).toBeVisible();
  await expect(p.locator('#toast-message')).toHaveText('Importazione eliminata.');
  await expect(p.locator('#toast')).toHaveAttribute('data-type','success');
  const after=await oracle(v);
  assert.equal(after.revision,before.revision+1);
  assert.equal(after.batches.length,before.batches.length-1);
  await shot(v,'batch-removed-toast');
  await assertClean(p,v.observed);
 }finally{await v.close();}
});
function preserved(before,after,section){
 assert.equal(after.revision,before.revision+1);
 for(const key of Object.keys(before))if(!['revision','meta',section].includes(key))assert.deepEqual(after[key],before[key],key+' preserved');
 assert.deepEqual(after.meta,before.meta.map(row=>({...row,data_revision:row.data_revision+1})));
 assert.deepEqual(after[section],[]);
}
for(const section of ['models','rules'])test('Settings bulk '+section+': authoritative consent, single native write, independent draft and exact preservation',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  await settings(v);await expect(p.locator('#delete-all-'+section)).toBeDisabled();
  let initial=await oracle(v);
  await seed(v,{import_models:[model('Zeta synthetic'),model('Alpha synthetic')],rules:[{pattern:'Synthetic rule',category_id:initial.categories[0].id},{pattern:'Synthetic second',category_id:initial.categories[1].id}]});
  await expect(p.locator('#sort-models')).toHaveCount(0);
  assert.deepEqual(await p.locator('#settings-models [data-edit-model] > span:first-of-type').allTextContents(),['Alpha synthetic','Zeta synthetic']);
  if(section==='models'){
   await p.locator('#add-rule').click();await p.locator('.rule-row').last().locator('.rule-contains').fill('Independent unsaved rule');
  }else{
   // A local model draft uses the existing draft container; never persist it.
   await p.evaluate(async()=>{const imports=await import('/imports.js');imports.settingsModels.push({...imports.settingsModels[0],id:'new_model_independent',name:'Independent unsaved model'});imports.renderSettingsModels();(await import('/settings.js')).updateSettingsStatus();});
  }
  const before=await oracle(v),dialog=p.locator('#delete-'+section+'-dialog'),writes=[];
  p.on('request',r=>{if(new URL(r.url()).pathname==='/api/settings/save')writes.push(r.postDataJSON());});
  for(const cancel of ['Escape','button','close']){
   await p.locator('#delete-all-'+section).click();
   await expect(dialog).toContainText('2');
   await expect(dialog.locator('[name=consent]')).not.toBeChecked();
   await expect(dialog.locator('.primary')).toBeDisabled();
   assert.deepEqual(await oracle(v),before);
   if(cancel==='Escape')await dialog.press('Escape');else await dialog.locator(cancel==='close'?'.dialog-header .icon-button':'.dialog-footer .secondary').click();
   await expect(dialog).toHaveCount(0);assert.equal(writes.length,0);
  }
  await p.locator('#delete-all-'+section).click();
  await dialog.locator('[name=consent]').check();
  await shot(v,'delete-'+section+'-consent');
  await dialog.locator('.primary').evaluate(button=>{button.click();button.click();});
  await expect(dialog).toHaveCount(0);
  // After explicit model removal, the authoritative count is one persistent essential success outcome.
  const done=p.locator('.essential-notice[data-type=success]');
  await expect(done).toHaveCount(1);
  await expect(done).toBeVisible();
  await expect(done.locator('.essential-message')).toHaveText(section==='models'?'2 modelli eliminati.':'2 regole eliminate.');
  await expect(done.locator('.essential-message')).toHaveAttribute('role','status');
  assert.deepEqual(writes,[{expected_revision:before.revision,[section==='models'?'import_models':'rules']:[]}]);preserved(before,await oracle(v),section);
  if(section==='models')await expect(p.locator('.rule-row').last().locator('.rule-contains')).toHaveValue('Independent unsaved rule');
  else await expect(p.locator('#settings-models')).toContainText('Independent unsaved model');
  await expect(p.locator('#delete-all-'+section)).toBeDisabled();await assertClean(p,v.observed);
 }finally{await v.close();}
});
test('Settings bulk: singular counts and same-section drafts disable deletion without writes',async()=>{
 const v=await visit(browser,{scenario:'plain',language:'en-GB',theme:'dark'}),p=v.page;
 try{
  const initial=await oracle(v);await seed(v,{import_models:[model('One model')],rules:[{pattern:'One rule',category_id:initial.categories[0].id}]});await settings(v);
  for(const section of ['models','rules']){
   await p.locator('#delete-all-'+section).click();
   const dialog=p.locator('#delete-'+section+'-dialog');
   await expect(dialog.locator('.definitive-onboarding-copy')).toHaveText(section==='models'?'Delete the saved import model?':'Delete the saved description rule?');
   await dialog.press('Escape');
  }
  await expect(p.locator('body')).toHaveJSProperty('inert',false);
  const before=await oracle(v);
  await p.locator('.rule-contains').fill('Changed locally');
  await expect(p.locator('.rule-contains')).toHaveValue('Changed locally');
  await expect(p.locator('#delete-all-rules')).toBeDisabled();
  await expect(p.locator('#delete-all-rules')).toHaveAttribute('aria-description',/Save or discard/);
  assert.deepEqual(await oracle(v),before);
  await p.locator('#add-rule').click();await expect(p.locator('#delete-all-rules')).toBeDisabled();assert.deepEqual(await oracle(v),before);
  await p.evaluate(async()=>{const imports=await import('/imports.js');imports.settingsModels[0].name='Changed locally';imports.renderSettingsModels();(await import('/settings.js')).updateSettingsStatus();});
  await expect(p.locator('#delete-all-models')).toBeDisabled();
  await expect(p.locator('#delete-all-models')).toHaveAttribute('aria-description',/Save or discard/);
  assert.deepEqual(await oracle(v),before);
  await assertClean(p,v.observed);
 }finally{await v.close();}
});
for(const section of ['models','rules'])test('Settings bulk '+section+': stale tab cannot extend consent to newly saved objects',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  const initial=await oracle(v),key=section==='models'?'import_models':'rules',first=section==='models'?model('First'):{pattern:'First',category_id:initial.categories[0].id};
  await seed(v,{[key]:[first]});await settings(v);await p.locator('#delete-all-'+section).click();const dialog=p.locator('#delete-'+section+'-dialog');await dialog.locator('[name=consent]').check();
  const opened=v.context.waitForEvent('page');
  await p.evaluate(()=>{window.open(location.href,'_blank');});
  const tab=await opened;
  await expect(tab.locator('#definitive-profile-trigger')).toBeVisible();
  const snapshot=await oracle(v);
  const authoritative=await api(tab,v.observed.credentials,'/api/state?year=2026');
  const saved=authoritative.body.state.settings[key];
  const second=section==='models'?model('Concurrent'):{pattern:'Concurrent',category_id:initial.categories[1].id};
  const response=await api(tab,v.observed.credentials,'/api/settings/save',{expected_revision:snapshot.revision,[key]:[...saved,second]});
  assert.equal(response.status,200);
  const concurrent=await oracle(v);
  v.observed.expectedHttpFailures.add('/api/settings/save:409');
  await dialog.locator('.primary').click();
  await expect(p.locator('#settings-'+section+'-error')).toBeVisible();
  await expect(p.locator('#reload-settings')).toBeVisible();
  assert.deepEqual(await oracle(v),concurrent);
  await expect(p.locator('#delete-all-'+section)).toBeDisabled();
  await expect(p.locator('#toast[data-type=success]')).not.toBeVisible();
  await assertClean(p,v.observed);
 }finally{await v.close();}
});
test('Settings refinements: rules classification disappears only after actual confirmed removal',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  const original=await oracle(v);await seed(v,{rules:[{pattern:'Supermarket',category_id:original.categories[0].id},{pattern:'market',category_id:original.categories[1].id}]});
  async function classify(){
   await p.locator('[data-view=import]').click();
   await p.locator('#import-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;-2.50;Supermarket synthetic;EUR\n')});
   await expect(p.locator('#custom-mapping-panel')).toBeVisible();
   await p.selectOption('#custom-date-format','ymd');
   await p.selectOption('#custom-decimal','dot');
   for(const [field,column]of Object.entries({date:'1',amount:'2',description:'3',currency:'4'}))await p.selectOption('#custom-map-'+field,column);
   const reply=p.waitForResponse('**/api/import/preview');await p.locator('#custom-preview').click();const body=await(await reply).json();return body.rows[0];
  }
  const first=await classify();
  assert.equal(first.suggested_category_id,original.categories[0].id);
  assert.ok(first.matched_rule_id);
  await p.locator('#cancel-preview').click();
  await settings(v);
  const before=await oracle(v);
  await p.locator('#delete-all-rules').click();
  await p.locator('#delete-rules-dialog [name=consent]').check();
  await p.locator('#delete-rules-dialog .primary').click();
  await expect(p.locator('#delete-rules-dialog')).toHaveCount(0);
  preserved(before,await oracle(v),'rules');
  const after=await classify();
  assert.equal(after.suggested_category_id,null);
  assert.equal(after.matched_rule_id,null);
  await assertClean(p,v.observed);
 }finally{await v.close();}
});
for(const section of ['models','rules'])test('Settings bulk '+section+': delayed preview cannot survive route loss or native session revocation',async()=>{
 for(const mode of ['route','revoked']){
  const v=await visit(browser,{scenario:'plain'}),p=v.page;let release;
  try{
   const initial=await oracle(v);
   await seed(v,{[section==='models'?'import_models':'rules']:section==='models'?[model('Synthetic')]:[{pattern:'Synthetic',category_id:initial.categories[0].id}]});
   await settings(v);
   const before=await oracle(v);
   let entered;const held=new Promise(ok=>entered=ok),released=new Promise(ok=>release=ok);
   await p.route('**/api/settings/preview',async route=>{const response=await route.fetch();assert.equal(response.status(),200);entered();await released;await route.fulfill({response});});
   await p.locator('#delete-all-'+section).click();
   await held;
   if(mode==='route')await p.evaluate(async()=>{const {setView}=await import('/ui.js');setView('dashboard');setView('settings');});
   else{
    assert.equal((await api(p,v.observed.credentials,'/api/session/close',{})).status,200);
    v.observed.expectHttpFailure('/api/state',409);
    assert.equal(await p.evaluate(async()=>{try{await(await import('/state.js')).refresh();}catch(error){return error.code;}}),'session.stale');
   }
   release();await p.unrouteAll({behavior:'wait'});await expect(p.locator('dialog[open]')).toHaveCount(0);await expect(p.locator('#toast[data-type=success]')).not.toBeVisible();
   // The SQL oracle runs through the real manager. Reopen the same synthetic
   // profile before using it; a revoked connection cannot execute queries.
   if(mode==='revoked'){await expect(p.locator('body')).toHaveClass(/definitive-locked/);await p.locator('.definitive-access button.primary').click();await expect(p.locator('body')).not.toHaveClass(/definitive-locked/);}
   assert.deepEqual(await oracle(v),before);assert.equal(v.observed.calls.filter(call=>call.path==='/api/settings/save').length,1,'Only fixture seed wrote');await assertClean(p,v.observed);
  }finally{release?.();await v.close();}
 }
});
for(const section of ['models','rules'])test('Settings bulk '+section+': lost reply and failed reread never turn into success or retry',async()=>{
 for(const mode of ['uncertain','refresh']){
  const v=await visit(browser,{scenario:'plain'}),p=v.page;
  try{
   const initial=await oracle(v);
   await seed(v,{[section==='models'?'import_models':'rules']:section==='models'?[model('Synthetic')]:[{pattern:'Synthetic',category_id:initial.categories[0].id}]});
   await settings(v);
   const before=await oracle(v);
   let sent=0,committed=false;
   if(mode==='refresh')await p.route('**/api/state?*',route=>committed?route.abort('failed'):route.continue());
   await p.route('**/api/settings/save',async route=>{sent++;const response=await route.fetch();assert.equal(response.status(),200);committed=true;if(mode==='uncertain')await route.abort('failed');else await route.fulfill({response});});
   await p.locator('#delete-all-'+section).click();
   const dialog=p.locator('#delete-'+section+'-dialog');
   await dialog.locator('[name=consent]').check();
   await dialog.locator('.primary').evaluate(button=>{button.click();button.click();});
   await expect(p.locator('#settings-'+section+'-error')).toBeVisible();
   await expect(p.locator('#toast[data-type=success]')).not.toBeVisible();
   assert.equal(sent,1);
   preserved(before,await oracle(v),section);
   await expect(p.locator('#delete-all-'+section)).toBeDisabled();
   assert.deepEqual(v.observed.errors,[]);
   if(mode==='refresh')await expect(p.locator('#settings-'+section+'-error')).toContainText('salvat');
  }finally{await v.close();}
 }
});
test('Settings refinements: subsection assets, useful rule grid, JSON table and three-line footer across languages and themes',async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language}),p=v.page;
  try{
   const initial=await oracle(v),long={...model('Unicode \u00e8 \u{1f4b6}'),sheet_names:[' Exact \u00e8 \u{1f4b6} '+'long '.repeat(24)],description_headers:['First\nsecond <script>literal</script>'],delimiter:'auto'};
   await seed(v,{import_models:[long,model('Second')],rules:[{pattern:'Synthetic grid',category_id:initial.categories[0].id}]});
   await settings(v);
   await expect(p.locator('#settings-rules-panel')).toBeVisible();
   assert.notEqual(await p.locator('#settings-rules-panel').evaluate(el=>el.parentElement.id),'settings-categories-panel');
   await expect(p.locator('[data-i18n="ui.for_example_if_the_description_contains_114378"]')).toHaveCount(0);
   await expect(p.locator('.rule-contains')).toHaveAttribute('placeholder',language==='it-IT'?'Es. Supermercato':'E.g. Supermarket');
   for(const [id,asset]of [['settings-language-heading','translate-2'],['settings-theme-heading','palette-line'],['models-exchange-heading','exchange-line']]){
    await expect(p.locator('#'+id+' svg')).toHaveAttribute('aria-hidden','true');
    await expect(p.locator('#'+id+' use')).toHaveAttribute('href','/assets/'+asset+'.svg');
    const response=await p.request.get(new URL('/assets/'+asset+'.svg',p.url()).href);
    assert.equal(response.status(),200);
    assert.equal(response.headers()['content-type'],'image/svg+xml');
   }
   const grid=await p.locator('.rule-fields').evaluate(el=>getComputedStyle(el).gridTemplateColumns.split(' ').map(Number.parseFloat));assert.equal(grid.length,2);assert.ok(grid[0]>grid[1]);
   if(language==='en-GB')await p.evaluate(async()=>(await import('/theme.js')).Theme.set('dark'));
   for(const section of ['models','rules']){
    await p.locator('#delete-all-'+section).click();
    const dialog=p.locator('#delete-'+section+'-dialog');
    await expect(dialog.locator('[name=consent]')).not.toBeChecked();
    await expect(dialog.locator('.primary')).toBeDisabled();
    for(const width of [390,320]){await p.setViewportSize({width,height:844});await overflow(p);}
    await p.setViewportSize({width:640,height:1000});
    await p.evaluate(()=>document.documentElement.style.zoom='2');
    await overflow(p);
    await p.evaluate(()=>document.documentElement.style.zoom='');
    await p.setViewportSize({width:390,height:844});
    await shot(v,'delete-'+section+'-'+language);
    await dialog.press('Escape');
   }
   await p.setViewportSize({width:1440,height:1000});
   await p.locator('#export-models').click();
   await expect(p.locator('#model-exchange-dialog')).toBeVisible();
   for(const summary of await p.locator('#model-exchange-items details summary').all())await summary.click();
   await expect(p.locator('.exchange-config').first()).toHaveCSS('border-top-width','1px');
   await expect(p.locator('.exchange-config-table').first()).toContainText(language==='it-IT'?'Automatico / Non specificato':'Automatic / unspecified');
   let downloads=0;p.on('download',()=>downloads++);await expect(p.locator('#apply-model-exchange')).toBeDisabled();assert.equal(downloads,0);
   for(const theme of ['light','dark','system']){
    await p.evaluate(async theme=>(await import('/theme.js')).Theme.set(theme),theme);
    if(theme==='system'){await p.emulateMedia({colorScheme:'dark'});await expect(p.locator('html')).toHaveAttribute('data-theme','dark');await p.emulateMedia({colorScheme:'light'});await expect(p.locator('html')).toHaveAttribute('data-theme','light');}
    for(const width of [1440,390,320]){await p.setViewportSize({width,height:1000});await overflow(p);}
    await p.setViewportSize({width:640,height:1000});await p.evaluate(()=>document.documentElement.style.zoom='2');await overflow(p);await p.evaluate(()=>document.documentElement.style.zoom='');
   }
   await p.setViewportSize({width:390,height:844});
   await shot(v,'json-'+language);
   await p.locator('#model-export-reviewed').check();
   const downloaded=p.waitForEvent('download');
   await p.locator('#apply-model-exchange').click();
   const file=await downloaded;
   const stream=await file.createReadStream(),chunks=[];
   for await(const chunk of stream)chunks.push(chunk);
   const exported=JSON.parse(Buffer.concat(chunks).toString('utf8'));
   assert.equal(exported.format_version,1);
   const actual=exported.templates.find(item=>item.name===long.name);
   assert.deepEqual(actual.sheet_names,long.sheet_names);
   assert.deepEqual(actual.description_headers,long.description_headers);
   assert.equal(actual.delimiter,'auto');
   assert.equal(JSON.stringify(exported).includes('Synthetic Income'),false);
   assert.equal(downloads,1);
   if(language==='en-GB')await p.evaluate(async()=>(await import('/theme.js')).Theme.set('dark'));
   const footer=p.locator('.sidebar-bottom');
   await footer.scrollIntoViewIfNeeded();
   const version=await p.evaluate(async()=>(await import('/api.js')).boot.app_version);
   assert.equal(typeof version,'string');
   assert.ok(version.length);
   await expect(footer.locator(':scope > strong')).toHaveText('Pecunia · '+version);
   await expect(footer.locator('p')).toHaveCount(2);
   await expect(footer).toContainText('© 2026 Flactarus');
   await expect(footer).not.toContainText('Remix Icon');
   await expect(footer).not.toContainText('Computationes');
   await expect(footer.locator('a')).toHaveAttribute('rel','noopener noreferrer');
   await expect(footer.locator('a')).toHaveAttribute('href','https://github.com/stelligera/pecunia');
   await expect(footer.locator('a strong')).toHaveText(language==='it-IT'?'GNU GPL v3 o successiva':'GNU GPL v3 or later');
   // The model exchange dialog closed above keeps the page inert until its native exit ends;
   // focus() on an inert link is ignored, so wait for that state rather than for a time.
   await expect(p.locator('dialog[data-modal-exiting]')).toHaveCount(0);await expect(p.locator('body')).not.toHaveAttribute('inert','');
   await p.keyboard.press('Tab');
   await footer.locator('a').focus();
   await expect(footer.locator('a')).toBeFocused();
   assert.equal(await footer.locator('a').evaluate(link=>link.matches(':focus-visible')),true);
   await expect(footer.locator('a')).toHaveCSS('text-decoration-line','underline');
   await shot(v,'footer-'+language);
   await p.emulateMedia({forcedColors:'active'});
   await overflow(p);
   await p.emulateMedia({forcedColors:'none'});
   await p.setViewportSize({width:1440,height:1000});
   assert.equal(await footer.locator('p').last().evaluate(line=>line.getBoundingClientRect().height<=parseFloat(getComputedStyle(line).lineHeight)+1),true,'Desktop footer introduction fits one logical line');
   assert.ok(await footer.evaluate(node=>{const children=[...node.children],s=getComputedStyle(node),sidebar=node.closest('.sidebar'),r=node.getBoundingClientRect(),box=sidebar.getBoundingClientRect();return children.length===4&&children.every(child=>Math.abs(child.getBoundingClientRect().height-parseFloat(s.lineHeight))<1)&&Math.abs((r.left-box.left)-(box.right-r.right))<=1;}),'Four footer lines share a rhythm and symmetric desktop inset');
   await p.locator('#settings-rules-panel').scrollIntoViewIfNeeded();
   await shot(v,'settings-panels-'+language);
   await assertClean(p,v.observed);
  }finally{await v.close();}
 }
});

// updateSettingsStatus() pulls the open opening-balance editor into the local draft.
// The native close below bypasses the cancel handler
// on purpose, so that only that earlier capture can carry the typed values into hasPendingSettings().
test('Settings opening draft: status update captures the open editor; cancel, save and profile clear keep drafts separate',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  await settings(v);const before=await oracle(v),product=before.products.find(row=>row.type==='checking');
  assert.equal(product.opening_balance_minor,10000);
  const pending=()=>p.evaluate(async()=>(await import('/settings.js')).hasPendingSettings());
  const openEditor=async()=>{await p.locator('[data-open-opening="'+product.id+'"]').click();await expect(p.locator('#opening-dialog')).toBeVisible();};
  const typeAndUpdate=async amount=>{await p.locator('#opening-balance-amount').fill(amount);await p.evaluate(async()=>(await import('/settings.js')).updateSettingsStatus());};
  assert.equal(await pending(),false);
  // 1. Capture through updateSettingsStatus() alone.
  await openEditor();assert.equal(await pending(),false,'Opening the editor alone is not a change');
  await typeAndUpdate('123,45');
  await p.evaluate(()=>document.getElementById('opening-dialog').close());
  assert.equal(await pending(),true,'Typed values reached the draft before the dialog closed');
  // 2. Cancel restores the native opening and leaves nothing pending.
  await p.evaluate(()=>document.getElementById('opening-dialog').showModal());await expect(p.locator('#opening-balance-amount')).toHaveValue('123,45');
  await p.locator('#opening-dialog').press('Escape');await expect(p.locator('#opening-dialog')).not.toBeVisible();
  assert.equal(await pending(),false);assert.deepEqual(await oracle(v),before);
  await openEditor();await expect(p.locator('#opening-balance-amount')).toHaveValue('100,00');
  // 3. Clearing the settings view, as a profile change does, drops the captured draft.
  await typeAndUpdate('55,00');assert.equal(await pending(),true);
  await p.evaluate(async()=>{const s=await import('/settings.js');s.clearSettings();document.getElementById('opening-dialog').close();});
  assert.equal(await pending(),false,'No draft survives the profile boundary');
  await p.evaluate(async()=>(await import('/settings.js')).renderSettings(true));assert.equal(await pending(),false);
  await openEditor();await expect(p.locator('#opening-balance-amount')).toHaveValue('100,00');
  // 4. Save writes exactly the typed value once, after explicit consent.
  await p.locator('#opening-balance-amount').fill('123,45');await p.locator('#opening-form [type=submit]').click();
  const confirm=p.locator('dialog[open]').last();await confirm.locator('[name=consent]').check();await confirm.locator('button.primary').click();
  await expect(p.locator('#opening-dialog')).not.toHaveAttribute('open','');
  const after=await oracle(v);assert.equal(after.products.find(row=>row.id===product.id).opening_balance_minor,12345);assert.equal(after.revision,before.revision+1);
  assert.equal(await pending(),false);await assertClean(p,v.observed);
 }finally{await v.close();}
});
