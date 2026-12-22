"use strict";
const {settleMotion}=require('./gui_preview/motion.cjs');
// Actual browser file selection and downloads over the native loopback runtime.
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {spawn,spawnSync}=require('node:child_process');
const {mkdirSync,readFileSync,writeFileSync}=require('node:fs');
const {join,resolve}=require('node:path');
const {randomUUID,createHash}=require('node:crypto');
const {chromium,expect}=require('playwright/test');
const {api:nativeApi,visit:runtimeVisit,assertClean,overflow}=require('./gui_preview/runtime.cjs');
const evidence=resolve(process.env.PECUNIA_GUI_EVIDENCE||join('.local/tools/test-runs/files',randomUUID()));
mkdirSync(evidence,{recursive:true});
const routeCoverage=new Set();
// The restore entry point is located by its current Italian catalogue label, not a copied literal.
const restoreLabel=JSON.parse(readFileSync('web/locales/it-IT.json','utf8'))['backups.restore.action'];
const catalogue=language=>JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'));
// Visible notifications carrying `message`; an outer notice that only wraps a matching inner one is not counted twice.
async function notificationsWith(page,message){
 return page.evaluate(message=>{
  const matches=[...document.querySelectorAll('[role=alert],[role=status],.notice,.toast')].filter(node=>node.getClientRects().length&&node.textContent.includes(message));
  return matches.filter(node=>!matches.some(other=>other!==node&&node.contains(other))).map(node=>node.id||node.className);
 },message);
}
let browser;before(async()=>{browser=await chromium.launch();});
// These workflows read Italian catalogue text over instances without a saved language: an unsaved preference is
// System, which follows the browser, so every context declares an Italian browser.
const italianContext=(options={})=>browser.newContext({locale:'it-IT',...options});
after(async()=>{await browser?.close();writeFileSync(join(evidence,'api-paths.json'),JSON.stringify([...routeCoverage].sort(),null,2)+'\n',{flag:'wx'});});
async function fixture({protectedProfile=false,directory=null,second=false}={}){
 directory=directory||join(evidence,'instance-'+randomUUID());
 const args=['-B','-E','-s','-m','tests.gui_runtime_worker',directory,...(second?['--second']:['--seed']),...(protectedProfile?['--accounting-protected']:[])];
 const child=spawn(resolve('.venv/Scripts/python.exe'),args,{windowsHide:true,stdio:['pipe','pipe','pipe']});
 let output='',errors='';
 const exited=new Promise(ok=>child.once('exit',ok));
 child.stderr.on('data',b=>errors+=b);
 const url=await new Promise((ok,no)=>{const timer=setTimeout(()=>no(Error('Native startup did not complete')),15000);child.stdout.on('data',b=>{output+=b;try{const value=JSON.parse(output.split('\n')[0]);clearTimeout(timer);ok(value.url);}catch{}});child.once('exit',code=>{clearTimeout(timer);no(Error('Runtime startup failed '+code+' '+errors));});});
 return {url,directory,child,exited,async stop(){if(child.exitCode===null)child.stdin.end('STOP\n');assert.equal(await exited,0);assert.ok(!errors.includes('Traceback'),'No unhandled Python error');}};
}
function watch(page){const calls=[],errors=[],authority={};page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>{const path=new URL(r.url()).pathname;if(!path.startsWith('/api/'))return;const h=r.headers();routeCoverage.add(r.method()+' '+path);calls.push({path,method:r.method(),filename:h['x-pecunia-file-name'],session:Boolean(h['x-pecunia-session'])});if(h['x-pecunia-token'])authority.instance=h['x-pecunia-token'];if(h['x-pecunia-session'])authority.session=h['x-pecunia-session'];if(h['x-pecunia-interface'])authority.interface=h['x-pecunia-interface'];});return {calls,errors,authority};}
// `refused`: the page is expected to be refused the single operational interface and to show only its explanation.
async function visit(page,url,password=null,{refused=false}={}){await page.clock.setFixedTime(new Date('2026-11-28T12:00:00Z'));await page.goto(url);if(refused){const heading=page.locator('.definitive-single-interface h1');await expect(heading).toBeVisible();await expect(heading).toHaveText(catalogue(await page.evaluate(()=>document.documentElement.lang))['app.single_interface.title']);await expect(page.locator('body')).toHaveClass(/definitive-locked/);return;}if(password){await page.locator('.definitive-access input[name=unlock]').fill(password);await page.locator('.definitive-access button.primary').click();}await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);await expect(page.locator('#definitive-profile')).toHaveCount(1);}
async function native(page,authority){return page.evaluate(async headers=>{const r=await fetch('/api/state?year=2026',{headers});if(!r.ok)throw Error('Native oracle read rejected');return(await r.json()).state;},{'X-Pecunia-Token':authority.instance,'X-Pecunia-Session':authority.session,'X-Pecunia-Interface':authority.interface});}
async function upload(page,bytes,name='synthetic.csv'){await page.locator('[data-view=import]').click();if(await page.locator('#import-done').isVisible())await page.locator('#import-another').click();await page.locator('#import-file').setInputFiles({name,mimeType:name.endsWith('.xlsx')?'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet':'text/csv',buffer:bytes});await expect(page.locator('#custom-mapping-panel')).toBeVisible();await expect(page.locator('#custom-field-value_date')).not.toBeVisible();}
async function mapping(page,prefix='custom',{currency=true,split=false}={}){
 await page.selectOption('#'+prefix+'-date-format','ymd');await page.selectOption('#'+prefix+'-decimal','dot');if(split)await page.selectOption('#'+prefix+'-amount-mode','split');
 for(const [field,column] of Object.entries(split?{date:'1',income:'2',expense:'3',description:'4'}:{date:'1',amount:'2',description:'3'}))await page.selectOption('#'+prefix+'-map-'+field,column);
 if(currency)await page.selectOption('#'+prefix+'-map-currency',split?'5':'4');
}
async function confirm(page){await page.locator('#confirm-import').click();await expect(page.locator('#delete-confirm-dialog')).toBeVisible();await page.locator('#accept-delete-confirm').click();await expect(page.locator('#import-done')).toBeVisible();}
async function shot(page,name){await page.screenshot({path:join(evidence,name+'.png')});}
function pythonOracle(operation,path,details={}){const r=spawnSync(resolve('.venv/Scripts/python.exe'),['-B','-E','-s','-m','tests.gui_file_fixtures',operation,path],{input:JSON.stringify(details),encoding:'utf8',windowsHide:true});assert.equal(r.status,0,r.stderr);return r.stdout.trim()?JSON.parse(r.stdout):null;}

test('Every documented import row problem code has a reason in both catalogues',()=>{
 // The engine's codes are read from its documented table and the shown reasons from the interface's own map, so a
 // code added on either side without a text, or a text for a code the engine never sends, fails here.
 const documented=[...readFileSync('docs/FINANCIAL-ENGINE.md','utf8').split('### Row problems and warnings')[1].split('File warnings:')[0]
   .matchAll(/`([a-z_]+\.[a-z_]+)`/g)].map(match=>match[1]).sort();
 const source=readFileSync('web/imports.js','utf8').split('const ISSUE_PROBLEM_KEYS=')[1].split('};')[0];
 const mapped=Object.fromEntries([...source.matchAll(/'([a-z_]+\.[a-z_]+)':'(imports\.issues\.problems\.[a-z_]+)'/g)].map(match=>[match[1],match[2]]));
 assert.equal(documented.length,23);assert.deepEqual(Object.keys(mapped).sort(),documented);
 for(const language of ['it-IT','en-GB']){
  const texts=catalogue(language);
  for(const key of new Set(Object.values(mapped)))assert.ok(texts[key],language+' '+key);
  assert.deepEqual(Object.keys(texts).filter(key=>key.startsWith('imports.issues.problems.')).sort(),[...new Set(Object.values(mapped))].sort());
 }
});

test('Real CSV mapping, selected source rows, commit, reimport and XLSX download',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({acceptDownloads:true}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  const csv=Buffer.from('Date;Amount;Description;Currency\n2026-11-28;-12.34;Synthetic CSV Expense;USD\n2026-11-28;20.01;=SYNTHETIC() link https://example.invalid;USD\n');
  await upload(page,csv,'synthetic € statement.csv');
  await mapping(page);
  await page.locator('#custom-preview').click();
  await expect(page.locator('#preview-body tr')).toHaveCount(2);
  await shot(page,'csv-preview');
  await confirm(page);
  const after=await native(page,observed.authority);
  assert.equal(after.movements.length,initial.movements.length+2);
  assert.equal(after.revision,initial.revision+1);
  assert.ok(after.movements.some(r=>r.amount_minor===-1234&&r.description==='Synthetic CSV Expense'));
  assert.ok(observed.calls.some(r=>r.filename==='synthetic%20%E2%82%AC%20statement.csv'));
  await page.locator('#import-another').click();
  await upload(page,csv);
  await mapping(page);
  await page.locator('#custom-preview').click();
  await expect(page.locator('#preview-body input[data-file-select]:disabled')).toHaveCount(2);
  await expect(page.locator('#confirm-import')).toBeDisabled();
  assert.equal((await native(page,observed.authority)).revision,after.revision);
  await page.locator('[data-view=transactions]').click();
  await page.locator('#filter-search').fill('Synthetic CSV Expense');
  await page.locator('#export').click();
  await page.selectOption('dialog[open] select[name=export_scope]','filtered');
  const downloaded=page.waitForEvent('download');
  await page.locator('dialog[open] .primary').click();
  const file=await downloaded,destination=join(evidence,randomUUID()+'.xlsx');
  await file.saveAs(destination);
  const workbook=pythonOracle('read-xlsx',destination);
  assert.equal(workbook.rows.length,2);
  assert.ok(JSON.stringify(workbook.rows).includes('Synthetic CSV Expense'));
  assert.equal((await native(page,observed.authority)).revision,after.revision);
  await page.locator('#export').click();
  const allDownload=page.waitForEvent('download');
  await page.locator('dialog[open] .primary').click();
  const allFile=await allDownload,allPath=join(evidence,randomUUID()+'.xlsx');
  await allFile.saveAs(allPath);
  const allBook=pythonOracle('read-xlsx',allPath);
  let found=false;
  for(let r=0;r<allBook.rows.length;r++)for(let c=0;c<allBook.rows[r].length;c++)if(allBook.rows[r][c]==='=SYNTHETIC() link https://example.invalid'){found=true;assert.equal(allBook.types[r][c],'s');}
  assert.equal(found,true,'Formula-like and URL text remains literal in the native workbook');
  assert.equal(allBook.hyperlinks,0);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Native XLSX split model, test without writes, JSON round trip and explicit settings save',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({acceptDownloads:true}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  const initial=await native(page,observed.authority);
  await page.locator('[data-view=settings]').click();
  await page.locator('#new-model').click();
  await expect(page.locator('#model-preview-mapping-panel')).toBeHidden();
  const input=join(evidence,randomUUID()+'.xlsx');
  pythonOracle('make-xlsx',input);
  await page.locator('#model-preview-file').setInputFiles(input);
  await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();
  await mapping(page,'model-preview',{split:true});
  await page.locator('#model-name').fill('Synthetic split model');
  await page.locator('#model-test').click();
  await expect(page.locator('#model-sample-body tr')).toHaveCount(2);
  await expect(page.locator('#model-sample-body')).toContainText('123,45');
  assert.equal((await native(page,observed.authority)).revision,initial.revision);
  await page.locator('#apply-model-editor').scrollIntoViewIfNeeded();
  await shot(page,'model-native-xlsx-test');
  await page.locator('#apply-model-editor').click();
  await expect(page.locator('#model-editor-dialog')).not.toBeVisible();
  const saved=await native(page,observed.authority);
  assert.equal(saved.settings.import_models.length,1);
  assert.equal(saved.revision,initial.revision+1);
  assert.deepEqual(saved.settings.product_layout,initial.settings.product_layout);
  assert.equal(saved.settings.import_models[0].columns.date,' Date ');
  await page.locator('#export-models').click();
  await page.locator('#model-export-reviewed').check();
  const downloading=page.waitForEvent('download');
  await page.locator('#apply-model-exchange').click();
  const downloaded=await downloading,path=join(evidence,randomUUID()+'.json');
  await downloaded.saveAs(path);
  const envelope=JSON.parse(readFileSync(path,'utf8'));
  assert.equal(envelope.format_version,1);
  assert.equal(envelope.templates.length,1);
  assert.equal(envelope.templates[0].id,undefined);
  assert.equal(envelope.templates[0].format_version,undefined);
  assert.equal(envelope.templates[0].columns.date,' Date ');
  await page.locator('#model-json-file').setInputFiles(path);
  await expect(page.locator('#model-exchange-dialog')).toBeVisible();
  await page.locator('[data-exchange-name]').fill('Synthetic imported model');
  assert.equal((await native(page,observed.authority)).revision,saved.revision);
  await page.locator('#apply-model-exchange').click();
  await expect(page.locator('#model-exchange-dialog')).not.toBeVisible();
  const imported=await native(page,observed.authority);
  assert.equal(imported.settings.import_models.length,2);
  assert.deepEqual(imported.settings.import_models.find(model=>model.id===saved.settings.import_models[0].id),saved.settings.import_models[0]);
  assert.deepEqual(imported.settings.categories,initial.settings.categories);
  // Editing a saved mapping without another file preserves exact headers and unrelated models.
  await page.locator('[data-edit-model="'+saved.settings.import_models[0].id+'"]').click();
  await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();
  await expect(page.locator('#model-test')).toBeDisabled();
  await page.locator('#model-name').fill('Synthetic renamed model');
  await page.locator('#apply-model-editor').click();
  await expect(page.locator('#model-editor-dialog')).not.toBeVisible();
  const edited=await native(page,observed.authority);
  assert.ok(edited.settings.import_models.some(model=>model.name==='Synthetic renamed model'&&model.columns.date===' Date '));
  assert.equal(edited.settings.import_models.length,2);
  await page.locator('[data-view=import]').click();
  await page.locator('#import-file').setInputFiles(input);
  await expect(page.locator('#custom-mapping-panel')).toBeVisible();
  await page.locator('#import-model-trigger').click();
  await page.locator('[data-model-choice="'+saved.settings.import_models[0].id+'"]').click();
  await expect(page.locator('#custom-amount-mode')).toHaveValue('split');
  await page.locator('#custom-preview').click();
  await expect(page.locator('#preview-body tr')).toHaveCount(2);
  await confirm(page);
  const done=await native(page,observed.authority);
  assert.ok(done.movements.some(row=>row.description==='Synthetic XLSX Income'&&row.amount_minor===12345));
  assert.ok(done.movements.some(row=>row.description==='Synthetic XLSX Expense'&&row.amount_minor===-1));
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Real plain/encrypted manual backups and restore into independent profiles',{timeout:120000},async()=>{
 for(const protectedProfile of [false,true]){
 const instance=await fixture({protectedProfile}),context=await italianContext({acceptDownloads:true}),page=await context.newPage(),observed=watch(page),password=protectedProfile?'Synthetic-Accounting-Pass1!':null;
 try{
  await visit(page,instance.url,password);await page.locator('[data-view=settings]').click();
  await page.locator('#definitive-profile').getByRole('button',{name:'Backup automatici',exact:true}).click();
  await page.locator('dialog[open] input[name=automatic]').check();
  await page.locator('dialog[open] .primary').click();
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  const initial=await native(page,observed.authority),source=join(instance.directory,'profiles',initial.profile.id+'.db'),hash=()=>createHash('sha256').update(readFileSync(source)).digest('hex'),originalHash=hash();
  await page.locator('#definitive-profile').getByRole('button',{name:'Crea backup',exact:true}).click();
  const downloading=page.waitForEvent('download');
  await page.locator('dialog[open] .primary').click();
  const downloaded=await downloading,archive=join(evidence,randomUUID()+'.pecunia');
  await downloaded.saveAs(archive);
  const artifact=pythonOracle('read-backup',archive);
  assert.equal(artifact.database,initial.profile.id+'.db');
  assert.equal(artifact.sha256,originalHash);
  assert.equal(artifact.encrypted,protectedProfile);
  assert.equal(hash(),originalHash);
  assert.equal((await native(page,observed.authority)).revision,initial.revision);
  if(!protectedProfile){await page.locator('#definitive-profile').getByRole('button',{name:'Cambia profilo',exact:true}).click();await expect(page.locator('.definitive-access')).toBeVisible();await page.locator('.definitive-access').getByRole('button',{name:restoreLabel,exact:true}).click();}
  else await page.locator('#definitive-profile').getByRole('button',{name:restoreLabel,exact:true}).click();
  await page.locator('dialog[open] input[name=backup_file]').setInputFiles(archive);
  await expect(page.locator('dialog[open] input[name=restore_name]')).toBeVisible();
  await shot(page,protectedProfile?'restore-encrypted-preview':'restore-plain-preview');
  await expect(page.locator('dialog[open] .primary')).toBeDisabled();
  await page.locator('dialog[open] input[name=restore_consent]').check();
  const inspected=observed.calls.filter(call=>call.path==='/api/public/backups/inspect').length;
  if(protectedProfile){await page.locator('dialog[open] input[name=restore_password]').fill('Wrong-Synthetic-Restore!');await page.locator('dialog[open] .primary').click();await expect(page.locator('dialog[open] [role=alert]')).toBeVisible();assert.equal(observed.calls.filter(call=>call.path==='/api/public/backups/restore').length,1);await page.locator('dialog[open] input[name=restore_password]').fill(password);}
  await page.locator('dialog[open] input[name=restore_name]').fill('Synthetic USD');
  await page.locator('dialog[open] .primary').click();
  await expect(page.locator('dialog[open] [role=alert]')).toBeVisible();
  await page.locator('dialog[open] input[name=restore_name]').fill('Synthetic Restored');
  if(protectedProfile)await page.locator('dialog[open] input[name=restore_password]').fill(password);
  const openedBefore=observed.calls.filter(call=>call.path==='/api/public/open').length;
  await page.locator('dialog[open] .primary').click();
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  assert.equal(observed.calls.filter(call=>call.path==='/api/public/backups/inspect').length,inspected);
  assert.equal(observed.calls.filter(call=>call.path==='/api/public/open').length,openedBefore,'Restore must not open another session');
  assert.ok(observed.calls.filter(call=>call.path.startsWith('/api/public/backups/')).every(call=>!call.session),'Restore uses only the instance token');
  if(!protectedProfile){await expect(page.locator('.definitive-access')).toBeVisible();}
  else {const still=await native(page,observed.authority);assert.equal(still.profile.id,initial.profile.id);await page.locator('#definitive-profile').getByRole('button',{name:'Cambia profilo',exact:true}).click();}
  // Do not reopen the enabled source: that is a separate, due automatic-backup operation.
  assert.equal(hash(),originalHash);
  await page.selectOption('.definitive-access select[name=profile]',{label:'Synthetic Restored'});
  if(password)await page.locator('.definitive-access input[name=unlock]').fill(password);
  await page.locator('.definitive-access button.primary').click();
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  const restored=await native(page,observed.authority);
  assert.notEqual(restored.profile.id,initial.profile.id);
  assert.equal(restored.profile.protected,protectedProfile);
  assert.equal(restored.currency_code,initial.currency_code);
  assert.equal(restored.revision,initial.revision);
  assert.deepEqual(restored.movements,initial.movements);
  assert.deepEqual(restored.plans,initial.plans);
  assert.deepEqual(restored.settings,initial.settings);
  assert.equal(restored.backup_settings.auto_enabled,false);
  assert.equal(restored.backup_settings.last_success_at,null);
  const checked=pythonOracle('read-db',join(instance.directory,'profiles',restored.profile.id+'.db'),{password});
  assert.deepEqual(checked.integrity,[['ok']]);
  assert.deepEqual(checked.foreign_keys,[]);
  assert.equal(checked.copies,0);
  assert.equal(hash(),originalHash);
  if(!protectedProfile){
   // A backup really runs; only response delivery/session availability is fault-injected.
   // Without a session the access screen hides <main>; the outcome stays visible in the access form's alert.
   let sent=0,downloads=0;page.on('download',()=>downloads++);
   for(const mode of ['lost','completed_without_session']){
    await page.route('**/api/backups/download',async route=>{sent++;const response=await route.fetch();assert.equal(response.status(),200);assert.equal(response.headers()['content-type'],'application/octet-stream');if(mode==='lost')return route.abort('failed');
     // Deterministically keep the closed dialog connected until the visible notice is verified.
     await page.locator('dialog[open]').evaluate(dialog=>{const remove=dialog.remove.bind(dialog);globalThis.__releaseBackupDialog=()=>{remove();delete globalThis.__releaseBackupDialog;delete globalThis.__closingBackupDialog;};globalThis.__closingBackupDialog=dialog;dialog.remove=()=>{};});
     await route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({outcome:'completed',session_available:false,session_error_code:'session.unavailable',session_warnings:[],download_available:false})});});
    await page.locator('[data-view=settings]').click();
    await page.locator('#definitive-profile').getByRole('button',{name:'Crea backup',exact:true}).click();
    await page.locator('dialog[open] .primary').click();
    if(mode==='lost'){await expect(page.locator('dialog[open] [role=alert]')).toContainText('potrebbe essere stata completata');await page.locator('dialog[open]').press('Escape');}
    else {await expect(page.locator('.definitive-access')).toBeVisible();await expect(page.locator('#profile-open-error')).toBeVisible();await expect(page.locator('#profile-open-error')).toContainText('non è stato possibile offrirlo');await expect(page.locator('#toast')).toHaveText('');assert.equal(await page.evaluate(()=>__closingBackupDialog.isConnected&&!__closingBackupDialog.open),true);await page.evaluate(()=>__releaseBackupDialog());}
    assert.equal(sent,mode==='lost'?1:2,'Each operation requires an explicit click; never retry');
    assert.equal(downloads,0,'Neither JSON facts nor lost bytes become a download');
    assert.equal(hash(),originalHash);
    await page.unroute('**/api/backups/download');
   }
  }
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
 }
});


test('Multipage choices use source identity, missing-currency consent and full filtered export',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({acceptDownloads:true}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const before=await native(page,observed.authority),lines=Array.from({length:61},(_,i)=>'2026-11-28;1.01;Synthetic Page '+String(i+1).padStart(2,'0'));
  await upload(page,Buffer.from('Date;Amount;Description\n'+lines.join('\n')+'\n'));
  await mapping(page,'custom',{currency:false});
  await page.locator('#custom-preview').click();
  await expect(page.locator('#preview-body tr')).toHaveCount(50);
  await page.locator('[data-file-select="2"]').uncheck();
  await page.locator('#preview-next').click();
  await expect(page.locator('#preview-body tr')).toHaveCount(11);
  await page.locator('[data-file-select="62"]').uncheck();
  await page.locator('#preview-previous').click();
  await expect(page.locator('[data-file-select="2"]')).not.toBeChecked();
  await expect(page.locator('#selection-count')).toContainText('59');
  await page.locator('#confirm-import').click();
  await expect(page.locator('#global-error')).toBeVisible();
  assert.equal(observed.calls.filter(call=>call.path==='/api/import/commit').length,0);
  await page.locator('#files-missing-currency input').check();
  await confirm(page);
  const saved=await native(page,observed.authority);
  assert.equal(saved.revision,before.revision+1);
  assert.equal(saved.movements.length,before.movements.length+59);
  assert.ok(!saved.movements.some(row=>row.description==='Synthetic Page 01'||row.description==='Synthetic Page 61'));
  await page.locator('[data-view=transactions]').click();
  await page.locator('#filter-search').fill('Synthetic Page');
  await expect(page.locator('#transactions-body tr')).toHaveCount(50);
  await page.locator('#export').click();
  await page.selectOption('[name=export_scope]','filtered');
  const download=page.waitForEvent('download');
  await page.locator('dialog[open] .primary').click();
  const file=await download,path=join(evidence,randomUUID()+'.xlsx');
  await file.saveAs(path);
  const workbook=pythonOracle('read-xlsx',path);
  assert.equal(workbook.rows.length,60,'All 59 filtered movements, not only the visible page');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

async function manual(page,{kind='income',account='Synthetic Account',amount='1000,01',description='Synthetic Income',date='2026-11-01'}={}){
 await page.locator('[data-view=transactions]').click();
 await page.locator('#new-movement').click();
 await page.selectOption('#edit-kind',kind);
 await page.selectOption('#edit-account',{label:account});
 await page.locator('#edit-date').fill(date);
 await page.locator('#edit-amount').fill(amount);
 await page.locator('#edit-description').fill(description);
 await page.locator('#edit-form [type=submit]').click();
 await expect(page.locator('#edit-dialog')).not.toBeVisible();
}

test('Explicit possible/contended consents, transfer link and differing planned match',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;-10.00;Synthetic Original;USD\n'));
  await mapping(page);
  await page.locator('#custom-preview').click();
  await expect(page.locator('#preview-body tr')).toHaveCount(1);
  await confirm(page);
  const original=(await native(page,observed.authority)).movements.find(row=>row.description==='Synthetic Original');
  await page.locator('[data-view=transactions]').click();
  await page.locator('#filter-search').fill('Synthetic Original');
  await expect(page.locator('#transactions-body tr')).toHaveCount(1);
  await page.locator('#transactions-body [data-edit="'+original.id+'"]').click();
  assert.deepEqual(observed.errors,[]);
  await expect(page.locator('#edit-dialog')).toBeVisible();
  await page.locator('#edit-description').fill('Synthetic Edited');
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-dialog')).not.toBeVisible();
  await manual(page,{account:'Synthetic Cash',amount:'42,00',description:'Synthetic Counterpart',date:'2026-11-28'});
  const before=await native(page,observed.authority),counterpart=before.movements.find(row=>row.description==='Synthetic Counterpart'),plan=before.plans.find(row=>row.description==='Synthetic Forecast');
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;-10.00;Synthetic Original;USD\n2026-11-28;-10.00;Synthetic Edited;USD\n2026-11-28;-42.00;Synthetic Imported Transfer;USD\n2026-12-14;-24.99;Synthetic Imported Plan;USD\n'));
  await mapping(page);
  await page.locator('#custom-preview').click();
  await expect(page.locator('#preview-body tr')).toHaveCount(4);
  await page.locator('[data-file-select="2"]').check();
  await page.locator('[data-file-select="3"]').check();
  await page.locator('#confirm-import').click();
  await expect(page.locator('#global-error')).toBeVisible();
  assert.equal(observed.calls.filter(call=>call.path==='/api/import/commit').length,1);
  await page.locator('[data-file-flag=confirm_possible][data-source-row="2"]').check();
  await page.locator('[data-file-flag=confirm_contended][data-source-row="3"]').check();
  await page.selectOption('[data-file-suggestion=transfer][data-source-row="4"]',counterpart.id);
  await page.selectOption('[data-file-suggestion=plan][data-source-row="5"]',plan.id);
  await page.locator('#confirm-import').click();
  await expect(page.locator('#global-error')).toBeVisible();
  assert.equal(observed.calls.filter(call=>call.path==='/api/import/commit').length,1);
  await page.locator('[data-file-flag=accept_differences][data-source-row="5"]').check();
  await confirm(page);
  const saved=await native(page,observed.authority);
  assert.equal(saved.movements.length,before.movements.length+4);
  assert.equal(saved.revision,before.revision+1);
  const linked=saved.movements.find(row=>row.description==='Synthetic Imported Transfer'),old=saved.movements.find(row=>row.id===counterpart.id),matched=saved.movements.find(row=>row.description==='Synthetic Imported Plan');
  assert.equal(linked.transfer_peer_id,counterpart.id);
  assert.equal(old.transfer_peer_id,linked.id);
  assert.equal(linked.amount_minor,-4200);
  assert.equal(old.amount_minor,4200);
  assert.equal(saved.plans.find(row=>row.id===plan.id).matched_transaction_id,matched.id);
  assert.equal(matched.amount_minor,-2499);
  assert.equal(saved.plans.find(row=>row.id===plan.id).amount_minor,-2500);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


async function freshPreview(page,description){await page.locator('[data-view=import]').click();if(await page.locator('#preview-panel').isVisible())await page.locator('#cancel-preview').click();await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;-1.23;'+description+';USD\n'));await mapping(page);await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(1);}

// Only one page operates Pecunia (single operational interface), so the concurrent requests below are sent from the
// page itself with its own credentials: the engine must still refuse every import that a newer preview, file or write
// has made stale.
test('Concurrent requests replace authority; stale revision, double submit, lost commit and late revoked reply',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  await freshPreview(page,'Synthetic Wrong Product');
  await page.locator('#import-account').evaluate(input=>{input.selectedIndex=1;input.dispatchEvent(new Event('change'));});
  await expect(page.locator('#confirm-import')).toBeDisabled();
  await page.locator('#import-account').evaluate(input=>{input.selectedIndex=0;input.dispatchEvent(new Event('change'));});
  await expect(page.locator('#confirm-import')).toBeDisabled();
  await freshPreview(page,'Synthetic Replaced');
  const initial=await native(page,observed.authority);
  // A concurrent preview request replaces the native preview without replacing its file.
  const previewRequest=page.waitForRequest('**/api/import/preview');await freshPreview(page,'Synthetic Replaced Preview');const requestBody=(await previewRequest).postDataJSON();
  const replaced=await page.evaluate(async({authority,body})=>{const response=await fetch('/api/import/preview',{method:'POST',headers:{'Content-Type':'application/json','X-Pecunia-Token':authority.instance,'X-Pecunia-Session':authority.session,'X-Pecunia-Interface':authority.interface},body:JSON.stringify(body)});return {status:response.status,value:await response.json()};},{authority:observed.authority,body:requestBody});
  assert.equal(replaced.status,200);
  await page.locator('#confirm-import').click();
  await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#global-error')).toBeVisible();
  await expect(page.locator('#confirm-import')).toBeDisabled();
  assert.equal((await native(page,observed.authority)).revision,initial.revision);
  // A concurrent upload replaces the session's bank file: the preview on screen can no longer be imported.
  await freshPreview(page,'Synthetic Replaced');
  const uploaded=await page.evaluate(async authority=>{const response=await fetch('/api/files',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-Pecunia-File-Name':'other.csv','X-Pecunia-Token':authority.instance,'X-Pecunia-Session':authority.session,'X-Pecunia-Interface':authority.interface},body:'Date;Amount;Description;Currency\n2026-11-28;-2.00;Synthetic Other Upload;USD\n'});return response.status;},observed.authority);
  assert.equal(uploaded,200);
  await page.locator('#confirm-import').click();
  if(await page.locator('#delete-confirm-dialog').isVisible())await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#global-error')).toBeVisible();
  assert.equal((await native(page,observed.authority)).revision,initial.revision);
  assert.ok(!(await native(page,observed.authority)).movements.some(row=>/Synthetic (Replaced|Other Upload)/.test(row.description)));
  // A concurrent write makes the preview's revision stale.
  await freshPreview(page,'Synthetic Stale');
  const product=await page.locator('#import-account').inputValue();
  const written=await page.evaluate(async({authority,body})=>{const response=await fetch('/api/transactions/save',{method:'POST',headers:{'Content-Type':'application/json','X-Pecunia-Token':authority.instance,'X-Pecunia-Session':authority.session,'X-Pecunia-Interface':authority.interface},body:JSON.stringify(body)});return response.status;},
   {authority:observed.authority,body:{expected_revision:initial.revision,product_id:product,kind:'expense',amount_minor:-100,date:'2026-11-28',description:'Synthetic Concurrent'}});
  assert.equal(written,200);
  const concurrent=await native(page,observed.authority);
  await page.locator('#confirm-import').click();
  if(await page.locator('#delete-confirm-dialog').isVisible())await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#confirm-import')).toBeDisabled();
  assert.equal((await native(page,observed.authority)).revision,concurrent.revision);
  assert.ok(!(await native(page,observed.authority)).movements.some(row=>row.description==='Synthetic Stale'));
  await freshPreview(page,'Synthetic Lost Commit');
  let sent=0;
  await page.route('**/api/import/commit',async route=>{sent++;const body=route.request().postDataJSON();assert.ok(body.rows.every(row=>typeof row.confirm_possible==='boolean'&&typeof row.confirm_contended==='boolean'&&!('amount_minor' in row)&&!('description' in row)));const response=await route.fetch();assert.equal(response.status(),200);await route.abort('failed');});
  await page.locator('#confirm-import').click();
  await page.locator('#accept-delete-confirm').evaluate(button=>{button.click();button.click();});
  await expect(page.locator('#global-error')).toBeVisible();
  await expect(page.locator('#confirm-import')).toBeDisabled();
  assert.equal(sent,1);
  const lost=await native(page,observed.authority);
  assert.equal(lost.revision,concurrent.revision+1);
  assert.equal(lost.movements.filter(row=>row.description==='Synthetic Lost Commit').length,1);
  await page.unroute('**/api/import/commit');
  // Hold only delivery of a real native preview; then revoke its session and open a different profile.
  let release,heldResolve,deliveredResolve;const released=new Promise(ok=>release=ok),held=new Promise(ok=>heldResolve=ok),delivered=new Promise(ok=>deliveredResolve=ok);
  await page.locator('#cancel-preview').click();
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;-3.00;PrivateOldFileSentinel;USD\n'));
  await mapping(page);
  await page.route('**/api/import/preview',async route=>{const response=await route.fetch();assert.equal(response.status(),200);heldResolve();await released;await route.fulfill({response});deliveredResolve();});
  await page.locator('#custom-preview').click();
  await held;
  await page.locator('#definitive-profile-trigger').click();
  await page.locator('#definitive-profile-menu').getByRole('button',{name:'Cambia profilo',exact:true}).click();
  if(await page.locator('#delete-confirm-dialog').isVisible())await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('.definitive-access')).toBeVisible();
  await page.locator('.definitive-access').getByRole('button',{name:'Nuovo profilo',exact:true}).click();
  await page.locator('dialog[open] input[name=name]').fill('Synthetic Isolated');
  await page.locator('dialog[open] button.primary').click();
  await expect(page.locator('#definitive-profile .definitive-profile-name')).toHaveText('Synthetic Isolated');
  release();
  await delivered;
  await page.unroute('**/api/import/preview');
  await page.evaluate(()=>new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(ok))));
  assert.equal(await page.evaluate(()=>document.body.textContent.includes('PrivateOldFileSentinel')),false);
  assert.equal(await page.locator('#import-file').evaluate(input=>input.files.length),0);
  assert.equal((await native(page,observed.authority)).movements.length,0);
  assert.deepEqual(await page.evaluate(()=>Object.keys(localStorage)),[]);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Invalid inputs, native row warnings, rejected downloads and model draft conflict',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({acceptDownloads:true}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);await page.locator('[data-view=settings]').click();
  for(const buffer of [Buffer.from('{broken'),Buffer.from('{"format":"pecunia-import-templates","format_version":1,"templates":[],"unexpected":true}'),Buffer.from('{"format":"pecunia-import-templates","format_version":1,"format_version":1,"templates":[]}'),Buffer.from([0xff,0xfe])]){
   await page.locator('#global-error').evaluate(node=>{node.hidden=true;node.textContent='';});
   await page.locator('#model-json-file').setInputFiles({name:'invalid.json',mimeType:'application/json',buffer});
   await expect(page.locator('#global-error')).toBeVisible();
   await expect(page.locator('#model-exchange-dialog')).not.toBeVisible();
   assert.equal((await native(page,observed.authority)).revision,initial.revision);
  }
  await page.locator('#definitive-profile').getByRole('button',{name:restoreLabel,exact:true}).click();
  await page.locator('dialog[open] input[name=backup_file]').setInputFiles({name:'invalid.pecunia',mimeType:'application/octet-stream',buffer:Buffer.from('Not an archive')});
  await expect(page.locator('dialog[open] [role=alert]')).toBeVisible();
  await expect(page.locator('dialog[open] .primary')).toBeDisabled();
  await page.locator('dialog[open]').press('Escape');
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.00;Synthetic Wrong Currency;EUR\n'));
  await mapping(page);
  await page.locator('#global-error').evaluate(node=>{node.hidden=true;node.textContent='';});
  await page.locator('#custom-preview').click();
  await expect(page.locator('#toast-message')).toContainText('valuta diversa');
  await expect(page.locator('#toast-message')).toHaveAttribute('role','alert');
  assert.equal((await native(page,observed.authority)).revision,initial.revision);
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;invalid;Synthetic Bad Amount;USD\n2026-11-28;0.01;Synthetic Caf\xe9;USD\n','latin1'));
  await mapping(page);
  await expect(page.locator('#custom-warning')).toContainText('1252');
  await page.locator('#custom-preview').click();
  await expect(page.locator('#preview-errors')).toContainText('1252');
  // The row problem has its own box, under its source row; the encoding note stays a separate notice.
  const rowIssues=page.locator('#preview-row-issues');
  await expect(rowIssues).toHaveClass(/\bdanger\b/);await expect(page.locator('#preview-errors')).not.toHaveClass(/\bdanger\b/);
  await expect(rowIssues.locator('#preview-row-issues-summary')).toHaveText('1 riga non verrà importata. È stato rilevato 1 errore.');
  await expect(rowIssues.locator('.row-issue-scroll > ul > li > strong')).toHaveText(['Riga 2']);
  await expect(rowIssues.locator('.row-issue-scroll > ul > li > ul > li')).toHaveText(['Importo: non è un importo valido nel formato scelto.']);
  await shot(page,'native-row-warnings');
  await page.locator('#cancel-preview').click();
  assert.equal((await native(page,observed.authority)).revision,initial.revision);
  let downloads=0;page.on('download',()=>downloads++);await page.locator('[data-view=transactions]').click();
  for(const kind of ['mime','size','json']){
   await page.route('**/api/export',async route=>{if(kind==='json')return route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:{code:'data.conflict'}})});const response=await route.fetch();const body=await response.body(),headers={...response.headers()};if(kind==='mime')headers['content-type']='text/plain';else headers['content-length']=String(body.length+1);await route.fulfill({response,headers,body});});
   // The dialog's own paragraph alert: an earlier essential outcome may also follow the active dialog.
   await page.locator('#export').click();
   await page.locator('dialog[open] .primary').click();
   await expect(page.locator('dialog[open] p[role=alert]')).toBeVisible();
   assert.equal(downloads,0,'Invalid or error responses cannot become files');
   await page.locator('dialog[open]').press('Escape');
   await page.unroute('**/api/export');
  }
  await page.locator('[data-view=settings]').click();
  await page.locator('#new-model').click();
  await page.locator('#model-preview-file').setInputFiles({name:'model.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.00;Synthetic Model;USD\n')});
  await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();
  await mapping(page,'model-preview');
  await page.locator('#model-name').fill('Synthetic Unsaved Draft');
  // A concurrent write (only this page can operate, so it is sent with this page's own credentials) changes the
  // revision under the open draft.
  const written=await page.evaluate(async({authority,body})=>{const response=await fetch('/api/transactions/save',{method:'POST',headers:{'Content-Type':'application/json','X-Pecunia-Token':authority.instance,'X-Pecunia-Session':authority.session,'X-Pecunia-Interface':authority.interface},body:JSON.stringify(body)});return response.status;},
   {authority:observed.authority,body:{expected_revision:(await native(page,observed.authority)).revision,product_id:await page.locator('#import-account').inputValue(),kind:'expense',amount_minor:-100,date:'2026-11-28',description:'Synthetic Changed Revision'}});
  assert.equal(written,200);
  const changed=await native(page,observed.authority);
  await page.locator('#apply-model-editor').click();
  await expect(page.locator('#model-editor-error')).toBeVisible();
  await expect(page.locator('#model-name')).toHaveValue('Synthetic Unsaved Draft');
  await expect(page.locator('#model-preview-map-date')).toHaveValue('1');
  const after=await native(page,observed.authority);
  assert.equal(after.revision,changed.revision);
  assert.deepEqual(after.settings.import_models,initial.settings.import_models);
  assert.deepEqual(after.settings.categories,initial.settings.categories);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('A second launch cannot replace an open restore, and a lost restore reply preserves the original and never retries',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({acceptDownloads:true}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  await page.locator('[data-view=settings]').click();
  const initial=await native(page,observed.authority),source=join(instance.directory,'profiles',initial.profile.id+'.db'),originalHash=createHash('sha256').update(readFileSync(source)).digest('hex');
  await page.locator('#definitive-profile').getByRole('button',{name:'Crea backup',exact:true}).click();
  const downloading=page.waitForEvent('download');
  await page.locator('dialog[open] .primary').click();
  const archive=join(evidence,randomUUID()+'.pecunia');
  await(await downloading).saveAs(archive);
  const restoreOpen=async target=>{await target.locator('[data-view=settings]').click();await target.locator('#definitive-profile').getByRole('button',{name:restoreLabel,exact:true}).click();await target.locator('dialog[open] input[name=backup_file]').setInputFiles(archive);await expect(target.locator('dialog[open] input[name=restore_name]')).toBeVisible();};
  await restoreOpen(page);
  // A second launch is refused (single operational interface) and leaves the open restore dialog untouched.
  const second=await fixture({directory:instance.directory,second:true}),tab=await context.newPage(),other=watch(tab);
  await visit(tab,second.url,null,{refused:true});
  assert.equal(await second.exited,0);
  await expect(page.locator('dialog[open] input[name=restore_name]')).toBeVisible();
  assert.equal(other.calls.some(call=>!['/api/public/handshake','/api/public/bootstrap','/api/public/interface'].includes(call.path)),false);
  assert.equal(observed.calls.filter(call=>call.path==='/api/public/backups/restore').length,0);
  let sent=0;
  await page.route('**/api/public/backups/restore',async route=>{sent++;const response=await route.fetch();assert.equal(response.status(),200);assert.equal((await response.json()).outcome,'completed');await route.abort('failed');});
  await page.locator('dialog[open] input[name=restore_name]').fill('Synthetic Lost Restore');
  await page.locator('dialog[open] input[name=restore_consent]').check();
  const opens=observed.calls.filter(call=>call.path==='/api/public/open').length;
  await page.locator('dialog[open] .primary').evaluate(button=>{button.click();button.click();});
  await expect(page.locator('dialog[open] [role=alert]')).toBeVisible();
  await expect(page.locator('dialog[open] .primary')).toBeDisabled();
  assert.equal(sent,1);
  assert.equal(observed.calls.filter(call=>call.path==='/api/public/open').length,opens);
  const state=await native(page,observed.authority);
  assert.equal(state.profile.id,initial.profile.id);
  assert.equal(state.revision,initial.revision);
  const profiles=await page.evaluate(async token=>(await(await fetch('/api/public/bootstrap',{headers:{'X-Pecunia-Token':token}})).json()).profiles,observed.authority.instance);
  assert.equal(profiles.filter(profile=>profile.name==='Synthetic Lost Restore').length,1);
  assert.equal(createHash('sha256').update(readFileSync(source)).digest('hex'),originalHash);
  assert.deepEqual(observed.errors,[]);
  assert.deepEqual(other.errors,[]);
 }finally{await context.close();await instance.stop();}
});


// Restore failure branches after a lost reply: a failed profile reread and a dialog that is no longer connected.
// The restore really completes natively; only the reply (and, in case 1, the reread) is lost by controlled injection.
test('Restore lost reply: failed profile reread and disconnected dialog report the problem without retry',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({acceptDownloads:true}),page=await context.newPage(),observed=watch(page);
 const catalog=JSON.parse(readFileSync('web/locales/it-IT.json','utf8'));
 try{
  await visit(page,instance.url);await page.locator('[data-view=settings]').click();
  const initial=await native(page,observed.authority),source=join(instance.directory,'profiles',initial.profile.id+'.db'),originalHash=createHash('sha256').update(readFileSync(source)).digest('hex');
  await page.locator('#definitive-profile').getByRole('button',{name:'Crea backup',exact:true}).click();
  const downloading=page.waitForEvent('download');
  await page.locator('dialog[open] .primary').click();
  const archive=join(evidence,randomUUID()+'.pecunia');
  await(await downloading).saveAs(archive);
  const openRestore=async name=>{
   await page.locator('#definitive-profile').getByRole('button',{name:restoreLabel,exact:true}).click();
   await page.locator('dialog[open] input[name=backup_file]').setInputFiles(archive);
   await page.locator('dialog[open] input[name=restore_name]').fill(name);await page.locator('dialog[open] input[name=restore_consent]').check();
   await expect(page.locator('dialog[open] .primary')).toBeEnabled();
  };
  const restoredCount=async name=>(await page.evaluate(async token=>(await(await fetch('/api/public/bootstrap',{headers:{'X-Pecunia-Token':token}})).json()).profiles,observed.authority.instance)).filter(profile=>profile.name===name).length;
  let sent=0,disconnect=false;
  await page.route('**/api/public/backups/restore',async route=>{
   sent++;const response=await route.fetch();assert.equal((await response.json()).outcome,'completed');
   if(disconnect)await page.evaluate(()=>document.querySelector('dialog[open]').remove());
   await route.abort('failed');
  });

  // 1. Dialog still open, the profile reread fails: the dialog keeps the uncertain restore message.
  await openRestore('Synthetic Reread Failure');
  await page.route('**/api/public/bootstrap',route=>route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:{code:'engine.failed'}})}));
  await page.locator('dialog[open] .primary').click();
  await expect(page.locator('dialog[open] [role=alert]')).toHaveText(catalog['errors.engine.uncertain']);
  await page.unroute('**/api/public/bootstrap');
  await expect(page.locator('dialog[open] input[name=backup_file]')).toBeEnabled();await expect(page.locator('dialog[open] .primary')).toBeDisabled();
  assert.equal(sent,1);assert.equal(await restoredCount('Synthetic Reread Failure'),1);
  await page.locator('dialog[open]').press('Escape');await expect(page.locator('dialog[open]')).toHaveCount(0);

  // 2. The dialog is gone when the reply is lost: the problem moves to the global notice.
  await openRestore('Synthetic Disconnected Dialog');disconnect=true;
  await page.locator('dialog[open] .primary').click();
  await expect(page.locator('#global-error')).toHaveText(catalog['errors.engine.uncertain']);await expect(page.locator('dialog[open]')).toHaveCount(0);
  assert.equal(sent,2);assert.equal(await restoredCount('Synthetic Disconnected Dialog'),1);
  // The busy state was released: a new restore can be prepared and submitted.
  disconnect=false;await openRestore('Synthetic After Release');await page.locator('dialog[open]').press('Escape');
  assert.equal(sent,2,'Never retried');
  const after=await native(page,observed.authority);assert.equal(after.profile.id,initial.profile.id);assert.equal(after.revision,initial.revision);
  assert.equal(createHash('sha256').update(readFileSync(source)).digest('hex'),originalHash);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Real file controls on mobile, Italian/English and light/dark',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({viewport:{width:1280,height:900},deviceScaleFactor:1.5}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  await freshPreview(page,'Synthetic Long description <img src=x onerror=alert(1)>');
  await shot(page,'desktop-it-light-import');
  assert.equal(await page.locator('#preview-body img').count(),0);
  await page.locator('#cancel-preview').click();
  await page.locator('[data-view=settings]').click();
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await expect(page.locator('.definitive-access')).toHaveCount(0);
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  await expect(page.locator('#definitive-profile-trigger')).toBeVisible();
  await freshPreview(page,'Synthetic English dark');
  await page.setViewportSize({width:390,height:844});
  await expect(page.locator('#confirm-import')).toContainText('Confirm');
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'No global mobile overflow; table scroll is intentional');
  await shot(page,'mobile-en-dark-import');
  await page.locator('#cancel-preview').click();
  await page.setViewportSize({width:1280,height:900});
  await page.locator('[data-view=transactions]').click();
  await page.locator('#export').click();
  await page.setViewportSize({width:390,height:844});
  await page.locator('dialog[open] select').focus();
  await page.keyboard.press('Tab');
  await shot(page,'mobile-en-dark-export');
  await page.locator('dialog[open]').press('Escape');
  await expect(page.locator('#export')).toBeFocused();
  await page.setViewportSize({width:1280,height:900});
  await page.locator('[data-view=settings]').click();
  await page.locator('#definitive-profile').getByRole('button',{name:JSON.parse(readFileSync('web/locales/en-GB.json','utf8'))['backups.restore.action'],exact:true}).click();
  await page.setViewportSize({width:320,height:700});
  assert.ok(await page.locator('dialog[open]').evaluate(node=>{const r=node.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth;}),'Restore dialog stays in viewport');
  await shot(page,'mobile-320-en-dark-restore');
  await page.locator('dialog[open]').press('Escape');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


// Rereading uses the retained original, not the first ten rows already in the DOM.
async function rereadHeader(page,prefix,row){
 await page.locator('#'+prefix+'-header').fill(String(row));
 const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/import/inspect'&&r.request().postDataJSON().header_row===row);
 await page.locator('#'+prefix+'-reinspect').click();
 assert.equal((await response).status(),200);
 await expect(page.locator('#'+prefix+'-sample-head')).toContainText('Date');
}

test('Targeted reread: XLSX row nineteen, exact native import, IT/EN and themes',{timeout:120000},async()=>{
 for(const language of ['it-IT','en-GB']){
 const instance=await fixture(),context=await italianContext({viewport:{width:1280,height:900}}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  if(language==='en-GB'){
   await page.locator('[data-view=settings]').click();await page.selectOption('#settings-theme','dark');await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
   await page.selectOption('#settings-language','en-GB');await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  }
  const initial=await native(page,observed.authority),input=join(evidence,randomUUID()+'.xlsx');pythonOracle('make-xlsx-reinspect',input);
  await upload(page,readFileSync(input),'synthetic.xlsx');
  await expect(page.locator('#custom-header')).toHaveValue('1');await expect(page.locator('#custom-delimiter')).toBeDisabled();
  assert.equal(await page.locator('#custom-delimiter').evaluate(n=>n.closest('label').hidden),true);
  await page.selectOption('#custom-sheet','12');await expect(page.locator('#custom-sample-head')).toContainText('PF');
  await rereadHeader(page,'custom',19);await mapping(page);
  await expect(page.locator('#custom-sample-body tr')).toHaveCount(2);await expect(page.locator('#custom-sample-head')).not.toContainText('PF');
  assert.deepEqual(await native(page,observed.authority),initial,'Inspecting every sheet and row never writes');
  const reread=observed.calls.filter(c=>c.path==='/api/import/inspect').length;
  await page.locator('#custom-header').fill('9999');await page.locator('#custom-reinspect').click();
  await expect(page.locator('#custom-source-error')).toContainText(language==='it-IT'?'intestazioni':'header');
  await expect(page.locator('#custom-sample-head th')).toHaveCount(0);await page.locator('#custom-preview').click();
  // The cause stays the only message: no required-column error for the columns an unusable header row cannot offer.
  await expect(page.locator('#custom-source-error')).toBeVisible();await expect(page.locator('#custom-mapping-error')).toBeHidden();await expect(page.locator('#custom-header')).toBeFocused();
  await expect(page.locator('#preview-panel')).toBeHidden();assert.deepEqual(await native(page,observed.authority),initial);
  await rereadHeader(page,'custom',19);await mapping(page);await page.locator('#custom-reinspect').focus();await expect(page.locator('#custom-reinspect')).toBeFocused();
  if(language==='en-GB')await page.setViewportSize({width:390,height:844});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));await shot(page,'reread-xlsx19-'+language);
  await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(2);
  await page.locator('#preview-body input[data-file-select]').nth(1).uncheck();await confirm(page);
  const after=await native(page,observed.authority),added=after.movements.filter(row=>!initial.movements.some(old=>old.id===row.id));
  assert.equal(after.revision,initial.revision+1);assert.equal(added.length,1);
  assert.equal(added[0].date,'2026-11-26');assert.equal(added[0].amount_minor,-1234);assert.equal(added[0].description,'Synthetic row twenty');
  assert.ok(observed.calls.filter(c=>c.path==='/api/import/inspect').length>reread);assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
 }
});

test('Targeted reread: exact unique headers, stale response, CSV/XLSX changes and no guessing',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority),input=join(evidence,randomUUID()+'.xlsx');pythonOracle('make-xlsx-reinspect',input,{reordered:true});
  await upload(page,readFileSync(input),'synthetic.xlsx');
  await page.selectOption('#custom-sheet','12');
  await expect(page.locator('#custom-sample-head')).toContainText('PF');
  await rereadHeader(page,'custom',19);
  await mapping(page);
  await rereadHeader(page,'custom',30);await expect(page.locator('#custom-map-date')).toHaveValue('4');
  await expect(page.locator('#custom-map-amount')).toHaveValue('3');
  await expect(page.locator('#custom-map-description')).toHaveValue('1');
  await expect(page.locator('#custom-map-currency')).toHaveValue('2');
  await rereadHeader(page,'custom',40);await expect(page.locator('#custom-map-amount')).toHaveValue('unresolved');
  assert.equal(await page.locator('#custom-map-amount option').evaluateAll(nodes=>nodes.filter(n=>n.textContent.startsWith('Amount')).every(n=>n.disabled)),true);
  await page.locator('#custom-preview').click();await expect(page.locator('#custom-field-amount .field-validation')).toContainText('Amount');
  await expect(page.locator('#preview-panel')).toBeHidden();
  // Hold a real response, then choose another header. The old result must never replace it.
  let received,release,delivered;const held=new Promise(ok=>received=ok),releasing=new Promise(ok=>release=ok),done=new Promise(ok=>delivered=ok);
  await page.route('**/api/import/inspect',async route=>{
   if(route.request().postDataJSON().header_row!==19)return route.continue();
   const response=await route.fetch();received();await releasing;await route.fulfill({response});delivered();
  });
  await page.locator('#custom-header').fill('19');await page.locator('#custom-reinspect').click();await held;
  await rereadHeader(page,'custom',30);release();await done;await page.unroute('**/api/import/inspect');
  await expect(page.locator('#custom-header')).toHaveValue('30');await expect(page.locator('#custom-sample-head th').first()).toHaveText('Description');
  assert.deepEqual(await native(page,observed.authority),initial);
  const csv=Buffer.from('"Preliminary\nrecord";x\n'+Array(17).fill('PF;x').join('\n')+'\nDate;Amount;Description;Currency\n2026-11-28;1.00;Synthetic CSV;USD\n');
  // A new file keeps only matching names. An explicit reread fixes the retained row selection.
  await page.locator('#import-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',buffer:csv});
  await expect(page.locator('#custom-header')).toHaveValue('1');
  await expect(page.locator('#custom-delimiter')).toBeEnabled();
  await page.selectOption('#custom-delimiter',';');
  await rereadHeader(page,'custom',19);
  await expect(page.locator('#custom-delimiter')).toBeEnabled();assert.equal(await page.locator('#custom-delimiter').evaluate(n=>n.closest('label').hidden),false);
  await expect(page.locator('#custom-sample-body')).toContainText('Synthetic CSV');await mapping(page);
  await page.locator('#import-file').setInputFiles(input);await expect(page.locator('#custom-delimiter')).toBeHidden();await expect(page.locator('#custom-delimiter')).toBeDisabled();
  assert.equal(await page.locator('#custom-delimiter').evaluate(n=>n.closest('label').hidden),true);
  assert.deepEqual(await native(page,observed.authority),initial);assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Rereading preserves an unresolved currency until it is restored or explicitly changed',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 const csv=Buffer.from('Date;Amount;Description;Currency\n2026-11-27;1.00;Synthetic original;EUR\nDate;Amount;Description;Other currency header\n2026-11-28;2.00;Synthetic replacement;EUR\n');
 const currency=page.locator('#custom-map-currency');
 const previewResponse=async()=>{
  const pending=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/import/preview');
  await page.locator('#custom-preview').click();
  const response=await pending;
  return {model:response.request().postDataJSON().model,body:await response.json()};
 };
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  await upload(page,csv);await page.selectOption('#custom-delimiter',';');await rereadHeader(page,'custom',1);
  await mapping(page);
  const original=await previewResponse();
  assert.deepEqual(original.model.currency_headers,['Currency']);
  assert.equal(original.body.error.code,'import.currency_mismatch');

  await rereadHeader(page,'custom',3);
  const requests=observed.calls.filter(call=>call.path==='/api/import/preview').length;
  await expect(currency).toHaveValue('unresolved');
  await page.locator('#custom-preview').press('Enter');
  await expect(currency).toBeFocused();
  await expect(currency).toHaveAttribute('aria-invalid','true');
  await expect(currency).toHaveAccessibleDescription(/Currency.*manca/);
  await expect(page.locator('#files-missing-currency')).toBeHidden();
  assert.equal(observed.calls.filter(call=>call.path==='/api/import/preview').length,requests);
  await shot(page,'unresolved-currency-blocks-preview-it');

  await rereadHeader(page,'custom',1);
  await expect(currency).toHaveValue('4');
  await expect(currency).not.toHaveAttribute('aria-invalid','true');
  const restored=await previewResponse();
  assert.deepEqual(restored.model,original.model);
  assert.equal(restored.body.error.code,'import.currency_mismatch');

  await rereadHeader(page,'custom',3);
  await page.selectOption('#custom-map-currency','4');
  const replacement=await previewResponse();
  assert.deepEqual(replacement.model.currency_headers,['Other currency header']);
  assert.equal(replacement.body.error.code,'import.currency_mismatch');
  await page.selectOption('#custom-map-currency','');
  await rereadHeader(page,'custom',1);
  await expect(currency).toHaveValue('');
  await rereadHeader(page,'custom',3);
  const omitted=await previewResponse();
  assert.deepEqual(omitted.model.currency_headers,[]);
  assert.ok(omitted.body.application.warnings.includes('currency.column_missing'));
  await expect(page.locator('#files-missing-currency')).toBeVisible();
  await expect(page.locator('[name=currency_consent]')).not.toBeChecked();
  await page.locator('#confirm-import').click();
  assert.ok(!observed.calls.some(call=>call.path==='/api/import/commit'));
  assert.deepEqual(await native(page,observed.authority),initial);assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Template column lists and saved shared columns survive inspection and explicit edits',{timeout:120000},async()=>{
 const instance=await fixture(),context=await browser.newContext({locale:'en-GB',viewport:{width:420,height:880},colorScheme:'dark'}),page=await context.newPage(),observed=watch(page);
 const longHeader='<img src=x onerror=alert(1)>'+('Long'.repeat(65));
 const model={name:'Synthetic shared columns',columns:{date:'Date',amount:'Amount',note:'Date'},
  description_headers:[' Description ',longHeader],currency_headers:['Currency','Currency detail'],sheet_names:[],
  header_row:1,amount_mode:'signed',delimiter:';',decimal:'dot',date_format:'ymd'};
 const sampleBytes=secondaries=>{
  const names=secondaries?['Date','Amount',' Description ','Currency',longHeader,'Currency detail','Replacement']:
   ['Date','Amount',' Description ','Currency',longHeader,longHeader,'Replacement'];
  return Buffer.from(names.join(';')+'\n2026-11-28;1.25;Synthetic;USD;Extra;USD;Explicit replacement\n');
 };
 const sample=async secondaries=>{
  await page.locator('#model-preview-file').setInputFiles({name:'mapping.csv',mimeType:'text/csv',buffer:sampleBytes(secondaries)});
  await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();
  await expect(page.locator('#model-preview-sample-head th').nth(5)).toHaveText(secondaries?'Currency detail':longHeader);
  await expect(page.locator('#model-test')).toBeEnabled();
 };
 const modelTest=async()=>{
  const request=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/models/test');
  await page.locator('#model-test').click();
  const response=await request;
  assert.equal(response.status(),200);
  return response.request().postDataJSON().model;
 };
 const mappingOnly=({columns,description_headers,currency_headers})=>({columns,description_headers,currency_headers});
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  const saved=await nativeApi(page,observed.authority,'/api/settings/save',{
   expected_revision:initial.revision,import_models:[model]
  });
  assert.equal(saved.status,200);
  await page.reload();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  await page.locator('[data-view=settings]').click();await page.locator('[data-edit-model]').click();
  const note=page.locator('#model-preview-map-note'),description=page.locator('#model-preview-map-description'),currency=page.locator('#model-preview-map-currency');
  const stored=await native(page,observed.authority);
  await expect(note.locator('option:checked')).toHaveText('Date');
  await expect(description).toHaveAccessibleDescription(/replaces the full description mapping/);
  await sample(false);
  const before=observed.calls.length;
  await page.locator('#model-test').press('Enter');
  await expect(description).toBeFocused();
  await expect(description).toHaveAccessibleDescription(/appears more than once/);
  await expect(currency).toHaveAccessibleDescription(/Currency detail.*missing/);
  assert.ok((await page.locator('#model-preview-field-description .field-validation').textContent()).includes(longHeader));
  await expect(page.locator('#model-preview-field-description .field-validation img')).toHaveCount(0);
  assert.equal(await page.locator('#model-preview-field-description .field-validation').evaluate(n=>n.scrollWidth<=n.clientWidth),true);
  await shot(page,'secondary-headers-inline-en-dark-narrow');
  await page.locator('#apply-model-editor').click();
  await expect(page.locator('#model-editor-dialog')).toBeVisible();
  assert.ok(!observed.calls.slice(before).some(call=>['/api/models/test','/api/models/validate','/api/settings/save'].includes(call.path)));

  await sample(true);
  await page.locator('#model-preview-reinspect').click();
  await expect(note.locator('option:checked')).toHaveText('Date [A]');
  assert.deepEqual(mappingOnly(await modelTest()),mappingOnly(model));
  const validation=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/models/validate');
  await page.locator('#apply-model-editor').click();
  assert.deepEqual(mappingOnly((await validation).request().postDataJSON().model),mappingOnly(model));
  await expect(page.locator('#model-editor-dialog')).toBeHidden();
  const afterSave=await native(page,observed.authority);
  assert.deepEqual(mappingOnly(afterSave.settings.import_models[0]),mappingOnly(model));

  await page.locator('[data-edit-model]').click();
  await sample(false);
  await page.locator('#model-test').click();
  await expect(currency).toHaveAttribute('aria-invalid','true');
  await page.selectOption('#model-preview-map-description','7');
  await expect(currency).toHaveAccessibleDescription(/Currency detail.*missing/);
  await expect(description).not.toHaveAttribute('aria-invalid','true');
  await page.selectOption('#model-preview-map-currency','');
  await page.selectOption('#model-preview-map-description','3');
  await expect(description.locator('option[value="1"]')).toHaveCount(0);
  assert.deepEqual(mappingOnly(await modelTest()),{
   columns:model.columns,description_headers:[' Description '],currency_headers:[]
  });
  await page.selectOption('#model-preview-map-note','7');
  assert.deepEqual((await modelTest()).columns,{...model.columns,note:'Replacement'});
  await page.locator('#model-editor-dialog').press('Escape');
  assert.deepEqual((await native(page,observed.authority)).settings.import_models,afterSave.settings.import_models);

  await page.locator('[data-view=import]').click();
  await page.locator('#import-model-trigger').click();
  await page.locator('[data-model-choice="'+afterSave.settings.import_models[0].id+'"]').click();
  await upload(page,sampleBytes(false));
  const pendingImport=observed.calls.length;
  await page.locator('#custom-preview').click();
  await expect(page.locator('#custom-map-description')).toHaveAccessibleDescription(/appears more than once/);
  await expect(page.locator('#custom-map-currency')).toHaveAccessibleDescription(/Currency detail.*missing/);
  assert.ok(!observed.calls.slice(pendingImport).some(call=>call.path==='/api/import/preview'));
  await page.locator('#custom-template-name').fill('Synthetic copy');
  await page.locator('#save-custom-template').click();
  await expect(page.locator('#custom-map-description')).toBeFocused();
  assert.ok(!observed.calls.slice(pendingImport).some(call=>['/api/models/validate','/api/settings/save'].includes(call.path)));
  await upload(page,sampleBytes(true));
  await expect(page.locator('#custom-sample-head th').nth(5)).toHaveText('Currency detail');
  const preview=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/import/preview');
  await page.locator('#custom-preview').click();
  const response=await preview;
  assert.equal(response.status(),200);
  assert.deepEqual(mappingOnly(response.request().postDataJSON().model),mappingOnly(model));
  await expect(page.locator('#files-missing-currency')).toBeHidden();
  assert.deepEqual(await native(page,observed.authority),afterSave);
  assert.deepEqual(stored.movements,afterSave.movements);assert.deepEqual(observed.errors,[]);

 }finally{await context.close();await instance.stop();}
});

test('Whitespace headers cannot be selected and a missing required column stays contextual',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 const csv=Buffer.from(' Date ;Amount;Description;   ;;Other\n2026-11-28;1.25;Synthetic text;Unused;Unused;Unused\n');
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  await upload(page,csv);
  await expect(page.locator('#custom-map-date option[value="4"]')).toBeDisabled();
  await expect(page.locator('#custom-map-date option[value="5"]')).toBeDisabled();
  await page.locator('#custom-preview').click();
  await expect(page.locator('#custom-map-date')).toBeFocused();
  await expect(page.locator('#custom-map-date')).toHaveAccessibleDescription(/Seleziona una colonna/);
  await expect(page.locator('#custom-map-currency')).not.toHaveAttribute('aria-invalid','true');
  assert.ok(!observed.calls.some(call=>call.path==='/api/import/preview'));
  await mapping(page,'custom',{currency:false});
  const pending=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/import/preview');
  await page.locator('#custom-preview').click();
  const response=await pending;
  assert.equal(response.status(),200);
  assert.equal(response.request().postDataJSON().model.columns.date,' Date ');
  assert.deepEqual(await native(page,observed.authority),initial);assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Targeted reread: model editor row nineteen, saved null header and portable CSV separator',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority),input=join(evidence,randomUUID()+'.xlsx');pythonOracle('make-xlsx-reinspect',input,{extraDescription:true});
  await page.locator('[data-view=settings]').click();await page.locator('#new-model').click();await page.locator('#model-preview-file').setInputFiles(input);
  await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();await expect(page.locator('#model-preview-header')).toHaveValue('1');
  await page.selectOption('#model-preview-sheet','12');await expect(page.locator('#model-preview-sample-head')).toContainText('PF');
  await rereadHeader(page,'model-preview',19);await mapping(page,'model-preview');await page.locator('#model-name').fill('Synthetic row nineteen');
  await page.locator('#model-test').click();await expect(page.locator('#model-sample-body tr')).toHaveCount(2);
  assert.deepEqual(await native(page,observed.authority),initial);await shot(page,'model-editor-xlsx19-it-light');
  await page.locator('#apply-model-editor').click();await expect(page.locator('#model-editor-dialog')).toBeHidden();
  const saved=await native(page,observed.authority),model=saved.settings.import_models[0];assert.equal(model.header_row,19);assert.deepEqual(model.sheet_names,[' Statement ']);
  // Seed the already-supported portable configuration; its None semantics belong to the native mapper.
  const response=await page.evaluate(async({authority,model,revision})=>{
   const r=await fetch('/api/settings/save',{method:'POST',headers:{'Content-Type':'application/json','X-Pecunia-Token':authority.instance,'X-Pecunia-Session':authority.session,'X-Pecunia-Interface':authority.interface},body:JSON.stringify({expected_revision:revision,import_models:[{...model,header_row:null,delimiter:';',description_headers:['Description','Detail'],sheet_names:['Missing alias',' Statement ']}]})});
   return {status:r.status,body:await r.json()};
  },{authority:observed.authority,model,revision:saved.revision});assert.equal(response.status,200,JSON.stringify(response.body));
  await page.reload();await expect(page.locator('#definitive-profile')).toBeVisible();await page.locator('[data-view=settings]').click();
  const persisted=await native(page,observed.authority);await page.locator('[data-edit-model="'+model.id+'"]').click();
  await expect(page.locator('#model-preview-header')).toHaveValue('');await expect(page.locator('#model-preview-delimiter')).toBeEnabled();
  await page.locator('#model-preview-file').setInputFiles(input);await expect(page.locator('#model-preview-sample-head')).toContainText('Date');
  await expect(page.locator('#model-preview-header')).toHaveValue('');
  await expect(page.locator('#model-preview-delimiter')).toHaveValue(';');
  await expect(page.locator('#model-preview-delimiter')).toBeDisabled();
  await page.locator('#model-preview-header').fill('0');await page.locator('#model-preview-reinspect').click();
  await expect(page.locator('#model-editor-error')).toBeVisible();await expect(page.locator('#model-preview-sample-head th')).toHaveCount(0);
  await page.locator('#model-preview-header').fill('');await page.locator('#model-preview-reinspect').click();
  await expect(page.locator('#model-preview-sample-head')).toContainText('Date');
  await page.locator('#model-test').click();await expect(page.locator('#model-sample-body tr')).toHaveCount(2);
  assert.deepEqual(await native(page,observed.authority),persisted);await shot(page,'model-editor-native-null-header');
  await page.locator('#apply-model-editor').click();await expect(page.locator('#model-editor-dialog')).toBeHidden();
  const after=await native(page,observed.authority);assert.equal(after.settings.import_models[0].header_row,null);assert.equal(after.settings.import_models[0].delimiter,';');
  assert.deepEqual(after.settings.import_models[0].description_headers,['Description','Detail']);assert.deepEqual(after.settings.import_models[0].sheet_names,['Missing alias',' Statement ']);
  const missing=join(evidence,randomUUID()+'.xlsx');pythonOracle('make-xlsx-reinspect',missing);
  await page.locator('[data-edit-model="'+model.id+'"]').click();await page.locator('#model-preview-file').setInputFiles(missing);
  await expect(page.locator('#model-editor-error')).toContainText('colonne');await page.locator('#apply-model-editor').click();
  await expect(page.locator('#model-editor-dialog')).toBeVisible();assert.deepEqual(await native(page,observed.authority),after);
  await page.locator('#model-editor-dialog').press('Escape');assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Targeted reread: empty initial header recovery and closed editor ignores late sample',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 const csv=Buffer.from('\nDate;Amount;Description;Currency\n2026-11-28;1.00;Synthetic blank first row;USD\n');
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  await page.locator('[data-view=import]').click();await page.locator('#import-file').setInputFiles({name:'blank.csv',mimeType:'text/csv',buffer:csv});
  const headerInvalid=catalogue('it-IT')['errors.import.header_invalid'];
  await expect(page.locator('#custom-mapping-panel')).toBeVisible();await expect(page.locator('#custom-source-error')).toHaveText(headerInvalid);
  await expect(page.locator('#custom-source-error')).toHaveAttribute('role','alert');
  assert.deepEqual(await notificationsWith(page,headerInvalid),['custom-source-error'],'One header notification');
  await page.locator('#custom-preview').click();await expect(page.locator('#preview-panel')).toBeHidden();
  await rereadHeader(page,'custom',2);await expect(page.locator('#custom-source-error')).toBeHidden();await mapping(page);await expect(page.locator('#custom-sample-body')).toContainText('Synthetic blank first row');
  await page.locator('#custom-reset').click();await page.locator('[data-view=settings]').click();await page.locator('#new-model').click();
  await page.locator('#model-preview-file').setInputFiles({name:'blank.csv',mimeType:'text/csv',buffer:csv});
  await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();await expect(page.locator('#model-editor-error')).toBeVisible();
  assert.deepEqual(await notificationsWith(page,headerInvalid),['model-editor-error'],'One header notification in the model editor');
  await rereadHeader(page,'model-preview',2);await mapping(page,'model-preview');await page.locator('#model-test').click();await expect(page.locator('#model-sample-body tr')).toHaveCount(1);
  await page.locator('#model-editor-dialog').press('Escape');await expect(page.locator('#model-editor-dialog')).toBeHidden();
  assert.deepEqual(await native(page,observed.authority),initial);
  let received,release,delivered;const held=new Promise(ok=>received=ok),releasing=new Promise(ok=>release=ok),done=new Promise(ok=>delivered=ok);
  await page.route('**/api/import/inspect',async route=>{const response=await route.fetch();received();await releasing;await route.fulfill({response});delivered();});
  await page.locator('#new-model').click();
  await page.locator('#model-preview-file').setInputFiles({name:'late.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description\n2026-11-28;1.00;Synthetic late sample\n')});
  await held;await page.locator('#model-editor-dialog').press('Escape');release();await done;await page.unroute('**/api/import/inspect');
  await page.locator('#new-model').click();await expect(page.locator('#model-preview-mapping-panel')).toBeHidden();await expect(page.locator('#model-preview-status')).toHaveText('');
  await page.locator('#model-editor-dialog').press('Escape');assert.deepEqual(await native(page,observed.authority),initial);assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


// Import categories are transient proposals until the one native import transaction commits.
async function categoryPreview(page,bytes,{auto=false}={}){
 await upload(page,bytes);await mapping(page);await page.selectOption('#custom-map-category','5');
 await page.locator('#import-auto-categories').setChecked(auto);await page.locator('#custom-preview').click();
}

test('Category import: required description is contextual in both editors and split accepts one amount column',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  const csv=Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.00;Synthetic description;USD\n');
  await upload(page,csv);await mapping(page);await page.selectOption('#custom-map-description','');
  await expect(page.locator('#custom-map-description')).toHaveAttribute('aria-required','true');
  assert.equal(await page.locator('#custom-map-description option').first().textContent(),'Seleziona una colonna');
  const count=path=>observed.calls.filter(c=>c.path===path).length;
  // A missing required column is reported as plain text under its own control, which describes it and is focused.
  const reason=prefix=>page.locator('#'+prefix+'-field-description .field-validation');
  const fieldOrder=prefix=>page.locator('#'+prefix+'-mapping-panel .custom-field-grid select:visible').evaluateAll(nodes=>nodes.map(node=>node.id.replace(/^.*-map-/,'')));
  assert.deepEqual(await fieldOrder('custom'),['date','description','category','amount','note','currency']);
  const described=async prefix=>{
   const control=page.locator('#'+prefix+'-map-description'),id=await reason(prefix).getAttribute('id');
   await expect(control).toHaveAttribute('aria-invalid','true');
   assert.ok((await control.getAttribute('aria-describedby')).split(' ').includes(id),'The control is described by its reason');
  };
  const previews=count('/api/import/preview');await page.locator('#custom-preview').click();
  await expect(reason('custom')).toHaveText(catalogue('it-IT')['imports.mapping.required.description']);await expect(page.locator('#custom-mapping-error')).toBeHidden();await described('custom');
  await expect(page.locator('#custom-map-description')).toBeFocused();
  assert.equal(count('/api/import/preview'),previews);
  await page.locator('#custom-template-name').fill('Synthetic mapping');await page.locator('#save-custom-template').click();
  await expect(reason('custom')).toHaveText(catalogue('it-IT')['imports.mapping.required.description']);assert.equal(count('/api/models/validate'),0);
  await page.selectOption('#custom-map-description','3');await expect(reason('custom')).toHaveCount(0);
  await expect(page.locator('#custom-map-description')).not.toHaveAttribute('aria-invalid','true');
  await page.selectOption('#custom-amount-mode','split');
  assert.deepEqual(await fieldOrder('custom'),['date','income','expense','description','category','note','currency']);
  await page.selectOption('#custom-map-income','2');
  await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(1);await page.locator('#cancel-preview').click();
  await page.locator('[data-view=settings]').click();
  await page.locator('#new-model').click();
  await page.locator('#model-preview-file').setInputFiles({name:'mapping.csv',mimeType:'text/csv',buffer:csv});
  await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();
  await mapping(page,'model-preview');
  assert.deepEqual(await fieldOrder('model-preview'),['date','amount','category','description','note','currency']);
  await page.selectOption('#model-preview-map-description','');const tests=count('/api/models/test');await page.locator('#model-test').click();
  await expect(reason('model-preview')).toHaveText(catalogue('it-IT')['imports.mapping.required.description']);await expect(page.locator('#model-preview-mapping-error')).toBeHidden();await described('model-preview');
  await expect(page.locator('#model-preview-map-description')).toBeFocused();
  assert.equal(count('/api/models/test'),tests);
  await page.locator('#model-name').fill('Synthetic missing description');await page.locator('#apply-model-editor').click();
  await expect(reason('model-preview')).toHaveText(catalogue('it-IT')['imports.mapping.required.description']);assert.equal(count('/api/models/validate'),0);
  await page.selectOption('#model-preview-decimal','comma');await expect(reason('model-preview')).toBeVisible();await page.selectOption('#model-preview-decimal','dot');
  await reason('model-preview').scrollIntoViewIfNeeded();
  await shot(page,'mapping-description-required');
  await page.selectOption('#model-preview-map-description','3');
  await page.locator('#model-test').click();
  await expect(page.locator('#model-sample-body tr')).toHaveCount(1);
  await page.locator('#model-editor-dialog').press('Escape');assert.deepEqual(await native(page,observed.authority),initial);assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Category import: automatic proposals, individual NULL, only selected creations and real commit',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  const csv=Buffer.from('Date;Amount;Description;Currency;Category\n2026-11-25;-1.23;Synthetic one;USD;New group\n2026-11-26;-2.00;Synthetic two;USD;NEW GROUP\n2026-11-27;3.00;Synthetic excluded;USD;Not needed\n');
  await categoryPreview(page,csv,{auto:true});await expect(page.locator('#preview-body tr')).toHaveCount(3);await expect(page.locator('#import-categories-dialog')).toHaveCount(0);
  await expect(page.locator('[data-file-category="2"]')).toHaveValue('new:2');await shot(page,'category-auto-proposals');assert.deepEqual(await native(page,observed.authority),initial);
  await page.locator('#match-import-categories').click();
  await expect(page.locator('#import-categories-dialog')).toBeVisible();
  await shot(page,'automatic-category-groups');
  await page.locator('#apply-category-matches').click();
  await page.selectOption('[data-file-category="3"]','');await page.locator('[data-file-select="4"]').uncheck();
  await page.locator('#confirm-import').click();
  await expect(page.locator('#import-category-confirmation summary')).toContainText('1 nuova categoria');
  await expect(page.locator('#import-category-confirmation')).toContainText('New group');
  await expect(page.locator('#import-category-confirmation')).not.toContainText('Not needed');
  await page.locator('#import-category-confirmation').evaluate(n=>n.open=true);
  await shot(page,'category-import-confirmation');
  await page.locator('#cancel-delete-confirm').click();
  assert.deepEqual(await native(page,observed.authority),initial);
  await confirm(page);
  const result=await native(page,observed.authority),category=result.settings.categories.find(c=>c.name==='New group');
  assert.ok(category);
  assert.ok(!result.settings.categories.some(c=>c.name==='Not needed'));
  const added=result.movements.filter(m=>!initial.movements.some(old=>old.id===m.id));
  assert.equal(added.length,2);
  assert.equal(added.find(m=>m.description==='Synthetic one').category_id,category.id);
  assert.equal(added.find(m=>m.description==='Synthetic two').category_id,null);
  assert.equal(result.revision,initial.revision+1);
  await page.reload();await expect(page.locator('#definitive-profile-trigger')).toBeVisible();assert.deepEqual((await native(page,observed.authority)).settings.categories,result.settings.categories);
  await upload(page,csv);
  await mapping(page);
  await page.selectOption('#custom-map-category','5');
  await expect(page.locator('#import-auto-categories')).not.toBeChecked();
  await page.selectOption('#custom-map-category','');
  await expect(page.locator('#import-auto-categories-panel')).toBeHidden();
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Category import: bulk matches span pages, preserve individual overrides and cancellation revokes preview',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({viewport:{width:1280,height:900}}),page=await context.newPage(),observed=watch(page);let preview;
 page.on('response',async r=>{if(new URL(r.url()).pathname==='/api/import/preview'&&r.status()===200)preview=await r.json();});
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority),category=initial.settings.categories[0];
  const rows=Array.from({length:55},(_,i)=>'2026-11-28;0.01;Synthetic bulk '+i+';USD;Bank group');
  const csv=Buffer.from('Date;Amount;Description;Currency;Category\n'+rows.join('\n')+'\n');
  await categoryPreview(page,csv);
  await expect(page.locator('#import-categories-dialog')).toBeVisible();
  await expect(page.locator('[data-category-group="2"]')).toHaveValue('@auto');
  await expect(page.locator('#import-categories-dialog')).toContainText('55 movimenti');
  const revoked=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/import/inspect');
  await page.locator('#import-categories-dialog').press('Escape');
  assert.equal((await revoked).status(),200);
  await expect(page.locator('#custom-mapping-panel')).toBeVisible();
  await expect(page.locator('#preview-panel')).toBeHidden();
  const denied=await page.evaluate(async({authority,preview})=>{const r=await fetch('/api/import/commit',{method:'POST',headers:{'Content-Type':'application/json','X-Pecunia-Token':authority.instance,'X-Pecunia-Session':authority.session,'X-Pecunia-Interface':authority.interface},body:JSON.stringify({preview_id:preview.preview_id,expected_revision:preview.revision,confirm_missing_currency:false,rows:[{source_row:2,category_id:null,confirm_possible:false,confirm_contended:false}]})});return r.status;},{authority:observed.authority,preview});
  assert.equal(denied,409);
  assert.deepEqual(await native(page,observed.authority),initial);
  await page.locator('#custom-preview').click();
  await expect(page.locator('#import-categories-dialog')).toBeVisible();
  await page.selectOption('[data-category-group="2"]',category.id);
  await page.locator('#apply-category-matches').click();
  await expect(page.locator('[data-file-category="2"]')).toHaveValue(category.id);
  await page.selectOption('[data-file-category="2"]','');await page.locator('#preview-next').click();await expect(page.locator('[data-file-category="56"]')).toHaveValue(category.id);
  await page.locator('#match-import-categories').click();
  await page.locator('#reset-category-matches').click();
  await page.locator('#apply-category-matches').click();
  await expect(page.locator('[data-file-category="56"]')).toHaveValue('');
  await page.locator('#match-import-categories').click();
  await page.selectOption('[data-category-group="2"]',category.id);
  await page.locator('#apply-category-matches').click();
  await page.locator('#preview-previous').click();
  await expect(page.locator('[data-file-category="2"]')).toHaveValue('');
  await expect(page.locator('[data-file-category="3"]')).toHaveValue(category.id);
  await page.locator('#match-import-categories').click();
  await page.selectOption('[data-category-group="2"]','');
  await page.locator('#import-categories-dialog').press('Escape');
  await expect(page.locator('[data-file-category="3"]')).toHaveValue(category.id);
  assert.deepEqual(await native(page,observed.authority),initial);assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Category import: English dark mobile groups, invalid names and reset without individual loss',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({viewport:{width:1280,height:900}}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  await page.locator('[data-view=settings]').click();
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  const initial=await native(page,observed.authority);
  const rows=Array.from({length:22},(_,i)=>'2026-11-28;0.01;Synthetic mobile '+i+';USD;'+(i===0?'x'.repeat(81):'Group '+i));
  await categoryPreview(page,Buffer.from('Date;Amount;Description;Currency;Category\n'+rows.join('\n')+'\n'));
  await expect(page.locator('#import-categories-dialog')).toBeVisible();await page.setViewportSize({width:390,height:844});
  await expect(page.locator('#import-categories-dialog')).toContainText('not valid for a personal category');
  assert.equal(await page.locator('[data-category-group]').count(),20);
  assert.ok(await page.locator('#import-categories-dialog').evaluate(n=>{const r=n.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth;}));
  assert.ok(await page.locator('#import-categories-dialog .dialog-scroll').evaluate(n=>n.scrollWidth<=n.clientWidth+1),'Long bank names must wrap, not clip the modal');
  assert.ok(await page.locator('#import-categories-dialog .settings-section-row > div').first().evaluate(n=>n.getBoundingClientRect().width>=220),'Mobile explanation retains a readable line width');
  await shot(page,'category-groups-en-dark-mobile');await page.locator('[data-category-group]').first().focus();await page.keyboard.press('ArrowDown');await page.keyboard.press('Tab');
  await page.locator('#import-categories-dialog').getByRole('button',{name:'Next',exact:true}).click();assert.equal(await page.locator('[data-category-group]').count(),2);
  await page.locator('#apply-category-matches').click();await expect(page.locator('#preview-body tr')).toHaveCount(22);
  await page.locator('#match-import-categories').click();await page.locator('#import-categories-dialog').press('Escape');
  await page.locator('#match-import-categories').click();
  // A second launch cannot replace the file any more (single operational interface): it is refused, and the open
  // category dialog and the data stay exactly as they were.
  const second=await fixture({directory:instance.directory,second:true}),tab=await context.newPage(),other=watch(tab);
  await visit(tab,second.url,null,{refused:true});assert.equal(await second.exited,0);
  await expect(page.locator('#import-categories-dialog')).toBeVisible();
  assert.equal(other.calls.some(call=>!['/api/public/handshake','/api/public/bootstrap','/api/public/interface'].includes(call.path)),false);
  assert.deepEqual(await native(page,observed.authority),initial);assert.deepEqual(observed.errors,[]);assert.deepEqual(other.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Import model save: new name then native-equivalent name requires explicit update',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page),responses=[];
 page.on('response',r=>{if(['/api/models/validate','/api/settings/preview','/api/settings/save'].includes(new URL(r.url()).pathname))responses.push({path:new URL(r.url()).pathname,status:r.status()});});
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority),input=join(evidence,randomUUID()+'.xlsx');pythonOracle('make-xlsx-reinspect',input);
  await upload(page,readFileSync(input),'synthetic.xlsx');
  await page.selectOption('#custom-sheet','12');
  await expect(page.locator('#custom-sample-head')).toContainText('PF');
  await rereadHeader(page,'custom',19);
  await mapping(page);
  await page.locator('#custom-template-name').fill('Synthetic Straße');await page.locator('#save-custom-template').click();
  await expect.poll(async()=>(await native(page,observed.authority)).settings.import_models.length).toBe(1);
  const saved=await native(page,observed.authority);assert.equal(saved.revision,initial.revision+1);
  await page.selectOption('#custom-decimal','comma');await page.locator('#custom-template-name').fill(' SYNTHETIC STRASSE ');await page.locator('#save-custom-template').click();
  await expect(page.locator('#update-import-model-dialog')).toBeVisible().catch(async error=>{const actual=await native(page,observed.authority);console.log('SAVE_DIAGNOSTIC',JSON.stringify({responses,revision_before:saved.revision,revision_after:actual.revision,models:actual.settings.import_models.map(m=>({id:m.id,name:m.name,decimal:m.decimal})),error:await page.locator('#custom-mapping-error').textContent()}));throw error;});
  assert.deepEqual(await native(page,observed.authority),saved);await page.locator('#update-import-model-dialog').press('Escape');
  await expect(page.locator('#custom-template-name')).toHaveValue(' SYNTHETIC STRASSE ');
  await expect(page.locator('#custom-decimal')).toHaveValue('comma');
  await expect(page.locator('#custom-mapping-error')).toBeHidden();
  await page.locator('#save-custom-template').click();
  await expect(page.locator('#update-import-model-dialog')).toBeVisible();
  await shot(page,'update-model-confirmation');
  await page.locator('#confirm-update-import-model').click();
  await expect.poll(async()=>(await native(page,observed.authority)).revision).toBe(saved.revision+1);
  const updated=await native(page,observed.authority);
  assert.equal(updated.settings.import_models.length,1);
  assert.equal(updated.settings.import_models[0].id,saved.settings.import_models[0].id);
  assert.equal(updated.settings.import_models[0].decimal,'comma');
  assert.deepEqual(updated.movements,initial.movements);
  assert.deepEqual(updated.settings.categories,initial.settings.categories);
  await expect(page.locator('#custom-header')).toHaveValue('19');
  await expect(page.locator('#custom-map-description')).toHaveValue('3');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Import model save: stale update cannot recreate deleted model',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.00;Synthetic save;USD\n'));await mapping(page);
  await page.locator('#custom-template-name').fill('Synthetic conflict');
  await page.locator('#save-custom-template').click();
  await expect.poll(async()=>(await native(page,observed.authority)).settings.import_models.length).toBe(1);
  const saved=await native(page,observed.authority);await page.locator('#save-custom-template').click();await expect(page.locator('#update-import-model-dialog')).toBeVisible();
  const result=await page.evaluate(async({authority,revision})=>{const r=await fetch('/api/settings/save',{method:'POST',headers:{'Content-Type':'application/json','X-Pecunia-Token':authority.instance,'X-Pecunia-Session':authority.session,'X-Pecunia-Interface':authority.interface},body:JSON.stringify({expected_revision:revision,import_models:[]})});return r.status;},{authority:observed.authority,revision:saved.revision});
  assert.equal(result,200);
  const changed=await native(page,observed.authority);await page.locator('#confirm-update-import-model').click();await expect(page.locator('#custom-mapping-error')).toContainText('cambiati');
  assert.deepEqual(await native(page,observed.authority),changed);
  await expect(page.locator('#custom-template-name')).toHaveValue('Synthetic conflict');
  await expect(page.locator('#custom-map-description')).toHaveValue('3');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Import model save: confirmed refresh failure and uncertain reply never retry',{timeout:120000},async()=>{
 for(const mode of ['refresh','lost']){
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);let writes=0,readFailure=false;
 try{
  await visit(page,instance.url);
  const initial=await native(page,observed.authority);
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.00;Synthetic outcome;USD\n'));
  await mapping(page);
  await page.locator('#custom-template-name').fill('Synthetic '+mode);
  await page.route('**/api/state?*',route=>readFailure?route.fulfill({status:500,contentType:'application/json',body:JSON.stringify({error:{code:'internal'}})}):route.continue());
  await page.route('**/api/settings/save',async route=>{writes++;const response=await route.fetch();assert.equal(response.status(),200);assert.equal((await response.json()).outcome,'completed');if(mode==='lost')return route.abort('failed');readFailure=true;await route.fulfill({response});});
  await page.locator('#save-custom-template').evaluate(button=>{button.click();button.click();});
  if(mode==='refresh'){
   const warning=JSON.parse(readFileSync('web/locales/it-IT.json','utf8'))['errors.engine.completed_refresh'];
   // A confirmed write with a failed reread is an essential outcome, outside the
   // ordinary toast, without expiry, until the user closes it.
   const essential=page.locator('.essential-notice');
   await expect(essential.locator('.essential-message')).toHaveText([warning]);await expect(essential).toHaveAttribute('data-type','warning');
   await expect(essential.locator('.essential-message')).toHaveAttribute('role','status');
   await expect(page.locator('#toast')).not.toBeVisible();
   await page.clock.install();await page.mouse.move(0,0);await page.locator('#import-product-trigger').focus();
   await page.clock.runFor(8001);await expect(essential).toHaveCount(1);await expect(essential.locator('.essential-message')).toHaveText(warning);
   // Ordinary notices use the single toast and coexist: they can no longer erase the essential outcome.
   const ordinary=await page.evaluate(async()=>{const {toast}=await import('/ui.js');return ['info','success','warning'].map(type=>toast('Synthetic ordinary '+type,type));});
   assert.deepEqual(ordinary,[true,true,true]);await expect(page.locator('#toast-message')).toHaveText('Synthetic ordinary warning');
   await expect(essential).toHaveCount(1);await expect(essential.locator('.essential-message')).toHaveText(warning);
   // A second report is an independent event (no deduplication by key); a view change keeps both.
   await page.evaluate(async()=>{const{I18n}=await import('/i18n.js');const U=await import('/ui.js');U.toast(I18n.present('errors.engine.completed_refresh'),'warning',{persistent:true,key:'engine.completed_refresh'});U.setView('settings');});
   await page.clock.runFor(60000);await expect(essential.locator('.essential-message')).toHaveText([warning,warning]);
   // Individual keyboard dismissal: focus moves to the next notice's close button, then to visible content.
   await essential.first().locator('.toast-close').focus();await page.keyboard.press('Enter');await expect(essential).toHaveCount(1);
   await expect(essential.locator('.toast-close')).toBeFocused();await page.keyboard.press('Enter');await expect(essential).toHaveCount(0);
   assert.equal(await page.evaluate(()=>document.activeElement?.checkVisibility()),true,'Dismissal leaves focus on visible content');
  }
  else await expect(page.locator('#custom-mapping-error')).toBeVisible();
  await expect(page.locator('#save-custom-template')).toBeEnabled();assert.equal(writes,1);readFailure=false;
  const after=await native(page,observed.authority);
  assert.equal(after.settings.import_models.length,1);
  assert.equal(after.revision,initial.revision+1);
  assert.deepEqual(after.movements,initial.movements);
  assert.deepEqual(after.settings.categories,initial.settings.categories);
  if(mode==='lost')assert.notEqual(await page.locator('#toast').textContent(),JSON.parse(readFileSync('web/locales/it-IT.json','utf8'))['models.saved']);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
 }
});

test('Import refinements: pagination, whole desktop rows, disclosure, completion and batch targets',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({viewport:{width:1280,height:900}}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  const csv=Buffer.from('Date;Amount;Description;Currency;Category\n'+Array.from({length:22},(_,i)=>'2026-10-01;30.00;Synthetic layout '+i+';USD;Group '+i).join('\n')+'\n');
  await upload(page,csv);await mapping(page);await page.selectOption('#custom-map-category','5');await page.locator('#import-auto-categories').check();
  await expect(page.locator('#import-auto-categories-panel .notice.info')).toBeVisible();
  assert.ok(await page.locator('#import-auto-categories-panel').evaluate(n=>n.getBoundingClientRect().top-n.previousElementSibling.getBoundingClientRect().bottom>=15));
  await shot(page,'mapping-checkbox-info');
  await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(22);
  const geometry=await page.locator('.preview-scroll').evaluate(n=>{const r=n.getBoundingClientRect(),rows=[...n.querySelectorAll('tbody tr')];return {bottom:r.bottom,seventh:rows[6].getBoundingClientRect().bottom,eighth:rows[7].getBoundingClientRect().top};});
  assert.ok(Math.abs(geometry.seventh-geometry.bottom)<1,JSON.stringify(geometry));assert.ok(geometry.eighth>=geometry.bottom-1);await shot(page,'preview-seven-whole-rows');
  await page.locator('#match-import-categories').click();await page.locator('#import-categories-dialog').getByRole('button',{name:'Successivi',exact:true}).click();
  const centers=await page.locator('#import-categories-dialog .pagination').evaluate(n=>{const r=n.getBoundingClientRect(),label=n.querySelector(':scope > span').getBoundingClientRect();return [r.x+r.width/2,label.x+label.width/2];});
  assert.ok(Math.abs(centers[0]-centers[1])<1);
  assert.equal(await page.locator('#import-category-groups').evaluate(n=>getComputedStyle(n).borderBottomWidth),'1px');
  const reset=await page.locator('#reset-category-matches').evaluate(n=>{const a=n.getBoundingClientRect(),b=n.parentElement.getBoundingClientRect();return [a.x+a.width/2,b.x+n.parentElement.clientLeft+n.parentElement.clientWidth/2];});
  assert.ok(Math.abs(reset[0]-reset[1])<1);
  await shot(page,'category-last-page-centered');
  await page.locator('#apply-category-matches').click();
  await page.locator('#confirm-import').click();
  const summary=page.locator('#import-category-confirmation summary');
  await expect(summary.locator('use')).toHaveAttribute('href','/assets/arrow-down-s-line.svg');
  await shot(page,'category-disclosure-closed');
  await summary.focus();
  await page.keyboard.press('Enter');
  await expect(page.locator('#import-category-confirmation')).toHaveAttribute('open','');
  await expect(page.locator('#import-category-confirmation')).toContainText('Group 21');
  await shot(page,'category-disclosure-open');
  await page.emulateMedia({forcedColors:'active'});
  await expect(summary).toBeVisible();
  await page.keyboard.press('Enter');
  await expect(page.locator('#import-category-confirmation')).not.toHaveAttribute('open','');
  await page.emulateMedia({forcedColors:'none'});
  await page.locator('#accept-delete-confirm').click();
  await expect(page.locator('#import-done')).toBeVisible();
  await expect(page.locator('#import-another')).toHaveClass(/secondary/);
  assert.equal(await page.locator('#import-another').evaluate(n=>n.classList.contains('text-button')),false);
  await shot(page,'import-completed-secondary');
  const after=await native(page,observed.authority);
  await page.locator('#open-import-batches').click();
  await expect(page.locator('dialog[open] [data-view-import-batch]')).toHaveCount(1);
  await expect(page.locator('dialog[open] .dialog-footer [data-view-import-batch]')).toHaveCount(0);
  await expect(page.locator('dialog[open] .danger-action')).toHaveCount(0);
  await shot(page,'single-batch-footer');
  await page.locator('dialog[open] .dialog-footer').getByRole('button',{name:'Chiudi',exact:true}).click();
  assert.equal((await native(page,observed.authority)).revision,after.revision);
  await page.locator('#import-another').click();
  await expect(page.locator('#dropzone')).toBeVisible();
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-10-02;1.00;Synthetic second batch;USD\n'));
  await mapping(page);
  await page.locator('#custom-preview').click();
  await confirm(page);
  await page.locator('#open-import-batches').click();
  await expect(page.locator('dialog[open] [data-view-import-batch]')).toHaveCount(2);
  const target=await page.locator('dialog[open] [data-view-import-batch]').nth(1).getAttribute('data-view-import-batch');
  await shot(page,'multiple-batches-explicit-targets');
  const requested=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/imports/delete/preview');
  await page.locator('[data-view-import-batch="'+target+'"]').click();
  assert.equal((await requested).postDataJSON().batch_id,target);
  await expect(page.locator('dialog[open] input[type=checkbox]')).not.toBeChecked();
  await page.locator('dialog[open]').press('Escape');
  await page.locator('#import-another').click();
  await page.locator('[data-view=settings]').click();
  const importedCategories=(await native(page,observed.authority)).settings.categories.map(row=>row.name);
  assert.deepEqual(importedCategories,[...importedCategories].sort((a,b)=>a.toLowerCase()<b.toLowerCase()?-1:a.toLowerCase()>b.toLowerCase()?1:0));
  assert.deepEqual(await page.locator('#settings-categories .badge-name').evaluateAll(nodes=>nodes.map(node=>{const visible=node.cloneNode(true);for(const hidden of visible.querySelectorAll('.sr-only'))hidden.remove();return visible.textContent;})),importedCategories);
  for(const name of importedCategories)await expect(page.locator('#settings-categories').getByRole('button',{name,exact:true})).toHaveAccessibleName(name);
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await page.setViewportSize({width:390,height:844});
  await page.locator('[data-view=import]').click();
  await page.locator('#open-import-batches').click();
  assert.ok(await page.locator('dialog[open]').evaluate(n=>{const r=n.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth;}));
  await shot(page,'batches-en-dark-mobile');
  await page.locator('dialog[open]').press('Escape');
  await upload(page,Buffer.from('Date;Amount;Description;Currency;Category\n2026-10-03;1.00;Synthetic English;USD;Never created on model save\n'));
  await mapping(page);
  await page.selectOption('#custom-map-category','5');
  await page.locator('#import-auto-categories').check();
  await page.locator('#import-auto-categories-panel').scrollIntoViewIfNeeded();
  await shot(page,'mapping-en-dark-mobile');
  const categories=(await native(page,observed.authority)).settings.categories;
  await page.locator('#custom-template-name').fill('Synthetic English');
  await page.locator('#save-custom-template').click();
  await expect.poll(async()=>(await native(page,observed.authority)).settings.import_models.length).toBe(1);
  await page.locator('#custom-template-name').fill('synthetic english');
  await page.locator('#save-custom-template').click();
  await expect(page.locator('#update-import-model-dialog')).toBeVisible();
  await expect(page.locator('#update-import-model-dialog')).toContainText('Update template');
  assert.ok(await page.locator('#update-import-model-dialog').evaluate(n=>{const r=n.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth;}));
  await shot(page,'update-model-en-dark-mobile');
  await page.locator('#update-import-model-dialog').press('Escape');
  await expect(page.locator('#save-custom-template')).toBeFocused();
  assert.deepEqual((await native(page,observed.authority)).settings.categories,categories);assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Import model editor: native revision conflict preserves unsaved configuration',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);await page.locator('[data-view=settings]').click();await page.locator('#new-model').click();
  await page.locator('#model-preview-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.00;Synthetic model conflict;USD\n')});
  await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();
  await mapping(page,'model-preview');
  await page.locator('#model-name').fill('Synthetic preserved draft');
  const response=await page.evaluate(async({authority,snapshot})=>{const r=await fetch('/api/settings/save',{method:'POST',headers:{'Content-Type':'application/json','X-Pecunia-Token':authority.instance,'X-Pecunia-Session':authority.session,'X-Pecunia-Interface':authority.interface},body:JSON.stringify({expected_revision:snapshot.revision,categories:[...snapshot.settings.categories,{name:'Synthetic concurrent category'}]})});return r.status;},{authority:observed.authority,snapshot:initial});
  assert.equal(response,200);
  const changed=await native(page,observed.authority);
  await page.locator('#apply-model-editor').click();
  await expect(page.locator('#model-editor-error')).toBeVisible();
  await expect(page.locator('#model-name')).toHaveValue('Synthetic preserved draft');
  await expect(page.locator('#model-preview-map-date')).toHaveValue('1');
  assert.deepEqual(await native(page,observed.authority),changed);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


async function batchDeletionPreview(page){
 await page.locator('#open-import-batches').click();
 const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/imports/delete/preview');
 await page.locator('[data-view-import-batch]').click();
 const preview=(await(await response).json()).preview;
 await expect(page.locator('.batch-deletion-dialog')).toBeVisible();return preview;
}
async function assertBatchPresentation(page,preview){
 const dialog=page.locator('.batch-deletion-dialog'),effects=preview.effects;
 const expected=await page.evaluate(async effects=>{
  const {money,fmtDate}=await import('/ui.js'),{native,product}=await import('/state.js');
  return {icons:effects.balance_deltas_minor.map(row=>'/assets/'+({checking:'bank-line',wallet:'wallet-3-line',cash:'cash-line',prepaid_card:'bank-card-line'}[product(row.product_id).type])+'.svg'),rows:effects.movements_to_delete.map(row=>[fmtDate(row.date),row.description,product(row.product_id).name,money(row.amount_minor)]),amounts:[...effects.balance_deltas_minor.map(row=>row.delta_minor),effects.income_total_delta_minor,effects.expense_total_delta_minor].map(money)};
 },effects);
 assert.deepEqual(await dialog.locator('tbody tr').evaluateAll(rows=>rows.map(row=>[...row.cells].map(cell=>cell.querySelector('.deletion-movement-description')?.textContent??cell.textContent))),expected.rows);
 assert.deepEqual(await dialog.locator('tbody tr').evaluateAll(rows=>rows.map(row=>row.dataset.movementId)),effects.movements_to_delete.map(row=>row.id));
 assert.deepEqual(await dialog.locator('.deletion-effect-amount').allTextContents(),expected.amounts);
 assert.deepEqual(await dialog.locator('.deletion-effect-delta use').evaluateAll(nodes=>nodes.map(node=>node.getAttribute('href'))),[...expected.icons,'/assets/arrow-left-down-line.svg','/assets/arrow-right-up-line.svg']);
 const right=await dialog.locator('.deletion-effect-amount').evaluateAll(nodes=>nodes.map(node=>node.getBoundingClientRect().right));
 assert.ok(Math.max(...right)-Math.min(...right)<1,'All native deltas share the amount column');
 await expect(dialog.locator('[name=consent]')).not.toBeChecked();await expect(dialog.locator('.primary')).toBeDisabled();
 assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No page overflow');
 assert.ok(await dialog.evaluate(node=>{const r=node.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth;}));
}

test('Batch deletion GUI: complete 300-row table, exact deltas, literal text and responsive consent',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({viewport:{width:1280,height:900}}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  const long='Synthetic <b>literal</b> & description '+('long readable text '.repeat(16));
  const csv=Buffer.from('Date;Amount;Description;Currency\n'+Array.from({length:300},(_,i)=>'2026-10-01;'+(i===0?'99999999.99':i%2?'-12.34':'30.00')+';'+(i===0?long:'Synthetic row '+i)+';USD').join('\n')+'\n');
  await upload(page,csv);await mapping(page);await page.locator('#custom-preview').click();await confirm(page);
  const before=await native(page,observed.authority),preview=await batchDeletionPreview(page),dialog=page.locator('.batch-deletion-dialog');
  assert.equal(preview.effects.movements_to_delete.length,300);await assertBatchPresentation(page,preview);
  // The details dialog enters with a translateX step transition: while it runs, the box edges are
  // fractional and the measured width can read 799.99994. Measure the 800 px once its own transitions end.
  await settleMotion(page,'.batch-deletion-dialog');assert.equal(await dialog.evaluate(node=>node.getBoundingClientRect().width),800);
  await expect(dialog.locator('td').filter({hasText:long})).toHaveCount(1);
  await expect(dialog.locator('tbody b')).toHaveCount(0);
  await dialog.locator('td').filter({hasText:long}).scrollIntoViewIfNeeded();
  await shot(page,'batch-300-long-literal-description');
  const region=dialog.locator('.deletion-effect-table');assert.ok(await region.evaluate(node=>node.scrollHeight>node.clientHeight));
  await region.focus();await page.keyboard.press('Control+End');await expect.poll(()=>region.evaluate(node=>node.scrollTop+node.clientHeight>=node.scrollHeight-2)).toBe(true);
  await dialog.locator('tbody tr').last().scrollIntoViewIfNeeded();await expect(dialog.locator('tbody tr').last()).toBeInViewport();
  await dialog.locator('tbody tr').first().scrollIntoViewIfNeeded();await expect(dialog.locator('tbody tr').first()).toBeInViewport();await shot(page,'batch-300-it-light-table');
  await dialog.locator('[name=consent]').focus();await page.keyboard.press('Enter');assert.equal(observed.calls.filter(call=>call.path==='/api/imports/delete/confirm').length,0);
  await dialog.locator('.deletion-effect-summary').scrollIntoViewIfNeeded();await shot(page,'batch-300-it-light-deltas');
  await dialog.press('Escape');assert.deepEqual(await native(page,observed.authority),before);await expect(page.locator('#open-import-batches')).toBeFocused();
  await page.locator('#import-another').click();
  await page.locator('[data-view=settings]').click();
  await page.selectOption('#settings-language','en-GB');
  await page.selectOption('#settings-theme','dark');
  await page.setViewportSize({width:390,height:844});await page.locator('[data-view=import]').click();await batchDeletionPreview(page);await assertBatchPresentation(page,preview);
  await shot(page,'batch-300-en-dark-mobile');
  await dialog.locator('.dialog-footer').scrollIntoViewIfNeeded();
  await expect(dialog.locator('.primary')).toBeInViewport();
  await shot(page,'batch-300-en-dark-mobile-footer');
  await page.setViewportSize({width:640,height:450});
  await assertBatchPresentation(page,preview);
  await dialog.locator('.dialog-footer').scrollIntoViewIfNeeded();
  await expect(dialog.locator('.primary')).toBeInViewport();
  await shot(page,'batch-300-en-dark-reduced-viewport');
  await dialog.locator('.dialog-header .icon-button').click();
  assert.deepEqual(await native(page,observed.authority),before);
  await batchDeletionPreview(page);
  await dialog.locator('.dialog-footer .secondary').click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator('#import-batches-dialog')).toBeVisible();
  await page.locator('#import-batches-dialog .dialog-footer button').click();
  assert.deepEqual(await native(page,observed.authority),before);
  await expect(page.locator('#open-import-batches')).toBeFocused();
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Batch deletion GUI: multiple products, affected plan and independent modified consent',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({viewport:{width:1280,height:900}}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority),plan=initial.plans.find(row=>row.description==='Synthetic Forecast');
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-12-15;-25.00;Synthetic Forecast;USD\n2026-10-01;100.10;Synthetic cash income;USD\n'));
  await mapping(page);
  await page.locator('#custom-preview').click();
  await page.selectOption('[data-file-suggestion=plan][data-source-row="2"]',plan.id);await confirm(page);
  const saved=await native(page,observed.authority),income=saved.movements.find(row=>row.description==='Synthetic cash income');
  await page.locator('[data-view=transactions]').click();
  await page.locator('#filter-search').fill(income.description);
  await expect(page.locator('#transactions-body tr')).toHaveCount(1);
  await page.locator('[data-edit="'+income.id+'"]').click();
  await expect(page.locator('#edit-dialog')).toBeVisible();
  await page.selectOption('#edit-account',{label:'Synthetic Cash'});
  await page.locator('#edit-form [type=submit]').click();
  await expect(page.locator('#edit-dialog')).not.toBeVisible();
  await page.locator('[data-view=import]').click();const before=await native(page,observed.authority),preview=await batchDeletionPreview(page),dialog=page.locator('.batch-deletion-dialog');
  await assertBatchPresentation(page,preview);
  assert.ok(await dialog.locator('.deletion-effect-table').evaluate(node=>node.clientHeight>node.querySelector('thead').getBoundingClientRect().height+30),'Short table exposes movement rows without header clipping');
  assert.equal(preview.effects.balance_deltas_minor.length,2);
  assert.equal(preview.effects.affected_plans[0].id,plan.id);
  assert.equal(preview.needs_second_confirmation,true);
  await expect(dialog).toContainText('Synthetic Forecast');
  await expect(dialog.locator('.import-modified-warning strong')).toHaveText("1 movimento modificato dopo l'importazione");
  await shot(page,'batch-multiple-products-plans');
  await expect(dialog.locator('input[type=checkbox]')).toHaveCount(1);await expect(dialog.locator('[name=consent]')).not.toBeChecked();await expect(dialog.locator('.primary')).toBeDisabled();
  assert.deepEqual(await dialog.locator('[data-modified-movement]').evaluateAll(nodes=>nodes.map(node=>node.dataset.modifiedMovement)),preview.modified_movements.map(row=>row.id));
  await dialog.locator('[name=consent]').check();await dialog.press('Escape');assert.deepEqual(await native(page,observed.authority),before);await batchDeletionPreview(page);
  await expect(dialog.locator('[name=consent]')).not.toBeChecked();
  await expect(dialog.locator('[name=consent]').locator('..')).toContainText('accetto anche la perdita');
  await expect(page.locator('dialog[open]')).toHaveCount(1);
  const request=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/imports/delete/confirm');await dialog.locator('[name=consent]').check();await dialog.locator('.primary').click();
  assert.deepEqual((await request).postDataJSON(),{expected_revision:preview.effects.revision,as_of_date:preview.effects.as_of_date,batch_id:preview.batch_id,confirm_modified:true});
  await expect(page.locator('dialog[open]')).toHaveCount(0);const after=await native(page,observed.authority);
  assert.equal(after.revision,before.revision+1);
  assert.deepEqual(after.movements,initial.movements);
  assert.equal(after.plans.find(row=>row.id===plan.id).matched_transaction_id,null);
  assert.deepEqual(after.settings.categories,initial.settings.categories);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


async function historyDetail(page,id){
 const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/imports/delete/preview');
 await page.locator('[data-view-import-batch="'+id+'"]').click();const preview=(await(await response).json()).preview;
 await expect(page.locator('.batch-deletion-dialog')).toBeVisible();return preview;
}
async function historyBack(page){await page.locator('.batch-deletion-dialog .dialog-footer .secondary').click();await expect(page.locator('#import-batches-dialog')).toBeVisible();await expect(page.locator('dialog[open]')).toHaveCount(1);await expect(page.locator('.batch-deletion-dialog')).toHaveCount(0);}

test('Import history detail: authoritative table, same filenames, product icons, seven rows and selective deletion',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({viewport:{width:1280,height:900}}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  const layout=structuredClone(initial.settings.product_layout);layout.ungrouped_products.push({name:'Synthetic Prepaid',type:'prepaid_card'},{name:'Synthetic Wallet',type:'wallet'});
  let response=await nativeApi(page,observed.authority,'/api/settings/save',{expected_revision:initial.revision,product_layout:layout});
  assert.equal(response.status,200);
  await page.evaluate(async()=>(await import('/state.js')).refresh());
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n'+Array.from({length:12},(_,i)=>'2026-10-01;'+(i+20)+'.00;Synthetic ordinary '+i+';USD').join('\n')+'\n'),'same-name.csv');
  await mapping(page);
  await page.locator('#custom-preview').click();
  await confirm(page);
  let snapshot=await native(page,observed.authority);let batches=(await nativeApi(page,observed.authority,'/api/imports')).body.batches;const first=batches[0].id;
  const products=snapshot.settings.product_layout.ungrouped_products,rows=snapshot.movements.filter(row=>row.import_batch_id===first);
  for(const [index,type]of ['prepaid_card','wallet','cash'].entries()){
   const product=products.find(product=>product.type===type),row=rows[index];
   response=await nativeApi(page,observed.authority,'/api/transactions/save',{expected_revision:snapshot.revision,transaction_id:row.id,product_id:product.id,kind:row.kind,amount_minor:row.amount_minor,date:row.date,description:row.description,category_id:row.category_id,note:row.note});
   assert.equal(response.status,200);
   snapshot=await native(page,observed.authority);
  }
  // One earlier row deletion makes created_count different from remaining_count.
  const removed=rows.at(-1),effects=(await nativeApi(page,observed.authority,'/api/transactions/delete/preview',{ids:[removed.id]})).body.preview;
  response=await nativeApi(page,observed.authority,'/api/transactions/delete/confirm',{ids:[removed.id],expected_revision:effects.revision,as_of_date:effects.as_of_date});
  assert.equal(response.status,200);
  await page.evaluate(async()=>(await import('/state.js')).refresh());
  for(let i=0;i<11;i++){
   await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-10-'+String(i+2).padStart(2,'0')+';'+(i+60)+'.00;Synthetic independent '+i+';USD\n'),i===0?'same-name.csv':'Synthetic history file '+i+'.csv');
   await mapping(page);
   await page.locator('#custom-preview').click();
   await confirm(page);
  }
  // Include a real Excel sheet as secondary metadata, without inventing one for CSV.
  const sample=join(evidence,randomUUID()+'.xlsx');
  pythonOracle('make-xlsx-reinspect',sample);
  await upload(page,readFileSync(sample),'Synthetic long file '+('readable name '.repeat(8))+'.xlsx');
  await page.selectOption('#custom-sheet','12');
  await rereadHeader(page,'custom',19);
  await mapping(page);
  await page.locator('#custom-preview').click();
  await confirm(page);
  snapshot=await native(page,observed.authority);batches=(await nativeApi(page,observed.authority,'/api/imports')).body.batches;
  await page.locator('#import-another').click();await page.locator('[data-view=settings]').click();const icons={};
  for(const product of products){icons[product.id]=await page.locator('[data-drop-product="'+product.id+'"] header h3 use').getAttribute('href');assert.equal(icons[product.id],'/assets/'+({checking:'bank-line',cash:'cash-line',prepaid_card:'bank-card-line',wallet:'wallet-3-line'}[product.type])+'.svg');}
  await expect(page.locator('#models-heading use')).toHaveAttribute('href','/assets/list-view.svg');
  await page.locator('[data-drop-product]').last().scrollIntoViewIfNeeded();
  await shot(page,'settings-four-product-icons');
  await page.locator('#models-heading').scrollIntoViewIfNeeded();
  await shot(page,'settings-model-list-icon');
  const database=join(instance.directory,'profiles',snapshot.profile.id+'.db'),sqlBefore=pythonOracle('read-db',database,{snapshot:true});
  await page.locator('[data-view=import]').click();
  await page.locator('#open-import-batches').click();
  const history=page.locator('#import-batches-dialog');
  // The dialog opens only after its native read, so wait for its rows first: before that,
  // getAnimations() is empty and the width could be measured inside the entrance scale(.98).
  await expect(history.locator('tbody tr')).toHaveCount(13);
  await settleMotion(page);
  assert.ok(await history.locator('.import-history-table').evaluate(node=>{const cells=[node.querySelector('th:nth-child(3)'),...node.querySelectorAll('td:nth-child(3)')];return cells.every(cell=>getComputedStyle(cell).textAlign==='center')&&getComputedStyle(node.querySelector('tbody tr:last-child td')).borderBottomWidth==='0px'&&parseFloat(getComputedStyle(node).borderBottomWidth)>0&&parseFloat(getComputedStyle(node.querySelector('tbody tr:first-child td')).borderBottomWidth)>0;}));
  await expect(history.locator('.danger-action')).toHaveCount(0);
  assert.equal(await history.evaluate(node=>node.getBoundingClientRect().width),800);
  assert.deepEqual(await history.locator('tbody tr').evaluateAll(rows=>rows.map(row=>row.dataset.importBatch)),batches.map(row=>row.id));
  for(const batch of batches){const row=history.locator('[data-import-batch="'+batch.id+'"]');await expect(row.locator('td').first().locator('.sub-text')).toHaveCount(batch.sheet_name?1:0);if(batch.sheet_name)await expect(row.locator('td .sub-text').first()).toHaveText(batch.sheet_name);await expect(row.locator('[data-view-import-batch]')).toHaveAttribute('data-view-import-batch',batch.id);}
  await expect(history.locator('[data-import-batch="'+first+'"] .number')).toContainText('11');
  await expect(history.locator('[data-import-batch="'+first+'"] .number .sub-text')).toHaveText('Importati inizialmente: 12');
  assert.ok(await history.locator('.import-history-table').evaluate(node=>node.scrollHeight>node.clientHeight));await shot(page,'history-many-it-light');
  const preview=await historyDetail(page,first),dialog=page.locator('.batch-deletion-dialog');
  assert.equal(preview.batch_id,first);
  await assertBatchPresentation(page,preview);
  await expect(page.locator('dialog[open]')).toHaveCount(1);
  const geometry=await dialog.locator('.deletion-effect-table').evaluate(node=>{node.scrollTop=0;const box=node.getBoundingClientRect(),rows=[...node.querySelectorAll('tbody tr')];return {bottom:box.bottom-parseFloat(getComputedStyle(node).borderBottomWidth),seventh:rows[6].getBoundingClientRect().bottom,eighth:rows[7].getBoundingClientRect().top};});
  assert.ok(Math.abs(geometry.bottom-geometry.seventh)<1,JSON.stringify(geometry));
  assert.ok(geometry.eighth>=geometry.bottom-1);
  const shown=await dialog.locator('.deletion-effect-delta use').evaluateAll(nodes=>nodes.map(node=>node.getAttribute('href')));
  assert.deepEqual(shown.slice(0,preview.effects.balance_deltas_minor.length),preview.effects.balance_deltas_minor.map(row=>icons[row.product_id]));
  assert.equal(new Set(preview.effects.balance_deltas_minor.map(row=>products.find(product=>product.id===row.product_id).type)).size,4);
  await dialog.locator('.dialog-scroll').evaluate(node=>node.scrollTop=0);
  await shot(page,'detail-description-top');
  await dialog.locator('.deletion-effect-table').scrollIntoViewIfNeeded();
  await shot(page,'detail-seven-rows-four-icons');
  await dialog.locator('tbody tr').last().scrollIntoViewIfNeeded();
  await expect(dialog.locator('tbody tr').last()).toBeInViewport();
  await dialog.locator('[name=consent]').check();await historyBack(page);await expect(page.locator('[data-view-import-batch="'+first+'"]').first()).toBeFocused();
  const target=batches.find(batch=>batch.file_name==='same-name.csv'&&batch.id!==first);
  const next=await historyDetail(page,target.id);
  await expect(dialog.locator('[name=consent]')).not.toBeChecked();
  assert.equal(next.batch_id,target.id);
  assert.notDeepEqual(next.effects.movements_to_delete.map(row=>row.id),preview.effects.movements_to_delete.map(row=>row.id));
  assert.deepEqual(await native(page,observed.authority),snapshot);
  assert.deepEqual(pythonOracle('read-db',database,{snapshot:true}),sqlBefore);
  const sending=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/imports/delete/confirm');
  await dialog.locator('[name=consent]').check();
  await dialog.locator('.primary').click();
  assert.deepEqual((await sending).postDataJSON(),{batch_id:target.id,expected_revision:next.effects.revision,as_of_date:next.effects.as_of_date,confirm_modified:false});
  await expect(dialog).toHaveCount(0);
  const after=await native(page,observed.authority);
  assert.equal(after.revision,snapshot.revision+1);
  assert.deepEqual(after.movements,snapshot.movements.filter(row=>!next.effects.movements_to_delete.some(item=>item.id===row.id)));
  assert.deepEqual(after.plans,snapshot.plans);
  assert.deepEqual(after.settings,snapshot.settings);
  const sqlAfter=pythonOracle('read-db',database,{snapshot:true});
  assert.equal(sqlAfter.revision,sqlBefore.revision+1);
  assert.deepEqual(sqlAfter.foreign_keys,[]);
  assert.deepEqual(sqlAfter.integrity,[['ok']]);
  const deleted=new Set(next.effects.movements_to_delete.map(row=>row.id));
  for(const [table,rows]of Object.entries(sqlBefore.tables))assert.deepEqual(sqlAfter.tables[table],table==='transactions'?rows.filter(row=>!deleted.has(row.id)):table==='import_batches'?rows.filter(row=>row.id!==target.id):rows);
  for(const old of snapshot.balances.product_balances){const delta=next.effects.balance_deltas_minor.find(row=>row.product_id===old.product_id)?.delta_minor||0;assert.equal(BigInt(after.balances.product_balances.find(row=>row.product_id===old.product_id).balance_minor),BigInt(old.balance_minor)+BigInt(delta));}
  for(const [field,delta]of [['income_total_minor','income_total_delta_minor'],['expense_total_minor','expense_total_delta_minor']])assert.equal(BigInt(after.balances[field]),BigInt(snapshot.balances[field])+BigInt(next.effects[delta]));
  await page.locator('#open-import-batches').click();
  await expect(history.locator('tbody tr')).toHaveCount(12);
  await expect(history.locator('[data-view-import-batch="'+target.id+'"]')).toHaveCount(0);
  await history.press('Escape');
  await page.locator('[data-view=settings]').click();
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.setViewportSize({width:390,height:844});
  await page.locator('[data-view=import]').click();
  await page.locator('#open-import-batches').click();
  await expect(history).toBeVisible();
  await shot(page,'history-en-dark-mobile');
  await historyDetail(page,first);
  await dialog.locator('.dialog-footer').scrollIntoViewIfNeeded();
  await expect(dialog.locator('.primary')).toBeInViewport();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await shot(page,'detail-en-dark-mobile');
  await dialog.press('Escape');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


test('Import history navigation: empty state, late reads, contextual errors, stale consent and revocation',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  const initial=await native(page,observed.authority);
  await page.locator('[data-view=import]').click();
  await page.locator('#open-import-batches').click();
  await expect(page.locator('#import-batches-dialog table')).toHaveCount(0);
  await expect(page.locator('#import-batches-dialog .danger-action')).toHaveCount(0);
  await page.locator('#import-batches-dialog .dialog-footer button').click();
  await expect(page.locator('#open-import-batches')).toBeFocused();
  assert.deepEqual(await native(page,observed.authority),initial);
  for(let i=0;i<2;i++){await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-10-0'+(i+1)+';'+(i+40)+'.00;Synthetic navigation '+i+';USD\n'));await mapping(page);await page.locator('#custom-preview').click();await confirm(page);}
  const before=await native(page,observed.authority),batches=(await nativeApi(page,observed.authority,'/api/imports')).body.batches;await page.locator('#open-import-batches').click();
  let entered,release;let arrived=new Promise(resolve=>entered=resolve),released=new Promise(resolve=>release=resolve),reads=0;
  await page.route('**/api/imports/delete/preview',async route=>{reads++;const response=await route.fetch();if(route.request().postDataJSON().batch_id===batches[0].id){entered();await released;}await route.fulfill({response});});
  await page.locator('[data-view-import-batch="'+batches[0].id+'"]').dblclick();
  await arrived;
  assert.equal(reads,1);
  await page.locator('#import-batches-dialog').press('Escape');
  await page.locator('#open-import-batches').click();
  await historyDetail(page,batches[1].id);
  release();
  await page.unrouteAll({behavior:'wait'});
  await expect(page.locator('.batch-deletion-dialog')).toContainText(batches[1].id);
  await expect(page.locator('dialog[open]')).toHaveCount(1);
  await expect(page.locator('.batch-deletion-dialog [name=consent]')).not.toBeChecked();
  assert.deepEqual(await native(page,observed.authority),before);
  await historyBack(page);
  await page.route('**/api/imports/delete/preview',route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:{code:'storage.io'}})}));
  await page.locator('[data-view-import-batch="'+batches[0].id+'"]').click();
  await expect(page.locator('#import-batches-dialog [role=alert]')).toBeVisible();
  await expect(page.locator('.batch-deletion-dialog')).toHaveCount(0);
  await page.unrouteAll({behavior:'wait'});
  // Only one page operates Pecunia (single operational interface): the concurrent change and the later revocation are
  // sent with this page's own credentials while its consent dialog is open.
  const preview=await historyDetail(page,batches[0].id);
  const competing=await nativeApi(page,observed.authority,'/api/transactions/save',{expected_revision:before.revision,product_id:before.movements[0].product_id,kind:'income',amount_minor:1,date:'2026-10-01',description:'Synthetic concurrent change'});
  assert.equal(competing.status,200);
  const request=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/imports/delete/confirm');
  await page.locator('.batch-deletion-dialog [name=consent]').check();
  await page.locator('.batch-deletion-dialog .primary').click();
  assert.equal((await request).postDataJSON().expected_revision,preview.effects.revision);
  await expect(page.locator('.batch-deletion-dialog [role=alert]')).toBeVisible();
  await expect(page.locator('.batch-deletion-dialog .primary')).toBeDisabled();
  await expect(page.locator('.batch-deletion-dialog [name=consent]')).not.toBeChecked();
  const concurrent=await native(page,observed.authority);
  assert.equal(concurrent.revision,before.revision+1);
  assert.equal(concurrent.movements.length,before.movements.length+1);
  assert.ok(before.movements.every(row=>concurrent.movements.some(item=>item.id===row.id)));
  await historyBack(page);
  await historyDetail(page,batches[1].id);
  let historyReads=0;
  await page.route('**/api/imports',route=>{historyReads++;return route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:{code:'storage.io'}})});});
  await page.locator('.batch-deletion-dialog .dialog-footer .secondary').click();
  await expect(page.locator('.batch-deletion-dialog [role=alert]')).toBeVisible();
  assert.equal(historyReads,1);
  await expect(page.locator('.batch-deletion-dialog [name=consent]')).not.toBeChecked();
  await page.unrouteAll({behavior:'wait'});
  await historyBack(page);
  arrived=new Promise(resolve=>entered=resolve);
  released=new Promise(resolve=>release=resolve);
  await page.route('**/api/imports/delete/preview',async route=>{const response=await route.fetch();entered();await released;await route.fulfill({response});});
  await page.locator('[data-view-import-batch="'+batches[0].id+'"]').click();
  await arrived;
  // Revoke the session exactly as a profile change does: close it, then announce the invalidation.
  const revoked=observed.authority.session;
  assert.equal((await nativeApi(page,observed.authority,'/api/session/close',{})).status,200);
  await page.evaluate(previous=>{const channel=new BroadcastChannel('pecunia.runtime');channel.postMessage({kind:'invalidate',previous,sender:'synthetic-test'});channel.close();},revoked);
  await expect(page.locator('body')).toHaveClass(/definitive-locked/);
  release();
  await page.unrouteAll({behavior:'wait'});
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  await expect(page.locator('#transactions-body')).toBeEmpty();
  await page.locator('.definitive-access button.primary').click();
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  assert.notEqual(observed.authority.session,revoked);
  assert.deepEqual(await native(page,observed.authority),concurrent);
  assert.deepEqual(observed.errors,[]);
  assert.deepEqual(await page.evaluate(async()=>(await import('/i18n.js')).I18n.diagnostics()),[]);
 }finally{await context.close();await instance.stop();}
});

test('Import detail outcomes: single write on double click, uncertain reply and confirmed refresh failure',{timeout:120000},async()=>{
 for(const mode of ['uncertain','refresh']){
  const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
  try{
   await visit(page,instance.url);
   for(let i=0;i<2;i++){await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-10-0'+(i+1)+';'+(i+70)+'.00;Synthetic outcome '+i+';USD\n'));await mapping(page);await page.locator('#custom-preview').click();await confirm(page);}
   const before=await native(page,observed.authority),batches=(await nativeApi(page,observed.authority,'/api/imports')).body.batches;
   await page.locator('#open-import-batches').click();
   const preview=await historyDetail(page,batches[0].id);
   let sent=0,committed=false;
   if(mode==='refresh')await page.route('**/api/state?*',route=>committed?route.abort('failed'):route.continue());
   let entered,release;const arrived=new Promise(resolve=>entered=resolve),released=new Promise(resolve=>release=resolve);
   await page.route('**/api/imports/delete/confirm',async route=>{sent++;const response=await route.fetch();assert.equal(response.status(),200);committed=true;entered();await released;if(mode==='uncertain')return route.abort('failed');return route.fulfill({response});});
   const dialog=page.locator('.batch-deletion-dialog');
   await dialog.locator('[name=consent]').check();
   await dialog.locator('.primary').dblclick();
   await arrived;
   assert.equal(sent,1);
   release();
   await expect(dialog.locator('[role=alert]')).toBeVisible();
   await expect(dialog.locator('.primary')).toBeDisabled();
   await expect(dialog.locator('[name=consent]')).not.toBeChecked();
   assert.equal(sent,1);
   await page.unrouteAll({behavior:'wait'});
   const after=await native(page,observed.authority);
   assert.equal(after.revision,before.revision+1);
   assert.deepEqual(after.movements,before.movements.filter(row=>!preview.effects.movements_to_delete.some(item=>item.id===row.id)));
   assert.deepEqual(after.settings,before.settings);
   await historyBack(page);
   await expect(page.locator('[data-view-import-batch="'+batches[0].id+'"]')).toHaveCount(0);
   await expect(page.locator('[data-view-import-batch="'+batches[1].id+'"]')).toHaveCount(1);
   assert.equal(sent,1);
   assert.deepEqual(observed.errors,[]);
  }finally{await context.close();await instance.stop();}
 }
});


test('Import consent: mixed native IDs, single dynamic checkbox and independent surviving batch oracle',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext({viewport:{width:1280,height:1000}}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority),plan=initial.plans.find(row=>row.description==='Synthetic Forecast');
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-10-01;11.00;Synthetic identical;USD\n2026-10-01;12.00;Synthetic identical;USD\n2026-10-01;13.00;Synthetic identical;USD\n2026-12-15;-25.00;Synthetic Forecast;USD\n'));
  await mapping(page);await page.locator('#custom-preview').click();await page.selectOption('[data-file-suggestion=plan][data-source-row="5"]',plan.id);await confirm(page);
  let snapshot=await native(page,observed.authority);const mixed=(await nativeApi(page,observed.authority,'/api/imports')).body.batches[0].id;
  const twins=snapshot.movements.filter(row=>row.import_batch_id===mixed&&row.description==='Synthetic identical').sort((a,b)=>a.amount_minor-b.amount_minor);
  for(const row of twins.slice(0,2)){
   const response=await nativeApi(page,observed.authority,'/api/transactions/save',{expected_revision:snapshot.revision,transaction_id:row.id,product_id:row.product_id,kind:row.kind,amount_minor:row.amount_minor,date:row.date,description:row.description,category_id:row.category_id,note:'Synthetic later edit'});
   assert.equal(response.status,200);
   snapshot=await native(page,observed.authority);
  }
  await page.evaluate(async()=>(await import('/state.js')).refresh());
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-10-03;31.00;Synthetic survivor;USD\n'),'same-name.csv');
  await mapping(page);
  await page.locator('#custom-preview').click();
  await confirm(page);
  snapshot=await native(page,observed.authority);const ordinary=(await nativeApi(page,observed.authority,'/api/imports')).body.batches.find(row=>row.id!==mixed).id;
  const database=join(instance.directory,'profiles',snapshot.profile.id+'.db'),sqlBefore=pythonOracle('read-db',database,{snapshot:true});
  await page.locator('#open-import-batches').click();await expect(page.locator('#import-batches-dialog tbody tr')).toHaveCount(2);await shot(page,'consent-two-batches');
  const dialog=page.locator('.batch-deletion-dialog');
  await historyDetail(page,ordinary);
  await expect(dialog.locator('input[type=checkbox]')).toHaveCount(1);
  await expect(dialog.locator('.import-modified-warning')).toHaveCount(0);
  await expect(dialog.locator('[name=consent]').locator('..')).toContainText("Ho controllato l'importazione e le conseguenze");
  await shot(page,'consent-ordinary-disabled');
  await dialog.locator('[name=consent]').check();await page.keyboard.press('Enter');await historyBack(page);assert.equal(observed.calls.filter(row=>row.path==='/api/imports/delete/confirm').length,0);
  let preview=await historyDetail(page,mixed);
  assert.equal(preview.modified_movements.length,2);
  assert.deepEqual(await page.evaluate(async()=>{const {t}=await import('/i18n.js');return [1,2].map(count=>t('imports.batches.modified_count',{count}));}),["1 movimento modificato dopo l'importazione","2 movimenti modificati dopo l'importazione"]);
  await assertBatchPresentation(page,preview);
  await expect(dialog.locator('.import-modified-warning strong')).toHaveText("2 movimenti modificati dopo l'importazione");
  assert.deepEqual(new Set(await dialog.locator('[data-modified-movement]').evaluateAll(nodes=>nodes.map(node=>node.dataset.modifiedMovement))),new Set(twins.slice(0,2).map(row=>row.id)));
  await expect(dialog.locator('[data-movement-id="'+twins[2].id+'"] [data-modified-movement]')).toHaveCount(0);
  await expect(dialog.locator('input[type=checkbox]')).toHaveCount(1);
  await expect(dialog.locator('.import-modified-warning')).toHaveAttribute('role','note');
  // The warning icon is the shared warning box's own (generated, decorative), drawn once.
  assert.match(await dialog.locator('.import-modified-warning').evaluate(node=>getComputedStyle(node,'::before').maskImage),/\/assets\/alert-line\.svg/);
  await expect(dialog.locator('.import-modified-warning svg')).toHaveCount(0);
  await dialog.locator('.import-modified-warning').scrollIntoViewIfNeeded();
  await shot(page,'consent-edited-it-disabled');
  await dialog.locator('[name=consent]').check();
  await expect(dialog.locator('.primary')).toBeEnabled();
  await shot(page,'consent-edited-it-enabled');
  await dialog.locator('.dialog-header .icon-button').click();
  assert.deepEqual(pythonOracle('read-db',database,{snapshot:true}),sqlBefore);
  await page.locator('#import-another').click();
  await page.locator('[data-view=settings]').click();
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.setViewportSize({width:390,height:844});
  await page.locator('[data-view=import]').click();
  await page.locator('#open-import-batches').click();
  preview=await historyDetail(page,mixed);
  assert.deepEqual(await page.evaluate(async()=>{const {t}=await import('/i18n.js');return [1,2].map(count=>t('imports.batches.modified_count',{count}));}),['1 transaction edited after the import','2 transactions edited after the import']);
  await expect(dialog.locator('.import-modified-warning strong')).toHaveText('2 transactions edited after the import');
  await expect(dialog.locator('[name=consent]')).not.toBeChecked();
  await expect(dialog.locator('.primary')).toBeDisabled();
  await dialog.locator('.import-modified-warning').scrollIntoViewIfNeeded();
  await shot(page,'consent-edited-en-dark-mobile-disabled');
  await dialog.locator('[name=consent]').check();
  await dialog.locator('.dialog-footer').scrollIntoViewIfNeeded();
  await expect(dialog.locator('.primary')).toBeInViewport();
  await shot(page,'consent-edited-en-dark-mobile-enabled');
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  const request=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/imports/delete/confirm');
  await dialog.locator('.primary').click();
  assert.deepEqual((await request).postDataJSON(),{batch_id:mixed,expected_revision:preview.effects.revision,as_of_date:preview.effects.as_of_date,confirm_modified:true});
  await expect(dialog).toHaveCount(0);
  assert.equal(observed.calls.filter(row=>row.path==='/api/imports/delete/confirm').length,1);
  const sqlAfter=pythonOracle('read-db',database,{snapshot:true}),deleted=new Set(preview.effects.movements_to_delete.map(row=>row.id));
  assert.equal(sqlAfter.revision,sqlBefore.revision+1);
  assert.deepEqual(sqlAfter.integrity,[['ok']]);
  assert.deepEqual(sqlAfter.foreign_keys,[]);
  assert.equal(sqlBefore.tables.plan_matches.filter(row=>deleted.has(row.transaction_id)).length,1);
  for(const [table,rows]of Object.entries(sqlBefore.tables))assert.deepEqual(sqlAfter.tables[table],table==='transactions'?rows.filter(row=>!deleted.has(row.id)):table==='import_batches'?rows.filter(row=>row.id!==mixed):table==='plan_matches'?rows.filter(row=>!deleted.has(row.transaction_id)):rows,table);
  const after=await native(page,observed.authority);assert.equal(after.plans.find(row=>row.id===plan.id).matched_transaction_id,null);
  for(const old of snapshot.balances.product_balances){const delta=preview.effects.balance_deltas_minor.find(row=>row.product_id===old.product_id)?.delta_minor||0;assert.equal(BigInt(after.balances.product_balances.find(row=>row.product_id===old.product_id).balance_minor),BigInt(old.balance_minor)+BigInt(delta));}
  await page.locator('#open-import-batches').click();
  await expect(page.locator('[data-view-import-batch="'+ordinary+'"]')).toHaveCount(1);
  await expect(page.locator('[data-view-import-batch="'+mixed+'"]')).toHaveCount(0);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Import consent: incomplete disclosures fail closed and hidden edits never trigger an automatic retry',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-10-01;17.00;Synthetic edited;USD\n'));
  await mapping(page);
  await page.locator('#custom-preview').click();
  await confirm(page);
  let snapshot=await native(page,observed.authority);
  const row=snapshot.movements.find(row=>row.description==='Synthetic edited');
  assert.equal((await nativeApi(page,observed.authority,'/api/transactions/save',{expected_revision:snapshot.revision,transaction_id:row.id,product_id:row.product_id,kind:row.kind,amount_minor:row.amount_minor,date:row.date,description:row.description,note:'Synthetic edit'})).status,200);
  await page.evaluate(async()=>(await import('/state.js')).refresh());
  snapshot=await native(page,observed.authority);
  const database=join(instance.directory,'profiles',snapshot.profile.id+'.db'),before=pythonOracle('read-db',database,{snapshot:true}),batch=row.import_batch_id,dialog=page.locator('.batch-deletion-dialog');
  await page.locator('#open-import-batches').click();
  for(const mode of ['missing','flag','foreign','duplicate','incomplete']){
   await page.route('**/api/imports/delete/preview',async route=>{const response=await route.fetch(),body=await response.json(),preview=body.preview;
    if(mode==='missing')delete preview.modified_movements;
    if(mode==='flag')preview.needs_second_confirmation=false;
    if(mode==='foreign')preview.modified_movements[0].id='0'.repeat(32);
    if(mode==='duplicate')preview.modified_movements.push(preview.modified_movements[0]);
    if(mode==='incomplete')delete preview.modified_movements[0].source_row;
    await route.fulfill({response,json:body});
   });
   await historyDetail(page,batch);
   await expect(dialog.locator('[role=alert]')).toBeVisible();
   await expect(dialog.locator('[name=consent]')).toBeDisabled();
   await expect(dialog.locator('.primary')).toBeDisabled();
   await expect(dialog.locator('input[type=checkbox]')).toHaveCount(1);
   await page.unrouteAll({behavior:'wait'});
   await historyBack(page);
  }
  assert.equal(observed.calls.filter(call=>call.path==='/api/imports/delete/confirm').length,0);assert.deepEqual(pythonOracle('read-db',database,{snapshot:true}),before);
  // An internally consistent but concealed disclosure cannot bypass the native guard.
  await page.route('**/api/imports/delete/preview',async route=>{const response=await route.fetch(),body=await response.json();body.preview.modified_movements=[];body.preview.needs_second_confirmation=false;await route.fulfill({response,json:body});});
  await historyDetail(page,batch);
  await expect(dialog.locator('.import-modified-warning')).toHaveCount(0);
  await dialog.locator('[name=consent]').check();
  const refused=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/imports/delete/confirm');
  await dialog.locator('.primary').click();
  const response=await refused;
  assert.equal((await response.json()).error.code,'import.confirmation_required');
  assert.equal(response.request().postDataJSON().confirm_modified,false);
  await expect(dialog.locator('[role=alert]')).toBeVisible();
  await expect(dialog.locator('[name=consent]')).not.toBeChecked();
  await expect(dialog.locator('.primary')).toBeDisabled();
  assert.equal(observed.calls.filter(call=>call.path==='/api/imports/delete/confirm').length,1);
  assert.deepEqual(pythonOracle('read-db',database,{snapshot:true}),before);
  await page.unrouteAll({behavior:'wait'});
  await historyBack(page);
  await historyDetail(page,batch);
  await expect(dialog.locator('.import-modified-warning strong')).toHaveText("1 movimento modificato dopo l'importazione");
  await expect(dialog.locator('[name=consent]')).not.toBeChecked();
  await expect(dialog.locator('.primary')).toBeDisabled();
  await dialog.press('Escape');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});


// A model selected before file choice must also govern the first inspection.
test('Targeted selected import model survives initial XLSX and CSV upload',{timeout:120000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  const model={name:'Synthetic preselected',columns:{date:'Date',amount:'Amount'},description_headers:['Description'],currency_headers:['Currency'],sheet_names:[' Statement '],header_row:19,amount_mode:'signed',delimiter:';',decimal:'dot',date_format:'ymd'};
  const saved=await nativeApi(page,observed.authority,'/api/settings/save',{expected_revision:initial.revision,import_models:[model]});assert.equal(saved.status,200,JSON.stringify(saved.body));
  await page.reload();await expect(page.locator('#definitive-profile')).toHaveCount(1);const baseline=await native(page,observed.authority),id=baseline.settings.import_models[0].id;
  await page.locator('[data-view=import]').click();await page.locator('#import-model-trigger').click();await page.locator('[data-model-choice="'+id+'"]').click();
  const file=join(evidence,randomUUID()+'.xlsx');pythonOracle('make-xlsx-reinspect',file);
  await upload(page,readFileSync(file),'synthetic.xlsx');
  await expect(page.locator('#custom-header')).toHaveValue('19');await expect(page.locator('#custom-sheet')).toHaveValue('12');
  await expect(page.locator('#custom-map-date')).toHaveValue('1');await expect(page.locator('#custom-map-amount')).toHaveValue('2');
  await expect(page.locator('#custom-map-description')).toHaveValue('3');
  await expect(page.locator('#custom-date-format')).toHaveValue('ymd');
  await expect(page.locator('#custom-decimal')).toHaveValue('dot');
  await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(2);await page.locator('#cancel-preview').click();
  // Cancelling the review resets the model; select it again before the CSV.
  await page.locator('#import-model-trigger').click();await page.locator('[data-model-choice="'+id+'"]').click();
  // Replacing the file still uses the selected model, including its CSV separator.
  const csv=Buffer.from(Array.from({length:18},()=> 'Preliminary').join('\n')+'\nDate;Amount;Description;Currency\n2026-11-28;1.23;Synthetic CSV;USD\n');
  await upload(page,csv);await expect(page.locator('#custom-header')).toHaveValue('19');await expect(page.locator('#custom-delimiter')).toHaveValue(';');
  await expect(page.locator('#custom-map-description')).toHaveValue('3');await expect(page.locator('#custom-sample-body')).toContainText('Synthetic CSV');
  // Without a model, keep the existing first-sheet/first-row workflow.
  await page.locator('#import-model-trigger').click();await page.locator('[data-model-choice=""]').click();
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;2.34;Synthetic manual;USD\n'));
  await expect(page.locator('#custom-header')).toHaveValue('1');await expect(page.locator('#custom-sheet')).toHaveValue('0');
  await mapping(page);await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(1);
  assert.deepEqual(await native(page,observed.authority),baseline,'Inspection and previews never save movements');assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Targeted import model product compatibility is specific and localised',{timeout:120000},async()=>{
 for(const language of ['it-IT','en-GB']){
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);const initial=await native(page,observed.authority);
  const model={name:'Synthetic cash only',product_type:'cash',columns:{date:'Date',amount:'Amount'},description_headers:['Description'],currency_headers:['Currency'],sheet_names:[],header_row:1,amount_mode:'signed',delimiter:';',decimal:'dot',date_format:'ymd'};
  const saved=await nativeApi(page,observed.authority,'/api/settings/save',{expected_revision:initial.revision,import_models:[model,{...model,name:'Synthetic all products',product_type:null}]});
  assert.equal(saved.status,200,JSON.stringify(saved.body));
  // A reload claims a new operational interface; the oracle reads only after the reloaded page has its profile.
  await page.reload();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);await expect(page.locator('#definitive-profile')).toHaveCount(1);
  if(language==='en-GB'){await page.locator('[data-view=settings]').click();await page.selectOption('#settings-language',language);await expect(page.locator('html')).toHaveAttribute('lang',language);await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);}
  const baseline=await native(page,observed.authority),models=baseline.settings.import_models,products=[...baseline.settings.product_layout.ungrouped_products,...baseline.settings.product_layout.groups.flatMap(group=>group.products)];
  const checking=products.find(product=>product.type==='checking'),cash=products.find(product=>product.type==='cash');
  await page.locator('[data-view=import]').click();
  await page.locator('#import-product-trigger').click();
  await page.locator('[data-product-choice="'+checking.id+'"]').click();
  await page.locator('#import-model-trigger').click();
  await page.locator('[data-model-choice="'+models.find(model=>model.product_type==='cash').id+'"]').click();
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.23;Synthetic compatibility;USD\n'));await mapping(page);
  const count=()=>observed.calls.filter(call=>call.path==='/api/import/preview').length,start=count();
  await page.locator('#custom-preview').click();
  const notice=page.locator('#toast');await expect(notice).toBeVisible();await expect(notice).toHaveAttribute('data-type','error');
  await expect(page.locator('#toast-message')).toContainText(language==='it-IT'?'Contanti':'Cash');
  await expect(page.locator('#toast-message')).toContainText(language==='it-IT'?'Conto corrente':'Current account');
  await expect(page.locator('#toast-message')).toContainText(language==='it-IT'?'Scegli un modello compatibile':'Choose a compatible model');
  assert.equal(count(),start,'Incompatible models never reach the native preview');
  await expect(page.locator('#custom-mapping-error')).toBeHidden();
  await expect(page.locator('#preview-panel')).toBeHidden();
  await page.clock.runFor(60000);await expect(notice).toBeVisible();await page.locator('#toast-close').click();
  await page.locator('#import-product-trigger').click();
  await page.locator('[data-product-choice="'+cash.id+'"]').click();
  await page.locator('#custom-preview').click();
  await expect(page.locator('#preview-body tr')).toHaveCount(1);
  assert.equal(count(),start+1);
  await page.locator('#cancel-preview').click();
  await page.locator('#import-product-trigger').click();
  await page.locator('[data-product-choice="'+checking.id+'"]').click();
  await page.locator('#import-model-trigger').click();
  await page.locator('[data-model-choice="'+models.find(model=>model.product_type===null).id+'"]').click();
  await upload(page,Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.23;Synthetic compatibility;USD\n'));
  await expect(page.locator('#custom-map-date')).toHaveValue('1');await expect(page.locator('#custom-preview')).toBeEnabled();
  // Unrestricted models remain valid; unrelated data.invalid stays the generic error.
  await page.route('**/api/import/preview',route=>route.fulfill({status:400,json:{error:{code:'data.invalid'}}}),{times:1});
  await page.locator('#custom-preview').click();await expect(page.locator('#toast-message')).toHaveText(JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'))['errors.data.invalid']);
  await page.locator('#toast-close').click();await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(1);
  assert.deepEqual(await native(page,observed.authority),baseline,'Compatibility checks and previews never change the database');assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
 }
});

test('Month-name import dates give the same native days in the model test whatever the interface language',{timeout:120000},async()=>{
 // Italian and English month names in one file: the engine reads them, the interface only shows its answer.
 const csv=Buffer.from('Data;Importo;Descrizione\n12 dicembre 2026;-12.34;Synthetic Italian month\nDecember 13th, 2026;20.01;Synthetic English month\n14 Dec. 2026;-1.00;Synthetic abbreviation\n');
 for(const language of ['it-IT','en-GB']){
 const instance=await fixture(),context=await browser.newContext({locale:language}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await expect(page.locator('html')).toHaveAttribute('lang',language);
  const initial=await native(page,observed.authority);
  await page.locator('[data-view=settings]').click();await page.locator('#new-model').click();
  await page.locator('#model-preview-file').setInputFiles({name:'month-names.csv',mimeType:'text/csv',buffer:csv});
  await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();
  await page.selectOption('#model-preview-date-format','auto');await page.selectOption('#model-preview-decimal','dot');
  for(const [field,column] of Object.entries({date:'1',amount:'2',description:'3'}))await page.selectOption('#model-preview-map-'+field,column);
  await page.locator('#model-name').fill('Synthetic month names');
  const answer=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/models/test');
  await page.locator('#model-test').click();
  const tested=await(await answer).json();
  assert.deepEqual(tested.application.candidates.map(row=>[row.source_row,row.date,row.kind,row.amount_minor]),
   [[2,'2026-12-12','expense',1234],[3,'2026-12-13','income',2001],[4,'2026-12-14','expense',100]]);
  assert.equal(tested.application.date_format,null);assert.deepEqual(tested.application.row_issues,[]);
  await expect(page.locator('#model-sample-body tr')).toHaveCount(3);
  await expect(page.locator('#model-editor-error')).toBeHidden();
  await shot(page,'model-month-names-'+language);
  assert.deepEqual(await native(page,observed.authority),initial,'The model test writes nothing');
  await page.locator('#apply-model-editor').click();await expect(page.locator('#model-editor-dialog')).not.toBeVisible();
  const saved=await native(page,observed.authority);
  assert.deepEqual(saved.settings.import_models.map(model=>[model.name,model.date_format]),[['Synthetic month names','auto']]);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
 }
});

test('Separate negative expenses import in both languages and cannot be saved as a template',{timeout:180000},async()=>{
 // Income positive and expenses negative in their own columns: offered only for the current import, because the
 // engine refuses to save or exchange such a template. The interface explains this before saving can be tried.
 const csv=Buffer.from('Date;Income;Expense;Description;Currency\n2026-11-28;100.00;;Separate income;USD\n2026-11-27;0;-12.34;Separate expense;USD\n2026-11-26;;12.34;Separate wrong sign;USD\n');
 for(const language of ['it-IT','en-GB']){
 const catalogue=JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'));
 const instance=await fixture(),context=await browser.newContext({locale:language}),page=await context.newPage(),observed=watch(page);
 try{
  await visit(page,instance.url);await expect(page.locator('html')).toHaveAttribute('lang',language);
  const initial=await native(page,observed.authority);
  await upload(page,csv,'separate.csv');
  const options=await page.locator('#custom-amount-mode option').evaluateAll(nodes=>nodes.map(node=>[node.value,node.textContent]));
  assert.deepEqual(options,[['signed',catalogue['models.values.signed_hint']],['split',catalogue['models.values.split_hint']],
   ['split_negative_expense',catalogue['models.values.split_negative_expense_hint']]]);
  assert.notEqual(catalogue['models.values.split_hint'],catalogue['models.values.split_negative_expense_hint']);
  const note=page.locator('#custom-current-import-only');
  await expect(note).toBeHidden();await expect(page.locator('#save-custom-template')).toBeEnabled();
  await page.selectOption('#custom-amount-mode','split_negative_expense');
  await expect(note).toBeVisible();await expect(note).toHaveText(catalogue['imports.mapping.current_import_only']);
  await expect(note).toHaveAttribute('role','status');
  await expect(page.locator('#custom-amount-mode')).toHaveAttribute('aria-describedby','custom-current-import-only');
  await expect(page.locator('#save-custom-template')).toBeDisabled();await expect(page.locator('#custom-template-name')).toBeDisabled();
  await expect(page.locator('#custom-field-income')).toBeVisible();await expect(page.locator('#custom-field-expense')).toBeVisible();
  await expect(page.locator('#custom-field-amount')).toBeHidden();
  const widths=await page.locator('#custom-amount-mode').evaluate(e=>{const s=getComputedStyle(e),ctx=document.createElement('canvas').getContext('2d');ctx.font=s.font;return {available:e.clientWidth-parseFloat(s.paddingLeft)-parseFloat(s.paddingRight),labels:[...e.options].map(o=>ctx.measureText(o.textContent).width)};});
  for(const width of widths.labels)assert.ok(width<=widths.available,'Every amount label fits its native field: '+JSON.stringify(widths));
  await page.selectOption('#custom-date-format','ymd');await page.selectOption('#custom-decimal','dot');
  for(const [field,column] of Object.entries({date:'1',income:'2',expense:'3',description:'4',currency:'5'}))await page.selectOption('#custom-map-'+field,column);
  await page.locator('#save-custom-template').scrollIntoViewIfNeeded();await shot(page,'separate-negative-mapping-'+language);
  const answer=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/import/preview');
  await page.locator('#custom-preview').click();
  const previewed=await(await answer).json();
  assert.deepEqual(previewed.application.candidates.map(row=>[row.source_row,row.kind,row.amount_minor]),[[2,'income',10000],[3,'expense',1234]]);
  assert.deepEqual(previewed.application.row_issues,[{source_row:4,field:'expense',problem:'amount.expense_not_negative'}]);
  await expect(page.locator('#preview-body tr')).toHaveCount(2);
  assert.deepEqual(await native(page,observed.authority),initial,'The preview writes nothing');
  await confirm(page);
  const after=await native(page,observed.authority);
  assert.equal(after.revision,initial.revision+1);
  assert.deepEqual(after.movements.filter(row=>row.description.startsWith('Separate ')).map(row=>[row.description,row.amount_minor]).sort(),
   [['Separate expense',-1234],['Separate income',10000]]);
  assert.deepEqual(after.settings.import_models,initial.settings.import_models,'No template was saved');
  // Choosing a mode that can be saved restores the ordinary save controls.
  await page.locator('#import-another').click();await upload(page,csv,'separate.csv');
  await page.selectOption('#custom-amount-mode','split_negative_expense');await expect(page.locator('#save-custom-template')).toBeDisabled();
  await page.selectOption('#custom-amount-mode','split');
  await expect(note).toBeHidden();await expect(page.locator('#custom-amount-mode')).not.toHaveAttribute('aria-describedby',/./);
  await expect(page.locator('#save-custom-template')).toBeEnabled();await expect(page.locator('#custom-template-name')).toBeEnabled();
  // The template editor saves templates, so it offers only the two modes that can be saved.
  await page.locator('[data-view=settings]').click();await page.locator('#new-model').click();
  assert.deepEqual(await page.locator('#model-preview-amount-mode option').evaluateAll(nodes=>nodes.map(node=>node.value)),['signed','split']);
  await page.locator('#model-editor-dialog').press('Escape');
  assert.equal(observed.calls.filter(call=>['/api/models/validate','/api/settings/save','/api/models/export'].includes(call.path)).length,0);
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
 }
});

// Physical columns: A and C are empty, and the headers reach Z, AA and AB.
function positionedRows(label){
 const fillers=Array.from({length:22},(_,index)=>'Filler '+String.fromCharCode(68+index));
 const row=(description,amount)=>[null,'2026-11-28',null,...fillers.map(()=>'x'),description,amount,'USD'];
 return [[null,'Date',null,...fillers,'Description','Amount','Currency'],row('Synthetic positioned expense '+label,-12.34),row('Synthetic positioned income '+label,20.01)];
}
const positionedCsv=label=>Buffer.from(positionedRows(label).map(row=>row.map(value=>value===null?'':String(value)).join(';')).join('\n')+'\n');
test('Column letters follow physical CSV and XLSX positions across Z and AA without changing saved models',{timeout:180000},async()=>{
 const instance=await fixture(),context=await italianContext(),page=await context.newPage(),observed=watch(page);
 const xlsx=join(evidence,randomUUID()+'.xlsx');pythonOracle('make-xlsx-positions',xlsx,{rows:positionedRows('xlsx')});
 // Values stay the 1-based physical positions; only the displayed text carries the letter.
 const shown={'1':' [A]','2':'Date [B]','3':' [C]','4':'Filler D [D]','25':'Filler Y [Y]','26':'Description [Z]','27':'Amount [AA]','28':'Currency [AB]'};
 const choices={date:'2',amount:'27',description:'26',currency:'28'};
 try{
  await visit(page,instance.url);
  for(const [name,bytes,label] of [['positions.csv',positionedCsv('csv'),'csv'],['positions.xlsx',readFileSync(xlsx),'xlsx']]){
   await upload(page,bytes,name);
   const options=await page.locator('#custom-map-currency option').evaluateAll(nodes=>Object.fromEntries(nodes.map(node=>[node.value,[node.textContent,node.disabled]])));
   for(const [value,text] of Object.entries(shown))assert.deepEqual(options[value],[text,text.startsWith(' ')],name+' column '+value);
   await page.selectOption('#custom-date-format','ymd');await page.selectOption('#custom-decimal','dot');
   for(const [field,value] of Object.entries(choices))await page.selectOption('#custom-map-'+field,value);
   await expect(page.locator('#custom-map-amount option:checked')).toHaveText('Amount [AA]');
   await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(2);
   const before=await native(page,observed.authority);await confirm(page);
   const after=await native(page,observed.authority),added=after.movements.filter(row=>!before.movements.some(old=>old.id===row.id));
   assert.deepEqual(added.map(row=>[row.date,row.amount_minor,row.description]).sort(),
    [['2026-11-28',-1234,'Synthetic positioned expense '+label],['2026-11-28',2001,'Synthetic positioned income '+label]].sort());
  }
  // A 1.0.0 model keeps exact header names only; letters never reach it.
  const model={name:'Synthetic positions',columns:{date:'Date',amount:'Amount'},description_headers:['Description'],currency_headers:['Currency'],sheet_names:[],header_row:1,amount_mode:'signed',delimiter:';',decimal:'dot',date_format:'ymd'};
  const current=await native(page,observed.authority);
  const saved=await nativeApi(page,observed.authority,'/api/settings/save',{expected_revision:current.revision,import_models:[model]});assert.equal(saved.status,200,JSON.stringify(saved.body));
  await page.reload();await expect(page.locator('#definitive-profile')).toHaveCount(1);
  const stored=(await native(page,observed.authority)).settings.import_models,id=stored[0].id;
  // Without a file the editor knows the header names but no physical position, so it shows no letter.
  await page.locator('[data-view=settings]').click();await page.locator('[data-edit-model="'+id+'"]').click();
  await expect(page.locator('#model-preview-map-date option:checked')).toHaveText('Date');
  await page.locator('#model-editor-dialog').press('Escape');await expect(page.locator('#model-editor-dialog')).toBeHidden();
  await page.locator('[data-view=import]').click();await page.locator('#import-model-trigger').click();await page.locator('[data-model-choice="'+id+'"]').click();
  await upload(page,positionedCsv('model'),'positions-model.csv');
  for(const [field,value] of Object.entries(choices))await expect(page.locator('#custom-map-'+field)).toHaveValue(value);
  await expect(page.locator('#custom-map-description option:checked')).toHaveText('Description [Z]');
  await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(2);await page.locator('#cancel-preview').click();
  assert.deepEqual((await native(page,observed.authority)).settings.import_models,stored,'Stored models keep their headers and format');
  assert.deepEqual(observed.errors,[]);
 }finally{await context.close();await instance.stop();}
});

test('Without products no new import file is read; history stays available and a created product re-enables import',{timeout:180000},async()=>{
 for(const [language,theme,width] of [['it-IT','light',1280],['en-GB','dark',390]]){
  const text=catalogue(language),hint=text['imports.no_products_hint'];
  const v=await runtimeVisit(browser,{scenario:'empty',language,scheme:theme,width,height:844}),{page,observed,runtime}=v;
  const oracle=()=>runtime.control('ORACLE','oracle'),fileCalls=()=>observed.calls.filter(call=>call.path==='/api/files'||call.path.startsWith('/api/import/')).length;
  const csv={name:'synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description\n2026-11-28;1.00;Synthetic\n')};
  try{
   await page.locator('.definitive-access [name=name]').fill('Synthetic Empty');await page.locator('.definitive-access button.primary').click();
   await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
   await page.locator('[data-view=import]').click();
   const empty=page.locator('#import-no-products'),create=empty.getByRole('button',{name:text['dashboard.intro.create_product'],exact:true});
   await expect(empty).toBeVisible();await expect(empty.locator('p')).toHaveText(hint);await expect(create).toHaveAccessibleDescription(hint);
   for(const selector of ['#dropzone','.import-options','#import-model-picker'])await expect(page.locator('#upload-panel '+selector)).toBeHidden();
   await expect(page.locator('#import-file')).toBeDisabled();
   await overflow(page);await page.screenshot({path:join(evidence,'no-products-'+language+'.png')});
   // A drop and a stale, re-enabled input are both refused before any file is sent or read.
   const transfer=await page.evaluateHandle(()=>{const data=new DataTransfer();data.items.add(new File(['Date;Amount\n'],'dropped.csv',{type:'text/csv'}));return data;});
   await page.locator('#dropzone').dispatchEvent('drop',{dataTransfer:transfer});
   await page.evaluate(()=>{document.getElementById('import-file').disabled=false;});
   await page.locator('#import-file').setInputFiles(csv);
   await expect(page.getByText(hint,{exact:true}).and(page.locator('[role=alert],[role=status],.toast'))).toHaveCount(1);
   await expect(page.locator('#import-file')).toBeDisabled();
   assert.equal(fileCalls(),0,'No file request without a product');
   // Import history keeps its own entry point.
   await page.locator('#open-import-batches').click();await expect(page.locator('dialog[open]')).toBeVisible();
   await page.keyboard.press('Escape');await expect(page.locator('dialog[open]')).toHaveCount(0);await expect(page.locator('#open-import-batches')).toBeFocused();
   // The existing product route, by keyboard; nothing is created automatically.
   await create.focus();await page.keyboard.press('Enter');
   await expect(page.locator('#view-settings')).toBeVisible();
   assert.equal(await page.locator('#settings-products-panel').evaluate(panel=>panel.contains(document.activeElement)),true);
   assert.equal((await oracle()).products.length,0);
   await page.locator('[data-add-badge=accounts]').click();await page.locator('#badge-name').fill('Synthetic Product');await page.locator('#save-badge').click();
   await expect(page.locator('#badge-dialog')).not.toBeVisible();
   await page.locator('[data-view=import]').click();
   await expect(empty).toBeHidden();await expect(page.locator('#dropzone')).toBeVisible();await expect(page.locator('#import-file')).toBeEnabled();
   await page.locator('#import-file').setInputFiles(csv);await expect(page.locator('#custom-mapping-panel')).toBeVisible();
   // Removing the last product abandons the import that can no longer finish, without writes.
   const before=await oracle();
   await page.evaluate(async()=>{const {native,refresh}=await import('/state.js'),{rpc}=await import('/api.js');await rpc('/api/settings/save',{expected_revision:native.revision,product_layout:{groups:[],ungrouped_products:[],ungrouped_position:0}});await refresh();});
   await expect(empty).toBeVisible();await expect(page.locator('#custom-mapping-panel')).toBeHidden();await expect(page.locator('#import-file')).toBeDisabled();
   const after=await oracle();
   assert.equal(after.products.length,0);assert.deepEqual([after.transactions,after.batches,after.categories],[before.transactions,before.batches,before.categories]);
   assert.deepEqual([after.transactions.length,after.batches.length],[0,0]);
   await assertClean(page,observed);
  }finally{await v.close();}
 }
});

test('A late upload reply after the last product is removed starts no column reading',{timeout:120000},async()=>{
 const v=await runtimeVisit(browser,{scenario:'empty',language:'it-IT',scheme:'light',width:1280,height:844}),{page,observed,runtime}=v;
 const oracle=()=>runtime.control('ORACLE','oracle');
 try{
  await page.locator('.definitive-access [name=name]').fill('Synthetic Late');await page.locator('.definitive-access button.primary').click();
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  await page.locator('[data-view=settings]').click();await page.locator('[data-add-badge=accounts]').click();
  await page.locator('#badge-name').fill('Synthetic Product');await page.locator('#save-badge').click();await expect(page.locator('#badge-dialog')).not.toBeVisible();
  await page.locator('[data-view=import]').click();await expect(page.locator('#import-file')).toBeEnabled();
  // Requests are recorded inside the page, synchronously, so a missing request is a fact rather than a race.
  await page.evaluate(()=>{const original=window.fetch;window.__paths=[];window.fetch=(input,init)=>{window.__paths.push(new URL(String(input instanceof Request?input.url:input),location.href).pathname);return original(input,init);};});
  let received,release,delivered;const held=new Promise(ok=>received=ok),releasing=new Promise(ok=>release=ok),done=new Promise(ok=>delivered=ok);
  await page.route('**/api/files',async route=>{const response=await route.fetch();received();await releasing;await route.fulfill({response});delivered();});
  await page.locator('#import-file').setInputFiles({name:'late.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description\n2026-11-28;1.00;Synthetic late\n')});
  await held;
  await page.evaluate(async()=>{const {native,refresh}=await import('/state.js'),{rpc}=await import('/api.js');await rpc('/api/settings/save',{expected_revision:native.revision,product_layout:{groups:[],ungrouped_products:[],ungrouped_position:0}});await refresh();});
  await expect(page.locator('#import-no-products')).toBeVisible();
  const before=await oracle();
  release();await done;await page.unroute('**/api/files');
  // uploadFile clears the chooser in its finally block once the reply has been handled; everything after it in the
  // same chain is synchronous up to the next request, so the recorded paths are complete at this point.
  await expect(page.locator('#import-file')).toHaveValue('');
  assert.deepEqual(await page.evaluate(()=>window.__paths.filter(path=>path.startsWith('/api/import/'))),[],'No column reading after the late reply');
  await expect(page.locator('#custom-mapping-panel')).toBeHidden();await expect(page.locator('#import-no-products')).toBeVisible();
  await expect(page.locator('#import-file')).toBeDisabled();await expect(page.locator('#upload-status')).toHaveText('');
  const after=await oracle();assert.deepEqual([after.transactions,after.batches,after.categories,after.products],[before.transactions,before.batches,before.categories,before.products]);
  await assertClean(page,observed);
 }finally{await v.close();}
});
