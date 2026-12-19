'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {artifactDirectory,insideScratch,assertLanguageObservations,compareApprovedBaseline,PIXEL_FILES,sha}=require('./gui_test_support.cjs');
const vm=require('node:vm'),{EventEmitter}=require('node:events');
// Exercise the real helper source with boundary stand-ins; no browser, profile or child engine is started.
function helper(name,overrides={}){
 const filename=path.resolve('tests',name),module={exports:{}};
 const local=require('node:module').createRequire(filename);
 const load=id=>Object.hasOwn(overrides,id)?overrides[id]:local(id);
 load.main=require.main;
 vm.runInThisContext(require('node:module').wrap(fs.readFileSync(filename,'utf8')),{filename})(module.exports,load,module,filename,path.dirname(filename));
 return module.exports;
}
function checkRunner(source){
 const block=source.match(/\$Suites = @\(([\s\S]*?)\n\s*\)/);assert.ok(block,'Explicit GUI runner exists');
 const files=[...block[1].matchAll(/'([^']+\.cjs)'/g)].map(match=>match[1]);
 assert.equal(new Set(files).size,files.length,'No duplicate suite');
 for(const file of files)assert.ok(fs.existsSync(file),'Suite exists: '+file);
 const expected=fs.readdirSync('tests').filter(name=>/^test_gui_.*\.cjs$/.test(name)).map(name=>'tests/'+name).sort();
 assert.deepEqual(files.filter(name=>/\/test_gui_/.test(name)).sort(),expected,'Every public GUI suite is registered');
 return files;
}
test('Explicit GUI selection rejects omissions, duplicates and nonexistent suites',()=>{
 const source=fs.readFileSync('scripts/dev.ps1','utf8');checkRunner(source);
 assert.throws(()=>checkRunner(source.replace("'tests/test_gui_field_validation.cjs',",'')),/registered/);
 assert.throws(()=>checkRunner(source.replace("'tests/test_gui_field_validation.cjs'","'tests/test_gui_field_validation.cjs', 'tests/test_gui_field_validation.cjs'")),/duplicate/);
 assert.throws(()=>checkRunner(source.replace('test_gui_field_validation.cjs','test_gui_missing_synthetic.cjs')),/Suite exists/);
});
test('Visual provenance covers About and registry bytes and rejects a missing web source',()=>{
 const filename=path.resolve('tests/gui_test_support.cjs');
 const fingerprint=(changed,missing)=>helper('gui_test_support.cjs',{'node:fs':{
  ...fs,readFileSync(file,...options){const bytes=fs.readFileSync(file,...options);return path.resolve(file)===path.resolve(changed||filename)&&changed?Buffer.concat([Buffer.from(bytes),Buffer.from('synthetic delta')]):bytes;},
  readdirSync(folder,options){const entries=fs.readdirSync(folder,options);return missing&&path.resolve(folder)===path.resolve('web')&&options?.recursive?[...entries,{isFile:()=>true,parentPath:path.resolve('web'),name:'synthetic-unlisted.js'}]:entries;}
 }}).sourceFingerprint();
 const original=fingerprint();
 for(const file of ['web/about.js','web/locales/languages.json','tests/test_gui_infrastructure.cjs','tests/gui_preview/scenarios.py'])assert.notEqual(fingerprint(file),original,file);
 assert.throws(()=>fingerprint(null,true),/inventory/);
});
test('Visit releases acquired resources after setup and close failures without losing the primary cause',async()=>{
 for(const failure of ['none','context','page','context-close','page-and-close']){
  const calls=[],primary=Error(failure),child=new EventEmitter();child.stdout=new EventEmitter();child.stderr=new EventEmitter();child.exitCode=null;
  child.stdin={end(){calls.push('STOP');child.exitCode=0;child.emit('exit',0);}};
  const runtime=helper('gui_preview/runtime.cjs',{'node:child_process':{spawn(){queueMicrotask(()=>child.stdout.emit('data',JSON.stringify({url:'http://127.0.0.1:1234/'})+'\n'));return child;}},
   'playwright/test':{expect:()=>({not:{toHaveClass:async()=>{}},toHaveText:async()=>{}})}});
  const page={on(){},addInitScript(){},clock:{setFixedTime:async()=>{}},goto:async()=>{},locator:()=>({})};
  const cleanup=Error('context release');
  const context={async newPage(){calls.push('page');if(['page','page-and-close'].includes(failure))throw primary;return page;},async close(){calls.push('context-close');if(failure==='context-close')throw primary;if(failure==='page-and-close')throw cleanup;}};
  const browser={async newContext(){calls.push('context');if(failure==='context')throw primary;return context;}};
  if(failure==='page-and-close')await assert.rejects(runtime.visit(browser,{directory:'synthetic'}),error=>error.cause===primary&&error.errors[0]===primary&&error.errors[1].errors.includes(cleanup));
  else if(['context','page'].includes(failure))await assert.rejects(runtime.visit(browser,{directory:'synthetic'}),error=>error===primary);
  else{const visit=await runtime.visit(browser,{directory:'synthetic'});if(failure==='context-close')await assert.rejects(visit.close(),error=>error.errors.includes(primary));else{await visit.close();await visit.close();assert.equal(calls.filter(x=>x==='STOP').length,1);}}
  assert.ok(calls.includes('STOP'),failure);if(failure!=='context')assert.ok(calls.indexOf('context-close')<calls.indexOf('STOP'));
 }
});
test('Suite cleanup continues after view and browser failures and preserves partial results',async()=>{
 for(const failure of ['none','view','browser','page-close','page-release']){
  const events=[],hooks={},written={},problem=Error(failure);let sequence=0;
  const views=[];
  const contract=helper('gui_preview/contract.cjs',{
   'node:test':{before:callback=>hooks.before=callback,after:callback=>hooks.after=callback},
   'node:fs':{writeFileSync(file,value){written[path.basename(file)]=JSON.parse(value);}},
   'playwright/test':{chromium:{launch:async()=>({async close(){events.push('browser');if(failure==='browser')throw problem;}})}},
   './runtime.cjs':{artifactDirectory:()=>path.resolve('synthetic-evidence'),assertClean:async()=>{if(failure==='page-close')throw problem;},
    visit:async()=>{const id=++sequence;let attempts=0;const view={page:{},observed:{errors:[]},runtime:{},async close(){events.push(id);attempts++;if((failure==='view'&&id===2)||(failure==='page-release'&&id===1&&attempts===1))throw problem;}};views.push(view);return view;}}
  });
  const suite=contract.createSuite('synthetic');await hooks.before();const first=await suite.open();await suite.open();suite.results.observation='partial';
  if(['page-close','page-release'].includes(failure))await assert.rejects(first.close(),error=>error.errors.includes(problem));
  if(['view','browser'].includes(failure))await assert.rejects(hooks.after(),error=>error.errors.includes(problem));else await hooks.after();
  assert.ok(events.includes(1)&&events.includes(2)&&events.includes('browser'));
  assert.equal(written['results.json'].observation,'partial');
  assert.equal(written['cleanup.json'].status,['view','browser'].includes(failure)?'failed':'completed');
  if(failure==='view')assert.equal(written['cleanup.json'].remaining_views,1);
  if(failure==='page-release'){assert.deepEqual(events,[1,2,1,'browser']);assert.equal(written['cleanup.json'].remaining_views,0);}
 }
});
test('Backup boundary test independently releases its directory and preserves primary and close failures',()=>{
 const source=fs.readFileSync('tests/test_gui_auto_backup_notices.cjs','utf8');
 const start=source.indexOf(' const short=fs.mkdtempSync'),end=source.indexOf('  const state=async',start);
 assert.ok(start>0&&end>start);
 const acquisition=source.slice(start,end);
 const cleanup=source.slice(source.indexOf(' }catch(error){errors.push(error);}',end),source.indexOf('\n});',end));
 assert.ok(cleanup.includes('fs.rmdirSync(short)'));
 // Execute the real acquisition and cleanup statements without the unchanged financial/path-boundary body.
 for(const failure of ['none','visit','close','body-and-close']){
  const script="const {test}=require('node:test');const assert=require('node:assert/strict');let removed=0,closed=0;"+
   "test('owner',async context=>{const fs={mkdtempSync:()=> 'owned',rmdirSync:p=>{assert.equal(p,'owned');removed++;}},path=require('node:path'),os=require('node:os'),browser={},language='en-GB';"+
   "const visit=async()=>{"+(failure==='visit'?"throw Error('primary visit');":"return {close:async()=>{closed++;"+(['close','body-and-close'].includes(failure)?"throw Error('cleanup close');":"")+"}};")+"};await(async()=>{"+acquisition+(failure==='body-and-close'?"throw Error('primary body');":"")+cleanup+"})().catch(error=>{assert.equal(error.cause,error.errors[0]);console.log(JSON.stringify(error.errors.map(item=>item.message)));throw error;});});"+
   "test('cleanup observed',()=>{assert.equal(removed,1);assert.equal(closed,"+(failure==='visit'?0:1)+");});";
  // This child is its own native test invocation, not a worker of the parent's serialised reporter.
  const environment={...process.env};delete environment.NODE_TEST_CONTEXT;
  const run=require('node:child_process').spawnSync(process.execPath,['--test-reporter=tap','-e',script],{encoding:'utf8',timeout:5000,env:environment});
  assert.equal(run.error,undefined);assert.equal(run.status,failure==='none'?0:1,run.stdout+run.stderr);
  assert.match(run.stdout,/ok 2 - cleanup observed/);if(failure!=='none')assert.match(run.stdout,failure==='visit'?/primary visit/:/cleanup close/);
  if(failure==='body-and-close')assert.match(run.stdout,/primary body/);
 }
});

test('Cleanup deadline reports unconfirmed ownership without claiming cancellation',async()=>{
 const {cleanupWithin}=require('./gui_preview/cleanup.cjs');
 let finish,released=false;
 const release=new Promise(resolve=>{finish=()=>{released=true;resolve();};});
 await assert.rejects(cleanupWithin(()=>release,'synthetic',20),error=>error.code==='test.cleanup_unconfirmed');
 assert.equal(released,false,'The underlying operation has not been cancelled or collected');
 finish();await release;assert.equal(released,true);
 const primary=Error('release refused');await assert.rejects(cleanupWithin(()=>Promise.reject(primary),'synthetic'),error=>error===primary);
});

test('Each evidence write is attempted independently and retains earlier cleanup errors',async()=>{
 for(const fail of ['results.json','cleanup.json','both']){
  const hooks={},attempts=[],original=Error('browser release refused'),writes=[];
  const contract=helper('gui_preview/contract.cjs',{
   'node:test':{before:callback=>hooks.before=callback,after:callback=>hooks.after=callback},
   'node:fs':{writeFileSync(file){const name=path.basename(file);attempts.push(name);if(fail===name||fail==='both'){const error=Error(name);writes.push(error);throw error;}}},
   'playwright/test':{chromium:{launch:async()=>({close:async()=>{throw original;}})}},
   './runtime.cjs':{artifactDirectory:()=>path.resolve('synthetic-evidence')}
  });
  contract.createSuite('synthetic');await hooks.before();
  await assert.rejects(hooks.after(),error=>error.errors[0]===original&&writes.every(item=>error.errors.includes(item)));
  assert.deepEqual(attempts,['results.json','cleanup.json']);
 }
});

test('A pending view release does not block browser escalation or partial evidence',async()=>{
 const hooks={},calls=[],written=[];
 const {cleanupWithin}=require('./gui_preview/cleanup.cjs');
 const contract=helper('gui_preview/contract.cjs',{
  'node:test':{before:callback=>hooks.before=callback,after:callback=>hooks.after=callback},
  './cleanup.cjs':{cleanupWithin:(operation,label)=>cleanupWithin(operation,label,20),describeFailure:require('./gui_preview/cleanup.cjs').describeFailure},
  'node:fs':{writeFileSync(file){written.push(path.basename(file));}},
  'playwright/test':{chromium:{launch:async()=>({close:async()=>{calls.push('browser');}})}},
  './runtime.cjs':{artifactDirectory:()=>path.resolve('synthetic-evidence'),
   visit:async()=>({page:{},observed:{errors:[]},close:()=>{calls.push('view');return new Promise(()=>{});}})}
 });
 const suite=contract.createSuite('synthetic');await hooks.before();await suite.open();
 await assert.rejects(hooks.after(),error=>error.errors[0].code==='test.cleanup_unconfirmed');
 assert.deepEqual(calls,['view','browser']);assert.deepEqual(written,['results.json','cleanup.json']);
});
test('Empty and invalid language observations cannot pass',()=>{
 assert.throws(()=>assertLanguageObservations([],'en-GB'),/At least one/);
 assert.throws(()=>assertLanguageObservations(['en-GB','it-IT'],'en-GB'),/Unexpected/);
 assert.throws(()=>assertLanguageObservations(null,'en-GB'),/At least one/);
 assertLanguageObservations(['en-GB','en-GB'],'en-GB');
});
test('Consecutive artifact directories never overwrite previous evidence',()=>{
 const first=artifactDirectory('isolation'),second=artifactDirectory('isolation');
 try{fs.writeFileSync(path.join(first,'proof.txt'),'first');fs.writeFileSync(path.join(second,'proof.txt'),'second');
  assert.notEqual(first,second);assert.equal(fs.readFileSync(path.join(first,'proof.txt'),'utf8'),'first');
 }finally{for(const folder of [first,second])fs.rmSync(folder,{recursive:true,force:true});}
});
test('Artifact paths reject external, absolute and escaping paths',()=>{
 for(const target of ['../outside','.test-data/../data','/tmp/external',path.resolve('data')])assert.throws(()=>insideScratch(target));
});
test('Legacy or absent baselines never count as a successful comparison',()=>{
 const review=artifactDirectory('comparison'),baseline=artifactDirectory('reference');
 try{fs.writeFileSync(path.join(baseline,'light-dashboard.png'),'obsolete image');
  assert.throws(()=>compareApprovedBaseline(review,baseline),/ENOENT/);
 }finally{for(const folder of [review,baseline])fs.rmSync(folder,{recursive:true,force:true});}
});
test('Synthetic manifests verify provenance, approval, hashes and pixel mismatch',()=>{
 const review=artifactDirectory('comparison'),baseline=artifactDirectory('reference');
 const provenance={format_version:1,source_sha256:'synthetic-fingerprint',platform:'synthetic'};
 const manifest={approval:{reviewer:'Synthetic unit fixture; not an approved application baseline',date:'2026-11-07'},provenance,sha256:{}};
 try{
  fs.writeFileSync(path.join(review,'visual-provenance.json'),JSON.stringify(provenance));
  for(const file of PIXEL_FILES){const bytes=Buffer.from('synthetic pixel fixture '+file);for(const folder of [review,baseline])fs.writeFileSync(path.join(folder,file),bytes);manifest.sha256[file]=sha(bytes);}
  const save=()=>fs.writeFileSync(path.join(baseline,'approval.json'),JSON.stringify(manifest));save();
  assert.deepEqual(compareApprovedBaseline(review,baseline),{status:'passed',comparisons:4});
  manifest.provenance={...provenance,source_sha256:'obsolete'};save();assert.throws(()=>compareApprovedBaseline(review,baseline),/Obsolete/);
  manifest.provenance=provenance;manifest.approval.reviewer='';save();assert.throws(()=>compareApprovedBaseline(review,baseline),/explicit reviewed/);
  manifest.approval.reviewer='Synthetic unit fixture';
  save();
  fs.writeFileSync(path.join(baseline,PIXEL_FILES[0]),'tampered');
  assert.throws(()=>compareApprovedBaseline(review,baseline),/hash mismatch/);
  const bytes=Buffer.from('synthetic pixel fixture '+PIXEL_FILES[0]);
  fs.writeFileSync(path.join(baseline,PIXEL_FILES[0]),bytes);
  fs.writeFileSync(path.join(review,PIXEL_FILES[0]),'changed');
  assert.throws(()=>compareApprovedBaseline(review,baseline),/Pixel mismatch/);
 }finally{for(const folder of [review,baseline])fs.rmSync(folder,{recursive:true,force:true});}
});
