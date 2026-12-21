"use strict";
// Run the real loopback runtime and native SQLCipher against private synthetic instances.
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {spawn}=require('node:child_process');
const {mkdirSync,writeFileSync,readFileSync}=require('node:fs');
const {resolve,join}=require('node:path');
const {randomUUID}=require('node:crypto');
const {chromium,expect}=require('playwright/test');
const evidence=resolve(process.env.PECUNIA_GUI_EVIDENCE||'.local/gui-runtime-evidence');
mkdirSync(evidence,{recursive:true});
const catalogIt=JSON.parse(readFileSync('web/locales/it-IT.json','utf8'));
const catalogEn=JSON.parse(readFileSync('web/locales/en-GB.json','utf8'));
let browser;
// These workflows read Italian catalogue text over instances without a saved language: an unsaved preference is
// System, which follows the browser, so every context declares an Italian browser.
const italianContext=(options={})=>browser.newContext({locale:'it-IT',...options});

before(async()=>{browser=await chromium.launch();});
after(async()=>{await browser?.close();});
async function runtime(directory,seed=false,second=false,missing=false,accounting=false,protectedAccounting=false){
  const process=spawn(resolve('.venv/Scripts/python.exe'),['-B','-E','-s','-m','tests.gui_runtime_worker',directory,...(seed?['--seed']:[]),...(second?['--second']:[]),...(missing?['--missing']:[]),...(accounting?['--accounting']:[]),...(protectedAccounting?['--accounting-protected']:[])],{windowsHide:true,stdio:['pipe','pipe','pipe']});
  const exited=new Promise(ok=>process.once('exit',code=>ok(code)));let out='',error='',credentialFailureExpected=false;process.stderr.on('data',b=>error+=b);
  const url=await new Promise((ok,no)=>{const timer=setTimeout(()=>no(Error('Real runtime did not publish its launch URL')),15000);process.stdout.on('data',b=>{out+=b;const line=out.split('\n')[0];try{const value=JSON.parse(line);clearTimeout(timer);ok(value.url);}catch{}});process.once('exit',code=>{clearTimeout(timer);no(Error('Runtime startup failed: '+code+' '+error));});});
  return {url,process,exited,directory,async control(command,kind){return new Promise((ok,no)=>{let pending='';const timer=setTimeout(()=>{process.stdout.off('data',listener);no(Error('Synthetic control did not reply: '+kind));},15000);const listener=b=>{pending+=b;for(const line of pending.split('\n')){try{const value=JSON.parse(line);if(value.control===kind){clearTimeout(timer);process.stdout.off('data',listener);ok(value.value);return;}}catch{}}};process.stdout.on('data',listener);process.stdin.write(command+'\n');});},expectCredentialFailure(){credentialFailureExpected=true;},async advance(seconds){await new Promise(ok=>{const listener=b=>{if(String(b).includes('advanced')){process.stdout.off('data',listener);ok();}};process.stdout.on('data',listener);process.stdin.write('ADVANCE '+seconds+'\n');});},async stop(){if(process.exitCode===null){process.stdin.end('STOP\n');}assert.equal(await exited,0,'Runtime must stop normally');const lines=error.replaceAll('\0','').trim().split(/\r?\n/).filter(Boolean);if(credentialFailureExpected){assert.ok(lines.every(line=>/ERROR CORE (sqlcipher_page_cipher: hmac check failed for pgno=1|sqlite3Codec: error decrypting page 1 data: 1|sqlcipher_codec_ctx_set_error: 1 lock=0)$/.test(line)),'Only the known native wrong-key diagnostics are permitted');}else assert.equal(error,'','No native stderr diagnostics');}};
}
async function fixture(seed=false,missing=false){return runtime(join(evidence,'instance-'+randomUUID()),seed,false,missing);}
// Each page is watched before its first navigation, so failures during the start are seen too. `errors` collects the
// page's unexpected failures: uncaught JavaScript errors and requests that failed without any HTTP response (transport
// failures). An HTTP error response is not a transport failure: each scenario checks the statuses it expects.
// A transport failure is expected only when the scenario causes it itself:
// - abortInjected(route) fails exactly the intercepted request, with net::ERR_FAILED; another failure, even of the same
//   path or with the same error text, is still reported;
// - expectServerStop() is called just before the action that stops the runtime: from then on a refused connection
//   (net::ERR_CONNECTION_REFUSED, and only that error) is the expected outcome of the page's later requests;
// - the page's claim of the single operational interface (POST /api/public/interface) stays open for the page's whole
//   life, and the page aborts it when it is unloaded: net::ERR_ABORTED is the normal end of that request only.
// `credentials.interface` is the identifier the page itself sends, so an oracle read made from the page is admitted.
// A report names the method, the path (no query or fragment) and the error text; never tokens, headers or bodies.
function watch(page){
 page.addInitScript(()=>{globalThis.__cspViolations=[];addEventListener('securitypolicyviolation',event=>__cspViolations.push(event.violatedDirective+':'+event.blockedURI));});
 const errors=[],calls=[],credentials={},injected=new Set();let serverStopped=false;
 page.on('pageerror',e=>errors.push(e.message));
 page.on('request',r=>{const path=new URL(r.url()).pathname;if(!path.startsWith('/api/'))return;calls.push([r.method(),path]);const h=r.headers();if(h['x-pecunia-token'])credentials.instance=h['x-pecunia-token'];if(h['x-pecunia-session'])credentials.session=h['x-pecunia-session'];if(h['x-pecunia-interface'])credentials.interface=h['x-pecunia-interface'];});
 page.on('requestfailed',request=>{
  const failure=request.failure()?.errorText,url=new URL(request.url());
  const expected=(injected.has(request)&&failure==='net::ERR_FAILED')||(serverStopped&&failure==='net::ERR_CONNECTION_REFUSED')||
   (request.method()==='POST'&&url.pathname==='/api/public/interface'&&failure==='net::ERR_ABORTED');
  if(!expected)errors.push('Unexpected request failure: '+request.method()+' '+(url.protocol.startsWith('http')?url.pathname:url.protocol)+' '+failure);
 });
 return {errors,calls,credentials,
  abortInjected(route){injected.add(route.request());return route.abort('failed');},
  expectServerStop(){serverStopped=true;}};
}
async function api(page,credentials,path,body){return page.evaluate(async({credentials,path,body})=>{const headers={'X-Pecunia-Token':credentials.instance};if(credentials.session)headers['X-Pecunia-Session']=credentials.session;if(credentials.interface)headers['X-Pecunia-Interface']=credentials.interface;const options={headers};if(body!==undefined){options.method='POST';headers['Content-Type']='application/json';options.body=JSON.stringify(body);}const r=await fetch(path,options);return {status:r.status,body:await r.json()};},{credentials,path,body});}
async function visit(page,url){await page.clock.setFixedTime(new Date('2026-11-28T12:00:00Z'));return page.goto(url);}
async function ready(page,name){await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);await expect(page.locator('#definitive-profile .definitive-profile-name')).toHaveText(name);await expect(page.locator('#toast')).toHaveText('');}
// A page refused the single operational interface: its explanation and explicit retry, and never the application.
async function blockedInterface(page,catalog=catalogIt){
 await expect(page.getByRole('heading',{level:1,name:catalog['app.single_interface.title']})).toBeVisible();
 await expect(page.getByText(catalog['app.single_interface.reason'],{exact:true})).toBeVisible();
 await expect(page.getByText(catalog['app.single_interface.instruction'],{exact:true})).toBeVisible();
 await expect(page.getByRole('button',{name:catalog['app.single_interface.retry']})).toBeEnabled();
 await expect(page.locator('body')).toHaveClass(/definitive-locked/);
 await expect(page.locator('#definitive-profile')).toBeHidden();
}
async function open(page,password){if(password!==undefined)await page.locator('.definitive-access input[name=unlock]').fill(password);await page.locator('.definitive-access button.primary').click();}
async function settings(page){await page.locator('[data-view=settings]').click();await expect(page.locator('#definitive-profile')).toBeVisible();}
function profileAction(page,name){return page.locator('#definitive-profile').getByRole('button',{name,exact:true});}
async function dialogSubmit(page){await page.locator('dialog[open] .dialog-footer .primary').click();}
async function shot(page,name){writeFileSync(join(evidence,name+'.json'),JSON.stringify(await page.evaluate(()=>({width:innerWidth,height:innerHeight,dpr:devicePixelRatio,language:document.documentElement.lang,theme:document.documentElement.dataset.theme,month:{label:document.querySelector('#dashboard-month')?.selectedOptions[0]?.textContent,width:document.querySelector('#dashboard-month')?.getBoundingClientRect().width}})),null,2));await page.screenshot({path:join(evidence,name+'.png'),fullPage:false});}
async function overflow(page){assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'No document overflow');}
async function secretsAbsent(page){assert.deepEqual(await page.evaluate(()=>globalThis.__cspViolations),[],'No CSP violation');assert.equal(await page.evaluate(()=>Object.keys(localStorage).some(k=>/token|session|password|profile|draft/i.test(k))),false);const keys=await page.evaluate(()=>Object.keys(sessionStorage));assert.deepEqual(keys.sort(),await page.locator('body').evaluate(e=>e.classList.contains('definitive-locked')?['pecunia.instance']:['pecunia.instance','pecunia.session']));if(keys.includes('pecunia.session'))assert.deepEqual(await page.evaluate(()=>Object.keys(JSON.parse(sessionStorage.getItem('pecunia.session'))).sort()),['activity','instance','profile','route','session']);}

test('Real startup, profile lifecycle, native preferences, avatar and restart', {timeout:120000},async()=>{
 const instance=await fixture();let context=await italianContext({deviceScaleFactor:1.5}),page=await context.newPage();const observed=watch(page);
 try{
  const root=await visit(page,instance.url);
  assert.equal(root.status(),200);
  assert.ok(root.headers()['content-security-policy'].includes("script-src 'self'"));
  assert.ok(!root.headers()['content-security-policy'].includes('unsafe-'));
  await expect(page.locator('.definitive-access input[name=name]')).toBeVisible();
  await shot(page,'first-profile-it-light-dpr15');
  assert.equal(new URL(page.url()).hash,'');
  assert.equal((await page.content()).includes(observed.credentials.instance),false);
  await page.locator('.definitive-access input[name=name]').fill('Synthetic EUR');
  await expect(page.locator('.definitive-access select[name=currency]')).toHaveValue('EUR');
  await open(page);
  await ready(page,'Synthetic EUR');
  await settings(page);
  await profileAction(page,'Rinomina').click();
  await page.locator('dialog[open]').press('Escape');
  await expect(profileAction(page,'Rinomina')).toBeFocused();
  await profileAction(page,'Rinomina').click();
  await page.locator('dialog[open] input[name=name]').fill('Synthetic Renamed');
  await dialogSubmit(page);
  await ready(page,'Synthetic Renamed');
  await profileAction(page,'Proteggi profilo').click();
  const password='Synthetic-Lifecycle-Password!';
  await page.locator('dialog[open] input[name=password]').fill(password);
  await page.locator('dialog[open] input[name=confirmation]').fill(password);
  await dialogSubmit(page);
  await ready(page,'Synthetic Renamed');
  await settings(page);
  await page.locator('#profile-lock-settings').click();
  await expect(page.locator('dialog[open] [name=lock_minutes]')).toHaveValue('15');
  await page.locator('dialog[open] [name=lock_minutes]').fill('5');
  await dialogSubmit(page);
  await page.locator('#profile-lock-settings').click();
  await expect(page.locator('dialog[open] [name=lock_minutes]')).toHaveValue('5');
  await page.locator('dialog[open]').press('Escape');
  await profileAction(page,'Cambia password').click();
  await page.locator('dialog[open] input[name=old]').fill(password);
  await page.locator('dialog[open] input[name=password]').fill(password+'2');
  await page.locator('dialog[open] input[name=confirmation]').fill(password+'2');
  await dialogSubmit(page);
  await ready(page,'Synthetic Renamed');
  await settings(page);
  const png=Buffer.from(await page.evaluate(()=>{const canvas=document.createElement('canvas');canvas.width=16;canvas.height=16;canvas.getContext('2d').fillRect(0,0,16,16);return canvas.toDataURL('image/png').split(',')[1];}),'base64');
  await page.locator('#definitive-profile input[type=file]').setInputFiles({name:'synthetic.png',mimeType:'image/png',buffer:png});
  await expect(page.locator('.avatar-crop')).toBeVisible();
  await page.locator('dialog[open] button.primary').click();
  await expect(page.locator('#definitive-profile .definitive-avatar img')).toBeVisible();
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await expect(page.locator('.definitive-access')).toHaveCount(0);
  await ready(page,'Synthetic Renamed');
  await settings(page);
  await shot(page,'profile-en-dark');
  await secretsAbsent(page);
  await profileAction(page,'Switch profile').click();
  await expect(page.locator('.definitive-access')).toBeVisible();
  instance.expectCredentialFailure();
  await open(page,'Wrong-Synthetic!');
  await expect(page.locator('.definitive-access [role=alert]')).toBeVisible();
  assert.equal(await page.locator('body').evaluate(e=>e.classList.contains('definitive-locked')),true);
  await open(page,password+'2');await ready(page,'Synthetic Renamed');await settings(page);await expect(page.locator('#definitive-profile .definitive-avatar img')).toBeVisible();
  // A new browser context has no browser persistence; preferences still come from the native library.
  const dataDir=instance.directory;await context.close();await instance.stop();
  const restarted=await runtime(dataDir);context=await italianContext();page=await context.newPage();const restartedObserved=watch(page);
  try{await visit(page,restarted.url);await expect(page.locator('html')).toHaveAttribute('lang','en-GB');await expect(page.locator('html')).toHaveAttribute('data-theme','dark');await open(page,password+'2');await ready(page,'Synthetic Renamed');await settings(page);
   await profileAction(page,'Delete profile').click();
   await shot(page,'delete-profile-en-dark');
   await expect(page.locator('dialog[open] .primary')).toBeDisabled();
   await page.locator('dialog[open] input[name=confirmation]').fill('Synthetic Renamed');
   await page.locator('dialog[open] input[name=password]').fill(password+'2');
   await page.locator('dialog[open] input[name=consent]').check();
   await expect(page.locator('dialog[open] .primary')).toBeEnabled();
   await dialogSubmit(page);
   await expect(page.locator('.definitive-access input[name=name]')).toBeVisible();
   assert.deepEqual(restartedObserved.errors,[]);
  }finally{await restarted.stop();}
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();if(instance.process.exitCode===null)await instance.stop();}
});

test('Native financial views, deferred controls, two real tabs, stale responses and expiry',{timeout:120000},async()=>{
 const instance=await fixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await ready(page,'Synthetic USD');assert.equal(observed.calls.filter(([,path])=>path==='/api/public/open').length,1,'Accounting startup makes one idle-only attempt');
  const native=await api(page,observed.credentials,'/api/state?year=2026&month=11');assert.equal(native.status,200);assert.equal(native.body.state.currency_code,'USD');
  await expect(page.locator('#metrics')).toContainText('1.000,01');
  await expect(page.locator('#metrics')).toContainText('700,01');
  await expect(page.locator('#account-balances')).toContainText('700,00');
  await expect(page.locator('#savings-panels')).not.toContainText('undefined');
  await page.selectOption('#dashboard-month','2026-10');
  await page.getByRole('button',{name:'Mostra obiettivo di Synthetic Cash',exact:true}).click();
  await expect(page.locator('#savings-panel .budget-figures strong').first()).toContainText('0,00');
  const projected=page.waitForResponse(r=>r.url().includes('/api/state?')&&r.url().includes('include_planned=true')&&r.url().includes('month=12'));
  await page.selectOption('#dashboard-month','2026-12');await page.locator('#include-planned').check();await projected;
  await expect(page.locator('#metrics')).toContainText('25,00');await expect(page.locator('#account-balances')).toContainText('675,00');
  await page.locator('#include-planned').uncheck();await page.selectOption('#dashboard-month','2026-11');await expect(page.locator('#metrics')).toContainText('1.000,01');
  await expect(page.locator('#new-plan')).toBeEnabled();
  await shot(page,'dashboard-usd-light');
  await page.setViewportSize({width:390,height:844});
  await overflow(page);
  await shot(page,'dashboard-usd-light-390');
  await page.setViewportSize({width:1280,height:900});
  await expect(page.locator('#new-movement')).toBeEnabled();
  await page.locator('[data-view=transactions]').click();
  await expect(page.locator('#transactions-body tr')).toHaveCount(6);
  await expect(page.locator('#transactions-body [data-edit]').first()).toBeEnabled();
  assert.equal(observed.calls.some(([method,path])=>method==='POST'&&/accounting|movements|plans|imports/.test(path)),false);
  // Second launch is the real application entry point, not a copied token or URL. With one operational interface it
  // is refused, and the first page keeps working undisturbed through the rest of this scenario.
  const second=await runtime(instance.directory,false,true),tab=await context.newPage(),tabWatch=watch(tab);
  await page.bringToFront();
  await visit(tab,second.url);
  await blockedInterface(tab);
  assert.equal(await second.exited,0);
  assert.deepEqual([...new Set(tabWatch.calls.map(([method,path])=>method+' '+path))].sort(),
   ['GET /api/public/bootstrap','POST /api/public/handshake','POST /api/public/interface'],'The refused tab reads nothing else');
  let heldResolve,releaseResolve,deliveredResolve,held=false;
  const deliveredRead=new Promise(ok=>deliveredResolve=ok);
  const heldRead=new Promise(ok=>heldResolve=ok),releaseRead=new Promise(ok=>releaseResolve=ok);
  await page.route('**/api/state?**',async route=>{if(held){await route.continue();return;}held=true;const response=await route.fetch();heldResolve();await releaseRead;await route.fulfill({response});deliveredResolve();});
  await page.locator('[data-view=dashboard]').click();await page.selectOption('#dashboard-month','2026-12');await heldRead;
  await settings(page);
  await profileAction(page,'Nuovo profilo').click();
  await page.locator('dialog[open] input[name=name]').fill('Synthetic CHF');
  await page.locator('dialog[open] select[name=currency]').selectOption('CHF');
  await page.locator('dialog[open] button.primary').click();
  await ready(page,'Synthetic CHF');
  releaseResolve();
  await deliveredRead;
  await page.unroute('**/api/state?**');
  await expect(page.locator('#metrics')).not.toContainText('1.000,01');
  await expect(page.locator('#toast')).toHaveText('');
  await blockedInterface(tab);
  assert.equal(await tab.locator('#transactions-body').textContent(),'');
  assert.equal(await tab.locator('#metrics').textContent(),'');
  assert.equal(await tab.locator('#account-balances').textContent(),'');
  assert.deepEqual(await tab.evaluate(()=>{const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT),found=[];while(walker.nextNode())if(walker.currentNode.data.includes('Synthetic Account'))found.push(walker.currentNode.parentElement.id||walker.currentNode.parentElement.outerHTML.slice(0,150));return found;}),[]);
  await secretsAbsent(tab);
  await page.setViewportSize({width:320,height:800});await overflow(page);await shot(page,'dashboard-chf-320');await page.setViewportSize({width:1280,height:900});await settings(page);
  await profileAction(page,'Proteggi profilo').click();
  await page.locator('dialog[open] input[name=password]').fill('Synthetic-Expiry-Lifecycle!');
  await page.locator('dialog[open] input[name=confirmation]').fill('Synthetic-Expiry-Lifecycle!');
  await dialogSubmit(page);
  await ready(page,'Synthetic CHF');
  await settings(page);
  await page.locator('#profile-lock-settings').click();
  await page.locator('dialog[open] [name=lock_minutes]').fill('5');
  await dialogSubmit(page);
  // Native session clock is explicitly advanced in the fixture. A real HTTP state read must reject expiry.
  await expect.poll(async()=>(await api(page,observed.credentials,'/api/state?year=2026')).body.state?.lock_minutes).toBe(5);
  await instance.advance(301);
  const expired=await api(page,observed.credentials,'/api/state?year=2026');
  assert.equal(expired.status,409);
  assert.equal(expired.body.error.code,'session.expired');
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
  await expect(page.locator('.definitive-access')).toBeVisible();
  assert.equal(await page.locator('#metrics').textContent(),'');
  assert.deepEqual(observed.errors,[]);assert.deepEqual(tabWatch.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Automatic backup once per due access, failure, settings and exit',{timeout:120000},async()=>{
 const instance=await fixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  await ready(page,'Synthetic USD');
  assert.equal(observed.calls.filter(([,path])=>path==='/api/public/open').length,1,'Accounting startup makes one idle-only attempt');
  await settings(page);
  const blocked=join(evidence,'blocked-destination-'+randomUUID());writeFileSync(blocked,'Synthetic obstacle, not a folder.');
  async function configure(folder){await profileAction(page,'Backup automatici').click();await page.locator('dialog[open] input[name=automatic]').check();await page.locator('dialog[open] input[name=folder]').fill(folder);const response=page.waitForResponse(r=>r.url().endsWith('/api/backups/settings'));await dialogSubmit(page);assert.equal((await response).status(),200);await expect(page.locator('dialog[open]')).toHaveCount(0);await expect(page.locator('#definitive-profile')).toContainText('Backup automatici attivi');}
  await configure(blocked);
  await profileAction(page,'Cambia profilo').click();
  let result=page.waitForResponse(r=>r.url().endsWith('/api/backups/auto/run'));
  await open(page);
  const failed=await(await result).json();
  assert.equal(failed.backup.status,'failed');
  await expect(page.locator('#global-error')).toBeVisible();
  await expect(page.locator('#global-error')).toContainText('non è riuscito');
  await expect(page.locator('#global-error')).toHaveAttribute('role','alert');
  assert.equal(observed.calls.filter(([,p])=>p==='/api/backups/auto/run').length,1);
  await page.selectOption('#dashboard-month','all');
  await expect(page.locator('#metrics')).toContainText('1.000,01');
  assert.equal(observed.calls.filter(([,p])=>p==='/api/backups/auto/run').length,1);
  await settings(page);
  await configure('');
  await profileAction(page,'Cambia profilo').click();
  result=page.waitForResponse(r=>r.url().endsWith('/api/backups/auto/run'));
  await open(page);
  const completed=await(await result).json();
  assert.equal(completed.backup.status,'completed');
  await expect(page.locator('#toast')).toHaveText('Backup automatico completato.');
  const after=await api(page,observed.credentials,'/api/state?year=2026');
  assert.equal(after.body.state.backup_due,false);
  assert.ok(after.body.state.backup_settings.last_success_at);
  await settings(page);
  await profileAction(page,'Backup automatici').click();
  await expect(page.locator('dialog[open] form')).not.toContainText('Nessun backup automatico riuscito registrato.');
  await expect(page.locator('dialog[open] form')).toContainText('Ultimo backup');
  await page.locator('dialog[open]').press('Escape');
  assert.equal(after.body.state.revision,9,'Backup preferences and execution must not advance financial revision');
  await settings(page);
  await profileAction(page,'Cambia profilo').click();
  await open(page);
  await ready(page,'Synthetic USD');
  assert.equal(observed.calls.filter(([,p])=>p==='/api/backups/auto/run').length,2);
  await page.locator('#definitive-profile-trigger').click();
  await page.locator('#definitive-profile-menu').getByRole('button',{name:'Esci da Pecunia',exact:true}).click();
  await expect(page.locator('dialog[open] .dialog-footer button').first()).toBeFocused();
  const exited=page.waitForResponse(r=>r.url().endsWith('/api/app/exit'));
  observed.expectServerStop();
  await dialogSubmit(page);
  assert.equal((await exited).status(),202);
  await expect(page.locator('body')).toHaveClass(/definitive-locked/);
  assert.equal(await page.locator('#account-balances').textContent(),'');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Unauthorized page, missing reference and rejected preference save',{timeout:60000},async()=>{
 const instance=await fixture(true,true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  const unauthorized=await italianContext(),denied=await unauthorized.newPage(),deniedObserved=watch(denied);
  await denied.goto(new URL('/',instance.url).href);
  await expect(denied.locator('.definitive-access')).toContainText('collegamento');
  assert.equal(await denied.locator('#metrics').textContent(),'');
  assert.deepEqual(deniedObserved.errors,[]);
  await unauthorized.close();
  await visit(page,instance.url);
  await page.locator('.definitive-access select[name=profile]').selectOption({label:'Synthetic Missing'});
  await expect(page.locator('.definitive-access button.primary')).toBeDisabled();
  await page.locator('.definitive-access').getByRole('button',{name:'Rimuovi riferimento',exact:true}).click();
  await dialogSubmit(page);
  await expect(page.locator('.definitive-access option')).toHaveCount(1);
  await open(page);
  await ready(page,'Synthetic USD');
  await settings(page);
  const previous=await page.locator('html').getAttribute('data-theme');let rejected=0;
  // Only this failure response is simulated. A rejected write must leave the native and visible preferences intact.
  await page.route('**/api/public/preferences',route=>{rejected++;return route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:{code:'data.conflict'}})});});
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('#settings-theme')).toHaveValue('system');
  assert.equal(await page.locator('html').getAttribute('data-theme'),previous);
  assert.equal(rejected,1);
  await page.unroute('**/api/public/preferences');
  const boot=await api(page,observed.credentials,'/api/public/bootstrap');assert.equal(boot.body.preferences.theme,'system');
  let lost=0;
  await page.route('**/api/public/preferences',async route=>{lost++;const response=await route.fetch();assert.equal(response.status(),200);await observed.abortInjected(route);});
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  assert.equal(lost,1);
  await page.unroute('**/api/public/preferences');
  await secretsAbsent(page);assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Presence is not activity; a lost confirmed response is not retried',{timeout:60000},async()=>{
 const instance=await fixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await page.clock.install();
  await visit(page,instance.url);
  await ready(page,'Synthetic USD');
  assert.equal(observed.calls.filter(([,path])=>path==='/api/public/open').length,1,'Accounting startup makes one idle-only attempt');
  const before=observed.calls.filter(([,p])=>p==='/api/session/activity').length;
  const presence=page.waitForResponse(r=>r.url().endsWith('/api/presence'));
  await page.clock.fastForward(60001);
  assert.equal((await presence).status(),200);
  assert.equal(observed.calls.filter(([,p])=>p==='/api/session/activity').length,before);
  const activity=page.waitForResponse(r=>r.url().endsWith('/api/session/activity'));
  await page.mouse.click(290,100);
  assert.equal((await activity).status(),200);
  await page.mouse.click(300,100);
  assert.equal(observed.calls.filter(([,p])=>p==='/api/session/activity').length,before+1);
  await settings(page);let writes=0;
  await page.route('**/api/profile/rename',async route=>{writes++;const response=await route.fetch();assert.equal(response.status(),200);await observed.abortInjected(route);});
  await profileAction(page,'Rinomina').click();
  await page.locator('dialog[open] input[name=name]').fill('Synthetic Confirmed');
  await dialogSubmit(page);
  await expect(page.locator('.definitive-access')).toContainText('Synthetic Confirmed');
  await expect(page.locator('.definitive-access')).toContainText(catalogIt['errors.engine.uncertain']);/* one alert, inserted with its text */await expect(page.locator('.definitive-access .notice.warning[role=alert]')).toContainText(catalogIt['errors.engine.uncertain']);
  await expect(page.locator('.definitive-access [role=alert]:not([hidden])')).toHaveCount(1);
  assert.equal(writes,1);
  assert.equal(await page.locator('#account-balances').textContent(),'');
  assert.equal(await page.evaluate(()=>document.body.textContent.includes('Synthetic Income')),false);
  await page.unroute('**/api/profile/rename');
  await open(page);
  await ready(page,'Synthetic Confirmed');
  await expect(page.locator('#metrics')).toContainText('1.000,01');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Confirmed creation and protection without a replacement session never retry',{timeout:60000},async()=>{
 // The access screen hides <main>: a partial outcome is shown in the access form's own alert, never only in the hidden global banner.
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  // Native mutations run. Only returned session availability is injected, exercising the qualified partial-result contract.
  let creates=0;
  await page.route('**/api/public/profiles/create',async route=>{creates++;const response=await route.fetch(),body=await response.json();assert.equal(body.access.created,true);body.access.opened=false;body.access.session=null;body.access.error_code='internal';await route.fulfill({status:409,json:body});});
  await page.locator('.definitive-access input[name=name]').fill('Synthetic Partial');
  await open(page);
  await expect(page.locator('.definitive-access')).toContainText('Synthetic Partial');
  await expect(page.locator('#profile-open-error')).toBeVisible();
  await expect(page.locator('#profile-open-error')).toHaveText(catalogIt['errors.engine.created_not_open']);
  await expect(page.locator('#toast')).toHaveText('');
  assert.equal(creates,1);
  await page.unroute('**/api/public/profiles/create');
  await open(page);
  await ready(page,'Synthetic Partial');
  await settings(page);
  let protects=0;
  await page.route('**/api/profile/protect',async route=>{protects++;const response=await route.fetch(),body=await response.json();assert.equal(body.result.outcome,'completed');body.result.session=null;body.result.session_error_code='session.unavailable';await route.fulfill({status:409,json:body});});
  await profileAction(page,'Proteggi profilo').click();
  await page.locator('dialog[open] input[name=password]').fill('Synthetic-Partial-Lifecycle!');
  await page.locator('dialog[open] input[name=confirmation]').fill('Synthetic-Partial-Lifecycle!');
  await dialogSubmit(page);
  await expect(page.locator('.definitive-access input[name=unlock]')).toBeVisible();
  await expect(page.locator('#profile-open-error')).toBeVisible();
  await expect(page.locator('#profile-open-error')).toHaveText(catalogIt['errors.engine.completed_no_session']);
  await expect(page.locator('#toast')).toHaveText('');
  assert.equal(protects,1);
  assert.equal(await page.locator('#metrics').textContent(),'');
  await page.unroute('**/api/profile/protect');
  await open(page,'Synthetic-Partial-Lifecycle!');
  await ready(page,'Synthetic Partial');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

// Real GUI actions use engine writes and independent serialised SQL oracles.
async function accountingFixture(protectedAccounting=false){return runtime(join(evidence,'accounting-'+randomUUID()),false,false,false,true,protectedAccounting);}
async function oracle(instance){const value=await instance.control('ORACLE','oracle');assert.equal(value.integrity,'ok');assert.deepEqual(value.foreign_keys,[]);return value;}
async function newMovement(page,{kind='expense',amount='12,34',account='Synthetic Account',destination=null,description='Accounting Movement',date='2026-11-26',category='Synthetic Category',note='Accounting note'}={}){
 await page.locator('[data-view=transactions]').click();
 await page.locator('#new-movement').click();
 await page.locator('#edit-kind').selectOption(kind);
 await page.locator('#edit-date').fill(date);
 await page.locator('#edit-account').selectOption({label:account});
 if(destination)await page.locator('#edit-destination').selectOption({label:destination});
 await page.locator('#edit-amount').fill(amount);
 await page.locator('#edit-description').fill(description);
 await page.locator('#edit-note').fill(note);
 if(kind!=='transfer')await page.locator('#edit-category').selectOption({label:category});
}
async function saveMovement(page){await page.locator('#edit-form [type=submit]').click();await expect(page.locator('#edit-dialog')).not.toBeVisible();}
async function consent(page){
 const checkbox=page.locator('dialog[open] input[name=consent]').last();
 await expect(checkbox).toBeVisible();
 await expect(checkbox).toBeEnabled();
 const identity=await checkbox.evaluate(node=>node.closest('dialog').getAttribute('aria-labelledby')),dialog=page.locator('dialog[aria-labelledby="'+identity+'"]');
 await expect(dialog.locator('input[name=consent]')).toBeEnabled();await dialog.locator('input[name=consent]').check();
 try{await expect(dialog.locator('.dialog-footer .primary')).toBeEnabled();await dialog.locator('.dialog-footer .primary').click();}
 catch(error){error.message+=' '+JSON.stringify(await dialog.evaluate(node=>({title:node.querySelector('h2').textContent,pending:node._pending,checked:node.querySelector('input[name=consent]').checked,disabled:node.querySelector('input[name=consent]').disabled})));throw error;}
}
async function transactions(page,search=''){await page.locator('[data-view=transactions]').click();await page.locator('#filter-search').fill(search);await page.locator('#filter-search').press('Tab');}

test('Dashboard years follow native data, eligible plans and coherent period fallback',{timeout:120000},async()=>{
 const instance=await accountingFixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await open(page,'Synthetic-Accounting-Pass1!');await ready(page,'Synthetic USD');
  const options=()=>page.locator('#dashboard-year option').evaluateAll(nodes=>nodes.map(node=>node.value));
  assert.deepEqual(await options(),['2026'],'No artificial future years');
  const before=await oracle(instance),product=before.products[0].id;
  async function save(path,body){const db=await oracle(instance);const response=await api(page,observed.credentials,path,{expected_revision:db.revision,...body});assert.equal(response.status,200);await page.evaluate(async()=>{await (await import('/state.js')).refresh();});return response;}
  await save('/api/transactions/save',{transaction_id:null,product_id:product,kind:'income',amount_minor:12345,date:'2001-02-03',description:'Sparse historical income'});
  await save('/api/transactions/save',{transaction_id:null,product_id:product,kind:'expense',amount_minor:-234,date:'2199-03-04',description:'Sparse future expense'});
  await save('/api/plans/save',{operation:'create',product_id:product,kind:'expense',amount_minor:-345,date:'2040-04-05',description:'Future eligible plan'});
  await save('/api/plans/save',{operation:'create',product_id:product,kind:'expense',amount_minor:-456,date:'1999-04-05',description:'Expired plan'});
  assert.deepEqual(await options(),['2199','2026','2001']);
  await save('/api/plans/save',{operation:'create',product_id:product,kind:'income',amount_minor:100001,date:'2090-01-01',description:'Matched future plan'});
  await save('/api/transactions/save',{transaction_id:null,product_id:product,kind:'income',amount_minor:100001,date:'2026-01-01',description:'Future plan match target'});
  let matched=await oracle(instance);
  await save('/api/plans/match',{planned_id:matched.planned.find(row=>row.description==='Matched future plan').id,transaction_id:matched.transactions.find(row=>row.description==='Future plan match target').id,accept_differences:true});
  const readings=[];page.on('response',async response=>{if(new URL(response.url()).pathname==='/api/state'&&response.status()===200){const body=await response.json();readings.push({query:new URL(response.url()).search,state:body.state});}});
  await page.selectOption('#dashboard-year','2001');await expect(page.locator('#dashboard-month')).toHaveValue('all');
  await page.selectOption('#dashboard-month','2001-02');
  await expect(page.locator('#metrics')).toContainText('123,45');
  await page.locator('#include-planned').check();await expect(page.locator('#include-planned')).not.toBeChecked();
  await expect(page.locator('#dashboard-year')).toHaveValue('2001');await expect(page.locator('#dashboard-month')).toHaveValue('2001-02');
  await page.selectOption('#dashboard-year','2026');await expect(page.locator('#dashboard-month')).toHaveValue('2026-11');
  await page.locator('#include-planned').check();await expect.poll(options).toEqual(['2199','2040','2026','2001']);
  await page.selectOption('#dashboard-year','2040');await expect(page.locator('#dashboard-month')).toHaveValue('all');
  await expect(page.locator('#include-planned')).toBeChecked();
  await page.locator('#include-planned').uncheck();await expect(page.locator('#dashboard-year')).toHaveValue('2026');await expect(page.locator('#dashboard-month')).toHaveValue('all');
  assert.deepEqual(await options(),['2199','2026','2001']);
  await page.selectOption('#dashboard-year','2199');
  const db=await oracle(instance),future=db.transactions.find(row=>row.description==='Sparse future expense');
  await save('/api/transactions/save',{transaction_id:future.id,product_id:product,kind:'expense',amount_minor:-234,date:'2001-03-04',description:future.description});
  await expect(page.locator('#dashboard-year')).toHaveValue('2026');assert.deepEqual(await options(),['2026','2001']);
  await page.selectOption('#dashboard-year','2001');
  const historical=(await oracle(instance)).transactions.filter(row=>row.date.startsWith('2001')).map(row=>row.id);
  const preview=await api(page,observed.credentials,'/api/transactions/delete/preview',{ids:historical});assert.equal(preview.status,200);
  await save('/api/transactions/delete/confirm',{ids:historical,as_of_date:'2026-11-28'});
  await expect(page.locator('#dashboard-year')).toHaveValue('2026');assert.deepEqual(await options(),['2026']);
  const stable=await oracle(instance);
  await instance.control('DAY 2027-01-01','day');await page.evaluate(async()=>{await (await import('/state.js')).refresh();});
  assert.deepEqual(await options(),['2027','2026']);await expect(page.locator('#dashboard-year')).toHaveValue('2026');
  assert.deepEqual(await oracle(instance),stable,'Period changes and native date rollover never write');
  const accepted=await page.evaluate(async()=>{const {native}=await import('/state.js');return {year:native.year,month:native.month,planned:native.include_planned};});
  assert.deepEqual(accepted,{year:2026,month:null,planned:false});
  assert.ok(readings.every(({query,state})=>{const p=new URLSearchParams(query);return Number(p.get('year'))===state.year&&Number(p.get('month')||0)===(state.month||0)&&p.get('include_planned')===String(state.include_planned);}));
  await shot(page,'dynamic-years');
  await settings(page);await page.selectOption('#settings-language','en-GB');await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await page.selectOption('#settings-theme','dark');await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.locator('[data-view=dashboard]').click();await page.setViewportSize({width:320,height:900});await overflow(page);
  await page.getByRole('combobox',{name:'Year',exact:true}).focus();await page.keyboard.press('ArrowUp');await page.keyboard.press('Escape');
  await expect(page.locator('#dashboard-year')).toHaveValue('2027');await expect(page.locator('#dashboard-year')).toBeFocused();
  await shot(page,'dynamic-years-en-dark-320');assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Dashboard years clear at profile boundaries and superseded corrective reads cannot restore an old period',{timeout:120000},async()=>{
 const instance=await accountingFixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await open(page,'Synthetic-Accounting-Pass1!');await ready(page,'Synthetic USD');
  let db=await oracle(instance);const product=db.products[0].id;
  const saved=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:db.revision,transaction_id:null,product_id:product,kind:'income',amount_minor:789,date:'2002-01-01',description:'Last year support'});assert.equal(saved.status,200);
  await page.evaluate(async()=>{await (await import('/state.js')).refresh();});await page.selectOption('#dashboard-year','2002');
  await expect(page.locator('#dashboard-month')).toHaveValue('all');
  db=await oracle(instance);const entry=db.transactions.find(row=>row.description==='Last year support');
  assert.equal((await api(page,observed.credentials,'/api/transactions/save',{expected_revision:db.revision,transaction_id:entry.id,product_id:product,kind:'income',amount_minor:789,date:'2026-01-01',description:entry.description})).status,200);
  let release,held;const barrier=new Promise(ok=>held=ok),continueRead=new Promise(ok=>release=ok);
  await page.route('**/api/state?**',async route=>{
   const url=new URL(route.request().url());
   if(url.searchParams.get('year')!=='2026'){await route.continue();return;}
   const response=await route.fetch();held();await continueRead;await route.fulfill({response});
  });
  const pending=page.evaluate(async()=>{try{await (await import('/state.js')).refresh();return 'completed';}catch(error){return error.code;}});
  await barrier;
  await page.route('**/api/state?**',async route=>route.continue());
  await page.selectOption('#dashboard-year','2026');await expect(page.locator('#dashboard-month')).toHaveValue('all');
  await expect.poll(()=>page.evaluate(async()=>(await import('/state.js')).native.year)).toBe(2026);
  release();assert.equal(await pending,'view.superseded');await page.unroute('**/api/state?**');
  // Repeat the disappeared-year read across a profile boundary, retaining a genuine old-profile response.
  db=await oracle(instance);
  assert.equal((await api(page,observed.credentials,'/api/transactions/save',{expected_revision:db.revision,transaction_id:entry.id,product_id:product,kind:'income',amount_minor:789,date:'2002-01-01',description:entry.description})).status,200);
  await page.evaluate(async()=>{await (await import('/state.js')).refresh();});await page.selectOption('#dashboard-year','2002');
  db=await oracle(instance);
  assert.equal((await api(page,observed.credentials,'/api/transactions/save',{expected_revision:db.revision,transaction_id:entry.id,product_id:product,kind:'income',amount_minor:789,date:'2026-01-01',description:entry.description})).status,200);
  const secondBarrier=new Promise(ok=>held=ok),secondContinue=new Promise(ok=>release=ok);
  await page.route('**/api/state?**',async route=>{
   if(new URL(route.request().url()).searchParams.get('year')!=='2026'){await route.continue();return;}
   const response=await route.fetch();held();await secondContinue;await route.fulfill({response});
  });
  const secondPending=page.evaluate(async()=>{try{await (await import('/state.js')).refresh();return 'completed';}catch(error){return error.code;}});
  await secondBarrier;
  await settings(page);await profileAction(page,'Nuovo profilo').click();
  await page.locator('dialog[open] input[name=name]').fill('Empty isolated profile');await page.locator('dialog[open] select[name=currency]').selectOption('EUR');
  // Release only after teardown has cleared the previous profile's native state and controls.
  await page.route('**/api/state?**',async route=>route.continue());
  await page.locator('dialog[open] button.primary').click();await ready(page,'Empty isolated profile');
  release();assert.equal(await secondPending,'view.superseded');await page.unroute('**/api/state?**');
  await expect(page.locator('#dashboard-year option')).toHaveText(['2026']);await expect(page.locator('#dashboard-month')).toHaveValue('2026-11');
  const empty=await oracle(instance);await instance.control('DAY 2027-01-01','day');
  await page.evaluate(async()=>{await (await import('/state.js')).refresh();});
  await expect(page.locator('#dashboard-year option')).toHaveText(['2027']);await expect(page.locator('#dashboard-month')).toHaveValue('2027-01');
  assert.deepEqual(await oracle(instance),empty,'An empty profile rollover changes no stored data');
  await page.evaluate(async()=>{await (await import('/profiles.js')).sessionLost();});
  await expect(page.locator('.definitive-access')).toBeVisible();await expect(page.locator('#dashboard-year option')).toHaveCount(0);await expect(page.locator('#dashboard-month option')).toHaveCount(0);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Transfer categories are not applicable; ordinary badges and unclassified filters keep native values',{timeout:120000},async()=>{
 const instance=await accountingFixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await open(page,'Synthetic-Accounting-Pass1!');await ready(page,'Synthetic USD');
  await newMovement(page,{kind:'income',amount:'2,34',description:'Category <income> & classified'});await saveMovement(page);
  await newMovement(page,{amount:'1,23',description:'Category <expense> & unclassified',category:catalogIt['categories.uncategorised']});await saveMovement(page);
  // The interface claim that each reload sends holds the interface; like presence, it writes nothing.
  const before=await oracle(instance),writes=()=>observed.calls.filter(([method,path])=>method==='POST'&&!['/api/public/preferences','/api/session/activity','/api/presence','/api/public/interface'].includes(path));
  const initialWrites=writes().length;
  const native=(await api(page,observed.credentials,'/api/state?year=2026&month=11')).body.state;
  const sorted=rows=>[...rows].sort((a,b)=>b.date.localeCompare(a.date)||b.id.localeCompare(a.id));
  const ids=rows=>sorted(rows).map(row=>row.id);
  const row=entry=>page.locator('#transactions-body tr').filter({has:page.locator('[data-edit="'+entry.id+'"]')});
  const category=entry=>row(entry).locator('td').nth(3);
  const transfer=before.transactions.filter(entry=>entry.description==='Synthetic Transfer');
  assert.equal(transfer.length,2);assert.deepEqual(transfer.map(entry=>entry.transfer_leg).sort(),['in','out']);
  assert.equal(transfer[0].transfer_id,transfer[1].transfer_id);assert.equal(transfer[0].amount_minor,-transfer[1].amount_minor);
  async function selected(expected,catalog,allPages=false){
   const wanted=ids(expected),seen=[];
   do{
    await expect(page.locator('#transactions-body [data-edit]')).toHaveCount(Math.min(50,wanted.length-seen.length));
    seen.push(...await page.locator('#transactions-body [data-edit]').evaluateAll(nodes=>nodes.map(node=>node.dataset.edit)));
    if(!allPages||await page.locator('#next-page').isDisabled())break;
    await page.locator('#next-page').click();
   }while(true);
   assert.deepEqual(seen,allPages?wanted:wanted.slice(0,50));
   // Movements totals intentionally include each selected transfer side; preserve that existing view contract.
   const total=expected.reduce((sum,entry)=>{sum[entry.amount_minor>0?'income':'expenses']+=Math.abs(entry.amount_minor);sum.deductions+=entry.deduction_minor||0;return sum;},{income:0,expenses:0,deductions:0});
   const amount=value=>new Intl.NumberFormat(language,{style:'currency',currency:'USD',useGrouping:'always'}).format(value/100);
   const summary=catalog['transactions.list.totals'][new Intl.PluralRules(language).select(expected.length)].replace('{count}',new Intl.NumberFormat(language).format(expected.length)).replace('{income}',amount(total.income)).replace('{expenses}',amount(total.expenses)).replace('{deductions}',amount(total.deductions));
   await expect(page.locator('#filtered-summary')).toHaveText(summary);
  }
  let language='it-IT';
  for(language of ['it-IT','en-GB']){
   const catalog=JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'));
   await settings(page);await page.selectOption('#settings-language',language);await expect(page.locator('html')).toHaveAttribute('lang',language);
   for(const theme of ['light','dark']){
    await settings(page);await page.selectOption('#settings-theme',theme);await expect(page.locator('html')).toHaveAttribute('data-theme',theme);
    await transactions(page,'Synthetic');
    await selected(before.transactions.filter(entry=>entry.description.includes('Synthetic')),catalog);
    // Verify the existing predicate before checking the presentation defect, including both ordinary kinds.
    await page.locator('#reset-filters').click();await page.locator('#filter-unclassified').check();
    const unclassified=before.transactions.filter(entry=>entry.category_id===null&&entry.kind!=='transfer');
    assert.ok(unclassified.some(entry=>entry.kind==='income'));assert.ok(unclassified.some(entry=>entry.kind==='expense'));
    await selected(unclassified,catalog,true);
    await page.selectOption('#filter-kind','expense');await page.selectOption('#filter-account',{label:'Synthetic Account'});
    await page.locator('#filter-search').fill('Category <expense>');await page.locator('#filter-search').press('Tab');
    await selected(unclassified.filter(entry=>entry.description==='Category <expense> & unclassified'),catalog);
    await page.selectOption('#filter-kind','transfer');await expect(page.locator('#transactions-body [data-edit]')).toHaveCount(0);
    await page.locator('#reset-filters').click();await selected(before.transactions,catalog,true);
    await transactions(page,'Synthetic');
    console.log('Existing unclassified predicate PASS: '+language+'/'+theme);
    for(const entry of transfer){
     await expect(category(entry).locator('.category-pill,.unclassified')).toHaveCount(0);
     await expect(category(entry).locator('[aria-hidden="true"]')).toHaveText('-');
     await expect(category(entry).locator('.sr-only')).toHaveText(language==='it-IT'?'Categoria non applicabile':'Category not applicable');
     const accessible=await category(entry).ariaSnapshot();
     assert.ok(accessible.includes(language==='it-IT'?'Categoria non applicabile':'Category not applicable'));
     assert.equal(await category(entry).locator('[aria-hidden="true"]').ariaSnapshot(),'');
     assert.equal(await category(entry).getAttribute('role'),null);
     assert.equal(await category(entry).locator('a,button,input,select,[tabindex]').count(),0);
     const product=before.products.find(product=>product.id===entry.product_id);
     await expect(row(entry).locator('td').nth(4)).toHaveText(product.name);
     await expect(row(entry).locator('td').nth(5)).toHaveText(catalog['transactions.kinds.transfer']);
     await expect(row(entry).locator('td.number')).toHaveText(new Intl.NumberFormat(language,{style:'currency',currency:'USD'}).format(entry.amount_minor/100));
    }
    for(const entry of before.transactions.filter(entry=>entry.description==='Synthetic Income'||entry.description==='Synthetic Expense')){
     await expect(category(entry).locator('.category-pill')).toHaveText(entry.category_id?'Synthetic Category':catalog['categories.uncategorised']);
     await expect(category(entry).locator('.unclassified')).toHaveCount(entry.category_id?0:1);
    }
    await transactions(page,'Category <');
    for(const entry of before.transactions.filter(entry=>entry.description.startsWith('Category <'))){
     await expect(row(entry).locator('.description-text')).toHaveText(entry.description);
     await expect(category(entry).locator('.category-pill')).toHaveText(entry.category_id?'Synthetic Category':catalog['categories.uncategorised']);
     await expect(category(entry).locator('.unclassified')).toHaveCount(entry.category_id?0:1);
    }
    await transactions(page,'Synthetic');
    for(const width of [1440,320]){
     await page.setViewportSize({width,height:900});await page.evaluate(()=>document.fonts.ready);await overflow(page);
     const geometry=await category(transfer[0]).evaluate(cell=>{
      const table=cell.closest('table'),heading=table.tHead.rows[0].cells[cell.cellIndex];
      return {cell:cell.getBoundingClientRect().width,heading:heading.getBoundingClientRect().width,display:getComputedStyle(cell).display};
     });
     assert.equal(geometry.display,'table-cell');assert.equal(geometry.cell,geometry.heading);assert.ok(geometry.cell>0);
     await category(transfer[0]).locator('[aria-hidden="true"]').scrollIntoViewIfNeeded();
     await shot(page,'transfer-category-'+language+'-'+theme+'-'+width);
    }
    await page.setViewportSize({width:1440,height:900});
    await page.locator('#toggle-bulk').click();await page.locator('[data-bulk-id="'+transfer[0].id+'"]').check();
    await expect(page.locator('#bulk-preview')).toBeEnabled();await page.locator('#toggle-bulk').click();
    await page.locator('[data-edit="'+transfer[0].id+'"]').click();
    await expect(page.locator('#edit-kind')).toHaveValue('transfer');await expect(page.locator('#edit-category').locator('..')).toBeHidden();
    await page.locator('#close-edit').click();await expect(page.locator('[data-edit="'+transfer[0].id+'"]')).toBeFocused();
   }
  }
  assert.deepEqual(await oracle(instance),before,'Rendering, filters, pagination and cancelled editors never change any native row or revision');
  const after=(await api(page,observed.credentials,'/api/state?year=2026&month=11')).body.state;
  assert.deepEqual(after,native,'Authoritative financial snapshot stays unchanged');assert.equal(writes().length,initialWrites);
  writeFileSync(join(evidence,'transfer-category-oracle.json'),JSON.stringify({before,after:await oracle(instance)},null,2));
  assert.deepEqual(observed.errors,[]);await secretsAbsent(page);
 }finally{await context.close();await instance.stop();}
});

test('Movements, whole-filter totals, transfer variants and native deletion effects',{timeout:120000},async()=>{
 const instance=await accountingFixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await ready(page,'Synthetic USD');const before=await oracle(instance);
  await transactions(page,'Pagination');
  await expect(page.locator('#transactions-body tr')).toHaveCount(50);
  await expect(page.locator('#filtered-summary')).toContainText('105');
  await expect(page.locator('#filtered-summary')).toContainText('1,05');
  const summary=await page.locator('#filtered-summary').textContent();
  await page.locator('#next-page').click();
  assert.equal(await page.locator('#filtered-summary').textContent(),summary);
  await expect(page.locator('#transactions-body tr')).toHaveCount(50);
  await page.locator('#next-page').click();
  await expect(page.locator('#transactions-body tr')).toHaveCount(5);
  await page.locator('#filter-search').fill('No matches synthetic');await expect(page.locator('#filtered-summary')).toContainText('0,00');
  await newMovement(page);
  await saveMovement(page);
  let db=await oracle(instance);
  const first=db.transactions.find(r=>r.description==='Accounting Movement');
  assert.equal(first.amount_minor,-1234);
  assert.equal(first.note,'Accounting note');
  assert.equal(db.revision,before.revision+1);
  await transactions(page,'Accounting Movement');
  await page.locator('#transactions-body [data-edit]').click();
  await page.locator('#edit-description').fill('Accounting Edited');
  await page.locator('#edit-deduction-enabled').check();
  await page.locator('#edit-deduction-amount').fill('2,34');
  await saveMovement(page);
  db=await oracle(instance);
  assert.equal(db.transactions.find(r=>r.id===first.id).deduction_minor,234);
  await newMovement(page,{kind:'transfer',destination:'Synthetic Cash',amount:'9,87',description:'Accounting Transfer'});
  await saveMovement(page);
  db=await oracle(instance);
  let out=db.transactions.find(r=>r.description==='Accounting Transfer'&&r.transfer_leg==='out'),incoming=db.transactions.find(r=>r.transfer_id===out.transfer_id&&r.transfer_leg==='in');
  assert.equal(out.amount_minor,-987);
  assert.equal(incoming.amount_minor,987);
  const originalIncoming={...incoming};
  await transactions(page,'Accounting Transfer');
  await page.locator('#transactions-body [data-edit]').first().click();
  const editedId=await page.locator('#edit-id').inputValue();
  await page.locator('#edit-note').fill('Accounting edited side');
  await saveMovement(page);
  db=await oracle(instance);
  const untouched=db.transactions.find(r=>r.id===(editedId===out.id?incoming.id:out.id));
  assert.equal(untouched.note,'Accounting note');
  // Change one destination, then reverse through the same approved editor.
  await transactions(page,'Accounting Transfer');
  await page.locator('#transactions-body [data-edit="'+out.id+'"]').click();
  await page.locator('#edit-destination').selectOption({label:'Synthetic Third'});
  await page.locator('#edit-note').fill('Accounting combined edit');
  const combinedRevision=db.revision,combinedCalls=observed.calls.filter(([,path])=>path==='/api/transfers/save').length;
  await saveMovement(page);
  db=await oracle(instance);
  assert.equal(db.revision,combinedRevision+1);
  assert.equal(observed.calls.filter(([,path])=>path==='/api/transfers/save').length,combinedCalls+1);
  assert.equal(db.transactions.find(r=>r.id===out.id).note,'Accounting combined edit');
  let sides=db.transactions.filter(r=>r.transfer_id===out.transfer_id);
  assert.equal(sides.find(r=>r.transfer_leg==='in').product_id,db.products.find(p=>p.name==='Synthetic Third').id);
  await transactions(page,'Accounting Transfer');
  await page.locator('#transactions-body [data-edit="'+out.id+'"]').click();
  await page.locator('#edit-account').selectOption({label:'Synthetic Third'});
  await page.locator('#edit-destination').selectOption({label:'Synthetic Account'});
  await saveMovement(page);
  db=await oracle(instance);
  out=db.transactions.find(r=>r.id===out.id);
  sides=db.transactions.filter(r=>r.transfer_id===out.transfer_id);
  assert.equal(sides.find(r=>r.transfer_leg==='out').product_id,db.products.find(p=>p.name==='Synthetic Third').id);
  await transactions(page,'Accounting Transfer');
  await page.locator('#transactions-body [data-edit="'+out.id+'"]').click();
  await page.locator('#unlink-movement').click();
  await consent(page);
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  db=await oracle(instance);
  assert.ok(db.transactions.filter(r=>r.id===out.id||r.id===incoming.id).every(r=>r.transfer_id===null));
  // Link two existing opposite movements through the bulk toolbar, then delete just one side.
  await transactions(page,'Accounting Transfer');
  await page.locator('#toggle-bulk').click();
  for(const box of await page.locator('#transactions-body [data-bulk-id]').all())await box.check();
  await page.locator('#bulk-link-transfer').click();
  await consent(page);
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  db=await oracle(instance);
  assert.ok(db.transactions.find(r=>r.id===out.id).transfer_id);
  await transactions(page,'Accounting Transfer');
  await page.locator('[data-delete="'+out.id+'"]').click();
  await expect(page.locator('dialog[open]')).toContainText(catalogIt['transactions.delete.kept_count'].replace('{count}','1'));
  const revision=db.revision;
  await page.locator('dialog[open]').press('Escape');
  assert.equal((await oracle(instance)).revision,revision);
  await page.locator('[data-delete="'+out.id+'"]').click();
  await consent(page);
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  db=await oracle(instance);
  assert.equal(db.transactions.some(r=>r.id===out.id),false);
  assert.equal(db.transactions.find(r=>r.id===incoming.id).transfer_id,null);
  assert.equal(db.models[0].definition,before.models[0].definition);
  assert.deepEqual(observed.errors,[]);
  await secretsAbsent(page);
 }finally{await context.close();await instance.stop();}
});

test('Settings, local drafts, native opening preview and preservation of unrelated models',{timeout:120000},async()=>{
 const instance=await accountingFixture(),context=await italianContext({viewport:{width:1280,height:1200}}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await ready(page,'Synthetic USD');await settings(page);const before=await oracle(instance);
  await page.locator('#add-rule').click();
  const draft=page.locator('.rule-row').last();
  await draft.locator('.rule-contains').fill('Accounting local draft');
  await draft.locator('.rule-category').selectOption({label:'Synthetic Category'});
  await profileAction(page,'Backup automatici').click();
  await page.locator('dialog[open]').press('Escape');
  await expect(draft.locator('.rule-contains')).toHaveValue('Accounting local draft');
  assert.equal((await oracle(instance)).revision,before.revision);
  // A cancelled context switch leaves local input and its base revision intact.
  await profileAction(page,'Cambia profilo').click();await page.locator('#delete-confirm-dialog').press('Escape');await expect(draft.locator('.rule-contains')).toHaveValue('Accounting local draft');
  await draft.locator('[data-save-rule]').click();
  await expect(draft.locator('[data-save-rule]')).not.toBeVisible();
  let db=await oracle(instance);
  assert.equal(db.rules.find(r=>r.pattern==='Accounting local draft').category_id,before.categories[0].id);
  await draft.locator('[data-rule-handle]').focus();
  await draft.locator('[data-rule-handle]').press('Alt+ArrowUp');
  await expect.poll(async()=>(await oracle(instance)).rules.find(r=>r.pattern==='Accounting local draft').position).toBe(0);
  await expect(page.locator('#view-settings')).toHaveAttribute('aria-busy','false');
  await page.locator('[data-add-badge=categories]').click();
  await page.locator('#badge-name').fill('Accounting Category');
  await page.locator('#save-badge').click();
  await expect(page.locator('#badge-dialog')).not.toBeVisible();
  db=await oracle(instance);
  assert.ok(db.categories.some(c=>c.name==='Accounting Category'));
  await page.locator('#new-group').click();
  await page.locator('#group-name').fill('Accounting Group');
  await page.locator('#group-form [type=submit]').click();
  await expect(page.locator('#group-dialog')).not.toBeVisible();
  db=await oracle(instance);
  const group=db.groups.find(g=>g.name==='Accounting Group');
  assert.ok(group);
  const third=db.products.find(p=>p.name==='Synthetic Third');
  await page.locator('[data-add-badge=accounts]').click();
  await page.locator('#badge-name').fill('Accounting New Product');
  await page.locator('#product-group').selectOption(group.id);
  await page.locator('#product-type').selectOption('prepaid_card');
  await page.locator('#product-savings-enabled').check();
  await page.locator('#settings-target').fill('0.01');
  assert.deepEqual(await page.locator('#badge-form').evaluate(form=>[...form.elements].filter(input=>!input.validity.valid).map(input=>({id:input.id,value:input.value,message:input.validationMessage}))),[]);
  await page.locator('#save-badge').click();
  await expect(page.locator('#badge-dialog')).not.toBeVisible();
  await expect(page.locator('dialog[open] input[name=consent]')).toHaveCount(0);
  db=await oracle(instance);
  const created=db.products.find(p=>p.name==='Accounting New Product');
  assert.equal(created.savings_bps,1);
  assert.equal(created.group_id,group.id);
  const handle=id=>page.locator('[data-product-handle=product][data-move-id="'+id+'"]');
  await page.locator('#opening-balances-list').scrollIntoViewIfNeeded();
  await page.evaluate(()=>{globalThis.__dragEvents=[];for(const kind of ['dragstart','dragover','drop','dragend'])document.addEventListener(kind,event=>__dragEvents.push({kind,prevented:event.defaultPrevented,product:event.target.closest('[data-drop-product]')?.dataset.dropProduct,group:event.target.closest('[data-drop-group]')?.dataset.dropGroup,owner:event.target.closest('[data-product-handle]')?.dataset.moveId,saving:document.querySelector('#view-settings').getAttribute('aria-busy')==='true'}));});
  await handle(third.id).dragTo(page.locator('[data-drop-product="'+created.id+'"]'));
  await expect.poll(async()=>{const actual=(await oracle(instance)).products.find(p=>p.id===third.id).group_id;return {actual,diagnostic:actual===group.id?null:await page.evaluate(()=>({events:__dragEvents,error:document.querySelector('#global-error').textContent,status:document.querySelector('#badge-order-status').textContent}))};}).toEqual({actual:group.id,diagnostic:null});
  await expect(page.locator('#view-settings')).toHaveAttribute('aria-busy','false');
  await handle(third.id).focus();
  await handle(third.id).press('Alt+ArrowLeft');
  await expect.poll(async()=>(await oracle(instance)).products.find(p=>p.id===third.id).group_id).toBe(null);
  await expect(page.locator('#view-settings')).toHaveAttribute('aria-busy','false');
  await page.locator('[data-product-handle=group][data-move-id="'+group.id+'"]').focus();
  await page.locator('[data-product-handle=group][data-move-id="'+group.id+'"]').press('Alt+ArrowUp');
  await expect.poll(async()=>(await oracle(instance)).meta[0].ungrouped_position).toBe(1);
  await expect(page.locator('#view-settings')).toHaveAttribute('aria-busy','false');
  const account=db.products.find(p=>p.name==='Synthetic Account'),revisionBeforeRefusal=(await oracle(instance)).revision;
  await page.locator('[data-drop-product="'+account.id+'"] [data-remove-badge]').click();
  await expect(page.locator('#settings-products-error')).toBeHidden();
   // The refusal is one essential error outcome, closed individually.
   const refusal=page.locator('.essential-notice').filter({hasText:'movimenti'});
   await expect(refusal).toHaveCount(1);
   await expect(refusal).toHaveAttribute('data-type','error');
   await expect(refusal.locator('.essential-message')).toHaveAttribute('role','alert');
   await expect(page.locator('dialog[open]')).toHaveCount(0);
   assert.equal((await oracle(instance)).revision,revisionBeforeRefusal);
   await refusal.locator('.toast-close').click();
   await expect(refusal).toHaveCount(0);
  await page.locator('[data-open-opening="'+third.id+'"]').click();
  await page.locator('.opening-enabled').check();
  await page.locator('.opening-date').fill('2026-01-01');
  await page.locator('#opening-balance-amount').fill('0');
  await page.locator('#opening-form [type=submit]').click();
  await expect(page.locator('dialog[open]').last().locator('table')).toHaveCount(2);
  await page.locator('dialog[open]').last().press('Escape');
  assert.equal((await oracle(instance)).products.find(p=>p.id===third.id).opening_date,null);
  await page.locator('#opening-form [type=submit]').click();
  await consent(page);
  await expect(page.locator('#opening-dialog')).not.toBeVisible();
  db=await oracle(instance);
  assert.equal(db.products.find(p=>p.id===third.id).opening_balance_minor,0);
  await page.locator('[data-open-opening="'+third.id+'"]').click();
  await expect(page.locator('.opening-enabled')).toBeChecked();
  await page.locator('.opening-enabled').uncheck();
  await page.locator('#opening-form [type=submit]').click();
  await consent(page);
  await expect(page.locator('#opening-dialog')).not.toBeVisible();
  db=await oracle(instance);
  assert.equal(db.products.find(p=>p.id===third.id).opening_balance_minor,null);
  assert.deepEqual(db.models,before.models);
  await expect(page.locator('#view-settings')).toHaveAttribute('aria-busy','false');
  assert.equal(await page.evaluate(async()=>(await import('/settings.js')).hasPendingSettings()),false,'No unconfirmed settings remain after the accepted operations');
  await page.setViewportSize({width:390,height:844});
  await page.locator('#opening-balances-list').scrollIntoViewIfNeeded();
  await overflow(page);
  await shot(page,'settings-it-light-390');
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await ready(page,'Synthetic USD');
  await expect(page.locator('.definitive-access')).toHaveCount(0);
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await newMovement(page,{amount:'1.23',description:'Accounting English expense'});
  await saveMovement(page);
  assert.equal((await oracle(instance)).transactions.find(row=>row.description==='Accounting English expense').amount_minor,-123);
  await settings(page);
  await page.setViewportSize({width:320,height:800});
  await page.locator('#opening-balances-list').scrollIntoViewIfNeeded();
  await overflow(page);
  await shot(page,'settings-en-dark-320');
  await page.setViewportSize({width:1280,height:900});
  await page.evaluate(()=>document.documentElement.style.zoom='2');
  await overflow(page);
  await page.selectOption('#settings-theme','system');
  await expect(page.locator('html')).toHaveAttribute('data-theme-preference','system');
  await secretsAbsent(page);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

async function newPlan(page,{kind='expense',amount='8,88',description='Accounting Plan',date='2026-11-20',destination=null}={}){
 await page.locator('[data-view=dashboard]').click();
 await page.locator('#new-plan').click();
 await page.locator('#edit-kind').selectOption(kind);
 await page.locator('#edit-date').fill(date);
 await page.locator('#edit-amount').fill(amount);
 await page.locator('#edit-description').fill(description);
 if(destination)await page.locator('#edit-destination').selectOption({label:destination});else await page.locator('#edit-category').selectOption({label:'Synthetic Category'});
 await page.locator('#edit-form [type=submit]').click();
 await expect(page.locator('#edit-dialog')).not.toBeVisible();
}
test('Protected profile, native plan confirmation/matching and modified import second consent',{timeout:120000},async()=>{
 const instance=await accountingFixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  await expect(page.locator('.definitive-access')).toBeVisible();
  assert.equal(observed.calls.some(([,path])=>path==='/api/public/open'),false);
  await open(page,'Synthetic-Accounting-Pass1!');
  await ready(page,'Synthetic USD');
  const initial=await oracle(instance);
  await newPlan(page);let db=await oracle(instance);let plan=db.planned.find(p=>p.description==='Accounting Plan');assert.equal(plan.amount_minor,-888);
  await page.locator('[data-plan-edit="'+plan.id+'"]').click();
  await page.locator('#edit-description').fill('Accounting Edited Plan');
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-dialog')).not.toBeVisible();
  await page.locator('[data-plan-confirm="'+plan.id+'"]').click();
  await page.locator('dialog[open] input[name=actual_date]').fill('2026-11-26');
  await page.locator('dialog[open] input[name=actual_amount]').fill('9,99');
  await consent(page);
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  db=await oracle(instance);
  let match=db.matches.find(m=>m.planned_id===plan.id);
  assert.ok(match);
  assert.equal(db.transactions.find(r=>r.id===match.transaction_id).amount_minor,-999);
  await page.locator('[data-plan-unlink="'+plan.id+'"]').click();
  await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#delete-confirm-dialog')).not.toBeVisible();
  db=await oracle(instance);
  assert.equal(db.matches.some(m=>m.planned_id===plan.id),false);
  await newMovement(page,{amount:'3,45',description:'Accounting Candidate'});
  await saveMovement(page);
  await newPlan(page,{amount:'3,44',description:'Accounting Match',date:'2026-11-22'});
  db=await oracle(instance);
  const candidate=db.transactions.find(r=>r.description==='Accounting Candidate'),planned=db.planned.find(r=>r.description==='Accounting Match');
  await page.locator('[data-plan-match="'+planned.id+'"]').click();
  await page.locator('#planned-match-search').fill('Accounting Candidate');
  await page.locator('[data-match-id="'+candidate.id+'"]').check();
  await expect(page.locator('#definitive-match-differences')).toBeVisible();
  await shot(page,'match-differences-it-desktop');
  await page.locator('#planned-match-save').click();
  await expect(page.locator('#planned-match-error')).toBeVisible();
  assert.equal((await oracle(instance)).matches.some(m=>m.planned_id===planned.id),false);
  await page.locator('#engine-match-accept').check();
  await page.locator('#planned-match-save').click();
  await expect(page.locator('#planned-match-dialog')).not.toBeVisible();
  db=await oracle(instance);
  assert.equal(db.matches.find(m=>m.planned_id===planned.id).transaction_id,candidate.id);
  await newPlan(page,{kind:'transfer',amount:'2,00',description:'Accounting Planned Transfer',date:'2026-11-20',destination:'Synthetic Cash'});
  db=await oracle(instance);
  const pair=db.planned.filter(p=>p.description==='Accounting Planned Transfer');
  assert.equal(pair.length,2);
  assert.equal(pair[0].amount_minor+pair[1].amount_minor,0);
  await page.locator('[data-plan-edit="'+pair[0].id+'"]').click();
  await page.locator('#edit-description').fill('Accounting Planned Transfer Edited');
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-dialog')).not.toBeVisible();
  db=await oracle(instance);
  assert.equal(db.planned.find(p=>p.id===pair[0].id).description,'Accounting Planned Transfer Edited');
  assert.equal(db.planned.find(p=>p.id===pair[1].id).description,'Accounting Planned Transfer');
  await page.locator('[data-plan-confirm="'+pair[0].id+'"]').click();
  await consent(page);
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  db=await oracle(instance);
  assert.equal(db.matches.filter(m=>pair.some(p=>p.id===m.planned_id)).length,2);
  // Deleting a planned side leaves the other side valid and keeps actual movements.
  const actualCount=db.transactions.length;
  await page.locator('[data-plan-delete="'+pair[0].id+'"]').click();
  await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#delete-confirm-dialog')).not.toBeVisible();
  db=await oracle(instance);
  assert.equal(db.transactions.length,actualCount);
  assert.equal(db.planned.some(p=>p.id===pair[0].id),false);
  assert.deepEqual(await page.evaluate(async()=>(await import('/i18n.js')).I18n.diagnostics()),[],'No localization diagnostic after planning');
  await page.locator('[data-view=import]').click();
  await expect(page.locator('#import-file')).toBeEnabled();
  await page.locator('#open-import-batches').click();
  await expect(page.locator('dialog[open]')).toContainText('synthetic-import.csv');
  await page.locator('dialog[open] [data-view-import-batch]').click();
  const batchDialog=page.locator('.batch-deletion-dialog'),beforeBatch=await oracle(instance),revision=db.revision;
  await expect(batchDialog.locator('.import-modified-warning')).toContainText('movimento modificato');
  await expect(batchDialog.locator('input[type=checkbox]')).toHaveCount(1);
  await expect(batchDialog.locator('[name=consent]')).not.toBeChecked();
  await expect(batchDialog.locator('.primary')).toBeDisabled();
  assert.deepEqual(await batchDialog.locator('[data-modified-movement]').evaluateAll(nodes=>nodes.map(node=>node.dataset.modifiedMovement)),beforeBatch.transactions.filter(row=>row.import_batch_id&&row.change_count>0).map(row=>row.id));
  await batchDialog.locator('[name=consent]').check();
  await shot(page,'batch-informed-consent-it-desktop');
  assert.equal((await oracle(instance)).revision,revision);
  await batchDialog.press('Escape');
  assert.deepEqual(await oracle(instance),beforeBatch);
  await page.locator('#open-import-batches').click();
  await page.locator('[data-view-import-batch]').click();
  await expect(batchDialog.locator('[name=consent]')).not.toBeChecked();
  await expect(batchDialog.locator('[name=consent]').locator('..')).toContainText('accetto anche la perdita');
  await expect(page.locator('dialog[open]')).toHaveCount(1);
  await consent(page);
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  db=await oracle(instance);
  assert.equal(db.batches.length,0);
  const external=db.transactions.find(r=>r.description==='External counterpart');
  assert.equal(external.kind,'income');
  assert.equal(external.amount_minor,3000);
  assert.equal(external.category_id,initial.categories[0].id);
  assert.equal(external.transfer_id,null);
  assert.deepEqual(db.models,initial.models);
  assert.deepEqual(observed.errors,[]);
  assert.deepEqual(await page.evaluate(async()=>(await import('/i18n.js')).I18n.diagnostics()),[],'No localization diagnostic after the complete plan/batch workflow');
  await secretsAbsent(page);
 }finally{await context.close();await instance.stop();}
});

test('Concurrent revisions, civil-day previews, duplicate submit, lost reply and late revoked response',{timeout:120000},async()=>{
 const instance=await accountingFixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  await ready(page,'Synthetic USD');
  await transactions(page,'Synthetic Expense');
  let db=await oracle(instance),expense=db.transactions.find(r=>r.description==='Synthetic Expense');
  await page.locator('#transactions-body [data-edit]').click();
  await page.locator('#edit-description').fill('Accounting stale draft');
  const competing=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:db.revision,transaction_id:null,product_id:expense.product_id,kind:'income',amount_minor:1,date:'2026-11-26',description:'Accounting competitor'});
  assert.equal(competing.status,200);
  await page.locator('#edit-form [type=submit]').click();/* A real revision conflict gets the same 409 as a refused resend of a committed write: the message must stay uncertain, never claim success or failure. */await expect(page.locator('#edit-error')).toHaveText(catalogIt['errors.data.conflict_write']);/* A real conflict must also restore focus to the still-open editor. */await expect(page.locator('#edit-form [type=submit]')).toBeFocused();
  await expect(page.locator('#edit-description')).toHaveValue('Accounting stale draft');
  db=await oracle(instance);
  assert.equal(db.transactions.find(r=>r.id===expense.id).description,'Synthetic Expense');
  assert.equal(db.transactions.filter(r=>r.description==='Accounting competitor').length,1);
  assert.equal(db.transactions.some(r=>r.description==='Accounting stale draft'),false);
  await page.locator('#close-edit').click();
  // A settings-preview conflict must refresh authoritative state too, while retaining the rejected input.
  await settings(page);
  await page.locator('#new-group').click();
  await page.locator('#group-name').fill('Accounting stale group');
  db=await oracle(instance);
  const competingSettings=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:db.revision,transaction_id:null,product_id:expense.product_id,kind:'income',amount_minor:1,date:'2026-11-26',description:'Accounting preview competitor'});
  assert.equal(competingSettings.status,200);
  await page.locator('#group-form [type=submit]').click();
  await expect(page.locator('#group-error')).toHaveText(JSON.parse(require('node:fs').readFileSync('web/locales/it-IT.json','utf8'))['settings.reload.concurrent']);
  await expect(page.locator('#group-name')).toHaveValue('Accounting stale group');
  db=await oracle(instance);
  assert.equal(db.groups.some(g=>g.name==='Accounting stale group'),false);
  await expect.poll(()=>page.evaluate(async()=>(await import('/state.js')).state.data_revision)).toBe(db.revision);
  await page.locator('#group-dialog').press('Escape');
  await transactions(page,'Synthetic Expense');
  await page.locator('#transactions-body [data-delete]').click();
  const revision=db.revision;
  await expect(page.locator('dialog[open] input[name=consent]').last()).toBeVisible();/* the preview has read 2026-11-28 before the day changes */await instance.control('DAY 2026-11-29','day');
  await consent(page);/* the dialog's own paragraph alert; the earlier group conflict may follow the dialog as an essential outcome */await expect(page.locator('dialog[open] p[role=alert]')).toBeVisible();
  assert.equal((await oracle(instance)).revision,revision);
  await page.locator('dialog[open]').press('Escape');
  await instance.control('DAY 2026-11-28','day');
  let writes=0,releaseResolve,heldResolve;const held=new Promise(ok=>heldResolve=ok),release=new Promise(ok=>releaseResolve=ok);
  await page.route('**/api/transactions/save',async route=>{writes++;const response=await route.fetch();heldResolve();await release;await route.fulfill({response});});
  await newMovement(page,{kind:'income',amount:'1,23',description:'Accounting double submit'});
  await page.locator('#edit-form [type=submit]').click();
  await held;
  await page.locator('#edit-form').evaluate(form=>form.dispatchEvent(new SubmitEvent('submit',{cancelable:true,bubbles:true,submitter:form.querySelector('[type=submit]')})));
  releaseResolve();
  await expect(page.locator('#edit-dialog')).not.toBeVisible();
  assert.equal(writes,1);
  await page.unroute('**/api/transactions/save');
  db=await oracle(instance);
  assert.equal(db.transactions.filter(r=>r.description==='Accounting double submit').length,1);
  let lost=0;
  await page.route('**/api/transactions/save',async route=>{lost++;const response=await route.fetch();assert.equal(response.status(),200);await observed.abortInjected(route);});
  await newMovement(page,{kind:'income',amount:'1,11',description:'Accounting lost reply'});
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-error')).toContainText(catalogIt['errors.engine.uncertain']);
  assert.equal(lost,1);
  db=await oracle(instance);
  assert.equal(db.transactions.filter(r=>r.description==='Accounting lost reply').length,1);
  await page.unroute('**/api/transactions/save');
  await page.locator('#close-edit').click();
  // A response body can be truncated after the native commit, independently of fetch admission.
  let truncated=0;
  await page.route('**/api/transactions/save',async route=>{truncated++;const response=await route.fetch();assert.equal(response.status(),200);await route.fulfill({status:200,contentType:'application/json',body:'{'});});
  await newMovement(page,{kind:'income',amount:'1,12',description:'Accounting truncated reply'});
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-error')).toContainText(catalogIt['errors.engine.uncertain']);
  assert.equal(truncated,1);
  db=await oracle(instance);
  assert.equal(db.transactions.filter(r=>r.description==='Accounting truncated reply').length,1);
  await page.unroute('**/api/transactions/save');
  await page.locator('#close-edit').click();
  // A confirmed write followed by a lost state read must remain a confirmed fact.
  let loseRead=true;await page.route('**/api/state?**',route=>{if(loseRead){loseRead=false;return observed.abortInjected(route);}return route.continue();});
  await newMovement(page,{kind:'income',amount:'2,22',description:'Accounting confirmed read lost'});await saveMovement(page);
   // One essential warning for the confirmed write; an earlier retained conflict may coexist.
   const confirmedRead=page.locator('.essential-notice').filter({hasText:catalogIt['errors.engine.completed_refresh']});
   await expect(confirmedRead).toHaveCount(1);
   await expect(confirmedRead).toHaveAttribute('data-type','warning');
   await expect(confirmedRead.locator('.essential-message')).toHaveText(catalogIt['errors.engine.completed_refresh']);
   db=await oracle(instance);
   assert.equal(db.transactions.filter(r=>r.description==='Accounting confirmed read lost').length,1);
   await page.unroute('**/api/state?**');
   await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
   await expect.poll(()=>page.evaluate(async()=>(await import('/state.js')).state.data_revision)).toBe(db.revision);
  // A second launch is refused while this page holds the single operational interface.
  const tab=await context.newPage(),tabWatch=watch(tab),second=await runtime(instance.directory,false,true);
  await visit(tab,second.url);
  await blockedInterface(tab);
  assert.equal(await second.exited,0);
  assert.equal(tabWatch.calls.some(([,p])=>p==='/api/public/open'),false);
  let responseResolve,continueResolve;
  const responded=new Promise(ok=>responseResolve=ok),continueResponse=new Promise(ok=>continueResolve=ok);
  await page.route('**/api/transactions/save',async route=>{const response=await route.fetch();responseResolve();await continueResponse;await route.fulfill({response});});
  await newMovement(page,{kind:'income',amount:'1,00',description:'Accounting late reply'});
  await page.locator('#edit-form [type=submit]').click();
  await responded;
  // No other page can end this session any more, so the engine ends it while the reply is held (the page's own
  // credentials, as an oracle), and the page learns it from its next read before the late reply arrives.
  assert.equal((await api(page,observed.credentials,'/api/session/close',{})).status,200);
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
  await expect(page.locator('.definitive-access')).toBeVisible();
  continueResolve();
  await expect(page.locator('#edit-dialog')).not.toBeVisible();
  assert.equal(await page.locator('#transactions-body').textContent(),'');
  assert.equal(await page.locator('#account-balances').textContent(),'');
  await page.unroute('**/api/transactions/save');
  await open(page);
  await ready(page,'Synthetic USD');
  db=await oracle(instance);
  assert.equal(db.transactions.filter(r=>r.description==='Accounting late reply').length,1);
  assert.deepEqual(observed.errors,[]);
  assert.deepEqual(tabWatch.errors,[]);
  await secretsAbsent(page);
  // The native COMMIT is real; only post-commit session availability is injected.
  let partial=0;
  await page.route('**/api/transactions/save',async route=>{partial++;const response=await route.fetch(),body=await response.json();assert.equal(body.outcome,'completed');body.session_available=false;await route.fulfill({status:200,json:body});});
  await newMovement(page,{kind:'income',amount:'1,00',description:'Accounting confirmed without session'});
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('.definitive-access')).toBeVisible();
  await expect(page.locator('#toast')).toHaveText(catalogIt['errors.engine.completed_no_session']);
  assert.equal(partial,1);
  db=await oracle(instance);
  assert.equal(db.transactions.filter(r=>r.description==='Accounting confirmed without session').length,1);
  assert.equal(await page.locator('#transactions-body').textContent(),'');
  await blockedInterface(tab);
  assert.deepEqual(observed.errors,[]);
  assert.deepEqual(tabWatch.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Dashboard and Movements New movement open one actual editor, write once each and keep the context',{timeout:120000},async()=>{
 const instance=await accountingFixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 const dashboardNew=page.locator('#dashboard-new-movement'),movementsNew=page.locator('#new-movement'),editor=page.locator('#edit-dialog');
 const editorState=()=>page.evaluate(()=>{const value=id=>document.getElementById(id).value;
  return {title:document.getElementById('edit-title').textContent,id:value('edit-id'),kind:value('edit-kind'),date:value('edit-date'),amount:value('edit-amount'),
   account:value('edit-account'),category:value('edit-category'),description:value('edit-description'),note:value('edit-note'),
   deletable:!document.getElementById('delete-movement').hidden,provenance:!document.getElementById('edit-provenance').hidden,
   deduction:document.getElementById('edit-deduction-enabled').checked};});
 const writes=()=>observed.calls.filter(([method,path])=>method==='POST'&&path==='/api/transactions/save').length;
 async function fill({kind,amount,description}){
  await page.locator('#edit-kind').selectOption(kind);await page.locator('#edit-date').fill('2026-11-27');
  await page.locator('#edit-account').selectOption({label:'Synthetic Account'});await page.locator('#edit-amount').fill(amount);
  await page.locator('#edit-description').fill(description);await page.locator('#edit-category').selectOption({label:'Synthetic Category'});
 }
 try{
  await visit(page,instance.url);
  await open(page,'Synthetic-Accounting-Pass1!');
  await ready(page,'Synthetic USD');
  // A Movements filter chosen earlier must survive a save made from the Dashboard.
  await transactions(page,'Entry point');
  await page.locator('[data-view=dashboard]').click();
  const initial=await oracle(instance),rows=Number(await page.locator('#nav-count').textContent());
  // Escape, Cancel, the close button and repeated keyboard opens never write; focus returns to the invoker.
  await dashboardNew.click();await expect(editor).toBeVisible();
  const fromDashboard=await editorState();
  await page.keyboard.press('Escape');await expect(editor).toBeHidden();await expect(dashboardNew).toBeFocused();
  await dashboardNew.click();await page.locator('#edit-form [data-cancel-via]').click();await expect(editor).toBeHidden();await expect(dashboardNew).toBeFocused();
  for(let open=0;open<3;open++){await dashboardNew.press('Enter');await expect(editor).toBeVisible();await page.locator('#close-edit').click();await expect(editor).toBeHidden();await expect(dashboardNew).toBeFocused();}
  await page.locator('[data-view=transactions]').click();
  await movementsNew.click();await expect(editor).toBeVisible();
  assert.deepEqual(await editorState(),fromDashboard,'Both entry points open the same new-movement editor state');
  await page.keyboard.press('Escape');await expect(editor).toBeHidden();await expect(movementsNew).toBeFocused();
  assert.equal(fromDashboard.title,catalogIt['transactions.editor.new_title']);
  assert.equal(fromDashboard.id,'');assert.equal(fromDashboard.deletable,false);assert.equal(fromDashboard.provenance,false);
  assert.equal(writes(),0);assert.equal((await oracle(instance)).revision,initial.revision);
  // One save from the Dashboard: one row, the Dashboard stays in view and is refreshed from the engine.
  await page.locator('[data-view=dashboard]').click();
  await dashboardNew.click();await fill({kind:'expense',amount:'12,34',description:'Entry point Dashboard'});
  await saveMovement(page);
  await expect(page.locator('#view-dashboard')).toBeVisible();await expect(dashboardNew).toBeFocused();
  await expect(page.locator('#nav-count')).toHaveText(String(rows+1));
  let db=await oracle(instance);
  const account=db.products.find(product=>product.name==='Synthetic Account').id;
  const added=db.transactions.filter(row=>!initial.transactions.some(old=>old.id===row.id));
  assert.equal(db.revision,initial.revision+1);assert.equal(added.length,1);assert.equal(writes(),1);
  assert.deepEqual([added[0].product_id,added[0].kind,added[0].amount_minor,added[0].date,added[0].description],[account,'expense',-1234,'2026-11-27','Entry point Dashboard']);
  await page.locator('[data-view=transactions]').click();
  await expect(page.locator('#filter-search')).toHaveValue('Entry point');
  await expect(page.locator('#transactions-body tr')).toHaveCount(1);await expect(page.locator('#transactions-body')).toContainText('Entry point Dashboard');
  // One save from Movements through the same editor.
  await movementsNew.click();await fill({kind:'income',amount:'5,00',description:'Entry point Movements'});
  await saveMovement(page);await expect(movementsNew).toBeFocused();
  await expect(page.locator('#transactions-body tr')).toHaveCount(2);
  const previous=db;db=await oracle(instance);
  const second=db.transactions.filter(row=>!previous.transactions.some(old=>old.id===row.id));
  assert.equal(db.revision,initial.revision+2);assert.equal(second.length,1);assert.equal(writes(),2);
  assert.deepEqual([second[0].product_id,second[0].kind,second[0].amount_minor,second[0].date,second[0].description],[account,'income',500,'2026-11-27','Entry point Movements']);
  assert.equal(db.planned.length,initial.planned.length,'No planned movement is created');
  // A draft opened from the Dashboard is refused, not overwritten, after a competing write.
  await page.locator('[data-view=dashboard]').click();
  await dashboardNew.click();await fill({kind:'expense',amount:'1,00',description:'Entry point stale draft'});
  const competing=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:db.revision,transaction_id:null,product_id:account,kind:'income',amount_minor:1,date:'2026-11-27',description:'Entry point competitor'});
  assert.equal(competing.status,200);
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-error')).toBeVisible();await expect(editor).toBeVisible();
  await expect(page.locator('#edit-description')).toHaveValue('Entry point stale draft');
  db=await oracle(instance);
  assert.equal(db.transactions.some(row=>row.description==='Entry point stale draft'),false);
  await page.keyboard.press('Escape');await expect(editor).toBeHidden();
  assert.deepEqual(observed.errors,[]);await secretsAbsent(page);
 }finally{await context.close();await instance.stop();}
});

test('Two real simultaneous pages: one obtains the single interface, the other is refused and never disturbs it',{timeout:90000},async()=>{
 const instance=await fixture(true),context=await italianContext(),first=await context.newPage(),second=await context.newPage(),a=watch(first),b=watch(second),claims=[];
 for(const page of [first,second])page.on('response',response=>{if(new URL(response.url()).pathname==='/api/public/interface')claims.push({page,status:response.status()});});
 try{
  // A request barrier releases both claims together; admission stays real. The winner's first state read is then held
  // until the other page has settled: before the single interface, a reply slower than 350 ms left the second tab on
  // the profile access page, and opening the profile there locked the first tab.
  let arrived=0,release,releaseRead;
  const both=new Promise(ok=>release=ok),readReleased=new Promise(ok=>releaseRead=ok);
  for(const page of [first,second]){
   await page.route('**/api/public/interface',async route=>{if(++arrived===2)release();await both;await route.continue();});
   await page.route('**/api/state?**',async route=>{await readReleased;await route.continue();});
  }
  const launch=await runtime(instance.directory,false,true);
  await Promise.all([visit(first,instance.url),visit(second,launch.url)]);
  assert.equal(await launch.exited,0);
  await expect.poll(()=>claims.length).toBe(2);
  assert.deepEqual(claims.map(claim=>claim.status).sort(),[200,409],'Exactly one claim obtains the interface');
  const winner=claims.find(claim=>claim.status===200).page,loser=claims.find(claim=>claim.status===409).page;
  const [winnerWatch,loserWatch]=winner===first?[a,b]:[b,a];
  await blockedInterface(loser);
  await expect(loser.getByRole('heading',{level:1})).toBeFocused();
  releaseRead();
  await ready(winner,'Synthetic USD');
  // An explicit retry while the winner is open is refused again and changes nothing for the winner.
  await loser.getByRole('button',{name:catalogIt['app.single_interface.retry']}).click();
  await expect.poll(()=>claims.length).toBe(3);
  assert.equal(claims[2].status,409);
  await blockedInterface(loser);
  await expect(loser.getByRole('heading',{level:1})).toBeFocused();
  assert.equal((await api(winner,winnerWatch.credentials,'/api/state?year=2026')).status,200,'The winner keeps its session');
  await ready(winner,'Synthetic USD');
  assert.equal(loserWatch.calls.some(([,path])=>['/api/public/open','/api/state'].includes(path)),false,'The refused page never opens or reads a profile');
  assert.equal(await loser.locator('.definitive-form').count(),0,'The refused page never shows the access form');
  assert.equal([...a.calls,...b.calls].filter(([,path])=>path==='/api/public/open').length,1,'The sole plain profile is opened once');
  assert.equal([...a.calls,...b.calls].filter(([,path])=>path==='/api/backups/auto/run').length,0);
  // Closing the winner gives the interface back. The other page's retry obtains it; the session the closed page left
  // open is reopened only through the access page.
  await winner.close();
  await loser.getByRole('button',{name:catalogIt['app.single_interface.retry']}).click();
  await expect(loser.locator('.definitive-access .definitive-form')).toBeVisible();
  await open(loser);
  await ready(loser,'Synthetic USD');
  assert.deepEqual(a.errors,[]);
  assert.deepEqual(b.errors,[]);
  await secretsAbsent(loser);
 }finally{await context.close();await instance.stop();}
});

// Copies one page's session storage into a new page, as a browser does when it duplicates a tab: the token and the
// session reference travel, the interface identifier (memory only) does not.
async function duplicate(source,context){
 const stored=await source.evaluate(()=>({...sessionStorage})),copy=await context.newPage();
 await copy.addInitScript(values=>{for(const [key,value] of Object.entries(values))sessionStorage.setItem(key,value);},stored);
 return copy;
}
function retry(page,catalog=catalogIt){return page.getByRole('button',{name:catalog['app.single_interface.retry']});}
function interfaceClaims(page){const statuses=[];page.on('response',response=>{if(new URL(response.url()).pathname==='/api/public/interface')statuses.push(response.status());});return statuses;}

test('A duplicated tab, reloads under a slow processor and a frozen holder keep exactly one operational interface',{timeout:120000},async()=>{
 const instance=await fixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await ready(page,'Synthetic USD');
  const copy=await duplicate(page,context),copyWatch=watch(copy),copyClaims=interfaceClaims(copy);
  await visit(copy,page.url());
  await blockedInterface(copy);await expect(copy.getByRole('heading',{level:1})).toBeFocused();
  assert.deepEqual(copyClaims,[409]);
  // Reloading the holder gives the interface back and claims it again; its stored session resumes without opening.
  const cdp=await context.newCDPSession(page);
  await cdp.send('Emulation.setCPUThrottlingRate',{rate:4});
  for(let index=0;index<10;index++){await page.reload();await ready(page,'Synthetic USD');}
  await cdp.send('Emulation.setCPUThrottlingRate',{rate:1});
  assert.equal(observed.calls.filter(([,path])=>path==='/api/public/open').length,1,'Reloads never reopen the profile');
  assert.deepEqual(copyClaims,[409],'The refused tab never retries by itself');
  // A frozen holder keeps the interface: the copy's explicit retry is refused, and the holder works on afterwards.
  await cdp.send('Page.setWebLifecycleState',{state:'frozen'});
  await retry(copy).click();await expect.poll(()=>copyClaims.length).toBe(2);assert.equal(copyClaims[1],409);
  await blockedInterface(copy);await expect(copy.getByRole('heading',{level:1})).toBeFocused();
  await cdp.send('Page.setWebLifecycleState',{state:'active'});
  await page.locator('[data-view=transactions]').click();await expect(page.locator('#transactions-body tr').first()).toBeVisible();
  assert.equal((await api(page,observed.credentials,'/api/state?year=2026')).status,200);
  // Closing the holder: the copy's retry obtains the interface and resumes the copied, still valid session.
  await page.close();
  await retry(copy).click();
  await ready(copy,'Synthetic USD');
  assert.equal(copyWatch.calls.some(([,path])=>path==='/api/public/open'),false,'The duplicate resumes, it never reopens');
  assert.deepEqual(observed.errors,[]);assert.deepEqual(copyWatch.errors,[]);
  await secretsAbsent(copy);
 }finally{await context.close();await instance.stop();}
});

test('Another browser is refused in its own language, and a crashed browser leaves no lasting refusal',{timeout:120000},async()=>{
 const instance=await fixture(true),context=await italianContext(),first=await context.newPage(),a=watch(first);
 const server=await chromium.launchServer(),other=await chromium.connect(server.wsEndpoint());let crashed=false;
 try{
  await visit(first,instance.url);await ready(first,'Synthetic USD');
  const otherPage=await (await other.newContext({locale:'en-GB'})).newPage(),b=watch(otherPage);
  const launch=await runtime(instance.directory,false,true);await visit(otherPage,launch.url);assert.equal(await launch.exited,0);
  await blockedInterface(otherPage,catalogEn);
  await expect(otherPage.locator('html')).toHaveAttribute('lang','en-GB');
  assert.equal((await api(first,a.credentials,'/api/state?year=2026')).status,200,'The first page keeps working');
  // The other browser obtains the interface once the first page is closed; the session that page left open is
  // reopened only through the access page.
  await first.close();
  await retry(otherPage,catalogEn).click();
  await expect(otherPage.locator('.definitive-access .definitive-form')).toBeVisible();
  await open(otherPage);await ready(otherPage,'Synthetic USD');
  assert.deepEqual(b.errors,[]);
  // The holding browser process ends abruptly. Once it has exited, a new page is not refused.
  const exited=new Promise(ok=>server.process().once('exit',ok));
  server.process().kill('SIGKILL');await exited;crashed=true;
  const next=await context.newPage(),c=watch(next),relaunch=await runtime(instance.directory,false,true);
  await visit(next,relaunch.url);
  await expect(next.locator('.definitive-access .definitive-form')).toBeVisible();
  await open(next);await ready(next,'Synthetic USD');
  assert.deepEqual(a.errors,[]);assert.deepEqual(c.errors,[]);
 }finally{if(!crashed){await other.close();await server.close();}await context.close();await instance.stop();}
});

test('Locking or changing profile keeps the single interface, and a stale copied session reopens nothing',{timeout:120000},async()=>{
 const instance=await accountingFixture(true),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await open(page,'Synthetic-Accounting-Pass1!');await ready(page,'Synthetic USD');
  const tab=await context.newPage(),tabWatch=watch(tab),tabClaims=interfaceClaims(tab),launch=await runtime(instance.directory,false,true);
  await visit(tab,launch.url);await blockedInterface(tab);
  // Copied now, while its session is valid; the lock below makes that session reference stale.
  const stale=await duplicate(page,context);
  // The engine's inactivity lock: the holder returns to the access page and still holds the interface.
  await instance.advance(15*60+1);
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
  await expect(page.locator('.definitive-access .definitive-form')).toBeVisible();
  // Keyboard retry from the refused tab: still refused, focus back on the explanation.
  await retry(tab).focus();await tab.keyboard.press('Enter');
  await expect.poll(()=>tabClaims.length).toBe(2);assert.deepEqual(tabClaims,[409,409]);
  await blockedInterface(tab);await expect(tab.getByRole('heading',{level:1})).toBeFocused();
  // Reopening and changing profile happen in the holder; the refused tab is never involved.
  await open(page,'Synthetic-Accounting-Pass1!');await ready(page,'Synthetic USD');
  await settings(page);await profileAction(page,'Cambia profilo').click();
  await expect(page.locator('.definitive-access .definitive-form')).toBeVisible();
  assert.deepEqual(tabClaims,[409,409]);assert.equal(tabWatch.calls.some(([,path])=>['/api/public/open','/api/state'].includes(path)),false);
  // A copy of the locked page's storage names an expired session: once it holds the interface it shows the access
  // page with no financial data, and opens nothing by itself.
  await page.close();
  const staleWatch=watch(stale);await visit(stale,instance.url.split('#')[0]);
  await expect(stale.locator('.definitive-access .definitive-form')).toBeVisible();
  assert.equal(await stale.locator('#transactions-body').textContent(),'');
  assert.equal(staleWatch.calls.some(([,path])=>path==='/api/public/open'),false);
  await retry(tab).click();await expect.poll(()=>tabClaims.length).toBe(3);assert.equal(tabClaims[2],409);
  assert.deepEqual(observed.errors,[]);assert.deepEqual(tabWatch.errors,[]);assert.deepEqual(staleWatch.errors,[]);
 }finally{await context.close();await instance.stop();}
});

// Static startup screen (web/index.html). It covers the time before the JavaScript start shows a usable state,
// so a start that stops early (a module that never loads) or is still waiting never leaves an empty page. With the
// style sheets it shows the logo and a loading bar, its bilingual text being for assistive technologies; without
// them the text itself is shown. A bilingual hint appears below the bar when the start takes more than 15 seconds;
// the tests drive that CSS animation with the Web Animations API instead of waiting.
// Interceptions below only fail or hold requests; the runtime, admission and profile opening stay real.
const STARTUP_IT='Avvio di Pecunia in corso.';
const STARTUP_EN='Pecunia is starting.';
const STARTUP_HINT_IT='L’avvio sta richiedendo più tempo del previsto. Se l’attesa persiste, prova a ricaricare la pagina.';
const STARTUP_HINT_EN='Starting is taking longer than expected. If the wait continues, try reloading the page.';
async function startupNoticeShown(page){
 const notice=page.locator('#startup-notice');
 await expect(notice).toBeVisible();
 // A loading bar is part of the screen: hidden from assistive technologies, which read the text instead.
 await expect(notice.locator('progress')).toHaveAttribute('aria-hidden','true');
 await expect(notice.locator('.sr-only > p[lang="it-IT"]')).toHaveText(STARTUP_IT);
 await expect(notice.locator('.sr-only > p[lang="en-GB"]')).toHaveText(STARTUP_EN);
 await expect(notice.locator('.startup-hint > p[lang="it-IT"]')).toHaveText(STARTUP_HINT_IT);
 await expect(notice.locator('.startup-hint > p[lang="en-GB"]')).toHaveText(STARTUP_HINT_EN);
 // The status says only that Pecunia is starting: the advice to reload is given once, by the hint.
 for(const text of [STARTUP_IT,STARTUP_EN])assert.ok(!/ricaricare|reloading/.test(text),'The status gives no reload advice');
 // A starting application is not an error and is not announced: no live region, no alert, no focus taken.
 assert.equal(await notice.evaluate(node=>node.closest('[role],[aria-live]')===null),true);
 assert.equal(await page.evaluate(()=>document.activeElement===document.body),true);
}
// Moves the start screen's hint animation to a time in milliseconds (no wall-clock wait) and reports whether the
// hint is visible and where the logo and the bar are.
async function startupHintAt(page,time){
 return page.locator('#startup-notice').evaluate((node,time)=>{
  const animation=document.getAnimations().find(item=>item.animationName==='startup-hint-reveal');
  animation.pause();animation.currentTime=time;
  const hint=node.querySelector('.startup-hint'),bar=node.querySelector('progress').getBoundingClientRect(),box=hint.getBoundingClientRect();
  const logo=[...node.querySelectorAll('img')].find(element=>getComputedStyle(element).display!=='none')?.getBoundingClientRect();
  return {delay:animation.effect.getTiming().delay,visible:getComputedStyle(hint).visibility==='visible',hintTop:box.top,barBottom:bar.bottom,
   logo:logo&&[logo.left,logo.top].join(),bar:[bar.left,bar.top,bar.width].join()};
 },time);
}
function contrastRatio(foreground,background){
 const luminance=color=>{const [r,g,b]=color.match(/\d+(\.\d+)?/g).slice(0,3).map(Number).map(value=>{value/=255;return value<=0.03928?value/12.92:((value+0.055)/1.055)**2.4;});return 0.2126*r+0.7152*g+0.0722*b;};
 const [light,dark]=[luminance(foreground),luminance(background)].sort((a,b)=>b-a);
 return (light+0.05)/(dark+0.05);
}

test('Static startup notice: failed or held module, handled start failure, normal start and no script or style sheet',{timeout:120000},async()=>{
 const instance=await fixture(true),launches=[];
 const launch=async()=>{const next=await runtime(instance.directory,false,true);assert.equal(await next.exited,0);launches.push(next);return next.url;};
 const contexts=[];const newContext=async options=>{const context=await italianContext(options);contexts.push(context);return context;};
 try{
  // 1. Intentional failure: an indispensable module never loads, so app.js never runs. The notice stays, readable
  //    and in both languages. This injection exercises only an unavailable module.
  const failed=await (await newContext()).newPage(),failedObserved=watch(failed);let aborted=0;
  await failed.route('**/profiles.js',route=>{aborted++;return failedObserved.abortInjected(route);});
  await failed.goto(new URL('/',instance.url).href);assert.equal(aborted,1);
  await startupNoticeShown(failed);await expect(failed.locator('body')).toHaveClass(/definitive-locked/);
  await expect(failed.getByRole('alert')).toHaveCount(0);assert.deepEqual(failedObserved.errors,[]);

  // 2. Normal start, no injected failure: the notice is in the served page and is gone once the application is ready.
  const normalContext=await newContext(),normal=await normalContext.newPage(),normalObserved=watch(normal);
  const root=await visit(normal,instance.url);assert.ok((await root.text()).includes('id="startup-notice"'));
  await ready(normal,'Synthetic USD');await expect(normal.locator('#startup-notice')).toHaveCount(0);
  await secretsAbsent(normal);assert.deepEqual(normalObserved.errors,[]);

  // 3. A module and then the bootstrap request are held until the test releases them. The notice is shown while each
  //    waits (also while the catalogues hide the body: data-i18n-pending) and the start then reaches the application.
  //    Same browser context as page 2, which is closed first: only one page holds the operational interface. Its
  //    session stays open in the engine, so the new page reaches the access page and opens the profile.
  await normal.close();
  const held=await normalContext.newPage(),heldObserved=watch(held),heldUrl=await launch();
  let moduleEntered,releaseModule,bootstrapEntered,releaseBootstrap,bootstrapCalls=0;
  const moduleArrived=new Promise(ok=>moduleEntered=ok),moduleReleased=new Promise(ok=>releaseModule=ok);
  const bootstrapArrived=new Promise(ok=>bootstrapEntered=ok),bootstrapReleased=new Promise(ok=>releaseBootstrap=ok);
  await held.route('**/profiles.js',async route=>{moduleEntered();await moduleReleased;await route.continue();});
  await held.route('**/api/public/bootstrap',async route=>{if(++bootstrapCalls===1){bootstrapEntered();await bootstrapReleased;}await route.continue();});
  await held.clock.setFixedTime(new Date('2026-11-28T12:00:00Z'));const loading=held.goto(heldUrl);
  await moduleArrived;await startupNoticeShown(held);
  // The hint waits 15 seconds, then appears below the bar without moving the logo or the bar; it is not announced
  // (no role or live region) and goes with the screen.
  const early=await startupHintAt(held,14999),late=await startupHintAt(held,15000);
  assert.equal(early.delay,15000);assert.equal(early.visible,false,'No hint during a normal start');
  assert.equal(late.visible,true,'Hint after 15 seconds');assert.ok(late.hintTop>=late.barBottom,'Hint below the loading bar');
  assert.deepEqual([late.logo,late.bar],[early.logo,early.bar],'The hint moves neither the logo nor the bar');
  // Accessibility tree: before 15 seconds only the status; afterwards the reload advice once in each language.
  const adviceAt=async time=>{await startupHintAt(held,time);const tree=await held.locator('#startup-notice').ariaSnapshot();
   return [(tree.match(/Avvio di Pecunia in corso\./g)||[]).length,(tree.match(/ricaricare/g)||[]).length,(tree.match(/reloading/g)||[]).length];};
  assert.deepEqual(await adviceAt(14999),[1,0,0],'Only the starting status before 15 seconds');
  assert.deepEqual(await adviceAt(15000),[1,1,1],'The reload advice once per language after 15 seconds');
  releaseModule();await bootstrapArrived;
  await expect(held.locator('html')).toHaveAttribute('data-i18n-pending','');await startupNoticeShown(held);
  releaseBootstrap();await loading;await expect(held.locator('.definitive-access')).toBeVisible();await open(held);
  await ready(held,'Synthetic USD');await expect(held.locator('#startup-notice')).toHaveCount(0);
  await secretsAbsent(held);assert.deepEqual(heldObserved.errors,[]);

  // 4. Start failures already handled by the application keep their own message, without the static notice:
  //    a failed language registry shows the emergency alert, and reloading after the failure starts normally;
  //    a page without admission shows the stopped page. Page 3 is closed first (one operational interface), so the
  //    reloaded page reaches the access page of the session that page 3 left open, and opens it.
  await held.close();
  const handled=await normalContext.newPage(),handledObserved=watch(handled),handledUrl=await launch();
  await handled.route('**/locales/languages.json',route=>handledObserved.abortInjected(route));
  await visit(handled,handledUrl);await expect(handled.getByRole('alert')).toHaveText('Open Pecunia from the application’s launch link to continue.');
  await expect(handled.locator('#startup-notice')).toHaveCount(0);
  await handled.unroute('**/locales/languages.json');await handled.reload();
  await expect(handled.locator('.definitive-access')).toBeVisible();await open(handled);await ready(handled,'Synthetic USD');
  await expect(handled.locator('#startup-notice')).toHaveCount(0);await expect(handled.getByRole('alert')).toHaveCount(0);assert.deepEqual(handledObserved.errors,[]);
  const unauthorized=await (await newContext()).newPage(),unauthorizedObserved=watch(unauthorized);await unauthorized.goto(new URL('/',instance.url).href);
  await expect(unauthorized.locator('.definitive-access')).toContainText('collegamento');
  await expect(unauthorized.locator('#startup-notice')).toHaveCount(0);
  assert.deepEqual(unauthorizedObserved.errors,[]);

  // 5. Without JavaScript, at a compact width (320 CSS px, the reflow width of 1280 px at 400% zoom): without the
  //    style sheet the native HTML text is readable; with it, also in forced colours, the logo and the loading bar
  //    are the only content, centred, and the text stays available to assistive technologies only.
  //    These are structural and computed-colour checks, not a WCAG qualification.
  for(const [name,options,styles] of [['no-css',{},false],['light',{},true],['forced-dark',{forcedColors:'active',colorScheme:'dark'},true]]){
   const page=await (await newContext({javaScriptEnabled:false,viewport:{width:320,height:568},...options})).newPage(),pageObserved=watch(page);
   if(!styles)await page.route('**/*.css',route=>pageObserved.abortInjected(route));
   await page.goto(new URL('/',instance.url).href);await startupNoticeShown(page);
   const layout=await page.locator('#startup-notice').evaluate(node=>{const box=node.getBoundingClientRect(),text=node.querySelector('p'),style=getComputedStyle(text),bar=node.querySelector('progress');
    const shown=[...node.querySelectorAll('img,progress')].filter(element=>element.getClientRects().length&&getComputedStyle(element).display!=='none').map(element=>element.getBoundingClientRect());
    return {top:box.top,right:box.right,overflow:node.scrollWidth>node.clientWidth,fontSize:parseFloat(style.fontSize),bodyFontSize:parseFloat(getComputedStyle(document.documentElement).fontSize),
     textShown:text.getBoundingClientRect().width>1,shown:shown.map(rect=>({left:rect.left,right:rect.right,top:rect.top,bottom:rect.bottom})),
     barColor:getComputedStyle(bar).color,background:getComputedStyle(document.body).backgroundColor};});
   assert.ok(layout.top<568&&layout.right<=320&&!layout.overflow,name+': the screen is on the first screen without horizontal scrolling');
   if(!styles){
    // Readable size: never smaller than the page's own body text (the browser default without the style sheet).
    assert.ok(layout.textShown,name+': without style sheets the text itself is shown');
    assert.ok(layout.fontSize>=layout.bodyFontSize,name+': text not smaller than the body text');
    // No animation without style sheets: the hint is shown at once, after the status text.
    await expect(page.locator('#startup-notice .startup-hint')).toBeVisible();
   }else{
    assert.equal((await startupHintAt(page,0)).visible,false,name+': no hint at the start');
    const hint=await startupHintAt(page,15000);
    assert.ok(hint.visible&&hint.hintTop>=hint.barBottom,name+': the delayed hint appears below the bar');
    await expect(page.locator('main')).toBeHidden();await expect(page.locator('.sidebar')).toBeHidden();
    assert.ok(!layout.textShown,name+': no visible text during a normal start');
    assert.ok(layout.shown.length>=1&&layout.shown.every(rect=>rect.top>=0&&rect.bottom<=568&&Math.abs((rect.left+rect.right)/2-160)<1),name+': logo and bar on the first screen, centred');
    if(name==='light')assert.ok(contrastRatio(layout.barColor,layout.background)>=3,name+': loading indicator contrast at least 3:1');
   }
   assert.deepEqual(pageObserved.errors,[]);
  }
 }finally{for(const context of contexts)await context.close();await instance.stop();}
});

test('Global fiscal card and drill-down agree across groups and all pages',async()=>{
 const {visit,api,assertClean}=require('./gui_preview/runtime.cjs');
 for(const scenario of ['plain','protected']){
 const v=await visit(browser,{scenario}),{page,runtime,observed}=v;
 try{
  if(scenario==='protected'){await page.locator('[name=unlock]').fill(require('./gui_preview/runtime.cjs').PASSWORD);await page.locator('.definitive-access button.primary').click();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);}
  const oracle=()=>runtime.control('ORACLE','oracle');
  let db=await oracle();const products=db.products;
  for(let i=0;i<53;i++){
   const product=products[i%products.length],deduction=i===0?5000:i===1?4500:i===2?500:1;
   const response=await api(page,observed.credentials,'/api/transactions/save',{
    expected_revision:(await oracle()).revision,product_id:product.id,kind:'expense',amount_minor:-deduction,
    deduction_minor:deduction,date:i===0?'2026-11-30':'2026-11-01',description:'Synthetic fiscal '+i});
   assert.equal(response.status,200);
  }
  await page.evaluate(async()=>{await(await import('/state.js')).refresh();});
  db=await oracle();const expected=db.transactions.filter(r=>r.kind==='expense'&&r.deduction_minor>0&&r.date.startsWith('2026-11'));
  const total=expected.reduce((sum,r)=>sum+r.deduction_minor,0);
  const groups=await page.locator('#dashboard-group option').evaluateAll(nodes=>nodes.map(n=>n.value));
  for(const group of groups){
   if(group!==await page.locator('#dashboard-group').inputValue()){
    const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/state');
    await page.selectOption('#dashboard-group',group);await response;
    await expect.poll(()=>page.evaluate(async()=>(await import('/state.js')).native.group_id||'')).toBe(group);
   }
   await expect(page.locator('#deduction-summary')).toBeVisible();
   assert.equal(await page.evaluate(async()=>(await import('/state.js')).state.global_deduction_minor),total);
   const button=page.locator('#show-deduction-movements');await expect(button).toBeVisible();
   await page.locator('#filter-search').evaluate(node=>node.value='incompatible');
   await button.focus();await page.keyboard.press('Enter');
   await expect(page.locator('#view-transactions')).toBeVisible();
   await expect(page.locator('#filter-from')).toHaveValue('2026-11-01');
   await expect(page.locator('#filter-to')).toHaveValue('2026-11-30');
   await expect(page.locator('#filter-search')).toHaveValue('');
   const actual=[];
   for(;;){
    actual.push(...await page.locator('#transactions-body [data-edit]').evaluateAll(nodes=>nodes.map(n=>n.dataset.edit)));
    if(await page.locator('#next-page').isDisabled())break;
    await page.locator('#next-page').click();
   }
   assert.deepEqual(actual.sort(),expected.map(r=>r.id).sort());
   assert.equal(await page.evaluate(async()=>String((await import('/transactions.js')).filteredTotals((await import('/transactions.js')).getFiltered()).fiscal_deduction_minor)),String(total));
   await expect(page.locator('#filtered-summary')).toContainText(new Intl.NumberFormat('it-IT',{minimumFractionDigits:2,maximumFractionDigits:2}).format(total/100));
   await page.locator('[data-view=dashboard]').click();
  }
  assert.deepEqual(await oracle(),db);
  const annualResponse=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/state');
  await page.selectOption('#dashboard-month','all');await annualResponse;
  await expect.poll(()=>page.evaluate(async()=>(await import('/state.js')).native.month)).toBe(null);
  await page.locator('#show-deduction-movements').click();
  await expect(page.locator('#filter-from')).toHaveValue('2026-01-01');
  await expect(page.locator('#filter-to')).toHaveValue('2026-12-31');
  assert.equal(await page.evaluate(async()=>String((await import('/transactions.js')).filteredTotals((await import('/transactions.js')).getFiltered()).fiscal_deduction_minor)),String(total));
  await page.locator('[data-view=dashboard]').click();
  await page.locator('#deduction-summary').screenshot({path:require('node:path').join(runtime.directory,'..','global-fiscal.png')});
  const edited=expected[0];
  const changed=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:db.revision,transaction_id:edited.id,product_id:edited.product_id,kind:'expense',amount_minor:edited.amount_minor,deduction_minor:null,date:edited.date,description:edited.description});
  assert.equal(changed.status,200);
  await page.evaluate(async()=>{await(await import('/state.js')).refresh();});
  assert.equal(await page.evaluate(async()=>(await import('/state.js')).state.global_deduction_minor),total-edited.deduction_minor);
  const periodResponse=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/state');
  await page.selectOption('#dashboard-month','2026-12');await periodResponse;
  await expect.poll(()=>page.evaluate(async()=>(await import('/state.js')).native.month)).toBe(12);
  await expect(page.locator('#deduction-summary')).toBeHidden();
  await expect(page.getByRole('button',{name:'Vedi detrazioni fiscali',exact:true})).toHaveCount(0);
  await page.locator('#definitive-profile-trigger').click();
  await page.locator('#definitive-profile-menu').getByRole('button',{name:'Cambia profilo',exact:true}).click();
  await expect(page.locator('body')).toHaveClass(/definitive-locked/);
  await expect(page.locator('#deduction-summary')).toBeEmpty();
  await assertClean(page,observed);
 }finally{await v.close();}
 }
});

test('Dashboard category links preserve accepted periods, identities and product scopes across actual and forecast views',async()=>{
 const {visit,api,assertClean,overflow}=require('./gui_preview/runtime.cjs');
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language,theme:language==='it-IT'?'light':'dark',width:language==='it-IT'?1440:390});
  const {page,runtime,observed}=v,oracle=()=>runtime.control('ORACLE','oracle');
  try{
   const snapshot=()=>page.evaluate(async()=>(await import('/state.js')).native);
   const refresh=()=>page.evaluate(async()=>{await(await import('/state.js')).refresh();});
   const save=async(path,body)=>{
    const response=await api(page,observed.credentials,path,{expected_revision:(await oracle()).revision,...body});
    assert.equal(response.status,200,JSON.stringify(response.body));
   };
   let native=await snapshot(),layout=structuredClone(native.settings.product_layout);
   layout.groups[1].products.push(layout.groups[0].products.pop());
   await save('/api/settings/save',{product_layout:layout,categories:[...native.settings.categories,
    {name:language==='it-IT'?'Da classificare':'Uncategorised'},{name:'Forecast only'},{name:'Extra category'}]});
   await refresh();native=await snapshot();
   const ordinary=native.settings.categories.find(c=>c.name==='Synthetic Category').id;
   const named=native.settings.categories.find(c=>c.name===(language==='it-IT'?'Da classificare':'Uncategorised')).id;
   const forecast=native.settings.categories.find(c=>c.name==='Forecast only').id;
   const extra=native.settings.categories.find(c=>c.name==='Extra category').id;
   const products=(await oracle()).products,first=layout.groups[0].products[0].id;
   for(let i=0;i<60;i++)await save('/api/transactions/save',{
    product_id:i<53?layout.groups[0].products[i%2].id:products[i%products.length].id,
    kind:'expense',amount_minor:-(100+i),date:i===0?'2026-11-30':'2026-11-20',category_id:ordinary,description:'Category page '+i});
   for(const category of [null,named,extra])for(const product of products)await save('/api/transactions/save',{
    product_id:product.id,kind:'expense',amount_minor:-321,date:'2026-11-30',category_id:category,description:'Distinct category'});
   for(const [kind,amount,date]of [['income',500,'2026-11-20'],['expense',-727,'2026-12-31'],['expense',-828,'2025-11-20']])await save('/api/transactions/save',{
    product_id:first,kind,amount_minor:amount,date,category_id:ordinary,description:'Period and kind boundary'});
   for(const category of [ordinary,forecast])await save('/api/plans/save',{
    operation:'create',product_id:first,kind:'expense',amount_minor:-999,date:'2026-11-30',category_id:category,description:'Category projection'});
   await refresh();
   const prepared=await oracle();
   const select=async(id,value,key,expected=value)=>{
    await page.selectOption(id,value);
    await expect.poll(async()=>(await snapshot())[key]).toBe(expected);
   };
   // Unmatched plans on or after the civil reference day (2026-11-28) are the pending plans, from the SQL oracle.
   const pending=prepared.planned.filter(row=>!prepared.matches.some(match=>match.planned_id===row.id)&&row.date>='2026-11-28');
   async function listed(expected,expectedPlans=[]){
    const seen=[],plans=[];
    for(;;){
     seen.push(...await page.locator('#transactions-body [data-edit]').evaluateAll(nodes=>nodes.map(node=>node.dataset.edit)));
     plans.push(...await page.locator('#transactions-body [data-plan-edit]').evaluateAll(nodes=>nodes.map(node=>node.dataset.planEdit)));
     if(await page.locator('#next-page').isDisabled())break;
     await page.locator('#next-page').click();
    }
    assert.deepEqual(seen.sort(),expected.map(row=>row.id).sort());
    assert.deepEqual(plans.sort(),expectedPlans.map(row=>row.id).sort());
    // Net expenses cover every listed row, actual and planned, so they equal the linked category amount.
    const sum=[...expected,...expectedPlans].reduce((sum,row)=>sum-BigInt(row.amount_minor),0n);
    assert.equal(await page.evaluate(async()=>String((await import('/transactions.js')).currentTransactionView().summary.expenses)),String(sum));
   }
   const scopes=['',layout.groups[0].id,layout.groups[1].id,'ungrouped'];
   for(const month of [11,null]){
    await select('#dashboard-month',month?'2026-11':'all','month',month);
    for(const group of scopes){
     if((await snapshot()).group_id!== (group||null))await select('#dashboard-group',group,'group_id',group||null);
     for(const planned of [false,true]){
      await page.locator('#include-planned').setChecked(planned);
      await expect.poll(async()=>(await snapshot()).include_planned).toBe(planned);
      let accepted=await snapshot();
      const report=accepted.category_report[planned?'scenario':'actual'].categories.filter(c=>c.expense_count);
      const links=page.locator('#category-chart a');assert.equal(await links.count(),report.length);
      if(report.length>3){
       if(await page.locator('#toggle-categories').getAttribute('aria-expanded')==='true')await page.locator('#toggle-categories').click();
       await expect(links.nth(3)).toBeHidden();
       await page.locator('#toggle-categories').click();await expect(links.nth(3)).toBeVisible();
      }
      if(planned)await expect(page.locator('#categories-panel .panel-heading p')).toContainText(language==='it-IT'?'anche le uscite previste in attesa':'also show pending planned expenses');
      for(const category of report){
       // Pending selector edits do not change the report that owns the rendered link.
       await page.locator('#dashboard-month').evaluate(node=>node.value=node.value==='all'?'2026-11':'all');
       const link=page.locator('#category-chart a[data-category-id="'+(category.category_id||'')+'"]');
       await link.focus();await page.keyboard.press('Enter');
       await expect(page.locator('#view-transactions')).toBeVisible();await expect(page.locator('#filter-category')).toBeFocused();
       await expect(page.locator('#filter-from')).toHaveValue(month?'2026-11-01':'2026-01-01');
       await expect(page.locator('#filter-to')).toHaveValue(month?'2026-11-30':'2026-12-31');
       await expect(page.locator('#filter-account')).toHaveValue(group==='ungrouped'?group:group?'group:'+group:'');
       const allowed=group==='ungrouped'?layout.ungrouped_products:group?layout.groups.find(g=>g.id===group).products:products;
       const member=row=>row.kind==='expense'&&row.category_id===category.category_id&&row.date.startsWith(month?'2026-11':'2026-')&&allowed.some(p=>p.id===row.product_id);
       const expected=prepared.transactions.filter(member),expectedPlans=planned?pending.filter(member):[];
       // The destination lists exactly the rows of the report that owns the link: its actual or its scenario rows.
       assert.equal(category.expense_count,expected.length+expectedPlans.length);
       assert.equal(String(category.expense_minor),String([...expected,...expectedPlans].reduce((sum,row)=>sum-BigInt(row.amount_minor),0n)));
       await expect(page.locator('#filter-include-planned')).toBeChecked({checked:planned});
       await listed(expected,expectedPlans);
       // Exact catalogue texts: the combined note also mentions actual transactions, so a fragment cannot tell them apart.
       await expect(page.locator('#transactions-actual-note')).toHaveText(JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'))[
        planned?'transactions.filters.combined_note':'transactions.filters.actual_only']);
       await page.locator('[data-view=dashboard]').click();
       await page.locator('#dashboard-month').evaluate((node,value)=>node.value=value,month?'2026-11':'all');
      }
     }
    }
   }
   // Manual filters, export and fiscal navigation share the same current view.
   await select('#dashboard-group',layout.groups[0].id,'group_id');
   await page.locator('#category-chart a[data-category-id="'+ordinary+'"]').click();
   await page.selectOption('#filter-account','product:'+first);
   await page.selectOption('#filter-category',ordinary);
   const manualMember=row=>row.kind==='expense'&&row.product_id===first&&row.category_id===ordinary&&row.date.startsWith('2026-');
   const manual=prepared.transactions.filter(manualMember);
   // The Dashboard still includes plans here, so the list shows them; the export below must still send actual ids only.
   await listed(manual,pending.filter(manualMember));
   await page.locator('#export').click();await page.selectOption('[name=export_scope]','filtered');
   const request=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/export'),download=page.waitForEvent('download');
   await page.locator('dialog[open] button.primary').click();
   const exported=await request;assert.deepEqual(exported.postDataJSON().ids.sort(),manual.map(row=>row.id).sort());await download;
   await page.locator('[data-view=dashboard]').click();
   await page.locator('#show-deduction-movements').click();
   await expect(page.locator('#filter-account')).toHaveValue('');
   await expect(page.locator('#filter-kind')).toHaveValue('');
   await expect(page.locator('#filter-to')).toHaveValue('2026-12-31');
   // Pending search, bulk selection and pagination are discarded on category navigation.
   await page.locator('#reset-filters').click();await page.locator('#toggle-bulk').click();
   await page.locator('#bulk-select-page').check();await page.locator('#next-page').click();
   await page.locator('#filter-search').fill('incompatible');
   await page.locator('[data-view=dashboard]').click();
   await page.locator('#category-chart a[data-category-id="'+ordinary+'"]').click();
   await expect(page.locator('#filter-search')).toHaveValue('');await expect(page.locator('#previous-page')).toBeDisabled();
   assert.equal(await page.locator('#transactions-body [data-bulk-id]:checked').count(),0);
   await expect(page.locator('#filter-deduction')).not.toBeChecked();
   assert.deepEqual(await oracle(),prepared,'Navigation, filters and export never write financial data');
   await overflow(page);await assertClean(page,observed);
  }finally{await v.close();}
 }
});

test('Category scopes follow current membership, retain unavailable identities and clear at profile boundaries',async()=>{
 const {visit,api,assertClean,overflow}=require('./gui_preview/runtime.cjs');
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language,theme:language==='it-IT'?'dark':'light',width:390,hasTouch:true});
  const {page,runtime,observed}=v,oracle=()=>runtime.control('ORACLE','oracle');
  try{
   const snapshot=()=>page.evaluate(async()=>(await import('/state.js')).native);
   const refresh=()=>page.evaluate(async()=>{await(await import('/state.js')).refresh();});
   const save=async(body)=>assert.equal((await api(page,observed.credentials,'/api/settings/save',{expected_revision:(await oracle()).revision,...body})).status,200);
   let native=await snapshot(),layout=structuredClone(native.settings.product_layout),group=layout.groups[0].id;
   const category=native.settings.categories.find(c=>c.name==='Synthetic Category').id;
   await page.selectOption('#dashboard-group',group);await expect.poll(async()=>(await snapshot()).group_id).toBe(group);
   await page.locator('#include-planned').check();await expect.poll(async()=>(await snapshot()).include_planned).toBe(true);
   await page.locator('#category-chart a').first().focus();
   assert.equal(await page.locator('#category-chart a').first().evaluate(node=>getComputedStyle(node).textDecorationLine),'underline');
   await page.locator('#categories-panel').screenshot({path:join(runtime.directory,'..','category-'+language+'.png')});
   await page.locator('#category-chart a[data-category-id="'+category+'"]').tap();
   await expect(page.locator('#filter-category')).toBeFocused();
   await page.locator('#view-transactions').screenshot({path:join(runtime.directory,'..','transactions-'+language+'.png')});
   await page.evaluate(async()=>{globalThis.categoryTestSnapshot=(await import('/state.js')).native;});
   layout.groups[1].products.push(layout.groups[0].products.shift());layout.groups[0].name='Changed scope';
   await save({product_layout:layout});await refresh();
   await expect(page.locator('#filter-account')).toHaveValue('group:'+group);
   await expect(page.locator('#filter-account option:checked')).toContainText('Changed scope');
   const db=await oracle(),allowed=layout.groups[0].products.map(p=>p.id);
   const expected=db.transactions.filter(r=>r.kind==='expense'&&r.category_id===category&&r.date.startsWith('2026-11')&&allowed.includes(r.product_id)).map(r=>r.id).sort();
   assert.deepEqual(await page.evaluate(async()=>(await import('/transactions.js')).getFiltered().map(r=>r.id).sort()),expected);
   await page.locator('#filter-search').fill('keep this filter');
   await page.evaluate(async()=>{(await import('/transactions.js')).showCategoryMovements('',globalThis.categoryTestSnapshot);});
   await expect(page.locator('#filter-search')).toHaveValue('keep this filter');
   await page.locator('#filter-search').fill('');await page.locator('#filter-search').press('Tab');
   // Deleting the selected group must retain an explicit unavailable filter.
   layout.ungrouped_products.push(...layout.groups.shift().products);
   layout.ungrouped_position=layout.groups.length;
   // The existing refresh path first refuses the deleted Dashboard group, then rereads all groups.
   observed.expectHttpFailure('/api/state',400);
   const unavailable=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/state'&&new URL(response.url()).searchParams.get('group_id')===group&&response.status()===400);
   await save({product_layout:layout});await refresh();
   assert.equal((await unavailable).status(),400);
   await expect(page.locator('#filter-account')).toHaveValue('group:'+group);
   await expect(page.locator('#filter-account option:checked')).toHaveText(language==='it-IT'?'Selezione non disponibile (nessun movimento)':'Unavailable selection (no transactions)');
   assert.deepEqual(await page.evaluate(async()=>(await import('/transactions.js')).getFiltered()),[]);
   await page.selectOption('#filter-account','ungrouped');
   native=await snapshot();await save({categories:native.settings.categories.filter(c=>c.id!==category)});await refresh();
   await expect(page.locator('#filter-category')).toHaveValue(category);
   assert.deepEqual(await page.evaluate(async()=>(await import('/transactions.js')).getFiltered()),[]);
   await settings(page);await profileAction(page,language==='it-IT'?'Nuovo profilo':'New profile').click();
   await page.locator('dialog[open] input[name=name]').fill('Isolated category destination');await page.selectOption('dialog[open] select[name=currency]','EUR');
   await page.locator('dialog[open] button.primary').click();await ready(page,'Isolated category destination');
   await expect(page.locator('#filter-account')).toHaveValue('');await expect(page.locator('#filter-category')).toHaveValue('');
   await expect(page.locator('#filter-from')).toHaveValue('');await expect(page.locator('#filter-kind')).toHaveValue('');
   await page.evaluate(async()=>{(await import('/transactions.js')).showCategoryMovements('',globalThis.categoryTestSnapshot);delete globalThis.categoryTestSnapshot;});
   await expect(page.locator('#view-dashboard')).toBeVisible();await expect(page.locator('#category-chart a')).toHaveCount(0);
   await overflow(page);await assertClean(page,observed);
  }finally{await v.close();}
 }
});
