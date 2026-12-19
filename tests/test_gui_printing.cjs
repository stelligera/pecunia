'use strict';
const {settleMotion}=require('./gui_preview/motion.cjs');
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {join}=require('node:path');
const {visit,assertClean,overflow}=require('./gui_preview/runtime.cjs');
const {printPdfText}=require('./gui_preview/print_pdf_text.cjs');
let browser;
before(async()=>{browser=await chromium.launch();});
after(async()=>{await browser?.close();});
const settle=page=>settleMotion(page,'dialog, .dashboard-sticky-controls, .transaction-sticky-actions, #view-transactions thead');
async function observePrint(page){
 await page.addInitScript(()=>{
  globalThis.__prints=[];
  globalThis.__nativePrint=window.print.bind(window);
  window.print=()=>{
   const sheet=document.querySelector('.movement-print-document');
   globalThis.__printClone=sheet.cloneNode(true);
   __prints.push({tableOnly:sheet.children.length===1&&sheet.firstElementChild.tagName==='TABLE'&&!sheet.querySelector('caption,h1,h2,footer'),
    text:sheet.textContent,rows:[...sheet.querySelectorAll('tbody tr')].map(tr=>[...tr.cells].map(c=>c.textContent)),
    scripts:sheet.querySelectorAll('script,img,a,button,input').length});
   if(globalThis.__useNativePrint)__nativePrint();
  };
 });
}
async function choosePrint(page,scope){
 await page.locator('#print-movements').click();
 const dialog=page.locator('.movements-print-dialog');
 await dialog.locator('[name=print_scope]').selectOption(scope);
 const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/transactions/print');
 await dialog.locator('.dialog-footer .primary').click();
 const data=await (await response).json();
 await expect(dialog.locator('.dialog-footer .primary')).toBeEnabled();
 await expect(page.locator('.movement-print-document')).toHaveCount(0);
 assert.equal(await page.locator('html').evaluate(e=>e.classList.contains('printing-movements')),false);
 await expect(dialog.locator('.dialog-footer .primary')).toBeFocused();
 return {dialog,data};
}
for(const [language,theme] of [['it-IT','light'],['en-GB','dark']])test('Native printing includes the complete filtered set with exact values and restores its dialog '+language,async()=>{
 const v=await visit(browser,{scenario:'large',language,theme,width:1600,height:900,beforeVisit:observePrint}),{page}=v;
 try{
  await page.evaluate(async()=>{
   const {native,refresh}=await import('/state.js'),{rpc}=await import('/api.js');
   const product=native.settings.product_layout.ungrouped_products[0]||native.settings.product_layout.groups[0].products[0];
   await rpc('/api/transactions/save',{expected_revision:native.revision,product_id:product.id,kind:'expense',amount_minor:-12345,
    date:'2026-11-28',description:'Synthetic Page É € <script>literal</script> '+'complete description '.repeat(5),
    note:'Unicode pi\u00f9 parit\u00e0 l\u2019euro \u20ac \u00a3 \u00b7 \u2013 '+ 'Untrusted <img src=x>\n'+'Complete Unicode note à è € '.repeat(20)});
   await refresh();
  });
  const native=await page.evaluate(async()=>structuredClone((await import('/state.js')).native));
  await page.locator('[data-view=transactions]').click();await page.evaluate(()=>document.fonts.ready);
  assert.deepEqual(await page.locator('.transaction-sticky-actions > button').evaluateAll(nodes=>nodes.map(n=>n.id)),['export','print-movements','new-movement']);
  await page.locator('#view-transactions [data-table-sort=description]').click();
  await page.locator('#filter-search').fill('Synthetic Page');
  const chosen=native.movements.filter(r=>r.description.toLowerCase().includes('synthetic page'));
  await expect(page.locator('#filtered-summary')).toContainText(String(chosen.length));
  await page.locator('#next-page').click();await expect(page.locator('#page-label')).toContainText('2');
  const before=await page.locator('#transactions-body').textContent();
  const {dialog,data}=await choosePrint(page,'filtered');
  assert.ok(data.rows.length>50);assert.equal(data.rows.length,chosen.length);
  assert.deepEqual(data.rows.map(r=>[r.date,r.description,r.amount_minor,r.deduction_minor]),chosen.map(r=>[r.date,r.description,r.amount_minor,r.deduction_minor]));
  const incoming=chosen.reduce((sum,r)=>sum+((r.kind==='income'||r.kind==='transfer'&&r.amount_minor>0)?BigInt(r.amount_minor):0n),0n);
  const outgoing=chosen.reduce((sum,r)=>sum-((r.kind==='expense'||r.kind==='transfer'&&r.amount_minor<0)?BigInt(r.amount_minor):0n),0n);
  assert.equal(data.money_in_minor,String(incoming));assert.equal(data.money_out_minor,String(outgoing));
  assert.equal(data.deduction_minor,String(chosen.reduce((sum,r)=>sum+BigInt(r.deduction_minor||0),0n)));
  const printed=await page.evaluate(()=>__prints.at(-1));
  assert.equal(printed.rows.length,chosen.length);assert.equal(printed.scripts,0);assert.ok(printed.tableOnly);
  assert.ok(printed.text.includes('<script>literal</script>')&&printed.text.includes('<img src=x>')&&printed.text.includes('€'));
  assert.ok(printed.text.includes('Synthetic Page'));
  assert.equal(await page.locator('#transactions-body').textContent(),before);await expect(page.locator('#page-label')).toContainText('2');
  // Inspect the same prepared print DOM with Chromium's print compositor, without adding a PDF product feature.
  await page.evaluate(()=>{
   document.querySelector('.movements-print-dialog .dialog-scroll').append(__printClone);
   document.documentElement.classList.add('printing-movements');
  });
  await page.emulateMedia({media:'print'});await page.setViewportSize({width:1032,height:750});
  await expect(page.locator('main')).toBeHidden();
  assert.equal(await page.locator('.movement-print-document thead').evaluate(e=>getComputedStyle(e).display),'table-header-group');
  assert.equal(await page.locator('.movement-print-document').evaluate(e=>e.scrollWidth<=e.clientWidth),true);
  await page.locator('.movement-print-document thead').screenshot({path:join(v.runtime.directory,'..',theme+'-print-headings.png')});
  const pdf=await page.pdf({preferCSSPageSize:true,printBackground:true});
  assert.ok(pdf.subarray(0,5).toString()==='%PDF-');
  const extracted=printPdfText(pdf);
  for(const word of ['pi\u00f9','parit\u00e0','\u2019','\u20ac','\u00a3','\u00b7','\u2013'])assert.ok(extracted.includes(word),'Printed PDF retains Unicode token '+word);
  assert.ok(!extracted.includes(language==='it-IT'?'Stampa movimenti':'Print transactions'),'No application heading in produced PDF');
  const widths=await page.locator('.movement-print-document th').evaluateAll(cells=>cells.map(c=>c.getBoundingClientRect().width));
  assert.ok(Math.max(...widths)-Math.min(...widths)<=1,'All seven columns have equal widths');
  assert.ok(await page.locator('.movement-print-document td').evaluateAll(cells=>cells.every(c=>c.scrollWidth<=c.clientWidth+1)),'Long content stays within its cell');
  const pages=(pdf.toString('latin1').match(/\/Type\s*\/Page\b/g)||[]).length;
  assert.ok(pages>=2,'The native print layout spans multiple pages');
  assert.ok(extracted.split(language==='it-IT'?'Data':'Date').length-1>=pages,'Column headings repeat in produced pages');
  await page.evaluate(()=>{__printClone.remove();document.documentElement.classList.remove('printing-movements');});
  await page.emulateMedia({media:'screen'});await page.setViewportSize({width:1600,height:900});
  await page.keyboard.press('Escape');await expect(dialog).not.toBeVisible();await expect(page.locator('#print-movements')).toBeFocused();
  const all=await choosePrint(page,'all');
  assert.equal(all.data.rows.length,native.movements.length,'All ignores the active search restriction');
  assert.equal(all.data.rows.filter(r=>r.kind==='transfer').length,native.movements.filter(r=>r.kind==='transfer').length);
  assert.equal(await page.locator('#transactions-body').textContent(),before,'Printing does not change paging or interactive sorting');
  await page.keyboard.press('Escape');await expect(all.dialog).not.toBeVisible();
  // Recheck the new action at normal, fitting intermediate and compact widths, including real sticky geometry.
  for(const width of [1600,1100,320]){
   await page.setViewportSize({width,height:900});await page.evaluate(()=>window.scrollTo(0,0));await settle(page);
   await overflow(page);
   for(const id of ['export','print-movements','new-movement'])assert.ok(await page.locator('#'+id).evaluate(e=>{
    const r=e.getBoundingClientRect();return e.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
   }),'Action is not covered at '+width+': '+id);
   if(width===1600){
    await page.evaluate(()=>window.scrollTo(0,900));await expect(page.locator('.transaction-sticky-actions')).toHaveAttribute('data-stuck');await settle(page);
    const g=await page.evaluate(()=>{
     const bar=document.querySelector('.transaction-sticky-actions').getBoundingClientRect(),button=document.querySelector('#print-movements').getBoundingClientRect(),head=document.querySelector('#view-transactions thead').getBoundingClientRect();
     const padding=parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sticky-bar-padding-block'));
     return {above:button.top-bar.top,below:bar.bottom-button.bottom,header:head.top,bottom:bar.bottom,padding};
    });
    assert.ok(g.padding>0,'The pinned bar padding token is defined');
    assert.equal(g.above,g.padding);assert.equal(g.below,g.padding);assert.equal(g.header,g.bottom);
   }
  }
  await assertClean(page,v.observed);
 }finally{await v.close();}
});

test('Printing refuses invalid dates and empty sets remain printable without financial writes',async()=>{
 const v=await visit(browser,{scenario:'plain',language:'en-GB',width:1600,height:900,beforeVisit:observePrint}),{page}=v;
 try{
  await page.locator('[data-view=transactions]').click();
  for(const id of ['filter-from','filter-to']){
   await page.locator('#'+id).fill('2200-01-01');await page.locator('#print-movements').click();
   await expect(page.locator('.movements-print-dialog')).toHaveCount(0);await expect(page.locator('#'+id)).toBeFocused();
   await page.locator('#reset-filters').click();
  }
  assert.equal(v.observed.calls.filter(c=>c.path==='/api/transactions/print').length,0);
  await page.locator('#filter-search').fill('No synthetic movement matches');
  await expect(page.locator('#transactions-body [data-edit]')).toHaveCount(0);
  await page.evaluate(()=>{globalThis.__useNativePrint=true;});
  const {data,dialog}=await choosePrint(page,'filtered');
  assert.equal(data.rows.length,0);assert.equal(data.money_in_minor,'0');assert.equal(data.money_out_minor,'0');
  const printed=await page.evaluate(()=>__prints.at(-1));assert.ok(printed.text.includes('No transactions in this set.'));
  await page.keyboard.press('Escape');await expect(dialog).not.toBeVisible();
  await assertClean(page,v.observed);
 }finally{await v.close();}
});

test('Profile teardown refuses a delayed print response and removes prepared content',async()=>{
 const v=await visit(browser,{scenario:'plain',language:'en-GB',beforeVisit:observePrint}),{page}=v;
 let release;const barrier=new Promise(resolve=>{release=resolve;});
 try{
  await page.locator('[data-view=transactions]').click();
  await page.route('**/api/transactions/print',async route=>{const response=await route.fetch();await barrier;await route.fulfill({response});});
  await page.locator('#print-movements').click();
  const request=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/transactions/print');
  await page.locator('.movements-print-dialog .primary').click();await request;
  await page.evaluate(async()=>{
   const {clearState}=await import('/state.js'),{clearSharedView}=await import('/ui.js');
   clearState();clearSharedView();
  });
  const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/transactions/print');
  release();await response;
  await expect.poll(()=>page.evaluate(async()=>(await import('/ui.js')).operation.filesBusy)).toBe(false);
  await expect(page.locator('.movement-print-document')).toHaveCount(0);
  await expect.poll(()=>page.evaluate(()=>__prints.length)).toBe(0);
  await assertClean(page,v.observed);
 }finally{release();await v.close();}
});

test('Keyboard opens and cancels printing at compact width without issuing a document request',async()=>{
 const v=await visit(browser,{scenario:'plain',language:'en-GB',theme:'dark',width:320,height:900,beforeVisit:observePrint}),{page}=v;
 try{
  await page.locator('[data-view=transactions]').click();await page.locator('#export').focus();
  await page.keyboard.press('Tab');await expect(page.locator('#print-movements')).toBeFocused();
  await page.keyboard.press('Enter');
  const dialog=page.locator('.movements-print-dialog');await expect(dialog).toHaveAccessibleName('Print transactions');
  await page.keyboard.press('Escape');await expect(dialog).not.toBeVisible();await expect(page.locator('#print-movements')).toBeFocused();
  await page.keyboard.press('Tab');await expect(page.locator('#new-movement')).toBeFocused();
  assert.equal(v.observed.calls.filter(c=>c.path==='/api/transactions/print').length,0);
  await overflow(page);await assertClean(page,v.observed);
 }finally{await v.close();}
});
