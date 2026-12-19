/* Automatic backup presentation only. Rare replies are injected explicitly; native writes stay isolated. */
'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {test,before,after}=require('node:test');const {chromium,expect}=require('playwright/test');
const {visit,api,assertClean,artifactDirectory}=require('./gui_preview/runtime.cjs');
let browser;before(async()=>{browser=await chromium.launch();});after(async()=>{await browser?.close();});
const catalog=language=>JSON.parse(fs.readFileSync('web/locales/'+language+'.json','utf8'));
const result=(status,error_code=null,warnings=[],session_available=true)=>({backup:{status,error_code,warnings},session_available,session_error_code:null,session_warnings:[]});

test('Automatic backup messages respect confirmed status, preserve other warnings and never expose unknown codes',{timeout:120000},async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language}),{page,runtime,observed}=v,c=catalog(language);
  try{
   const before=await runtime.control('ORACLE','oracle');
   const cases=[
    [result('completed'),['backups.automatic.status.completed'],'success'],
    [result('not_due'),['backups.automatic.status.not_due'],'info'],
    [result('disabled'),['backups.automatic.status.disabled'],'info'],
    [result('failed','backup.collision'),['errors.backup.collision'],'error'],
    [result('failed','backup.destination_too_long'),['errors.backup.destination_too_long'],'error'],
    [result('failed','backup.destination'),['backups.automatic.status.failed'],'error'],
    [result('completed',null,['backup.retention_incomplete']),['errors.backup.retention_incomplete'],'warning'],
    [result('completed',null,['backup.retention_unconfirmed']),['errors.backup.retention_unconfirmed'],'warning'],
    [result('completed',null,['backup.retention_unconfirmed','backup.retention_incomplete','backup.cleanup','unknown.sensitive','unknown.sensitive']),['errors.backup.retention_unconfirmed','backups.automatic.status.warnings'],'warning'],
    [result('failed_unrecorded','backup.collision',['backup.retention_incomplete']),['backups.automatic.status.unconfirmed','backups.automatic.status.warnings'],'error'],
    [result('published_unrecorded','backup.collision',['backup.retention_unconfirmed'],false),['backups.automatic.status.unrecorded','backups.automatic.status.warnings','errors.session.unavailable'],'warning'],
    [result('unconfirmed',null,[],false),['backups.automatic.status.unconfirmed','errors.session.unavailable'],'warning'],
    [result('unknown.status','unknown.sensitive',['unknown.sensitive']),['backups.automatic.status.unconfirmed','backups.automatic.status.warnings'],'warning'],
   ];
   const actual=await page.evaluate(async values=>{const {backupMessage,backupNoticeType}=await import('/backups.js');return values.map(value=>({message:backupMessage(value),type:backupNoticeType(value)}));},cases.map(row=>row[0]));
   for(let i=0;i<cases.length;i++){
    const message=actual[i].message;
    assert.deepEqual({message:message.text,type:actual[i].type},{message:cases[i][1].map(key=>c[key]).join(' '),type:cases[i][2]},language+'/'+i);
    assert.equal(message.language,language);assert.equal(message.parts.map(part=>part.text).join(''),message.text);
    assert.ok(message.parts.every(part=>part.language===language||part.language===null));
   }
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);assert.equal(observed.calls.filter(call=>call.path==='/api/backups/auto/run').length,0);await assertClean(page,observed);
  }finally{await v.close();}
 }
});

for(const language of ['it-IT','en-GB'])test('Automatic backup important outcomes persist in the existing unlocked or access region '+language,{timeout:120000},async()=>{
 const c=catalog(language),out=artifactDirectory('backup-notices-'+language.toLowerCase());
 for(const [name,value,key,type]of [
  ['collision',result('failed','backup.collision'),'errors.backup.collision','error'],
  ['unconfirmed',result('unconfirmed',null,[],false),'backups.automatic.status.unconfirmed','warning'],
  ['incomplete',result('completed',null,['backup.retention_incomplete']),'errors.backup.retention_incomplete','warning'],
  ['unconfirmed-retention',result('completed',null,['backup.retention_unconfirmed']),'errors.backup.retention_unconfirmed','warning'],
  ['mixed',result('completed',null,['backup.retention_incomplete','backup.cleanup']),'errors.backup.retention_incomplete','warning'],
  ['lost-session',result('published_unrecorded',null,['backup.retention_unconfirmed'],false),'backups.automatic.status.unrecorded','warning'],
 ]){
  const v=await visit(browser,{scenario:'plain',language,width:language==='it-IT'?1280:390,height:900,theme:language==='it-IT'?'light':'dark'}),{page,runtime,observed}=v;
  try{
   assert.equal((await api(page,observed.credentials,'/api/backups/settings',{auto_enabled:true,frequency:'daily',copies:3,folder:null})).status,200);
   const before=await runtime.control('ORACLE','oracle');
   await page.locator('[data-view=settings]').click();
   await page.locator('#definitive-profile').getByRole('button',{name:c['profiles.switch'],exact:true}).click();
   await expect(page.locator('.definitive-access')).toBeVisible();
   let sent=0;
   await page.route('**/api/backups/auto/run',route=>{sent++;return route.fulfill({status:200,contentType:'application/json',json:value});});
   await page.locator('.definitive-access button.primary').click();
   const notice=page.locator(value.session_available?'#global-error':'#profile-open-error');
   await expect(notice).toBeVisible();
   await expect(notice).toContainText(c[key]);
   await expect(notice).toHaveClass(new RegExp('notice.*'+(type==='error'?'danger':'warning')));
   await expect(notice).toHaveAttribute('role',type==='error'?'alert':'status');
   await expect(page.locator('#toast')).toHaveText('');
   assert.equal(sent,1);
   if(!value.session_available){await expect(page.locator('body')).toHaveClass(/definitive-locked/);await expect(notice).not.toContainText(c['errors.backup.retention_unconfirmed']);await expect(notice).toContainText(c['errors.session.unavailable']);await expect(notice).not.toContainText(c['errors.engine.completed_no_session']);}
   else{
    await page.evaluate(async()=>{(await import('/backups.js')).automaticDialog();});
    await expect(page.locator('dialog[open]')).toBeVisible();
    await expect(page.locator('dialog[open]')).not.toContainText(c['errors.backup.retention_incomplete']);
    await expect(page.locator('dialog[open]')).not.toContainText(c['errors.backup.retention_unconfirmed']);
    await page.keyboard.press('Escape');
    await expect(notice).toBeVisible();
   }
   await notice.scrollIntoViewIfNeeded();
   await page.screenshot({path:path.join(out,name+'.png')});
   assert.equal(sent,1);
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
   await assertClean(page,observed);
  }finally{await v.close();}
 }
});

test('Automatic backup settings show the actually recorded last failure without inventing persistent retention',{timeout:120000},async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language}),{page,runtime,observed}=v,c=catalog(language);
  try{
   const folder=path.join(runtime.directory,'synthetic-missing-destination');
   assert.equal((await api(page,observed.credentials,'/api/backups/settings',{auto_enabled:true,frequency:'daily',copies:3,folder})).status,200);
   const before=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
   const response=await api(page,observed.credentials,'/api/backups/auto/run',{});assert.equal(response.status,200);assert.equal(response.body.backup.status,'failed');
   await page.evaluate(async()=>(await import('/state.js')).refresh());
   const after=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
   assert.equal(after.backup_settings.last_error_code,response.body.backup.error_code);
   for(const key of ['revision','movements','plans','balances','settings'])assert.deepEqual(after[key],before[key],key);
   await page.evaluate(async()=>(await import('/backups.js')).automaticDialog());
   await expect(page.locator('dialog[open]')).toContainText(c['backups.automatic.status.failed']);
   await expect(page.locator('dialog[open]')).not.toContainText(c['errors.backup.retention_incomplete']);
   await expect(page.locator('dialog[open]')).not.toContainText(c['errors.backup.retention_unconfirmed']);
   await page.keyboard.press('Escape');
   // Rare persisted collision and too-long destination are explicit snapshot injections, not further backups.
   for(const code of ['backup.collision','backup.destination_too_long']){
    await page.route('**/api/state?*',async route=>{const response=await route.fetch(),body=await response.json();body.state.backup_settings.last_error_code=code;await route.fulfill({response,json:body});});
    await page.evaluate(async()=>{await(await import('/state.js')).refresh();(await import('/backups.js')).automaticDialog();});
    await expect(page.locator('dialog[open]')).toContainText(c['errors.'+code]);
    await page.keyboard.press('Escape');
    await page.unrouteAll({behavior:'wait'});
   }assert.equal(observed.calls.filter(call=>call.path==='/api/backups/auto/run').length,1);await assertClean(page,observed);
  }finally{await v.close();}
 }
});

// The settings dialog refuses, through the real API and session, an enabled
// destination whose automatic backup file path cannot exist on this system.
const crypto=require('node:crypto'),{spawnSync}=require('node:child_process');
const enginePython=path.resolve(__dirname,'..','.venv','Scripts','python.exe');
// Independent oracle of the engine's own runtime (Node itself would add the \\?\ prefix on Windows):
// can Python create one file whose full path is 260 UTF-16 units? "classic" means it cannot.
function pythonPathLimit(directory){
 const probe=path.join(directory,'p'.repeat(260-directory.length-1));assert.equal(probe.length,260);
 const run=spawnSync(enginePython,['-B','-E','-s','-c',"import os,sys\ntry:\n open(sys.argv[1],'xb').close()\nexcept FileNotFoundError:\n print('classic')\nelse:\n os.remove(sys.argv[1]);print('long')",probe],{encoding:'utf8'});
 assert.equal(run.status,0,run.stderr);assert.equal(run.stderr,'');assert.match(run.stdout.trim(),/^(classic|long)$/);return run.stdout.trim();
}
// A folder path of exactly `length` ASCII characters below `base`; nothing is created.
function folderOfLength(base,length){
 let folder=base;while(length-folder.length>102)folder=path.join(folder,'d'.repeat(100));
 folder=path.join(folder,'e'.repeat(length-folder.length-1));assert.equal(folder.length,length);return folder;
}
// Every file below the private data folder, with size and SHA-256: proves no backup, profile or partial file changed.
function inventory(directory){
 const files={};for(const entry of fs.readdirSync(directory,{recursive:true,withFileTypes:true})){
  if(!entry.isFile())continue;const file=path.join(entry.parentPath,entry.name),relative=path.relative(directory,file);
  // The instance lock is held open with a byte-range lock: only its presence and size are compared.
  files[relative]=entry.name==='instance.lock'?String(fs.statSync(file).size):crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
 }return files;
}

for(const language of ['it-IT','en-GB'])test('Automatic backup settings refuse a destination too long for this system and accept a corrected one '+language,{timeout:120000},async()=>{
 const c=catalog(language),out=artifactDirectory('backup-too-long-'+language.toLowerCase());
 const short=fs.mkdtempSync(path.join(os.tmpdir(),'pecunia-'));
 let v;const errors=[];
 try{
  v=await visit(browser,{scenario:'plain',language});const {page,runtime,observed}=v;
  const state=async()=>(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  // Valid previous settings and one previous automatic backup in the default folder.
  assert.equal((await api(page,observed.credentials,'/api/backups/settings',{auto_enabled:true,frequency:'daily',copies:3,folder:null})).status,200);
  const run=await api(page,observed.credentials,'/api/backups/auto/run',{});assert.equal(run.status,200);assert.equal(run.body.backup.status,'completed');
  await page.evaluate(async()=>(await import('/state.js')).refresh());
  const previous=(await state()).backup_settings,files=inventory(runtime.directory),oracle=await runtime.control('ORACLE','oracle');
  assert.equal(Object.keys(files).filter(name=>name.endsWith('.pecunia')).length,1);
  // "backup_alba_<date>_<time>.pecunia" is 35 characters: folder + separator + name.
  // The boundary paths start in a new, short system temporary folder, so the scenario does not depend on how deep
  // the evidence folder is. The path limit is a property of the system, so probing it there is equivalent.
  const limit=pythonPathLimit(short),base=path.join(short,'synthetic-destination');
  assert.ok(base.length<200,'Synthetic base leaves room for the boundary: '+base.length);
  const tooLong=folderOfLength(base,260-1-35),boundary=folderOfLength(base,259-1-35);
  fs.writeFileSync(path.join(out,'preconditions.json'),JSON.stringify({language,limit,method:'Python 3.14 open(xb) at 260 UTF-16 units in a new short temporary folder',
   evidenceFolderLength:out.length,shortFolderLength:short.length,finalNameLength:35,tooLongFolderLength:tooLong.length,tooLongFilePathLength:tooLong.length+36,
   boundaryFolderLength:boundary.length,boundaryFilePathLength:boundary.length+36},null,1)+'\n',{flag:'wx'});

  await page.locator('[data-view=settings]').click();
  const opener=page.locator('#definitive-profile').getByRole('button',{name:c['backups.automatic.title'],exact:true});
  await opener.click();const dialog=page.locator('dialog[open]');await expect(dialog).toBeVisible();
  await expect(dialog.locator('[name=automatic]')).toBeChecked();
  await dialog.locator('[name=frequency]').selectOption('weekly');await dialog.locator('[name=copies]').fill('5');
  const folder=dialog.getByRole('textbox',{name:c['backups.automatic.folder'],exact:true});await folder.fill(tooLong);
  const writes=()=>observed.calls.filter(call=>call.path==='/api/backups/settings'&&call.method==='POST').length,sent=writes();
  if(limit==='classic')observed.expectHttpFailure('/api/backups/settings',400);
  await folder.press('Enter');  // keyboard submission of the native form

  if(limit==='classic'){
   // Contextual, persistent alert in the dialog; no timed toast; the dialog stays open with the typed values.
   const alert=dialog.getByRole('alert');await expect(alert).toHaveText(c['errors.backup.destination_too_long']);await expect(alert).toBeVisible();
   await expect(page.locator('#toast')).toHaveText('');assert.equal(writes(),sent+1);
   await expect(folder).toHaveValue(tooLong);await expect(dialog.locator('[name=copies]')).toHaveValue('5');
   assert.equal(await dialog.evaluate(d=>d.contains(document.activeElement)),true,'Focus stays in the dialog');
   await page.keyboard.press('Tab');await page.keyboard.press('Shift+Tab');await expect(folder).toBeFocused();
   await expect(alert).toHaveText(c['errors.backup.destination_too_long']);
   await page.screenshot({path:path.join(out,'refused.png'),fullPage:true});
   // Authoritative reread: nothing of the refused settings was saved; no data, backup or partial file changed.
   assert.deepEqual((await state()).backup_settings,previous);assert.deepEqual(inventory(runtime.directory),files);
   assert.deepEqual(await runtime.control('ORACLE','oracle'),oracle);assert.equal(fs.existsSync(base),false);
  }else{
   // Declared branch for systems without the classic limit: the same destination is valid and saved.
   await expect(dialog).toHaveCount(0);assert.equal((await state()).backup_settings.folder,tooLong);
   await opener.click();await expect(dialog).toBeVisible();
  }

  // Correction to the longest accepted destination: saved, dialog closed, normal interaction resumes.
  await folder.fill(boundary);await folder.press('Enter');await expect(dialog).toHaveCount(0);
  const saved=(await state()).backup_settings;
  assert.deepEqual([saved.auto_enabled,saved.frequency,saved.copies,saved.folder],[true,'weekly',5,boundary]);
  // Contract: a textually different destination resets the recorded outcomes; the earlier archive stays on disk unchanged.
  assert.deepEqual([saved.last_success_at,saved.last_error_code],[null,null]);assert.deepEqual(await runtime.control('ORACLE','oracle'),oracle);
  const archives=list=>Object.entries(list).filter(([name])=>name.endsWith('.pecunia'));assert.deepEqual(archives(inventory(runtime.directory)),archives(files));
  assert.equal(fs.existsSync(base),false,'Saving settings never creates the destination');
  await opener.click();await expect(dialog).toBeVisible();
  await expect(folder).toHaveValue(boundary);await expect(dialog.getByRole('alert')).toBeHidden();
  // Escape closes the dialog; once its closing transition ends, focus returns to the opener.
  await page.keyboard.press('Escape');await expect(dialog).toHaveCount(0);await expect(opener).toBeFocused();
  await assertClean(page,observed);
 }catch(error){errors.push(error);}
 finally{
  try{await v?.close();}catch(error){errors.push(error);}
  // Not recursive: the folder must be empty again, since the destination is never created and the probe file is removed.
  try{fs.rmdirSync(short);}catch(error){errors.push(error);}
 }
 if(errors.length)throw new AggregateError(errors,'Backup boundary test failed',{cause:errors[0]});
});
