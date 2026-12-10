'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require('playwright');
const {assertNoDocumentOverflow}=require('./overflow_diagnostics.cjs');
test('Overflow diagnostics reject global overflow but preserve internal table scrolling',async()=>{
 const browser=await chromium.launch({headless:true});
 try{
  const page=await browser.newPage({viewport:{width:320,height:500}});
  await page.setContent('<!doctype html><style>body{margin:0}.table-scroll{width:300px;overflow:auto}table{width:900px}</style><div class="table-scroll"><table><tr><td>synthetic table</td></tr></table></div>');
  await assertNoDocumentOverflow(page,'synthetic internal scrolling');
  await page.evaluate(()=>{const element=document.createElement('div');element.id='synthetic-offender';element.style.width='480px';element.style.height='20px';document.body.append(element);});
  let output;
  await assert.rejects(async()=>{try{await assertNoDocumentOverflow(page,'synthetic failure control');}catch(error){output=error.message.split('diagnostic artifacts: ')[1];throw error;}},/document overflow 480 > 320 \+ 2/);
  const report=JSON.parse(fs.readFileSync(path.join(output,'layout.json'),'utf8'));
  assert(report.details.offenders.some(item=>item.id==='synthetic-offender'&&!item.containedBy));
  assert.equal(report.details.offenders.find(item=>item.id==='synthetic-offender').documentScrollWidthWhenHidden,320);
  assert(report.details.offenders.some(item=>item.tag==='TABLE'&&item.containedBy?.classes==='table-scroll'));
  assert(fs.statSync(path.join(output,'viewport.png')).size>0);
  await page.locator('#synthetic-offender').evaluate(element=>element.remove());
  const parent=path.dirname(output),before=fs.readdirSync(parent);
  await assertNoDocumentOverflow(page,'synthetic corrected control');
  assert.deepEqual(fs.readdirSync(parent),before,'Passing assertions must not create artifacts');
 }finally{await browser.close();}
});
