/* Synthetic GUI infrastructure only. Never imported by production code. */
'use strict';
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),scratch=path.join(root,'.test-data');
const TEST_DAY='2026-11-07',TEST_INSTANT=TEST_DAY+'T12:00:00Z';
function insideScratch(relative){
 assert(typeof relative==='string'&&!path.isAbsolute(relative),'Use a repository-relative synthetic path');
 const resolved=path.resolve(root,relative);assert(resolved.startsWith(scratch+path.sep),'Artifacts must stay inside .test-data');
 for(let current=resolved;current!==root;current=path.dirname(current)){
  if(fs.existsSync(current))assert(!fs.lstatSync(current).isSymbolicLink(),'Synthetic paths must not traverse symbolic links');
 }
 return resolved;
}
function artifactDirectory(suite){
 assert(/^[a-z-]+$/.test(suite));
 const base=insideScratch(process.env.PECUNIA_TEST_ARTIFACT_ROOT||'.test-data/gui-runs');
 fs.mkdirSync(base,{recursive:true});return fs.mkdtempSync(path.join(base,suite+'-'));
}
function assertLanguageObservations(observations,expected){
 assert(Array.isArray(observations)&&observations.length>0,'At least one visible-language observation is required');
 assert(observations.every(value=>value===expected),'Unexpected language while the document is visible');
}
const sha=value=>crypto.createHash('sha256').update(value).digest('hex');
// The style sheets index.html links, in link order: the page's whole visual source.
function linkedStyleSheets(){
 const html=fs.readFileSync(path.join(root,'web/index.html'),'utf8');
 return [...html.matchAll(/<link rel="stylesheet" href="\/([^"]+\.css)">/g)].map(match=>'web/'+match[1]);
}
function sourceFingerprint(){
 const files=['web/app.js', 'web/api.js', 'web/state.js', 'web/profiles.js', 'web/dashboard.js', 'web/transactions.js', 'web/plans.js', 'web/tables.js', 'web/settings.js', 'web/imports.js', 'web/exports.js', 'web/backups.js', 'web/about.js', 'web/ui.js', 'web/layout.js', 'web/theme.js', 'web/i18n.js', 'web/index.html', ...linkedStyleSheets(), ...fs.readdirSync(path.join(root,'web/assets')).sort().map(name=>'web/assets/'+name), ...fs.readdirSync(path.join(root,'web/fonts')).sort().map(name=>'web/fonts/'+name), 'web/locales/languages.json', 'web/locales/it-IT.json', 'web/locales/en-GB.json', 'pecunia/api.py', 'tests/gui_runtime_worker.py', 'tests/gui_preview/runtime.cjs', 'tests/gui_preview/contract.cjs', 'tests/gui_preview/scenarios.py', 'tests/test_gui_runtime.cjs', 'tests/test_gui_files.cjs', 'tests/test_gui_preview.cjs', 'tests/test_gui_profiles.cjs', 'tests/test_gui_accounting.cjs', 'tests/test_theme.cjs', 'tests/frozen_clock.py', 'tests/gui_test_support.cjs'];
 const expected=fs.readdirSync(path.join(root,'web'),{recursive:true,withFileTypes:true})
  .filter(entry=>entry.isFile()).map(entry=>path.relative(root,path.join(entry.parentPath,entry.name)).replaceAll(path.sep,'/')).sort();
 assert.deepEqual(files.filter(name=>name.startsWith('web/')).sort(),expected,'Visual source inventory must cover every web file exactly once');
 // Record the entry point when a test claims visual provenance; shared fixtures remain listed above.
 const entry=require.main?.filename;
 if(entry){
  const relative=path.relative(root,entry).replaceAll(path.sep,'/');
  assert(relative.startsWith('tests/')&&!relative.includes('../'),'Visual provenance needs a repository test entry point');
  if(!files.includes(relative))files.push(relative);
 }
 return sha(files.map(name=>name+'\0'+sha(fs.readFileSync(path.join(root,name)))).join('\n'));
}
const PIXEL_FILES=['light-dashboard.png','light-movements.png','light-import.png','light-movement-dialog.png'];
function visualProvenance(browser){
 return {format_version:2,source_sha256:sourceFingerprint(),scope:'web sources and listed GUI test prerequisites; not the complete financial engine',platform:process.platform,os_release:require('node:os').release(),architecture:process.arch,
  test_entry:require.main?.filename?path.relative(root,require.main.filename).replaceAll(path.sep,'/'):null,
  fixture_files:['tests/gui_preview/scenarios.py','tests/gui_runtime_worker.py','tests/frozen_clock.py'],
  node:process.version,playwright:require('playwright/package.json').version,chromium:browser.version(),
  viewport:{width:1440,height:1000},dpr:1,locale:'it-IT',timezone:'UTC',test_day:TEST_DAY};
}
function compareApprovedBaseline(review,baseline){
 // This is opt-in and separate from mandatory CI. No automatic approval writer exists.
 const reference=JSON.parse(fs.readFileSync(path.join(baseline,'approval.json'),'utf8'));
 const current=JSON.parse(fs.readFileSync(path.join(review,'visual-provenance.json'),'utf8'));
 assert(reference.approval&&typeof reference.approval.reviewer==='string'&&reference.approval.reviewer.trim()&&
  typeof reference.approval.date==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(reference.approval.date),'An explicit reviewed approval manifest is required');
 assert.deepEqual(reference.provenance,current,'Obsolete or incompatible baseline provenance');
 for(const file of PIXEL_FILES){
  const approved=fs.readFileSync(path.join(baseline,file));
  assert.equal(reference.sha256?.[file],sha(approved),'Approved image hash mismatch: '+file);
  assert(approved.equals(fs.readFileSync(path.join(review,file))),'Pixel mismatch: '+file);
 }
 return {status:'passed',comparisons:PIXEL_FILES.length};
}
module.exports={root,scratch,TEST_DAY,TEST_INSTANT,insideScratch,artifactDirectory,assertLanguageObservations,sourceFingerprint,visualProvenance,compareApprovedBaseline,PIXEL_FILES,sha};
