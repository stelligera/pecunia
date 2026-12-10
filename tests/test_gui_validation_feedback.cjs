'use strict';
// Validation and feedback contracts over real, isolated native profiles.
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {mkdirSync,readFileSync,writeFileSync}=require('node:fs');
const {join,resolve}=require('node:path');
const {randomUUID}=require('node:crypto');
const {spawnSync}=require('node:child_process');
const {chromium,expect}=require('playwright/test');
const {visit,api,assertClean}=require('./gui_preview/runtime.cjs');
const evidence=resolve(process.env.PECUNIA_GUI_EVIDENCE||'.local/gui-validation-feedback');
const artifacts=join(evidence,'focused-'+randomUUID());
mkdirSync(artifacts,{recursive:true});
const model={name:'Synthetic saved model',columns:{date:'Date',amount:'Amount'},description_headers:['Description'],currency_headers:['Currency'],sheet_names:['Synthetic alias'],header_row:1,delimiter:';',amount_mode:'signed',decimal:'dot',date_format:'ymd'};
const catalogs=Object.fromEntries(['it-IT','en-GB'].map(language=>[language,JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'))]));
let browser;
before(async()=>{browser=await chromium.launch();});
after(async()=>{await browser?.close();});
const snapshot=page=>page.evaluate(async()=>(await import('/state.js')).native);
async function reread(page){await page.evaluate(async()=>{await(await import('/state.js')).refresh();(await import('/settings.js')).renderSettings(true);});}
async function seedModel(run){
  const native=await snapshot(run.page);
  const result=await api(run.page,run.observed.credentials,'/api/settings/save',{expected_revision:native.revision,import_models:[model]});
  assert.equal(result.status,200);await reread(run.page);
}
const oracle=run=>run.runtime.control('ORACLE','oracle');
async function dismiss(page){if(await page.locator('#toast').isVisible())await page.locator('#toast-close').click();}

test('Used product refusal is one persistent accessible toast; unused deletion remains native',{timeout:60000},async()=>{
  const run=await visit(browser,{scenario:'plain'}),p=run.page;
  try{
    await p.locator('[data-view=settings]').click();
    const before=await oracle(run),writes=run.observed.calls.filter(c=>c.path==='/api/settings/save').length;
    await p.locator('[data-remove-badge=accounts]').first().click();
    // The refusal is one essential error outcome, outside the ordinary toast, until closed.
    const refusal=p.locator('.essential-notice');
    await expect(refusal).toHaveCount(1);await expect(refusal).toBeVisible();await expect(refusal).toHaveAttribute('data-type','error');
    await expect(refusal.locator('.essential-message')).toHaveText(catalogs['it-IT']['errors.product.in_use']);
    await expect(refusal.locator('.essential-message')).toHaveAttribute('role','alert');
    await expect(refusal.locator('.essential-message')).toHaveAttribute('aria-live','assertive');
    await expect(p.locator('#toast')).toBeHidden();
    await expect(p.locator('#settings-products-error')).toBeHidden();
    await p.clock.fastForward(15000);await expect(refusal).toHaveCount(1);await expect(refusal).toBeVisible();
    assert.deepEqual(await oracle(run),before,'Refusal changes no database rows');
    assert.equal(run.observed.calls.filter(c=>c.path==='/api/settings/save').length,writes);
    await refusal.locator('.toast-close').click();await expect(refusal).toHaveCount(0);
    const native=await snapshot(p),layout=structuredClone(native.settings.product_layout);
    layout.ungrouped_products.push({name:'Synthetic unused',type:'wallet'});
    assert.equal((await api(p,run.observed.credentials,'/api/settings/save',{expected_revision:native.revision,product_layout:layout})).status,200);
    await reread(p);
    const seeded=await oracle(run),unused=seeded.products.find(product=>product.name==='Synthetic unused');assert.ok(unused);
    await p.locator('[data-drop-product="'+unused.id+'"] [data-remove-badge=accounts]').click();
    await expect(p.locator('dialog[open]:not([hidden]) input[name=consent]')).toBeVisible();
    await p.locator('dialog[open]:not([hidden]) input[name=consent]').check();
    const writeCount=run.observed.calls.filter(c=>c.path==='/api/settings/save').length;
    await p.locator('dialog[open]:not([hidden]) button.primary').click();
    await expect(p.locator('#view-settings')).toHaveAttribute('aria-busy','false');
    const deleted=await oracle(run);
    assert.deepEqual(deleted.products,seeded.products.filter(product=>product.id!==unused.id));
    for(const key of ['transactions','planned','matches','batches'])assert.deepEqual(deleted[key],seeded[key]);
    assert.equal(deleted.revision,seeded.revision+1);assert.equal(deleted.integrity,'ok');assert.deepEqual(deleted.foreign_keys,[]);
    assert.equal(run.observed.calls.filter(c=>c.path==='/api/settings/save').length,writeCount+1);
    await assertClean(p,run.observed);
  }finally{await run.close();}
});

async function configuration(page,mode){
  const summary=page.locator('#model-exchange-items summary').first();
  await summary.focus();await page.keyboard.press('Enter');
  await expect(page.locator('#model-exchange-items details').first()).toHaveAttribute('open','');
  await page.evaluate(async()=>Promise.allSettled(document.getAnimations().map(animation=>animation.finished)));
  const colors=[];
  for(const theme of ['light','dark']){
    await page.emulateMedia({colorScheme:theme});await expect(page.locator('html')).toHaveAttribute('data-theme',theme);
    const styles=await page.locator('#model-exchange-items').evaluate(node=>{
      const th=node.querySelector('th'),td=node.querySelector('td'),summary=node.querySelector('summary');
      const probe=document.createElement('span');probe.style.background='var(--table-heading-bg)';node.append(probe);
      const expected=getComputedStyle(probe).backgroundColor;probe.remove();
      return {first:getComputedStyle(th).backgroundColor,second:getComputedStyle(td).backgroundColor,expected,
        weight:getComputedStyle(summary).fontWeight,font:parseFloat(getComputedStyle(summary).fontSize),height:summary.getBoundingClientRect().height};
    });
    assert.equal(styles.first,styles.expected);assert.equal(styles.second,'rgba(0, 0, 0, 0)');
    assert.equal(styles.weight,'600');assert.ok(styles.font<13);assert.ok(styles.height>=24);colors.push({theme,...styles});
    await page.locator('#model-exchange-dialog').screenshot({path:join(artifacts,mode+'-'+theme+'.png')});
  }
  writeFileSync(join(artifacts,mode+'-styles.json'),JSON.stringify(colors,null,2)+'\n',{flag:'wx'});
  await summary.focus();await page.keyboard.press('Enter');await expect(page.locator('#model-exchange-items details').first()).not.toHaveAttribute('open','');
}

test('JSON disclosure styles, truthful IT/EN feedback, cancel, collision, error and failed reread',{timeout:120000},async()=>{
  const run=await visit(browser,{scenario:'plain'}),p=run.page;
  try{
    await seedModel(run);await p.locator('[data-view=settings]').click();const initial=await oracle(run);
    await p.locator('#export-models').click();await configuration(p,'export');
    await p.locator('#cancel-model-exchange').click();await expect(p.locator('#toast')).toBeHidden();
    assert.deepEqual(await oracle(run),initial);
    await p.locator('#export-models').click();await p.locator('#model-export-reviewed').check();
    const downloading=p.waitForEvent('download');await p.locator('#apply-model-exchange').click();
    const download=await downloading,json=join(artifacts,'models.json');await download.saveAs(json);
    await expect(p.locator('#toast-message')).toHaveText(catalogs['it-IT']['models.exchange.download_started']);
    await expect(p.locator('#toast-message')).toHaveAttribute('role','status');await dismiss(p);
    await p.locator('#model-json-file').setInputFiles(json);await expect(p.locator('#model-exchange-dialog')).toBeVisible();
    await configuration(p,'import');await expect(p.locator('#apply-model-exchange')).toBeDisabled();
    assert.deepEqual(await oracle(run),initial,'Same-name collision does not save');
    await p.locator('#cancel-model-exchange').click();await expect(p.locator('#toast')).toBeHidden();
    await p.locator('#model-json-file').setInputFiles(json);await p.locator('[data-exchange-name]').fill('Synthetic imported');
    await p.locator('#apply-model-exchange').click();await expect(p.locator('#model-exchange-dialog')).toBeHidden();
    await expect(p.locator('#toast-message')).toHaveText(catalogs['it-IT']['models.exchange.imported']);
    const imported=await oracle(run);assert.equal(imported.models.length,initial.models.length+1);
    assert.deepEqual(imported.models.find(m=>m.id===initial.models[0].id),initial.models[0]);
    for(const key of ['products','transactions','planned','matches','batches'])assert.deepEqual(imported[key],initial[key]);
    await dismiss(p);
    // Inject a validation HTTP failure without reaching a native write.
    await p.locator('#model-json-file').setInputFiles(json);await p.locator('[data-exchange-name]').fill('Synthetic rejected');
    run.observed.expectHttpFailure('/api/models/import-preview',503);
    await p.route('**/api/models/import-preview',route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:{code:'engine.failed'}})}));
    await p.locator('#apply-model-exchange').click();await expect(p.locator('#model-exchange-error')).toBeVisible();
    await expect(p.locator('#toast')).toBeHidden();assert.deepEqual(await oracle(run),imported);
    await p.unroute('**/api/models/import-preview');await p.locator('#cancel-model-exchange').click();
    await p.locator('#settings-language').selectOption('en-GB');
    await expect(p.locator('html')).toHaveAttribute('lang','en-GB');
    await p.locator('#export-models').click();await p.locator('#model-export-reviewed').check();
    const englishDownload=p.waitForEvent('download');await p.locator('#apply-model-exchange').click();await englishDownload;
    await expect(p.locator('#toast-message')).toHaveText(catalogs['en-GB']['models.exchange.download_started']);await dismiss(p);
    await p.locator('#model-json-file').setInputFiles(json);await p.locator('[data-exchange-name]').fill('Synthetic English import');
    await p.locator('#apply-model-exchange').click();await expect(p.locator('#model-exchange-dialog')).toBeHidden();
    await expect(p.locator('#toast-message')).toHaveText(catalogs['en-GB']['models.exchange.imported']);await dismiss(p);
    // Confirmed native write, failed authoritative reread: no success claim.
    await p.locator('#model-json-file').setInputFiles(json);await p.locator('[data-exchange-name]').fill('Synthetic reread failure');
    const prior=await oracle(run);let committed=false;
    await p.route('**/api/settings/save',async route=>{const response=await route.fetch();committed=response.ok();await route.fulfill({response});});
    run.observed.expectHttpFailure('/api/state',503);
    await p.route('**/api/state?*',route=>committed?route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:{code:'engine.failed'}})}):route.continue());
    await p.locator('#apply-model-exchange').click();await expect(p.locator('#model-exchange-dialog')).toBeHidden();
    // The confirmed-but-not-reread outcome is one essential warning; no success is claimed.
    const reread=p.locator('.essential-notice').filter({hasText:catalogs['en-GB']['errors.engine.completed_refresh']});
    await expect(reread).toHaveCount(1);await expect(reread).toHaveAttribute('data-type','warning');
    await expect(reread.locator('.essential-message')).toHaveText(catalogs['en-GB']['errors.engine.completed_refresh']);
    await expect(p.locator('#toast-message')).not.toHaveText(catalogs['en-GB']['models.exchange.imported']);
    const partial=await oracle(run);
    assert.equal(partial.models.length,prior.models.length+1);assert.equal(partial.revision,prior.revision+1);
    assert.equal(partial.integrity,'ok');assert.deepEqual(partial.foreign_keys,[]);
    await assertClean(p,run.observed);
  }finally{await run.close();}
});

async function visibility(page,prefix,format){
  const sheet=page.locator('#'+prefix+'-sheet'),delimiter=page.locator('#'+prefix+'-delimiter');
  if(format==='csv'){
    await expect(sheet).toBeHidden();await expect(delimiter).toBeVisible();
    assert.equal(await sheet.evaluate(e=>e.closest('label').hidden),true);
    const focused=await sheet.evaluate(e=>{e.focus();return document.activeElement===e;});assert.equal(focused,false,'Hidden sheet cannot receive focus');
  }else if(format==='xlsx'){
    await expect(sheet).toBeVisible();await expect(delimiter).toBeHidden();
  }else{await expect(sheet).toBeVisible();await expect(delimiter).toBeVisible();}
}

test('CSV/XLSX replacement, saved unknown format, error and superseded sample preserve configuration',{timeout:120000},async()=>{
  const run=await visit(browser,{scenario:'plain'}),p=run.page;
  try{
    await seedModel(run);const before=await oracle(run);
    const xlsx=join(artifacts,'sample.xlsx');
    const generated=spawnSync(resolve('.venv/Scripts/python.exe'),['-B','-E','-s','-m','tests.gui_file_fixtures','make-xlsx',xlsx],{input:'{}',encoding:'utf8',windowsHide:true});
    assert.equal(generated.status,0,generated.stderr);
    const files={csv:{name:'Synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.23;Synthetic;USD\n')},xlsx:{name:'Synthetic.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:readFileSync(xlsx)}};
    const inspections=[];p.on('request',request=>{if(new URL(request.url()).pathname==='/api/import/inspect')inspections.push(request.postDataJSON());});
    await p.locator('[data-view=import]').click();await p.locator('#import-model-trigger').click();await p.locator('[data-model-choice=""]').click();
    for(const format of ['csv','xlsx','csv']){
      const start=inspections.length;await p.locator('#import-file').setInputFiles(files[format]);
      await expect(p.locator('#import-file')).toBeEnabled();await expect(p.locator('#upload-status')).toContainText(files[format].name);
      await visibility(p,'custom',format);
      if(format==='csv')assert.ok(inspections.slice(start).every(body=>body.sheet_name===null),'CSV sends no stale sheet name');
    }
    await p.locator('[data-view=settings]').click();
    for(const mode of ['edit','create']){
      await p.locator(mode==='edit'?'[data-edit-model]':'#new-model').first().click();
      if(mode==='edit')await visibility(p,'model-preview','unknown');
      for(const format of ['csv','xlsx','csv']){
        const start=inspections.length;await p.locator('#model-preview-file').setInputFiles(files[format]);
        await expect(p.locator('#model-preview-file')).toBeEnabled();await expect(p.locator('#model-preview-map-date')).toContainText('Date');
        await visibility(p,'model-preview',format);
        if(format==='csv')assert.ok(inspections.slice(start).every(body=>body.sheet_name===null));
      }
      await p.locator('#close-model-editor').click();await expect(p.locator('#model-editor-dialog')).toBeHidden();
    }
    // A superseded response must not reconfigure a newly reopened saved model.
    await p.locator('[data-edit-model]').first().click();let release,arrived;
    const gate=new Promise(resolve=>{release=resolve;}),seen=new Promise(resolve=>{arrived=resolve;});
    await p.route('**/api/import/inspect',async route=>{const response=await route.fetch();arrived();await gate;await route.fulfill({response});});
    await p.locator('#model-preview-file').setInputFiles(files.csv);await seen;
    await p.locator('#close-model-editor').click();await p.locator('[data-edit-model]').first().click();release();
    await visibility(p,'model-preview','unknown');await p.unroute('**/api/import/inspect');
    // Refused headers preserve controls for the newly selected, recognized format.
    run.observed.expectHttpFailure('/api/import/inspect',400);
    await p.route('**/api/import/inspect',route=>route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:{code:'import.mapping_invalid'}})}));
    await p.locator('#model-preview-file').setInputFiles(files.csv);await expect(p.locator('#model-preview-file')).toBeEnabled();
    await visibility(p,'model-preview','csv');await p.unroute('**/api/import/inspect');
    await p.locator('#model-preview-file').setInputFiles(files.xlsx);await expect(p.locator('#model-preview-file')).toBeEnabled();await visibility(p,'model-preview','xlsx');
    await p.locator('#close-model-editor').click();assert.deepEqual(await oracle(run),before,'Sample changes do not persist model or financial changes');
    await assertClean(p,run.observed);
  }finally{await run.close();}
});
