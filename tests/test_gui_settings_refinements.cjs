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
// A second tab opened from the page is refused (single operational interface); the concurrent save is therefore
// sent with this page's own credentials while its consent is checked.
for(const section of ['models','rules'])test('Settings bulk '+section+': a concurrent save cannot extend consent to newly saved objects',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  const initial=await oracle(v),key=section==='models'?'import_models':'rules',first=section==='models'?model('First'):{pattern:'First',category_id:initial.categories[0].id};
  await seed(v,{[key]:[first]});await settings(v);await p.locator('#delete-all-'+section).click();const dialog=p.locator('#delete-'+section+'-dialog');await dialog.locator('[name=consent]').check();
  const opened=v.context.waitForEvent('page');
  await p.evaluate(()=>{window.open(location.href,'_blank');});
  const tab=await opened;
  await expect(tab.locator('.definitive-single-interface h1')).toBeVisible();
  await expect(tab.locator('#definitive-profile-trigger')).toBeHidden();
  const snapshot=await oracle(v);
  const authoritative=await api(p,v.observed.credentials,'/api/state?year=2026');
  const saved=authoritative.body.state.settings[key];
  const second=section==='models'?model('Concurrent'):{pattern:'Concurrent',category_id:initial.categories[1].id};
  const response=await api(p,v.observed.credentials,'/api/settings/save',{expected_revision:snapshot.revision,[key]:[...saved,second]});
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

const openingCalculationPath='/api/settings/opening-balance/calculate';
async function openCalculatorProduct(v,type='checking'){
 await settings(v);
 const product=(await oracle(v)).products.find(row=>row.type===type);
 await v.page.locator('[data-open-opening="'+product.id+'"]').click();
 return product;
}
for(const language of ['it-IT','en-GB'])for(const theme of ['light','dark']){
 test('Opening calculator presentation '+language+' '+theme,async()=>{
  const v=await visit(browser,{scenario:'plain',language,theme,width:1080,height:1100});
  const p=v.page;
  try{
   const product=await openCalculatorProduct(v),before=await oracle(v);
   const manual=p.locator('#opening-dialog'),dialog=p.locator('#opening-calculator-dialog');
   const submit=dialog.locator('#opening-confirm-calculation'),consent=dialog.locator('[name=consent]');
   const math=dialog.locator('#opening-calculation-details > summary'),effects=dialog.locator('#opening-calculation-effects > summary');
   const shot=(name)=>dialog.screenshot({path:join(shots,name+'-'+language+'-'+theme+'.png'),animations:'disabled'});
   const shots=dirname(v.runtime.directory);
   await manual.screenshot({path:join(shots,'manual-'+language+'-'+theme+'.png'),animations:'disabled'});
   await p.locator('#opening-balance-date').fill('2026-11-01');
   await p.locator('#opening-calculate').press('Enter');
   await expect(p.locator('#opening-reference-date')).toBeFocused();
   await expect(p.locator('#opening-reference-date')).toHaveValue('2026-11-28');
   await expect(submit).toBeDisabled();
   await expect(manual).not.toHaveAttribute('open','');
   await expect(dialog.locator('#opening-calculation-start')).toHaveValue('2026-11-01');
   await expect(p.locator('#opening-result')).toBeHidden();
   await expect(p.locator('#opening-reference-balance')).toHaveValue(language==='it-IT'?'0,00':'0.00');
   await shot('calculator-before');
   await p.locator('#opening-reference-balance').fill(language==='it-IT'?'7100,01':'7100.01');
   const request=p.waitForRequest(r=>new URL(r.url()).pathname===openingCalculationPath);
   await p.locator('#opening-calculate-result').click();
   assert.deepEqual((await request).postDataJSON(),{expected_revision:before.revision,product_id:product.id,
     start_date:'2026-11-01',reference_date:'2026-11-28',reference_balance_minor:710001});
   await expect(p.locator('#opening-result')).toBeVisible();
   await expect(p.locator('[data-calculated=opening_balance_minor]')).toContainText(language==='it-IT'?'5.700,00':'5,700.00');
   await expect(p.locator('#opening-calculation-status')).toHaveAttribute('role','status');
   await expect(math.locator('svg')).toHaveAttribute('aria-hidden','true');
   await expect(math.locator('use')).toHaveAttribute('href','/assets/arrow-right-s-line.svg');
   assert.equal(await math.evaluate(el=>getComputedStyle(el).listStyleType),'none');
   assert.equal(await math.evaluate(el=>getComputedStyle(el.querySelector('svg')).fill===getComputedStyle(el).color),true);
   const rotation=summary=>summary.locator('svg').evaluate(el=>getComputedStyle(el).transform);
   const closedRotation=await rotation(math);
   await expect(consent).toBeDisabled();
   await expect(dialog.locator('#opening-calculation-details table')).toBeHidden();
   await expect(dialog.locator('#opening-calculation-effects table')).toBeHidden();
   await shot('calculator-closed');
   await dialog.locator('#opening-calculate-result').focus();
   await p.keyboard.press('Tab');await expect(math).toBeFocused();
   await p.keyboard.press('Shift+Tab');await expect(dialog.locator('#opening-calculate-result')).toBeFocused();
   await math.press('Space');
   await expect(dialog.locator('#opening-calculation-details table')).toBeVisible();
   assert.notEqual(await rotation(math),closedRotation);
   await expect(consent).toBeDisabled();
   await effects.press('Enter');
   await expect(dialog.locator('#opening-calculation-effects table')).toBeVisible();
   assert.notEqual(await rotation(effects),closedRotation);
   await expect(consent).toBeEnabled();
   await expect(consent).not.toBeChecked();
   await shot('calculator-open');
   await math.press('Space');
   await expect(dialog.locator('#opening-calculation-effects table')).toBeVisible();
   assert.deepEqual(await oracle(v),before);
   if(language==='en-GB'&&theme==='dark'){
    await p.emulateMedia({forcedColors:'active',reducedMotion:'reduce'});
    await p.setViewportSize({width:320,height:420});
    await overflow(p);
    await consent.check();
    await expect(submit).toBeEnabled();
    await submit.focus();
    await expect(submit).toBeFocused();
    await p.screenshot({path:join(shots,'calculator-en-GB-dark-320x420.png'),animations:'disabled'});
   }
   await dialog.locator('.dialog-footer .secondary').click();
   await expect(p.locator('#opening-calculate')).toBeFocused();
   await expect(p.locator('.opening-amount')).toHaveValue(language==='it-IT'?'100,00':'100.00');
   await manual.press('Escape');
   await expect(p.locator('[data-open-opening="'+product.id+'"]')).toBeFocused();
   assert.deepEqual(await oracle(v),before);
   await assertClean(p,v.observed);
  }finally{await v.close();}
 });
}
test('Opening calculator saves once only after the existing explicit confirmation',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  const product=await openCalculatorProduct(v),before=await oracle(v),writes=[];
  p.on('request',r=>{if(new URL(r.url()).pathname==='/api/settings/save')writes.push(r.postDataJSON());});
  await p.locator('#opening-balance-date').fill('2026-11-01');
  await p.locator('#opening-calculate').click();
  const reference=p.locator('#opening-reference-date'),balance=p.locator('#opening-reference-balance');
  await p.locator('#opening-calculation-start').fill('2026-11-02');
  await reference.fill('2026-10-31');await balance.fill('5100,00');
  await balance.press('Enter');
  assert.equal(writes.length,0);
  await p.locator('#opening-calculate-result').click();
  await expect(reference).toHaveAttribute('aria-invalid','true');
  await expect(reference).toBeFocused();
  await reference.fill('2026-11-28');
  await p.locator('#opening-calculate-result').click();
  await expect(p.locator('[data-calculated=opening_balance_minor]')).toContainText('5.700,00');
  assert.deepEqual(await oracle(v),before);
  const dialog=p.locator('#opening-calculator-dialog');
  const confirm=dialog.locator('#opening-confirm-calculation');
  await expect(confirm).toBeDisabled();
  assert.equal(writes.length,0);
  const consent=dialog.locator('[name=consent]');
  await expect(consent).toBeDisabled();
  await dialog.locator('#opening-calculation-details > summary').click();
  await expect(consent).toBeDisabled();
  await dialog.locator('#opening-calculation-effects > summary').click();
  const effects=dialog.locator('#opening-calculation-effects');
  await expect(effects.locator('p')).toContainText('100,00');
  await expect(effects.locator('tr').filter({hasText:'Movimenti esclusi'}).locator('td')).toHaveText('1');
  await expect(effects.locator('tr').filter({hasText:'Variazione del saldo'}).locator('td')).toContainText('3.599,99');
  await consent.check();
  await confirm.evaluate(button=>{button.click();button.click();});
  await expect(p.locator('#opening-calculator-dialog')).not.toBeVisible();
  await expect(p.locator('#opening-dialog')).not.toHaveAttribute('open','');
  assert.equal(writes.length,1);
  assert.equal(writes[0].expected_revision,before.revision);
  const after=await oracle(v);
  assert.equal(after.revision,before.revision+1);
  const stored=after.products.find(row=>row.id===product.id);
  assert.equal(stored.opening_date,'2026-11-02');
  assert.equal(stored.opening_balance_minor,570000);
  assert.deepEqual(after.transactions,before.transactions);
  await assertClean(p,v.observed);
  await v.close();
  const reopened=await visit(browser,{scenario:null,directory:v.runtime.directory});
  try{
   const fresh=await oracle(reopened);
   assert.deepEqual(fresh.products,after.products);
   assert.deepEqual(fresh.transactions,before.transactions);
   await openCalculatorProduct(reopened);
   await expect(reopened.page.locator('#opening-balance-date')).toHaveValue('2026-11-02');
   await expect(reopened.page.locator('#opening-balance-amount')).toHaveValue('5700,00');
  }finally{await reopened.close();}
 }finally{await v.close();}
});
test('Opening calculator discards a late response across input and dialog changes',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  await openCalculatorProduct(v);
  const before=await oracle(v),calc=p.locator('#opening-calculate-result'),result=p.locator('#opening-result');
  let release,arrival,finished;
  const held=new Promise(resolve=>{release=resolve;});
  const first=new Promise(resolve=>{arrival=resolve;});
  const released=new Promise(resolve=>{finished=resolve;});
  let seen=0;
  await p.route('**'+openingCalculationPath,async route=>{
   if(++seen!==1){await route.continue();return;}
   const response=await route.fetch();
   arrival();
   try{await held;await route.fulfill({response});}finally{finished();}
  });
  const enter=async value=>{
   await p.locator('#opening-calculate').click();
   await p.locator('#opening-reference-balance').fill(value);
   await calc.click();
  };
  try{
   await enter('7100,01');await first;
   await p.locator('#opening-calculator-dialog').press('Escape');
   await expect(p.locator('#opening-calculate')).toBeFocused();
   await expect(result).toBeHidden();
   await p.locator('.opening-enabled').uncheck();
   await expect(p.locator('#opening-calculate')).toBeDisabled();
   await p.locator('.opening-enabled').check();
   await expect(p.locator('#opening-form [type=submit]')).toBeEnabled();
   await enter('8100,01');
   await expect(result).toBeVisible();
   await expect(p.locator('[data-calculated=opening_balance_minor]')).toContainText('6.700,00');
   release();await released;
   await expect(p.locator('[data-calculated=opening_balance_minor]')).toContainText('6.700,00');
   await p.locator('#opening-reference-date').fill('2026-11-29');
   await expect(result).toBeHidden();
   assert.deepEqual(await oracle(v),before);
  }finally{release();await p.unrouteAll({behavior:'wait'});}
  await assertClean(p,v.observed);
 }finally{await v.close();}
});

test('Opening calculator cannot overwrite a change committed before confirmation',async()=>{
 const v=await visit(browser,{scenario:'plain',instant:'2026-11-29T01:00:00Z',timezone:'America/Los_Angeles'}),p=v.page;
 try{
  const product=await openCalculatorProduct(v),before=await oracle(v);
  await p.locator('#opening-calculate').click();
  await expect(p.locator('#opening-reference-date')).toHaveValue('2026-11-28');
  await p.locator('#opening-reference-balance').fill('7100,01');
  await p.locator('#opening-calculate-result').click();
  await expect(p.locator('[data-calculated=opening_balance_minor]')).toContainText('5.700,00');
  const moved=await api(p,v.observed.credentials,'/api/transactions/save',{expected_revision:before.revision,
    product_id:product.id,kind:'income',amount_minor:1,date:'2026-11-28',description:'Concurrent synthetic movement'});
  assert.equal(moved.status,200);
  const updated=await oracle(v),writes=[];
  p.on('request',r=>{if(new URL(r.url()).pathname==='/api/settings/save')writes.push(r);});
  v.observed.expectHttpFailure('/api/settings/preview',409);
  await p.locator('#opening-calculation-effects > summary').click();
  await p.locator('#opening-calculator-dialog [name=consent]').check();
  await p.locator('#opening-confirm-calculation').click();
  await expect(p.locator('#opening-calculation-error')).toBeVisible();
  await expect(p.locator('#opening-confirm-calculation')).toBeDisabled();
  assert.equal(writes.length,0);
  assert.deepEqual(await oracle(v),updated);
  await assertClean(p,v.observed);
 }finally{await v.close();}
});

test('Opening calculator invalidates reviewed effects on every input and restores the manual draft',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  await openCalculatorProduct(v);
  const before=await oracle(v),dialog=p.locator('#opening-calculator-dialog'),consent=dialog.locator('[name=consent]');
  const fields=['#opening-calculation-start','#opening-reference-date','#opening-reference-balance'];
  const original=['2026-01-01','2026-11-28','7100,01'];
  const changed=['2026-11-02','2026-11-29','7100,02'];
  const manual=p.locator('#opening-dialog');
  await manual.locator('.opening-amount').fill('123,45');
  await p.locator('#opening-calculate').click();
  for(let index=0;index<fields.length;index++){
   await dialog.locator('#opening-reference-balance').fill(original[2]);
   await dialog.locator('#opening-calculate-result').click();
   await expect(consent).toBeVisible();
   await expect(consent).not.toBeChecked();
   await expect(consent).toBeDisabled();
   await dialog.locator('#opening-calculation-effects > summary').click();
   await consent.check();
   await expect(dialog.locator('#opening-confirm-calculation')).toBeEnabled();
   await dialog.locator(fields[index]).fill(changed[index]);
   await expect(dialog.locator('#opening-result')).toBeHidden();
   await expect(consent).not.toBeChecked();
   await expect(dialog.locator('#opening-confirm-calculation')).toBeDisabled();
   await dialog.locator(fields[index]).fill(original[index]);
  }
  for(const dismiss of ['close','Escape','cancel']){
   if(dismiss==='Escape')await dialog.press('Escape');
   else await dialog.locator(dismiss==='close'?'.dialog-header button':'.dialog-footer .secondary').click();
   await expect(manual).toBeVisible();
   await expect(manual.locator('#opening-calculate')).toBeFocused();
   await expect(manual.locator('.opening-date')).toHaveValue(original[0]);
   await expect(manual.locator('.opening-amount')).toHaveValue('123,45');
   if(dismiss!=='cancel')await manual.locator('#opening-calculate').click();
  }
  assert.deepEqual(await oracle(v),before);
  await assertClean(p,v.observed);
 }finally{await v.close();}
});

test('Opening calculator refuses invalid calculation and preview, and never retries an uncertain save',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  const product=await openCalculatorProduct(v),before=await oracle(v),writes=[];
  const dialog=p.locator('#opening-calculator-dialog'),calculation=dialog.locator('#opening-calculate-result');
  const balance=dialog.locator('#opening-reference-balance'),consent=dialog.locator('[name=consent]');
  await p.locator('#opening-calculate').click();
  await balance.fill('90071992547409,91');
  v.observed.expectHttpFailure(openingCalculationPath,400);
  await calculation.click();
  await expect(balance).toHaveAttribute('aria-invalid','true');
  await expect(balance).toBeFocused();
  await expect(dialog.locator('#opening-result')).toBeHidden();

  const preview='**/api/settings/preview';
  v.observed.expectHttpFailure('/api/settings/preview',400);
  await p.route(preview,route=>route.fulfill({status:400,json:{error:{code:'data.invalid'}}}));
  await balance.fill('7100,01');await calculation.click();
  await expect(dialog.locator('#opening-calculation-error')).toBeVisible();
  await expect(consent).toBeHidden();
  assert.deepEqual(await oracle(v),before);
  await p.unroute(preview);

  p.on('request',r=>{if(new URL(r.url()).pathname==='/api/settings/save')writes.push(r);});
  await p.route('**/api/settings/save',async route=>{
   const accepted=await route.fetch();
   assert.equal(accepted.status(),200);
   await route.fulfill({status:200,contentType:'application/json',body:'{'});
  });
  await calculation.click();
  await dialog.locator('#opening-calculation-effects > summary').click();
  await consent.check();
  const response=p.waitForResponse(r=>new URL(r.url()).pathname==='/api/settings/save');
  await dialog.locator('#opening-confirm-calculation').click();
  await response;
  await expect(dialog.locator('#opening-calculation-error')).toContainText('potrebbe essere stata completata');
  await expect(dialog.locator('#opening-confirm-calculation')).toBeDisabled();
  assert.equal(writes.length,1);
  const after=await oracle(v);
  assert.equal(after.revision,before.revision+1);
  assert.equal(after.products.find(item=>item.id===product.id).opening_balance_minor,570000);
  assert.deepEqual(after.transactions,before.transactions);
  await assertClean(p,v.observed);
 }finally{await p.unrouteAll({behavior:'wait'});await v.close();}
});

test('Opening calculator loses its pending preview and draft when the native session is revoked',async()=>{
 const v=await visit(browser,{scenario:'plain'}),p=v.page;
 try{
  await openCalculatorProduct(v);
  const writes=[];
  p.on('request',r=>{if(new URL(r.url()).pathname==='/api/settings/save')writes.push(r);});
  const routePattern='**/api/settings/preview';
  let entered,release,delivered;
  const waiting=new Promise(resolve=>{entered=resolve;});
  const held=new Promise(resolve=>{release=resolve;});
  const finished=new Promise(resolve=>{delivered=resolve;});
  await p.route(routePattern,async route=>{
   const response=await route.fetch();
   entered();
   try{await held;await route.fulfill({response});}finally{delivered();}
  });
  try{
   await p.locator('#opening-calculate').click();
   await p.locator('#opening-reference-balance').fill('7100,01');
   await p.locator('#opening-calculate-result').click();
   await waiting;
   assert.equal((await api(p,v.observed.credentials,'/api/session/close',{})).status,200);
   v.observed.expectHttpFailure('/api/state',409);
   await p.evaluate(async()=>{try{await (await import('/state.js')).refresh();}catch(problem){if(!problem.code)throw problem;}});
   await expect(p.locator('body')).toHaveClass(/definitive-locked/);
   release();await finished;
   await expect(p.locator('dialog[open]')).toHaveCount(0);
   assert.equal(writes.length,0);
   await assertClean(p,v.observed);
  }finally{release();await p.unrouteAll({behavior:'wait'});}
 }finally{await v.close();}
});

test('Category search filters the full catalogue immediately and leaves settings untouched',async()=>{
 const v=await visit(browser,{scenario:'plain',language:'it-IT',theme:'light',width:1440}),{page,observed}=v;
 try{
  const longName='Z'.repeat(80);
  const names=['Caffè [1]','CAFFE [2]','Casa <test>','Accessori per caffè',longName,
   ...Array.from({length:195},(_,index)=>'Filler '+String(index).padStart(3,'0'))];
  await seed(v,{categories:names.map(name=>({name}))});
  await settings(v);
  const search=page.getByRole('searchbox',{name:'Cerca categoria'});
  const clear=page.getByRole('button',{name:'Azzera ricerca categorie'});
  const list=page.locator('#settings-categories');
  const status=page.locator('#category-search-status');
  const before=await oracle(v);
  const route=page.url();
  const calls=observed.calls.length;
  // The localisation helper includes a visually hidden copy for the accessible name.
  const badgeNames=locator=>locator.evaluateAll(nodes=>nodes.map(node=>{
   const label=node.cloneNode(true);
   label.querySelectorAll('.sr-only').forEach(copy=>copy.remove());
   return label.textContent;
  }));
  const fullOrder=await badgeNames(list.locator('.badge-name'));
  assert.equal(fullOrder.length,200);
  assert.deepEqual(new Set(fullOrder),new Set(names));
  assert.equal(fullOrder[0],'Accessori per caffè');
  assert.equal(fullOrder.at(-1),longName);
  await expect(search).toHaveAttribute('type','search');
  await expect(page.locator('#category-search-icon')).toBeVisible();
  await expect(clear).toBeHidden();
  await expect(status).toHaveAttribute('role','status');

  const visibleNames=list.locator('.settings-badge:not([hidden]) .badge-name');
  for(const query of ['  caFfE  ','CAFFÈ','caffe\u0300']){
   await search.fill(query);
   await expect.poll(()=>badgeNames(visibleNames)).toEqual(fullOrder.filter(name=>['Caffè [1]','CAFFE [2]','Accessori per caffè'].includes(name)));
  }
  await expect(status).toHaveText('3 categorie trovate');
  await expect(status).toHaveClass(/sr-only/);
  await expect(page.locator('#category-search-icon')).toBeHidden();
  await search.fill('[2]');
  await expect.poll(()=>badgeNames(visibleNames)).toEqual(['CAFFE [2]']);
  await expect(list.getByRole('button',{name:'Caffè [1]',exact:true})).toHaveCount(0);
  await expect(list.getByRole('button',{name:'CAFFE [2]',exact:true})).toHaveCount(1);
  await page.keyboard.press('Tab');
  await expect(clear).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(page.locator('[data-add-badge=categories]')).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(page.locator('#delete-all-categories')).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(visibleNames).toBeFocused();
  await search.fill('<test>');
  await expect.poll(()=>badgeNames(visibleNames)).toEqual(['Casa <test>']);
  await search.fill('.*');
  await expect(visibleNames).toHaveCount(0);
  await expect(status).toHaveText('Nessuna categoria trovata');
  await expect(search).toBeFocused();
  await expect(page.locator('#delete-all-categories')).toBeEnabled();
  await expect(page.locator('#delete-all-categories')).toHaveAccessibleDescription(/tutte le categorie.*nascoste/i);
  await page.keyboard.press('Tab');
  await page.keyboard.press('Enter');
  await expect(search).toBeFocused();
  await expect(search).toHaveValue('');
  await expect(page.locator('#category-search-icon')).toBeVisible();
  await expect(clear).toBeHidden();
  await expect.poll(()=>badgeNames(visibleNames)).toEqual(fullOrder);
  await expect(status).toHaveText('200 categorie trovate');
  await expect(page.locator('#delete-all-categories')).toHaveAccessibleDescription('');
  await search.fill('   ');
  await expect.poll(()=>badgeNames(visibleNames)).toEqual(fullOrder);
  await search.fill('');
  await expect.poll(()=>badgeNames(visibleNames)).toEqual(fullOrder);

  assert.deepEqual(await oracle(v),before);
  assert.deepEqual(observed.calls.slice(calls).filter(call=>call.path!=='/api/session/activity'&&call.path!=='/api/presence'),[]);
  assert.equal(page.url(),route);
  assert.equal(await page.evaluate(async()=>(await import('/settings.js')).hasPendingSettings()),false);

  await search.fill('caffè');
  const panel=page.locator('article').filter({has:list});
  await panel.screenshot({path:join(dirname(v.runtime.directory),'category-search-it-light-desktop.png')});
  await page.locator('[data-view=dashboard]').click();
  await expect(page.locator('#view-dashboard')).toBeVisible();
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  await settings(v);
  await expect(search).toHaveValue('caffè');
  await expect(visibleNames).toHaveCount(3);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Category search reflows with long names and accessible controls in both languages and themes',async()=>{
 for(const [language,theme,label,clearLabel,none,empty] of [
  ['it-IT','light','Cerca categoria','Azzera ricerca categorie','Nessuna categoria trovata','Non ci sono ancora categorie.'],
  ['en-GB','dark','Search categories','Clear category search','No categories found','There are no categories yet.']
 ]){
  const v=await visit(browser,{scenario:'plain',language,theme,width:320}),{page,observed}=v;
  try{
   const longName='É'.repeat(80);
   await seed(v,{categories:[{name:longName}]});
   await settings(v);
   const search=page.getByRole('searchbox',{name:label});
   const clear=page.getByRole('button',{name:clearLabel});
   const status=page.locator('#category-search-status');
   const scope=page.locator('#category-search-delete-scope');
   const badge=page.locator('#settings-categories .badge-name');
   const panel=page.locator('article').filter({has:badge});
   await expect(page.locator('html')).toHaveAttribute('lang',language);
   await expect(page.locator('html')).toHaveAttribute('data-theme',theme);
   await expect(search).toHaveAttribute('placeholder',label);
   await expect(page.locator('label[for=category-search]')).toHaveClass('sr-only');
   for(const width of [320,1440]){
    await page.setViewportSize({width,height:900});
    await search.fill('ee');
    await expect(badge).toHaveAccessibleName(longName);
    await expect(badge).toBeVisible();
    await expect(scope).toHaveClass('sr-only');
    await expect(status).toHaveClass(/sr-only/);
    const wrapper=search.locator('..');
    const add=page.locator('[data-add-badge=categories]');
    const wrapperBox=await wrapper.boundingBox(),addBox=await add.boundingBox();
    assert.equal(wrapperBox.height,addBox.height,'Search matches the New category height');
    if(width===1440){assert.equal(wrapperBox.width,240);assert.ok(wrapperBox.x+wrapperBox.width<=addBox.x);assert.equal(wrapperBox.y,addBox.y);}
    for(const element of [search,clear,badge]){
     const box=await element.boundingBox();
     assert.ok(box.x>=0&&box.x+box.width<=width+1,'Category content fits the viewport');
     assert.ok(await element.evaluate(node=>node.scrollWidth<=node.clientWidth+1),'Category content fits its control');
    }
    for(const control of [search,clear,badge]){
     const {width:targetWidth,height}=await control.boundingBox();
     assert.ok(targetWidth>=24&&height>=24,'Category controls have at least a 24 px target');
    }
    await page.keyboard.press('Tab');
    await expect(clear).toBeFocused();
    await expect(clear).toHaveCSS('outline-style','solid');
    await expect(clear).toHaveCSS('outline-width','2px');
    await expect(clear).toHaveCSS('border-top-width','0px');
    const targetBefore=await clear.boundingBox();
    await clear.hover();
    const hoverColor=await clear.evaluate(node=>{
     const probe=document.createElement('span');
     probe.style.backgroundColor='var(--icon-hover)';
     node.append(probe);
     const color=getComputedStyle(probe).backgroundColor;
     probe.remove();return color;
    });
    await expect(clear).toHaveCSS('background-color','rgba(0, 0, 0, 0)');
    const surface=await clear.evaluate(node=>{
     const style=getComputedStyle(node,'::before');
     return {width:style.width,height:style.height,color:style.backgroundColor,
      radius:style.borderRadius,left:style.left,top:style.top,transform:style.transform};
    });
    assert.equal(surface.width,'26px');
    assert.equal(surface.height,'26px');
    assert.equal(surface.color,hoverColor);
    assert.equal(surface.radius,await clear.evaluate(node=>getComputedStyle(node).borderRadius));
    assert.equal(parseFloat(surface.left),targetBefore.width/2);
    assert.equal(parseFloat(surface.top),targetBefore.height/2);
    assert.equal(surface.transform,'matrix(1, 0, 0, 1, -13, -13)');
    assert.deepEqual(await clear.boundingBox(),targetBefore,'Hover preserves the clickable area');
    await expect(clear).toBeFocused();
    await overflow(page);
    if(width===320)await panel.screenshot({path:join(dirname(v.runtime.directory),'category-search-'+language+'-'+theme+'-320.png')});
    await search.fill('unmatched');
    await expect(status).toHaveText(none);
    await expect(clear).toBeVisible();
    await overflow(page);
    if(width===320)await panel.screenshot({path:join(dirname(v.runtime.directory),'category-search-no-results-'+language+'-'+theme+'-320.png')});
   }
   await seed(v,{categories:[]});
   await expect(search).toHaveValue('unmatched');
   await expect(status).toHaveText(empty);
   await expect(clear).toBeVisible();
   await expect(page.locator('#delete-all-categories')).toBeDisabled();
   await clear.click();
   await expect(search).toBeFocused();
   await expect(status).toHaveText(empty);
   await assertClean(page,observed);
  }finally{await v.close();}
 }
});
