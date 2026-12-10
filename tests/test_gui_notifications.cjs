/* Focused notifications over the real synthetic runtime; component injections are explicit. */
'use strict';
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {join,dirname}=require('node:path');
const {chromium,expect}=require('playwright/test');
const {visit,api,assertClean,overflow,PASSWORD}=require('./gui_preview/runtime.cjs');
let browser;
before(async()=>{browser=await chromium.launch();});
after(async()=>{await browser?.close();});
const emit=(page,message,type,options={})=>page.evaluate(async({message,type,options})=>(await import('/ui.js')).toast(message,type,options),{message,type,options});
const dismiss=page=>page.evaluate(async()=>(await import('/ui.js')).clearToast());
const shot=(view,name)=>view.page.screenshot({path:join(dirname(view.runtime.directory),name+'.png')});

test('Notifications component: four types, exact timers, deduplication, pause and persistent error priority',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,observed}=v;
 try{
  await page.clock.install({time:new Date('2026-11-28T12:00:00Z')});await page.clock.pauseAt(new Date('2026-11-28T12:00:01Z'));await page.mouse.move(0,0);
  for(const [type,delay]of [['success',4000],['info',5000],['warning',8000]]){
   await emit(page,'Synthetic '+type,type);await expect(page.locator('#toast')).toHaveAttribute('data-type',type);
   await expect(page.locator('#toast-message')).toHaveAttribute('role','status');
   await page.clock.runFor(1000);await emit(page,'Synthetic '+type,type);
   await page.clock.runFor(delay-1001);await expect(page.locator('#toast')).toBeVisible();
   await page.clock.runFor(1);await expect(page.locator('#toast')).not.toBeVisible();
  }
  await emit(page,'Synthetic hover','warning');await page.clock.runFor(1000);await page.locator('#toast').hover();
  await page.clock.runFor(20000);await expect(page.locator('#toast')).toBeVisible();
  await page.mouse.move(0,0);await page.clock.runFor(6999);await expect(page.locator('#toast')).toBeVisible();
  await page.clock.runFor(1);await expect(page.locator('#toast')).not.toBeVisible();
  await page.locator('[data-view=settings]').focus();await emit(page,'Synthetic focus','info');
  await expect(page.locator('[data-view=settings]')).toBeFocused();await page.locator('#toast-close').focus();
  await page.clock.runFor(20000);await expect(page.locator('#toast')).toBeVisible();
  await page.keyboard.press('Enter');await expect(page.locator('#toast')).not.toBeVisible();await expect(page.locator('[data-view=settings]')).toBeFocused();
  await emit(page,'Synthetic persistent error','error',{key:'synthetic'});await page.clock.runFor(60000);
  assert.equal(await emit(page,'Synthetic success must wait','success'),false);
  await expect(page.locator('#toast-message')).toHaveText('Synthetic persistent error');
  await expect(page.locator('#toast-message')).toHaveAttribute('role','alert');
  assert.equal(await page.locator('#toast-close').getAttribute('type'),'button');
  await dismiss(page);await emit(page,'Synthetic replacement','info');await page.clock.runFor(5000);
  await expect(page.locator('#toast')).not.toBeVisible();await assertClean(page,observed);
 }finally{await v.close();}
});

test('Notifications component: native nested dialogs, close/focus, no overlap, themes and compact reflow',async()=>{
 for(const [language,width,theme]of [['it-IT',1440,'light'],['en-GB',390,'dark'],['it-IT',320,'system']]){
  const v=await visit(browser,{scenario:'plain',language,width,theme,hasTouch:true}),{page,observed}=v;
  try{
   for(const type of ['success','error','warning','info']){
    await emit(page,language==='it-IT'?'Messaggio sintetico di revisione '+type:'Synthetic review message '+type,type);
    assert.ok(await page.locator('#toast-icon use').getAttribute('href'));
    const contrast=await page.locator('#toast').evaluate(node=>{
     const style=getComputedStyle(node),luminance=value=>value.match(/[\d.]+/g).slice(0,3).map(Number).map(c=>c/255).map(c=>c<=0.04045?c/12.92:((c+0.055)/1.055)**2).reduce((sum,c,i)=>sum+c*[0.2126,0.7152,0.0722][i],0);
     const a=luminance(style.color),b=luminance(style.backgroundColor);return(Math.max(a,b)+0.05)/(Math.min(a,b)+0.05);
    });assert.ok(contrast>=4.5,type+' notification text contrast');
    await overflow(page);if(width===1440||type==='error')await shot(v,'toast-'+type+'-'+language+'-'+width);
    await page.locator('#toast-close').tap();await expect(page.locator('#toast')).not.toBeVisible();
   }
   await page.evaluate(async()=>{
    const {modal,field,input}=await import('/ui.js');
    modal('profiles.avatar.editor_title','profiles.avatar.editor_help',(parent)=>parent.append(field('profiles.avatar.zoom',input('text','synthetic'))));
   });
   const first=page.locator('dialog[open]');await first.locator('input').focus();
   await page.evaluate(async()=>Promise.allSettled(document.getAnimations().map(animation=>animation.finished)));
   const original=await first.boundingBox();
   await emit(page,'Synthetic modal message that wraps without covering buttons. '.repeat(3),'warning');
   await expect(first.locator('#toast')).toBeVisible();await expect(first.locator('input')).toBeFocused();
   const after=await first.boundingBox();assert.ok(Math.abs(after.height-original.height)<1);
   const closeInset=await first.locator('#toast-close').evaluate(button=>button.parentElement.getBoundingClientRect().right-button.getBoundingClientRect().right);
   assert.ok(closeInset>=8&&closeInset<=20);
   assert.equal(await first.locator('#toast-close').evaluate(button=>button.closest('dialog').matches(':modal')),true);
   await page.evaluate(async()=>{const {pending}=await import('/ui.js');pending(document.querySelector('dialog[open]'),true);});
   await expect(page.locator('#toast-close')).toBeEnabled();
   await page.evaluate(async()=>{const {pending}=await import('/ui.js');pending(document.querySelector('dialog[open]'),false);});
   await page.evaluate(async()=>{const {modal,text}=await import('/ui.js');modal('profiles.avatar.editor_title','profiles.avatar.editor_help',parent=>parent.append(text('p','Synthetic nested dialog')));});
   await expect(page.locator('dialog[open]').last().locator('#toast')).toBeVisible();
   await page.locator('#toast-close').focus();await page.keyboard.press('Enter');
   await expect(page.locator('dialog[open]')).toHaveCount(2);await expect(page.locator('#toast')).not.toBeVisible();
   await emit(page,'Synthetic owned error','error');await page.keyboard.press('Escape');
   await expect(page.locator('dialog[open]')).toHaveCount(1);await expect(page.locator('#toast')).not.toBeVisible();
   await emit(page,'Synthetic survives dialog close','info');await page.keyboard.press('Escape');
   await expect(page.locator('body>#toast')).toBeVisible();await dismiss(page);
   await page.evaluate(async()=>{const {modal,text}=await import('/ui.js');modal('profiles.avatar.editor_title','profiles.avatar.editor_help',parent=>parent.append(text('p','Synthetic modal')));});
   await emit(page,'Synthetic global error','error',{owner:null});await page.keyboard.press('Escape');await expect(page.locator('body>#toast')).toBeVisible();await dismiss(page);
   await page.evaluate(async()=>{const {modal,text}=await import('/ui.js');modal('profiles.avatar.editor_title','profiles.avatar.editor_help',parent=>parent.append(text('p','Synthetic owner')));});
   await emit(page,'Synthetic first error','error',{key:'first'});
   await page.evaluate(async()=>{const {modal,alertAt}=await import('/ui.js');modal('profiles.avatar.editor_title','profiles.avatar.editor_help',parent=>alertAt(parent));});
   await expect(page.locator('#toast')).not.toBeVisible();assert.equal(await emit(page,'Synthetic second error','error',{key:'second'}),false);
   await expect(page.locator('dialog[open]').last().locator('[role=alert]')).toHaveText('Synthetic second error');
   await page.keyboard.press('Escape');await expect(page.locator('#toast-message')).toHaveText('Synthetic first error');await expect(page.locator('#toast')).toBeVisible();
   await page.keyboard.press('Escape');await expect(page.locator('#toast')).not.toBeVisible();
   await page.emulateMedia({forcedColors:'active',reducedMotion:'reduce'});await emit(page,'Synthetic forced colors','info');await overflow(page);await dismiss(page);
   await page.setViewportSize({width:780,height:1000});
   await page.evaluate(()=>document.documentElement.style.zoom='2');
   await emit(page,'Synthetic wrapping at CSS zoom 200%. '.repeat(4),'warning');
   await overflow(page);
   await dismiss(page);
   await assertClean(page,observed);
  }finally{await v.close();}
 }
});

test('Notifications ownership: native password refusal stays contextual and a late model read cannot survive revocation',async()=>{
 const v=await visit(browser,{scenario:'protected'}),{page,runtime,observed}=v;
 let release,delivered;
 try{
  observed.expectHttpFailure('/api/public/open',403);
  await page.locator('input[name=unlock]').fill('Wrong-Synthetic-Notification!42');await page.locator('.definitive-access button.primary').click();
  await expect(page.locator('.definitive-access [role=alert]')).toBeVisible();await expect(page.locator('#toast')).not.toBeVisible();
  await page.locator('input[name=unlock]').fill(PASSWORD);await page.locator('.definitive-access button.primary').click();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  const before=await runtime.control('ORACLE','oracle');await modelDraft(page,'Synthetic stale notification');
  let signal;const held=new Promise(resolve=>signal=resolve),released=new Promise(resolve=>release=resolve),settled=new Promise(resolve=>delivered=resolve);
  await page.route('**/api/models/validate',async route=>{const response=await route.fetch();assert.equal(response.status(),200);signal();await released;await route.fulfill({response});delivered();});
  await page.locator('#apply-model-editor').click();await held;
  assert.equal((await api(page,observed.credentials,'/api/session/close',{})).status,200);observed.expectHttpFailure('/api/state',409);
  const code=await page.evaluate(async()=>{try{await(await import('/state.js')).refresh();}catch(error){return error.code;}});assert.equal(code,'session.stale');
  await expect(page.locator('.definitive-access')).toBeVisible();release();await settled;await page.unroute('**/api/models/validate');
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(resolve)));
  await expect(page.locator('#toast')).not.toBeVisible();
  await expect(page.locator('#model-name-feedback')).toHaveCount(0);
  await page.locator('input[name=unlock]').fill(PASSWORD);await page.locator('.definitive-access button.primary').click();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await assertClean(page,observed);
 }finally{
  release?.();
  try{await v.close();}catch(error){
   // This intentional native wrong-password attempt can emit these three
   // SQLCipher diagnostics. All other stderr and cleanup failures still fail.
   assert.match(error.message,/^No native stderr diagnostics/);
   assert.equal(error.expected,'');
   const lines=error.actual.replaceAll('\0','').trim().split(/\r?\n/).map(line=>line.replace(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}: ERROR CORE /,''));
   assert.deepEqual(lines,['sqlcipher_page_cipher: hmac check failed for pgno=1','sqlite3Codec: error decrypting page 1 data: 1','sqlcipher_codec_ctx_set_error: 1 lock=0']);
  }
 }
});

async function modelDraft(page,name){
 await page.locator('[data-view=settings]').click();await page.locator('#new-model').click();
 await page.locator('#model-preview-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.00;Synthetic model;EUR\n')});
 await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();
 await page.selectOption('#model-preview-date-format','ymd');await page.selectOption('#model-preview-decimal','dot');
 for(const [key,value]of Object.entries({date:'1',amount:'2',description:'3',currency:'4'}))await page.selectOption('#model-preview-map-'+key,value);
 await page.locator('#model-name').fill(name);
}
test('Notifications native model editor: duplicate and casefold error, accessible reason, unchanged draft, corrected success',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  await modelDraft(page,'Synthetic Stra\u00dfe');await page.locator('#apply-model-editor').click();await expect(page.locator('#model-editor-dialog')).not.toBeVisible();
  await expect(page.locator('#toast')).toHaveAttribute('data-type','success');await dismiss(page);
  await modelDraft(page,'Synthetic Stra\u00dfe');const before=await runtime.control('ORACLE','oracle');
  for(const name of ['Synthetic Stra\u00dfe',' SYNTHETIC STRASSE ']){
   await page.locator('#model-name').fill(name);await page.locator('#apply-model-editor').click();
   await expect(page.locator('#model-editor-dialog #toast')).toBeVisible();await expect(page.locator('#toast')).toHaveAttribute('data-type','error');
   await expect(page.locator('#model-name')).toBeFocused();await expect(page.locator('#model-name')).toHaveAttribute('aria-invalid','true');
   await expect(page.locator('#model-name')).toBeInViewport();
   const visible=await page.locator('#model-name').evaluate(field=>{const box=field.getBoundingClientRect(),scroll=field.closest('form').getBoundingClientRect(),notice=document.getElementById('toast').getBoundingClientRect();return box.top>=scroll.top&&box.bottom<=scroll.bottom&&box.bottom<=notice.top;});
   assert.equal(visible,true,'Correctable name stays inside its scroll area above the toast');
   await expect(page.locator('#model-name')).toHaveAttribute('aria-describedby',/model-name-feedback/);await expect(page.locator('#model-editor-error')).not.toBeVisible();
   await expect(page.locator('#toast-message')).toHaveAttribute('aria-live','off');
   await expect(page.locator('#model-preview-map-date')).toHaveValue('1');await expect(page.locator('#model-preview-status')).toContainText('synthetic.csv');
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
   await page.locator('#apply-model-editor').scrollIntoViewIfNeeded();
   const footerVisible=await page.locator('#apply-model-editor').evaluate(button=>button.getBoundingClientRect().bottom<=document.getElementById('toast').getBoundingClientRect().top);
   assert.equal(footerVisible,true,'Toast never covers the primary action');
   await shot(v,'duplicate-model-modal');await page.locator('#toast-close').focus();await page.keyboard.press('Enter');
   await expect(page.locator('#model-name')).toBeFocused();assert.ok(await page.locator('#model-name-feedback').textContent());
  }
  await page.locator('#model-name').fill('Synthetic corrected model');await page.locator('#apply-model-editor').click();
  await expect(page.locator('#model-editor-dialog')).not.toBeVisible();await expect(page.locator('#toast')).toHaveAttribute('data-type','success');
  await expect(page.locator('#model-name-feedback')).toHaveCount(0);
  const after=await runtime.control('ORACLE','oracle');
  assert.equal(after.revision,before.revision+1);
  assert.equal(after.models.length,before.models.length+1);
  assert.deepEqual(after.transactions,before.transactions);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Notifications native consumers: unreadable files, persistent validation, critical errors and revoked context cleanup',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  const before=await runtime.control('ORACLE','oracle');
  const bad={name:'synthetic.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:Buffer.from('not an xlsx archive')};
  observed.expectHttpFailure('/api/files',400);observed.expectHttpFailure('/api/import/inspect',400);
  await page.locator('[data-view=import]').click();await page.locator('#import-file').setInputFiles(bad);
  await expect(page.locator('#toast')).toBeVisible();await expect(page.locator('#toast')).toHaveAttribute('data-type','error');await expect(page.locator('#global-error')).not.toBeVisible();
  await page.locator('#import-file').setInputFiles({name:'synthetic-corrected.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.00;Synthetic corrected file;EUR\n')});
  await expect(page.locator('#custom-mapping-panel')).toBeVisible();await expect(page.locator('#toast')).not.toBeVisible();
  await page.locator('[data-view=settings]').click();await expect(page.locator('#toast')).not.toBeVisible();
  await page.locator('#new-model').click();await page.locator('#model-preview-file').setInputFiles(bad);
  await expect(page.locator('#model-editor-dialog #toast')).toBeVisible();await expect(page.locator('#model-editor-error')).not.toBeVisible();
  await page.keyboard.press('Escape');await expect(page.locator('#toast')).not.toBeVisible();
  await page.locator('[data-view=transactions]').click();await page.locator('#new-movement').click();
  await page.locator('#edit-date').fill('2026-11-28');
  await page.locator('#edit-amount').fill('1,00');
  await page.locator('#edit-description').fill('');
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-description')).toHaveAttribute('aria-invalid','true');
  await expect(page.locator('#toast')).not.toBeVisible();await page.keyboard.press('Escape');
  // Inject only a presentation failure: never pretend that a financial write succeeded.
  await page.evaluate(async()=>{const {notifyError}=await import('/ui.js');notifyError(Object.assign(new Error('Synthetic private diagnostic must not appear'),{code:'engine.uncertain'}));});
  const uncertain=await page.evaluate(async()=>(await import('/i18n.js')).t('errors.engine.uncertain'));
  await expect(page.locator('#global-error')).toHaveText(uncertain);
  assert.equal(await page.evaluate(()=>document.body.textContent.includes('Synthetic private diagnostic must not appear')),false);
  await shot(v,'critical-context-retained');
  await page.evaluate(async()=>{const {notifyError}=await import('/ui.js');notifyError({code:'action.cancelled'});notifyError({code:'view.superseded'});});
  await expect(page.locator('#toast')).not.toBeVisible();
  await emit(page,'Synthetic private notification','error');assert.equal((await api(page,observed.credentials,'/api/session/close',{})).status,200);observed.expectHttpFailure('/api/state',409);
  const code=await page.evaluate(async()=>{try{await(await import('/state.js')).refresh();}catch(error){return error.code;}});assert.equal(code,'session.stale');
  await expect(page.locator('#toast')).not.toBeVisible();await expect(page.locator('#toast-message')).toHaveText('');await expect(page.locator('#toast-close')).toHaveCount(1);
  await expect(page.locator('.definitive-access')).toBeVisible();assert.equal(await page.evaluate(()=>document.body.textContent.includes('Synthetic private notification')),false);
  await page.locator('.definitive-access button.primary').click();
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Persistent confirmed outcome is cleared by native revocation and cannot cross a reopened session',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  const before=await runtime.control('ORACLE','oracle');
  await emit(page,'Synthetic confirmed outcome','warning',{persistent:true,key:'engine.completed_refresh'});
  await expect(page.locator('.essential-message')).toHaveText('Synthetic confirmed outcome');
  assert.equal((await api(page,observed.credentials,'/api/session/close',{})).status,200);observed.expectHttpFailure('/api/state',409);
  const code=await page.evaluate(async()=>{try{await(await import('/state.js')).refresh();}catch(error){return error.code;}});assert.equal(code,'session.stale');
  await expect(page.locator('#toast')).not.toBeVisible();await expect(page.locator('#toast-message')).toHaveText('');await expect(page.locator('.essential-notice')).toHaveCount(0);
  await page.locator('.definitive-access button.primary').click();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  await expect(page.locator('#toast')).not.toBeVisible();assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
  await assertClean(page,observed);
 }finally{await v.close();}
});


test('Export and backup errors retain fallback language and clear stale metadata',{timeout:120000},async()=>{
 const fs=require('node:fs');
 const catalogs=Object.fromEntries(['it-IT','en-GB'].map(code=>[code,JSON.parse(fs.readFileSync('web/locales/'+code+'.json','utf8'))]));
 for(const [language,other]of [['it-IT','en-GB'],['en-GB','it-IT']])for(const consumer of ['export','backup']){
  const code=consumer==='export'?'export.not_delivered':'backup.verification_failed',key='errors.'+code,endpoint=consumer==='export'?'/api/export':'/api/backups/download';let missing=true,requests=0;
  const v=await visit(browser,{scenario:'plain',language,beforeVisit:async page=>{
   await page.route('**/locales/'+language+'.json',async route=>{const response=await route.fetch(),catalog=await response.json();if(missing)delete catalog[key];await route.fulfill({response,json:catalog});});
   await page.route('**'+endpoint,route=>{requests++;return route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:{code}})});});
  }}),{page,runtime,observed}=v;
  try{
   const before=await runtime.control('ORACLE','oracle');
   if(consumer==='export'){await page.locator('[data-view=transactions]').click();await page.locator('#export').click();}
   else{await page.locator('[data-view=settings]').click();await page.locator('#profile-backup-download').click();}
   await page.locator('dialog[open] .primary').click();const status=page.locator('dialog[open] p[role=alert]');
   await expect(status).toHaveText(catalogs[other][key]);await expect(status).toHaveAttribute('lang',other);await expect(status).toBeVisible();assert.equal(requests,1);
   missing=false;
   await page.evaluate(async({language,code})=>{
    const {initializeI18n}=await import('/i18n.js'),registry=await(await fetch('/locales/languages.json')).json(),catalogs={};
    for(const item of registry.languages)catalogs[item.code]=await(await fetch('/locales/'+item.code+'.json')).json();
    initializeI18n({catalogs,languages:registry,preference:language,document,navigator,savePreference:async()=>{throw Error('No preferences write in this test');}});
    const dialog=document.querySelector('dialog[open]'),status=dialog.querySelector('p[role=alert]');(await import('/ui.js')).showProblem(dialog,status,{code});
   },{language,code});
   await expect(status).toHaveText(catalogs[language][key]);await expect(status).toHaveAttribute('lang',language);
   await page.evaluate(async()=>{const dialog=document.querySelector('dialog[open]');(await import('/ui.js')).showProblem(dialog,dialog.querySelector('p[role=alert]'),new Error('<img src=x onerror=alert(1)> private'));});
   await expect(status).toHaveText(catalogs[language]['errors.engine.failed']);assert.equal(await status.locator('img').count(),0);
   await page.evaluate(async()=>{const dialog=document.querySelector('dialog[open]');(await import('/ui.js')).showProblem(dialog,dialog.querySelector('p[role=alert]'),{messageKey:'common.delete_named_question',messageParams:{name:'<img src=x> & literal'}});});
   await expect(status).toContainText('<img src=x> & literal');assert.equal(await status.locator('img').count(),0);
   await page.evaluate(async()=>{const dialog=document.querySelector('dialog[open]');(await import('/ui.js')).showProblem(dialog,dialog.querySelector('p[role=alert]'),{code:'action.cancelled'});});
   await expect(status).toHaveText('');await expect(status).toBeHidden();assert.equal(await status.getAttribute('lang'),null);assert.equal(requests,1);
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);assert.deepEqual(observed.errors,[]);assert.deepEqual(await page.evaluate(()=>globalThis.__cspViolations),[]);
  }finally{await v.close();}
 }
});


test('Coexistence: independent outcomes, repeated text, critical errors and ordinary timers',async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language,width:language==='it-IT'?320:1440,height:language==='it-IT'?236:1000}),{page,runtime,observed}=v;
  try{
   const oracle=await runtime.control('ORACLE','oracle');
   await page.clock.install({time:new Date('2026-11-28T12:00:00Z')});
   await page.clock.pauseAt(new Date('2026-11-28T12:00:01Z'));
   await page.mouse.move(0,0);
   await emit(page,'Synthetic earlier critical','error');
   for(const [text,type]of [['Synthetic independent','success'],['Synthetic independent','success'],['Synthetic backup warning','warning'],['Synthetic refresh detail','info']])await emit(page,text,type,{persistent:true});
   await expect(page.locator('.essential-notice')).toHaveCount(5);
   await page.evaluate(async()=>{const ui=await import('/ui.js');ui.notifyError({code:'engine.uncertain'});ui.notifyError({code:'files.invalid_download'});});
   await expect(page.locator('#global-error')).toHaveAttribute('role','alert');
   await page.locator('[data-view=settings]').click();await expect(page.locator('.essential-notice')).toHaveCount(7);
   await page.clock.runFor(9001);await expect(page.locator('.essential-notice')).toHaveCount(7);
   await expect(page.locator('.essential-message').filter({hasText:'Synthetic independent'})).toHaveCount(2);
   for(const[type,delay]of [['success',4000],['info',5000],['warning',8000]]){
    await emit(page,'Synthetic ordinary '+type,type);
    await page.clock.runFor(delay-1);
    await expect(page.locator('#toast')).toBeVisible();
    await page.clock.runFor(1);
    await expect(page.locator('#toast')).not.toBeVisible();
    await expect(page.locator('.essential-notice')).toHaveCount(7);
   }
   const count=await page.locator('.essential-notice').count();
   await page.evaluate(()=>{window.heldNotice=document.querySelector('.essential-notice');window.heldMessage=window.heldNotice.querySelector('.essential-message');});
   await page.locator('.essential-notice .toast-close').first().focus();await page.keyboard.press('Enter');
   await expect(page.locator('.essential-notice')).toHaveCount(count-1);
   assert.equal(await page.evaluate(()=>!window.heldNotice.textContent&&!window.heldMessage.textContent),true);
   await expect(page.locator('.essential-notice .toast-close').first()).toBeFocused();
   assert.deepEqual(await runtime.control('ORACLE','oracle'),oracle);await assertClean(page,observed);
  }finally{await v.close();}
 }
});

test('Coexistence: native modal scroll, keyboard close and synchronous revocation',async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language,width:320,height:236}),{page,runtime,observed}=v;
  try{
   const oracle=await runtime.control('ORACLE','oracle');
   for(let i=0;i<6;i++)await emit(page,'Synthetic active outcome '+i,'warning',{persistent:true});
   await page.locator('[data-view=transactions]').click();await page.locator('#new-movement').click();
   await expect(page.locator('#edit-form > .essential-notices')).toBeVisible();
   await page.evaluate(async()=>(await import('/ui.js')).pending(document.getElementById('edit-dialog'),true));
   for(const close of await page.locator('.essential-notice .toast-close').all())await expect(close).toBeEnabled();
   await expect(page.locator('#edit-amount')).toBeDisabled();
   await page.evaluate(async()=>(await import('/ui.js')).pending(document.getElementById('edit-dialog'),false));
   for(let i=0;i<6;i++){
    const close=page.locator('.essential-notice .toast-close').nth(i);
    await close.focus();
    await page.keyboard.press('Tab');
    await page.keyboard.press('Shift+Tab');
    await expect(close).toBeInViewport();
    assert.ok(await close.getAttribute('aria-label'));
    assert.notEqual(await close.evaluate(e=>getComputedStyle(e).outlineStyle),'none');
   }
   await page.locator('#edit-amount').focus();await expect(page.locator('#edit-amount')).toBeInViewport();
   await page.locator('#close-edit').click();await expect(page.locator('main > .essential-notices')).toBeVisible();
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
   await page.evaluate(()=>{window.oldMessages=[...document.querySelectorAll('.essential-message')];});
   const cleared=await page.evaluate(async()=>{(await import('/profiles.js')).sessionLost();return window.oldMessages.every(n=>n.textContent==='')&&document.querySelectorAll('.essential-notice').length===0;});
   assert.equal(cleared,true,'Revocation clears held DOM synchronously');
   await page.locator('.definitive-access button.primary').click();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
   await emit(page,'Synthetic new session','info',{persistent:true});
   await expect(page.locator('.essential-message')).toHaveText('Synthetic new session');
   assert.deepEqual(await runtime.control('ORACLE','oracle'),oracle);await assertClean(page,observed);
  }finally{await v.close();}
 }
});


test('Coexistence GAP A2 A3 A4: real handlers retain injected warnings and refresh errors',async()=>{
 for(const language of ['it-IT','en-GB'])for(const accessKind of ['unknown','warnings']){
  const c=require('../web/locales/'+language+'.json');
  const v=await visit(browser,{scenario:'plain',language,beforeVisit:async page=>{
   await page.route('**/api/public/open',async route=>{const response=await route.fetch(),json=await response.json();assert.equal(Boolean(json.access),true);json.access.backup_due=accessKind==='unknown'?null:false;json.access.warnings=accessKind==='warnings'?['synthetic']:[];await route.fulfill({response,json});});
  }}),{page,runtime,observed}=v;
  try{
   const oracle=await runtime.control('ORACLE','oracle');
   const accessKey=accessKind==='unknown'?'backups.automatic.due_unknown':'profiles.access.opened_with_warnings';
   await expect(page.locator('.essential-message')).toHaveText(c[accessKey]);
   await page.route('**/api/backups/download',async route=>{const response=await route.fetch();await route.fulfill({response,headers:{...response.headers(),'x-pecunia-warnings':'["synthetic"]'}});});
   await page.locator('[data-view=settings]').click();await page.locator('#profile-backup-download').click();
   const downloaded=page.waitForEvent('download');await page.locator('dialog[open] .primary').click();await downloaded;
   await expect(page.locator('dialog[open]')).toHaveCount(0);await expect(page.locator('.essential-message').last()).toHaveText(c['backups.automatic.status.warnings']);
   await page.locator('[data-view=dashboard]').click();observed.expectHttpFailure('/api/state',400);
   await page.route('**/api/state?**',route=>route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:{code:'data.invalid'}})}));
   let count=2;
   for(const id of ['dashboard-year','dashboard-month','dashboard-group','include-planned']){
    await page.locator('#'+id).dispatchEvent('change');await expect(page.locator('.essential-notice')).toHaveCount(++count);
    await expect(page.locator('.essential-message').last()).toHaveText(c['errors.data.invalid']);await expect(page.locator('.essential-notice').last()).toHaveAttribute('data-type','info');
   }
   await page.clock.install({time:new Date('2026-11-28T12:00:00Z')});await page.clock.pauseAt(new Date('2026-11-28T12:00:01Z'));await page.mouse.move(0,0);await page.clock.runFor(9001);
   await expect(page.locator('.essential-notice')).toHaveCount(6);assert.deepEqual(await runtime.control('ORACLE','oracle'),oracle);await assertClean(page,observed);
  }finally{await v.close();}
 }
});

test('Coexistence GAP A1: safe post-revocation outcomes and obsolete replies cannot cross login',{timeout:120000},async()=>{
 for(const language of ['it-IT','en-GB'])for(const outcome of ['rejected','postcondition_failed','unverified']){
  const c=require('../web/locales/'+language+'.json'),v=await visit(browser,{scenario:'journal-plain',language}),{page,runtime,observed}=v;
  try{
   const oracle=await runtime.control('ORACLE','oracle');
   await page.route('**/api/profile/maintenance',async route=>{
    assert.equal((await api(page,observed.credentials,'/api/session/close',{})).status,200);
    await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({result:{outcome,session_available:false}})});
   });
   const d=page.getByRole('dialog').filter({has:page.getByRole('heading',{name:c['backups.maintenance.title'],exact:true})});
   await d.getByRole('button',{name:c['backups.maintenance.run'],exact:true}).click();
   const key=outcome==='rejected'?'backups.maintenance.rejected':outcome==='postcondition_failed'?'backups.maintenance.verification_failed':'backups.maintenance.unverified';
   await expect(page.locator('body')).toHaveClass(/definitive-locked/);await expect(page.locator('.definitive-access .essential-message')).toHaveText(c[key]);
   assert.equal(await page.locator('.essential-message').evaluate(e=>e.textContent.includes('Alba')),false);
   await page.clock.install({time:new Date('2026-11-28T12:00:00Z')});await page.clock.pauseAt(new Date('2026-11-28T12:00:01Z'));await page.mouse.move(0,0);await page.clock.runFor(9001);
   await expect(page.locator('.essential-message')).toHaveText(c[key]);
   await page.locator('.definitive-access button.primary').click();
   await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
   await expect(page.locator('.essential-notice')).toHaveCount(0);
   assert.equal(observed.calls.filter(x=>x.path==='/api/profile/maintenance').length,1);assert.deepEqual(await runtime.control('ORACLE','oracle'),oracle);await assertClean(page,observed);
  }finally{await v.close();}
 }
 for(const phase of ['reply','bootstrap']){
  const c=require('../web/locales/it-IT.json'),v=await visit(browser,{scenario:'journal-plain'}),{page,runtime,observed}=v;let release,reached;
  const gate=new Promise(resolve=>release=resolve),arrived=new Promise(resolve=>reached=resolve);let finishReply;const replyFinished=new Promise(resolve=>finishReply=resolve);
  try{
   const oracle=await runtime.control('ORACLE','oracle');let held=false;
   if(phase==='bootstrap')await page.route('**/api/public/bootstrap',async route=>{if(held){await route.continue();return;}held=true;const response=await route.fetch();reached();await gate;await route.fulfill({response});finishReply();});
   await page.route('**/api/profile/maintenance',async route=>{
    assert.equal((await api(page,observed.credentials,'/api/session/close',{})).status,200);
    if(phase==='reply'){reached();await gate;}
    await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({result:{outcome:'postcondition_failed',session_available:false}})});if(phase==='reply')finishReply();
   });
   const d=page.getByRole('dialog').filter({has:page.getByRole('heading',{name:c['backups.maintenance.title'],exact:true})});
   await d.getByRole('button',{name:c['backups.maintenance.run'],exact:true}).click();await arrived;
   await page.evaluate(async()=>(await import('/profiles.js')).sessionLost());
   await page.locator('.definitive-access button.primary').click();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
   await emit(page,'Synthetic current session outcome','info',{persistent:true});release();
   // Drain the controlled old reply and its async continuation without sleeps.
   await replyFinished;await page.evaluate(()=>new Promise(resolve=>setTimeout(resolve,0)));
   await expect(page.locator('.essential-message')).toHaveText('Synthetic current session outcome');await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
   assert.deepEqual(await runtime.control('ORACLE','oracle'),oracle);await assertClean(page,observed);
  }finally{release();await v.close();}
 }
});


test('Coexistence GAP A5: native deletion counts persist independently without financial changes',{timeout:120000},async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language}),{page,runtime,observed}=v;
  try{
   await modelDraft(page,'Synthetic timing model');await page.locator('#apply-model-editor').click();await expect(page.locator('#model-editor-dialog')).not.toBeVisible();await dismiss(page);
   await page.locator('#add-rule').click();await page.locator('.rule-row').last().locator('.rule-contains').fill('Synthetic timing rule');
   await page.locator('.rule-row').last().locator('.rule-category').selectOption({label:'Synthetic Category'});
   await page.locator('.rule-row').last().locator('[data-save-rule]').click();await expect(page.locator('#delete-all-rules')).toBeEnabled();
   const before=await runtime.control('ORACLE','oracle');assert.equal(before.rules.length,1);assert.equal(before.models.length,1);
   let expected=0;
   for(const section of ['rules','models','categories']){
    const count=before[section].length;
    await page.locator('#delete-all-'+section).click();const d=page.locator('#delete-'+section+'-dialog');await expect(d).toBeVisible();
    await d.locator('input[type=checkbox]').check();await d.locator('.primary').click();await expect(d).not.toBeVisible();
    const text=await page.evaluate(async({section,count})=>(await import('/i18n.js')).I18n.present(section+'.delete_all.done',{count}).text,{section,count});
    await expect(page.locator('.essential-message').last()).toHaveText(text);await expect(page.locator('.essential-notice')).toHaveCount(++expected);
    const after=await runtime.control('ORACLE','oracle');assert.equal(after[section].length,0);assert.equal(after.revision,before.revision+expected);
    assert.deepEqual(after.products,before.products);assert.deepEqual(after.groups,before.groups);assert.deepEqual(after.planned,before.planned);assert.deepEqual(after.matches,before.matches);
    if(section!=='categories')assert.deepEqual(after.transactions,before.transactions);
    else{
     // Native ON DELETE SET NULL increments change_count for each changed classification.
     const financial=rows=>rows.map(row=>Object.fromEntries(Object.entries(row).filter(([key])=>!key.includes('category')&&key!=='change_count')));
     assert.deepEqual(financial(after.transactions),financial(before.transactions));assert.ok(after.transactions.every(row=>row.category_id===null));
     for(const row of after.transactions){const previous=before.transactions.find(old=>old.id===row.id);assert.equal(row.change_count,previous.change_count+(previous.category_id===null?0:1));}
    }
    assert.equal(after.integrity,'ok');assert.deepEqual(after.foreign_keys,[]);
   }
   await page.clock.install({time:new Date('2026-11-28T12:00:00Z')});
   await page.clock.pauseAt(new Date('2026-11-28T12:00:01Z'));
   await page.mouse.move(0,0);
   await page.clock.runFor(9001);
   await expect(page.locator('.essential-notice')).toHaveCount(3);
   await assertClean(page,observed);
  }finally{await v.close();}
 }
});


test('Coexistence: active outcomes expose native live roles and named close controls',async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language,width:320,height:236}),{page,observed}=v;
  try{
   for(const type of ['success','warning','info','error'])await emit(page,'Synthetic accessible '+type,type,{persistent:true});
   const cdp=await page.context().newCDPSession(page),tree=await cdp.send('Accessibility.getFullAXTree');
   assert.ok(tree.nodes.filter(n=>!n.ignored&&n.role?.value==='status').length>=3);assert.ok(tree.nodes.some(n=>!n.ignored&&n.role?.value==='alert'));
   const label=await page.locator('.essential-notice .toast-close').first().getAttribute('aria-label');
   assert.ok(tree.nodes.filter(n=>!n.ignored&&n.role?.value==='button'&&n.name?.value===label).length>=4);await cdp.detach();
   assert.equal(await page.locator('.essential-notices').getAttribute('aria-live'),null,'No enclosing live region that repeats the entire set');
   await page.emulateMedia({forcedColors:'active'});
   for(const node of await page.locator('.essential-notice').all())assert.ok(await node.evaluate(e=>{const s=getComputedStyle(e);return parseFloat(s.borderTopWidth)>=1&&s.color!==s.backgroundColor;}));
   await assertClean(page,observed);
  }finally{await v.close();}
 }
});


test('Coexistence: closing the last outcome during pending keeps focus in the native dialog',async()=>{
 const v=await visit(browser,{scenario:'plain',width:320,height:236}),{page,observed}=v;
 try{
  await page.locator('[data-view=transactions]').click();await page.locator('#new-movement').click();
  await emit(page,'Synthetic pending outcome','info',{persistent:true});
  await page.evaluate(async()=>(await import('/ui.js')).pending(document.getElementById('edit-dialog'),true));
  await page.locator('.essential-notice .toast-close').focus();await page.keyboard.press('Enter');
  await expect(page.locator('.essential-notice')).toHaveCount(0);
  assert.equal(await page.evaluate(()=>{const e=document.activeElement;return e.closest('#edit-dialog')!==null&&!e.disabled&&e.getClientRects().length>0;}),true,'Focus remains on a visible enabled target inside the native dialog');
  await page.evaluate(async()=>(await import('/ui.js')).pending(document.getElementById('edit-dialog'),false));
  await page.locator('#close-edit').click();await assertClean(page,observed);
 }finally{await v.close();}
});

test('Contextual errors: a repeated reread shows one error in place; correction, closing and completion remove it',async()=>{
 const fs=require('node:fs');
 for(const language of ['it-IT','en-GB']){
  const c=JSON.parse(fs.readFileSync('web/locales/'+language+'.json','utf8')),header=c['errors.import.header_invalid'];
  const v=await visit(browser,{scenario:'plain',language}),{page,observed}=v;
  const editorError=page.locator('#model-editor-error'),essential=page.locator('.essential-notice');
  const reread=async row=>{
   await page.locator('#model-preview-header').fill(row);await page.locator('#model-preview-reinspect').click();
   await expect(page.locator('#model-preview-reinspect')).toBeEnabled();
  };
  observed.expectHttpFailure('/api/import/inspect',400);
  try{
   await modelDraft(page,'Synthetic Corrected Model');
   for(let attempt=0;attempt<3;attempt++){
    await reread('9');
    await expect(editorError).toBeVisible();await expect(editorError).toHaveText(header);await expect(editorError).toHaveAttribute('role','alert');
    await expect(page.getByText(header,{exact:true})).toHaveCount(1);await expect(essential).toHaveCount(0);
   }
   await reread('1');await expect(editorError).toBeHidden();await expect(essential).toHaveCount(0);
   // Closing the editor is closing the error's context: nothing is left on the page or in the next editor.
   await reread('9');await expect(editorError).toHaveText(header);
   await page.locator('#cancel-model-editor').click();await expect(page.locator('#model-editor-dialog')).not.toBeVisible();
   await expect(essential).toHaveCount(0);await expect(page.getByText(header,{exact:true})).toBeHidden();
   await modelDraft(page,'Synthetic Corrected Model');await expect(editorError).toBeHidden();await expect(essential).toHaveCount(0);
   await reread('9');await expect(editorError).toHaveText(header);
   await reread('1');
   for(const [key,value]of Object.entries({date:'1',amount:'2',description:'3',currency:'4'}))await page.selectOption('#model-preview-map-'+key,value);
   await page.locator('#apply-model-editor').click();await expect(page.locator('#model-editor-dialog')).not.toBeVisible();
   await expect(page.locator('#toast')).toHaveAttribute('data-type','success');
   await expect(essential).toHaveCount(0);await expect(page.getByText(header,{exact:true})).toBeHidden();
   await assertClean(page,observed);
  }finally{await v.close();}
 }
});

test('Lasting outcomes survive clearing and editors; ordinary errors are replaced, not copied; no empty notice',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,observed}=v;
 const c=JSON.parse(require('node:fs').readFileSync('web/locales/it-IT.json','utf8'));
 const messages=page.locator('.essential-notice .essential-message');
 const ui=(name,...values)=>page.evaluate(async({name,values})=>(await import('/ui.js'))[name](...values),{name,values});
 try{
  // An independent outcome follows the open editor; the editor's own save must not use it as its alert region.
  await emit(page,'Synthetic independent outcome','error',{persistent:true});
  await modelDraft(page,'Synthetic Lasting Model');await expect(page.locator('#model-editor-dialog .essential-notices')).toBeVisible();
  await page.locator('#apply-model-editor').click();await expect(page.locator('#model-editor-dialog')).not.toBeVisible();
  await expect(messages).toHaveText(['Synthetic independent outcome']);await expect(messages).toBeVisible();
  // An uncertain outcome is kept when its region is cleared; an ordinary error is not.
  await ui('notifyError',{code:'engine.uncertain'});await expect(page.locator('#global-error')).toHaveText(c['errors.engine.uncertain']);
  await ui('clearError');await expect(page.locator('#global-error')).toBeHidden();
  await expect(messages).toHaveText(['Synthetic independent outcome',c['errors.engine.uncertain']]);
  await ui('notifyError',{code:'files.invalid_download'});await ui('notifyError',{code:'files.invalid_download'});
  await expect(page.locator('#global-error')).toHaveText(c['errors.files.invalid_download']);
  await ui('notifyError',{code:'data.invalid'});await expect(page.locator('#global-error')).toHaveText(c['errors.data.invalid']);
  await ui('clearError');await expect(page.locator('#global-error')).toBeHidden();
  await expect(messages).toHaveText(['Synthetic independent outcome',c['errors.engine.uncertain']]);
  // An independent operation's outcome marked as lasting, such as the automatic backup at access, is kept too.
  await ui('showNotice','Synthetic independent failure','global-error','error',{lasting:true});
  await ui('clearError');await expect(page.locator('#global-error')).toBeHidden();
  await expect(messages).toHaveText(['Synthetic independent outcome',c['errors.engine.uncertain'],'Synthetic independent failure']);
  for(const message of await messages.all())await expect(message).toBeVisible();
  await assertClean(page,observed);
 }finally{await v.close();}
});
