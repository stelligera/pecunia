/* Real runtime maintenance, with explicitly labelled response-only fault injection. */
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {visit,api,assertClean,overflow,artifactDirectory,PASSWORD}=require('./gui_preview/runtime.cjs');
let browser;before(async()=>{browser=await chromium.launch();});after(async()=>{await browser?.close();});
const catalog=language=>JSON.parse(fs.readFileSync('web/locales/'+language+'.json','utf8'));
const dialog=(page,c)=>page.getByRole('dialog').filter({has:page.getByRole('heading',{name:c['backups.maintenance.title'],exact:true})});
async function unlock(v,c){
 await expect(v.page.getByRole('heading',{name:c['backups.maintenance.title'],exact:true})).toHaveCount(0);
 await v.page.locator('.definitive-access input[name=unlock]').fill(PASSWORD);
 await v.page.locator('.definitive-access button.primary').click();
}
for(const [language,encrypted,width,theme] of [['it-IT',false,320,'light'],['en-GB',true,390,'dark']]){
 test('Native journal maintenance '+language+' '+(encrypted?'encrypted':'plain'),async()=>{
  const c=catalog(language),v=await visit(browser,{scenario:encrypted?'journal-protected':'journal-plain',language,width,theme});
  const {page,runtime,observed}=v;
  try{
   if(encrypted)await unlock(v,c);
   const box=dialog(page,c);await expect(box).toBeVisible();
   const before=await runtime.control('ORACLE','oracle');
   await expect(box.getByRole('button',{name:c['backups.maintenance.later'],exact:true})).toBeFocused();
   await overflow(page);await page.screenshot({path:path.join(artifactDirectory('maintenance-shot'),language+'-prompt.png')});
   await page.keyboard.press('Escape');await expect(box).toHaveCount(0);
   assert.equal(observed.calls.filter(x=>x.path==='/api/profile/maintenance').length,0);
   await page.evaluate(async()=>{await (await import('/state.js')).refresh();});
   await expect(box).toHaveCount(0);
   await page.locator('[data-view=settings]').click();
   const notice=page.locator('#maintenance-backup-status');await expect(notice).toBeVisible();
   await page.screenshot({path:path.join(artifactDirectory('maintenance-shot'),language+'-backup.png')});
   await notice.getByRole('button',{name:c['backups.maintenance.run'],exact:true}).click();
   await box.getByRole('button',{name:c['backups.maintenance.run'],exact:true}).dblclick();
   const done=page.getByRole('dialog').filter({has:page.getByRole('heading',{name:c['backups.maintenance.completed'],exact:true})});
   await expect(done).toBeVisible();await overflow(page);
   await page.screenshot({path:path.join(artifactDirectory('maintenance-shot'),language+'-success.png')});
   assert.equal(observed.calls.filter(x=>x.path==='/api/profile/maintenance').length,1);
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
   await done.locator('.dialog-footer').getByRole('button',{name:c['common.actions.close'],exact:true}).click();
   await expect(page.locator('#profile-backup-download')).toBeFocused();
   await expect(page.locator('#maintenance-backup-status')).toBeHidden();
   const download=page.waitForEvent('download');
   await page.locator('#definitive-profile').getByRole('button',{name:c['backups.create.title'],exact:true}).click();
   await page.locator('dialog[open] .dialog-footer .primary').click();
   const file=await download;assert.equal(await file.failure(),null);
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await assertClean(page,observed);
  }finally{await v.close();}
 });
}
test('Injected lost maintenance response never retries or reports success',async()=>{
 const c=catalog('it-IT'),v=await visit(browser,{scenario:'journal-plain'});const {page,observed}=v;
 try{
  const box=dialog(page,c);await expect(box).toBeVisible();
  await page.route('**/api/profile/maintenance',async route=>{await route.fetch();await route.abort('failed');});
  await box.getByRole('button',{name:c['backups.maintenance.run'],exact:true}).click();
  await expect(box.locator('.notice')).toHaveText(c['backups.maintenance.unverified']);
  await expect(box.getByRole('button',{name:c['backups.maintenance.run'],exact:true})).toBeDisabled();
  await expect(page.getByRole('heading',{name:c['backups.maintenance.completed'],exact:true})).toHaveCount(0);
  assert.equal(observed.calls.filter(x=>x.path==='/api/profile/maintenance').length,1);
 }finally{await v.close();}
});
test('Later and a legitimate user write refresh the backup status without maintenance',async()=>{
 const c=catalog('it-IT'),v=await visit(browser,{scenario:'journal-plain',width:1440});const {page,observed}=v;
 try{
  const box=dialog(page,c);await expect(box).toBeVisible();
  await page.screenshot({path:path.join(artifactDirectory('maintenance-shot'),'desktop-prompt.png')});
  await box.getByRole('button',{name:c['backups.maintenance.later'],exact:true}).focus();
  await page.keyboard.press('Enter');await expect(box).toHaveCount(0);
  await page.locator('[data-view=settings]').click();
  await expect(page.locator('#maintenance-backup-status').getByRole('button',{name:c['backups.maintenance.run'],exact:true})).toBeVisible();
  await page.locator('#maintenance-backup-status').scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(artifactDirectory('maintenance-shot'),'desktop-backup-active.png')});
  const value=await api(page,observed.credentials,'/api/state?year=2026');const s=value.body.state;
  const product=s.settings.product_layout.groups[0].products[0];
  const saved=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:s.revision,
   transaction_id:null,product_id:product.id,kind:'income',amount_minor:123,date:'2026-11-30',description:'Synthetic user-requested income',
   category_id:null,note:'',deduction_minor:null});assert.equal(saved.status,200);
  await page.evaluate(async()=>{await (await import('/state.js')).refresh();});
  await expect(page.locator('#maintenance-backup-status')).toBeHidden();
  assert.equal(observed.calls.filter(x=>x.path==='/api/profile/maintenance').length,0);
  await expect(box).toHaveCount(0);await assertClean(page,observed);
 }finally{await v.close();}
});
// Native outcome -> message key shown by web/backups.js.
for(const [outcome,messageKey] of [['rejected','backups.maintenance.rejected'],['postcondition_failed','backups.maintenance.verification_failed']]){
 test('Injected '+outcome+' is not displayed as completed',async()=>{
  const c=catalog('en-GB'),v=await visit(browser,{scenario:'journal-plain',language:'en-GB'});const {page,observed}=v;
  try{
   const box=dialog(page,c);await expect(box).toBeVisible();
   await page.route('**/api/profile/maintenance',route=>route.fulfill({status:200,contentType:'application/json',
    body:JSON.stringify({result:{outcome,committed:outcome==='postcondition_failed',session_available:true,error_code:'storage.io'}})}));
   await box.getByRole('button',{name:c['backups.maintenance.run'],exact:true}).click();
   await expect(box.locator('.notice')).toHaveText(c[messageKey]);
   await expect(page.getByRole('heading',{name:c['backups.maintenance.completed'],exact:true})).toHaveCount(0);
   assert.equal(observed.calls.filter(x=>x.path==='/api/profile/maintenance').length,1);
  }finally{await v.close();}
 });
}
test('Normal profile has no maintenance prompt',async()=>{
 const v=await visit(browser,{scenario:'plain'}),c=catalog('it-IT');
 try{
  await expect(dialog(v.page,c)).toHaveCount(0);
  await v.page.locator('[data-view=settings]').click();
  await expect(v.page.locator('#maintenance-backup-status')).toBeHidden();
  await assertClean(v.page,v.observed);
 }finally{await v.close();}
});
test('Maintenance uses the existing transport admission activity notification',async()=>{
 const v=await visit(browser,{scenario:'plain'});
 try{
  // Isolated callback observation; the HTTP request and session remain real.
  const result=await v.page.evaluate(async()=>{
   const api=await import('/api.js'),notifications=[];
   api.initializeTransport({onSessionLost:()=>{},onStopped:()=>{},onAdmission:at=>notifications.push(at)});
   const value=await api.rpc('/api/profile/maintenance',{consent:true});
   return {outcome:value.result.outcome,notifications};
  });
  assert.equal(result.outcome,'not_needed');assert.equal(result.notifications.length,1);
  assert.equal(Number.isFinite(result.notifications[0]),true);
 }finally{await v.close();}
});
test('A late confirmed response cannot republish a revoked profile',async()=>{
 const v=await visit(browser,{scenario:'journal-plain'}),{page,observed}=v,c=catalog('it-IT');
 let release,admitted;const waiting=new Promise(resolve=>{release=resolve;}),started=new Promise(resolve=>{admitted=resolve;});
 try{
  const box=dialog(page,c);await expect(box).toBeVisible();
  await page.route('**/api/profile/maintenance',async route=>{
   const response=await route.fetch();admitted();await waiting;await route.fulfill({response});
  });
  await box.getByRole('button',{name:c['backups.maintenance.run'],exact:true}).click();await started;
  const closed=await api(page,observed.credentials,'/api/session/close',{});assert.equal(closed.status,200);
  await page.evaluate(async()=>{try{await (await import('/state.js')).refresh();}catch{}});
  await expect(page.locator('body')).toHaveClass(/definitive-locked/);
  const finished=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/profile/maintenance');
  release();await (await finished).finished();
  await page.evaluate(()=>new Promise(requestAnimationFrame));
  await expect(page.getByRole('heading',{name:c['backups.maintenance.completed'],exact:true})).toHaveCount(0);
  await expect(page.locator('body')).toHaveClass(/definitive-locked/);
  assert.equal(observed.calls.filter(x=>x.path==='/api/profile/maintenance').length,1);
 }finally{release();await v.close();}
});
