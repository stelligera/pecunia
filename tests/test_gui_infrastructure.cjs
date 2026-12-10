'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {artifactDirectory,insideScratch,assertLanguageObservations,compareApprovedBaseline,PIXEL_FILES,sha}=require('./gui_test_support.cjs');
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
