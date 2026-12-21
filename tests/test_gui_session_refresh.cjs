/* Real isolated runtimes. Credentials stay in memory; assertions never print them. */
'use strict';
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {visit,start,watch,api,ready,PASSWORD,assertClean}=require('./gui_preview/runtime.cjs');
const {readFileSync}=require('node:fs');
const refusedTitle=JSON.parse(readFileSync('web/locales/it-IT.json','utf8'))['app.single_interface.title'];
// Requests a page refused the single operational interface may make: nothing that reads or changes a profile.
const REFUSED_PAGE_ROUTES=['/api/public/handshake','/api/public/bootstrap','/api/public/interface'];
async function refused(page,observed){
 await expect(page.getByRole('heading',{level:1,name:refusedTitle})).toBeVisible();
 await expect(page.locator('#metrics')).toBeEmpty();
 assert.equal(observed.calls.some(c=>!REFUSED_PAGE_ROUTES.includes(c.path)),false);
}
let browser;before(async()=>{browser=await chromium.launch();});after(async()=>{await browser?.close();});
const key='pecunia.session';
async function open(v){
 await v.page.locator('[name=unlock]').fill(PASSWORD);await v.page.locator('.definitive-access button.primary').click();
 await expect(v.page.locator('body')).not.toHaveClass(/definitive-locked/);
}
const record=page=>page.evaluate(k=>JSON.parse(sessionStorage.getItem(k)),key);
async function reload(v){await v.page.reload();await expect(v.page.locator('body')).not.toHaveClass(/definitive-locked/);}

test('Refresh restores three routes and only minimal session metadata, without replay or revision changes',async()=>{
 const v=await visit(browser,{scenario:'protected'}),{page,observed}=v;
 try{
  await open(v);const before=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  for(const route of ['dashboard','transactions','settings']){
   await page.locator('[data-view='+route+']').click();const saved=await record(page);
   assert.deepEqual(Object.keys(saved).sort(),['activity','instance','profile','route','session']);
   assert.equal(saved.profile===before.profile.id,true);assert.equal(saved.route,route);
   const calls=observed.calls.length;await reload(v);
   assert.equal(await page.evaluate(()=>location.hash),'#'+route);
   assert.equal((await record(page)).activity,saved.activity);
   assert.equal(observed.calls.slice(calls).some(c=>['/api/public/open','/api/public/profiles/create','/api/backups/auto/run','/api/session/activity'].includes(c.path)),false);
  }
  await page.evaluate(async()=>{(await import('/ui.js')).modal('profiles.create.title','profiles.create.description',p=>{
   const input=document.createElement('input');input.value='Synthetic unsaved draft';p.append(input);
  });});
  await reload(v);await expect(page.locator('dialog[open]')).toHaveCount(0);
  assert.equal(await page.evaluate(()=>document.body.textContent.includes('Synthetic unsaved draft')),false);
  assert.equal((await api(page,observed.credentials,'/api/state?year=2026')).body.state.revision,before.revision);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Native session deadline is unchanged by repeated reload and expires at the exact boundary',async()=>{
 const v=await visit(browser,{scenario:'protected'}),{page,observed,runtime}=v;
 try{
  await open(v);const minutes=(await api(page,observed.credentials,'/api/state?year=2026')).body.state.lock_minutes;
  const credentials={...observed.credentials},limit=minutes*60;
  assert.equal(await runtime.control('SESSION_ELAPSED '+(limit-1),'elapsed'),true);
  await reload(v);await reload(v);
  assert.equal(await runtime.control('SESSION_ELAPSED '+(limit-.001),'elapsed'),true);
  // Each reload claims a new operational interface: the session under test is the copied one, the interface current.
  credentials.interface=observed.credentials.interface;
  assert.equal((await api(page,credentials,'/api/state?year=2026')).status,200);
  assert.equal(await runtime.control('SESSION_ELAPSED '+limit,'elapsed'),true);
  observed.expectHttpFailure('/api/state',409);
  assert.equal((await api(page,credentials,'/api/state?year=2026')).status,409);
  await page.reload();await expect(page.locator('.definitive-access')).toBeVisible();
  assert.equal(await record(page),null);await expect(page.locator('#transactions-body')).toBeEmpty();
 }finally{await v.close();}
});

test('Real activity after passive recovery still extends the native deadline',async()=>{
 const v=await visit(browser,{scenario:'protected'}),{page,observed,runtime}=v;
 try{
  await open(v);const limit=(await api(page,observed.credentials,'/api/state?year=2026')).body.state.lock_minutes*60;
  await runtime.control('SESSION_ELAPSED '+(limit-1),'elapsed');await reload(v);
  const response=page.waitForResponse(r=>r.url().endsWith('/api/session/activity'));
  await page.locator('[data-view=transactions]').click();await response;
  assert.equal(await runtime.control('SESSION_ELAPSED '+(limit+1),'elapsed'),false);
  assert.equal((await api(page,observed.credentials,'/api/state?year=2026')).status,200);
 }finally{await v.close();}
});

test('Malformed, mismatched and revoked records never reveal a profile; unknown routes fall back',async()=>{
 const v=await visit(browser,{scenario:'protected'}),{page,observed}=v;
 try{
  await open(v);const saved=await record(page),credentials={...observed.credentials};
  for(const bad of ['{',JSON.stringify({...saved,instance:'0'.repeat(64)}),JSON.stringify({...saved,profile:'0'.repeat(32)}),JSON.stringify({...saved,activity:Date.now()+1e12}),JSON.stringify({...saved,extra:'refused'})]){
   await page.evaluate(({key,bad})=>sessionStorage.setItem(key,bad),{key,bad});await page.reload();
   await expect(page.locator('.definitive-access')).toBeVisible();await expect(page.locator('#metrics')).toBeEmpty();
  }
  await page.evaluate(({key,saved})=>{sessionStorage.setItem(key,JSON.stringify(saved));location.hash='not-a-route';},{key,saved});
  await reload(v);assert.equal(await page.evaluate(()=>location.hash),'#dashboard');
  credentials.interface=observed.credentials.interface;
  assert.equal((await api(page,credentials,'/api/session/close',{})).status,200);
  observed.expectHttpFailure('/api/state',409);
  await page.evaluate(({key,saved})=>sessionStorage.setItem(key,JSON.stringify(saved)),{key,saved});await page.reload();
  await expect(page.locator('.definitive-access')).toBeVisible();assert.equal(await record(page),null);
 }finally{await v.close();}
});

test('Denied writes or removals keep memory access usable but never authorize a stale recovery',async()=>{
 for(const method of ['setItem','removeItem','getItem']){
  const v=await visit(browser,{scenario:'protected',beforeVisit:async page=>page.addInitScript(({key,method})=>{
   const original=Storage.prototype[method];Storage.prototype[method]=function(k,...args){if(k===key)throw new DOMException('Synthetic denied','SecurityError');return original.call(this,k,...args);};
  },{key,method})});
  try{
   await open(v);await v.page.locator('[data-view=settings]').click();
   if(method==='removeItem'){
    await api(v.page,v.observed.credentials,'/api/session/close',{});v.observed.expectHttpFailure('/api/state',409);
   }
   await v.page.reload();
   if(method==='removeItem'||method==='setItem'||method==='getItem')await expect(v.page.locator('.definitive-access')).toBeVisible();
   await expect(v.page.locator('#metrics')).toBeEmpty();
  }finally{await v.close();}
 }
});

// A duplicated tab copies sessionStorage. While the original page holds the single operational interface the copy is
// refused before it reads anything; once the original closes, the copied record recovers only the current authority,
// and an invalidation still cancels a recovery in flight.
test('Copied tab records are refused while the page is open, then recover only current authority; invalidation cancels an in-flight recovery',async()=>{
 const v=await visit(browser,{scenario:'protected'});let tab;
 const seed=({key,saved})=>{sessionStorage.setItem('pecunia.instance',saved.instance);sessionStorage.setItem(key,JSON.stringify(saved));};
 try{
  await open(v);const saved=await record(v.page);
  const copied=await v.context.newPage(),copiedObserved=watch(copied);
  try{
   await copied.addInitScript(seed,{key,saved});
   await copied.goto(new URL('/#settings',v.runtime.url).href);
   await refused(copied,copiedObserved);
  }finally{await copied.close();}
  assert.equal((await api(v.page,v.observed.credentials,'/api/state?year=2026')).status,200);
  await v.page.close();
  tab=await v.context.newPage();const observed=watch(tab);
  await tab.addInitScript(seed,{key,saved});
  let release,seen;const arrived=new Promise(r=>seen=r),held=new Promise(r=>release=r);
  await tab.route('**/api/state?*',async route=>{const response=await route.fetch();seen();await held;await route.fulfill({response});});
  const navigation=tab.goto(new URL('/#transactions',v.runtime.url).href);await arrived;
  const credentials={...observed.credentials};assert.equal(credentials.session===saved.session,true);
  assert.equal((await api(tab,credentials,'/api/session/close',{})).status,200);
  await tab.evaluate(async previous=>{const channel=new BroadcastChannel('pecunia.runtime');channel.postMessage({kind:'invalidate',previous,sender:'synthetic-test'});channel.close();},saved.session);
  await expect(tab.locator('.definitive-access')).toBeVisible();const delivered=tab.waitForResponse(r=>r.url().includes('/api/state?'));release();await delivered;await navigation;
  await expect(tab.locator('#metrics')).toBeEmpty();
  assert.equal(await record(tab),null);assert.equal(observed.errors.length,0);
 }finally{await tab?.close();await v.close();}
});

test('Completely unavailable sessionStorage preserves current-page login and fails closed on reload',async()=>{
 const v=await visit(browser,{scenario:'protected',beforeVisit:async page=>page.addInitScript(()=>{
  for(const name of ['getItem','setItem','removeItem'])Storage.prototype[name]=()=>{throw new DOMException('Synthetic storage denial','SecurityError');};
 })});
 try{
  await open(v);await v.page.reload();await expect(v.page.locator('body')).toHaveClass(/definitive-locked/);
  await expect(v.page.locator('#metrics')).toBeEmpty();
  assert.equal(v.observed.errors.length,0);
 }finally{await v.close();}
});

test('A restarted native runtime rejects a previous instance record, even on a simulated reused origin',async()=>{
 const first=await visit(browser,{scenario:'protected'});let saved;
 try{await open(first);saved=await record(first.page);}finally{await first.close();}
 const v=await visit(browser,{scenario:'protected',beforeVisit:async page=>page.addInitScript(({key,saved})=>{if(!sessionStorage.getItem(key))sessionStorage.setItem(key,JSON.stringify(saved));},{key,saved})});
 try{
  await expect(v.page.locator('.definitive-access')).toBeVisible();assert.equal(await record(v.page),null);
  assert.equal(v.observed.calls.some(c=>c.path==='/api/state'),false);
  await open(v);const current=await record(v.page);
  await v.page.evaluate(({key,saved,current})=>sessionStorage.setItem(key,JSON.stringify({...saved,instance:current.instance})),{key,saved,current});
  v.observed.expectHttpFailure('/api/state',409);await v.page.reload();await expect(v.page.locator('.definitive-access')).toBeVisible();
  await open(v);await reload(v);
 }finally{await v.close();}
});

// The former handoff of a session to a second tab over BroadcastChannel no longer exists: a second page, even of the
// same instance, is refused. A real profile change on the operating page revokes the previous session and clears its
// transient search, and the refused page never shows data.
test('A second page is refused across a real profile change, which revokes the previous session and its transient search',async()=>{
 const v=await visit(browser,{scenario:'protected'});let tab;
 try{
  await open(v);const saved=await record(v.page);
  tab=await v.context.newPage();const observed=watch(tab);
  await tab.addInitScript(instance=>sessionStorage.setItem('pecunia.instance',instance),saved.instance);
  await tab.goto(new URL('/#transactions',v.runtime.url).href);
  await refused(tab,observed);assert.equal(await record(tab),null);
  await v.page.reload();await expect(v.page.locator('body')).not.toHaveClass(/definitive-locked/);
  await v.page.locator('[data-view=settings]').click();
  const search=v.page.locator('#category-search');
  await search.fill('First tab synthetic query');
  await expect(search).toHaveValue('First tab synthetic query');
  assert.equal(await v.page.evaluate(()=>JSON.stringify(sessionStorage).includes('synthetic query')||JSON.stringify(localStorage).includes('synthetic query')||location.href.includes('synthetic%20query')),false);
  await v.page.getByRole('button',{name:'Nuovo profilo',exact:true}).click();
  const dialog=v.page.locator('.definitive-onboarding-dialog');
  await dialog.locator('[name=name]').fill('Synthetic Next');await dialog.locator('button.primary').click();
  await expect(dialog).toHaveCount(0);
  // Adopting the new session closes the dialog and forgets the previous session reference at once; the new reference
  // is written only when the new profile's authoritative state has loaded. The closed dialog is therefore not the end
  // of the change: wait for the new profile on screen, then require the reference of exactly this session and profile.
  await ready(v.page,'Synthetic Next');
  const next=await record(v.page),current=(await api(v.page,v.observed.credentials,'/api/state?year=2026')).body.state.profile.id;
  assert.notEqual(next,null,'The new session reference is saved once the new profile is shown');
  assert.equal(next.session!==saved.session&&next.session===v.observed.credentials.session,true);
  assert.equal(next.profile!==saved.profile&&next.profile===current,true);
  await refused(tab,observed);assert.equal(await record(tab),null);
  await v.page.locator('[data-view=settings]').click();
  await expect(search).toHaveValue('');
  await expect(v.page.locator('#category-search-status')).toHaveText('Non ci sono ancora categorie.');
  v.observed.expectHttpFailure('/api/state',409);
  const previous=await api(v.page,{instance:saved.instance,session:saved.session,interface:v.observed.credentials.interface},'/api/state?year=2026');
  assert.equal(previous.status,409);assert.equal(previous.body.error.code.startsWith('session.'),true);
 }finally{await tab?.close();await v.close();}
});
