'use strict';
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {visit,ready,assertClean,overflow}=require('./gui_preview/runtime.cjs');
const {join}=require('node:path');
const {cleanupWithin}=require('./gui_preview/cleanup.cjs');
let browser,browserLaunch;
before(()=>{browserLaunch=chromium.launch().then(value=>{browser=value;});return browserLaunch;});
after(async()=>{
 // A zero-match selection can enter teardown while the asynchronous before hook is still acquiring the browser.
 try{await cleanupWithin(()=>browserLaunch,'browser acquisition');}
 finally{await cleanupWithin(()=>browser?.close(),'browser');}
});
const table=(page,body)=>page.locator('table:has(#'+body+')');
const heading=(page,body,key)=>table(page,body).locator('th:has([data-table-sort="'+key+'"])');
const handle=(page,body,key)=>heading(page,body,key).locator('> .import-column-resize');
const fitDivider=(page,body,key)=>heading(page,body,key).locator('> .table-fit-divider');
const width=async locator=>(await locator.locator('xpath=ancestor-or-self::th').boundingBox()).width;
async function drag(page,locator,delta){
 await locator.scrollIntoViewIfNeeded();const box=await locator.boundingBox();
 await page.mouse.move(box.x+box.width/2,box.y+box.height/2);await page.mouse.down();
 await page.mouse.move(box.x+box.width/2+delta,box.y+box.height/2+6);await page.mouse.up();
}
const widthButton=locator=>locator.locator('xpath=ancestor-or-self::th').locator('.table-column-width');
const widthDialog=page=>page.locator('#table-column-width-dialog');
// Enters a width through the contextual modal, kept within the range the modal itself declares.
async function numeric(page,locator,value){
 const trigger=widthButton(locator);await trigger.focus();await expect(trigger).toBeFocused();await page.keyboard.press('Enter');
 const dialog=widthDialog(page),input=dialog.locator('input');await expect(input).toBeFocused();
 const minimum=Number(await input.getAttribute('min')),maximum=Number(await input.getAttribute('max'));
 await input.fill(String(Math.min(maximum,Math.max(value,minimum))));
 await dialog.locator('[type=submit]').click();await expect(trigger).toBeFocused();
 return {minimum,maximum};
}
async function bounds(page,locator){
 await widthButton(locator).click();const input=widthDialog(page).locator('input');await expect(input).toBeFocused();
 const result={minimum:Number(await input.getAttribute('min')),maximum:Number(await input.getAttribute('max')),value:Number(await input.inputValue())};
 await page.keyboard.press('Escape');await expect(widthDialog(page)).toHaveCount(0);
 return result;
}
async function seed(page){
 await page.evaluate(async()=>{
  const {native,refresh}=await import('/state.js'),{rpc}=await import('/api.js');
  const product=native.settings.product_layout.groups[0].products[0].id;
  let revision=native.revision;
  for(let index=0;index<62;index++){
   // A distinct earlier date puts the longest value on a later page regardless of random UUID ordering.
   const body={expected_revision:revision++,product_id:product,kind:'expense',amount_minor:index===0?-9999999999999:-123,date:index===0?'2026-01-01':'2026-11-28',description:index===0?'Resize longest filtered description on another page WWWWWWWWWWWWWWWWW':'Resize short '+index,category_id:native.settings.categories[0].id,note:''};
   await rpc('/api/transactions/save',body);
   if(index<3){delete body.note;body.expected_revision=revision++;body.operation='create';await rpc('/api/plans/save',body);}
  }
  await refresh();
 });
}
const SHARED={'transactions-body':['description','category','product'],'planned-body':['description','product']};
// Table, region and every visible column: fixed columns must keep their geometry while shared widths move.
async function geometry(page,body){
 return table(page,body).evaluate(node=>{
  const box=node.getBoundingClientRect(),region=node.parentElement;
  const cells=[...node.tHead.rows[0].cells],row=node.tBodies[0].rows[0];
  const actions=row.lastElementChild,group=actions.firstElementChild,buttons=actions.querySelectorAll('button');
  const label=cells.at(-1),range=document.createRange();range.selectNodeContents(label);const text=range.getBoundingClientRect(),end=label.getBoundingClientRect();
  return {width:box.width,frame:region.clientWidth,scroll:region.scrollWidth,
   columns:Object.fromEntries(cells.filter(cell=>!cell.hidden).map((cell,index)=>[cell.querySelector('[data-table-sort]')?.dataset.tableSort||'column'+index,{left:cell.getBoundingClientRect().left-box.left,width:cell.getBoundingClientRect().width}])),
   aligned:cells.every((cell,index)=>cell.hidden||Math.abs(cell.getBoundingClientRect().width-row.cells[index].getBoundingClientRect().width)<1),
   start:group.getBoundingClientRect().left-actions.getBoundingClientRect().left,end:actions.getBoundingClientRect().right-buttons[buttons.length-1].getBoundingClientRect().right,
   // The Actions cell's own padding: the planned table approves a compact 12 px inset, the movements table keeps 17 px.
   padding:parseFloat(getComputedStyle(actions).paddingLeft),
   headingCentre:Math.abs((text.left+text.right)/2-(end.left+end.right)/2)};
 });
}
function fixedColumns(g,body){
 return Object.fromEntries(Object.entries(g.columns).filter(([key])=>!SHARED[body].includes(key)));
}
function assertFilled(g,message){
 assert.ok(Math.abs(g.width-g.frame)<1&&g.scroll<=g.frame+1&&g.aligned,message+' '+JSON.stringify(g));
}
function assertSameFixed(before,after,body,message){
 const a=fixedColumns(before,body),b=fixedColumns(after,body);
 for(const key of Object.keys(a))assert.ok(Math.abs(a[key].left-b[key].left)<1&&Math.abs(a[key].width-b[key].width)<1,message+' '+key+' '+JSON.stringify([a[key],b[key]]));
}

for(const language of ['it-IT','en-GB'])test('Shared-budget sizing, full filtered auto-fit and independent session widths preserve native data '+language,async()=>{
 const v=await visit(browser,{scenario:'plain',language,hasTouch:true,width:1920}),{page,runtime,observed}=v;
 try{
  await seed(page);const oracle=await runtime.control('ORACLE','oracle');
  await page.locator('[data-view=transactions]').click();
  const description=handle(page,'transactions-body','description'),category=handle(page,'transactions-body','category');
  await expect(page.locator('#transactions-reset-widths,#planned-reset-widths')).toHaveCount(0);
  const original=await width(description),originalCategory=await width(category),toolbar=page.locator('#view-transactions .table-toolbar'),originalToolbar=await toolbar.boundingBox();
  const start=await geometry(page,'transactions-body');assertFilled(start,'Default layout fills the region');
  await drag(page,description,80);
  assert.ok(Math.abs(await width(description)-original-80)<1&&Math.abs(await width(category)-originalCategory+80)<1,'Description takes its growth from Category');
  assertSameFixed(start,await geometry(page,'transactions-body'),'transactions-body','Dragging keeps fixed columns in place');
  assert.equal((await toolbar.boundingBox()).height,originalToolbar.height,'Resizing adds no toolbar action or extra row');
  await expect(table(page,'transactions-body').locator('th[aria-sort]')).toHaveCount(0);
  await category.focus();const categoryStart=await width(category),productStart=await width(heading(page,'transactions-body','product'));
  await page.keyboard.press('ArrowRight');
  assert.ok(Math.abs(await width(category)-categoryStart-16)<1&&Math.abs(await width(heading(page,'transactions-body','product'))-productStart+16)<1,'Arrow keys move the Category/Product boundary');
  await numeric(page,description,120);
  const calls=observed.calls.length,shortFit=await bounds(page,description);
  await description.dblclick();const fitted=await width(description);
  assert.ok(fitted>400&&fitted<shortFit.maximum,'Longest result is on another page and determines an uncapped fit: '+fitted);
  assert.equal(observed.calls.length,calls,'Auto-fit makes no API request');
  assertFilled(await geometry(page,'transactions-body'),'Fit stays within the region');
  assertSameFixed(start,await geometry(page,'transactions-body'),'transactions-body','Fit keeps fixed columns in place');
  await expect(table(page,'transactions-body').locator('th[aria-sort]')).toHaveCount(0);
  await numeric(page,description,Number.MAX_SAFE_INTEGER);await description.dblclick();assert.ok(Math.abs(await width(description)-fitted)<1,'Fit shrinks too');
  await numeric(page,description,120);await widthButton(description).tap();
  await widthDialog(page).locator('button').filter({hasText:language==='it-IT'?'Adatta':'Fit'}).click();
  assert.ok(Math.abs(await width(description)-fitted)<1);
  await widthButton(description).focus();await page.keyboard.press('Enter');
  await page.keyboard.press('Tab');await page.keyboard.press('Tab');await page.keyboard.press('Enter');
  assert.ok(Math.abs(await width(description)-fitted)<1,'Keyboard fit matches pointer fit');
  // Real cancellation and release outside the handle never reach sorting or row controls.
  await description.dispatchEvent('pointercancel',{pointerId:1,isPrimary:true});
  await expect(table(page,'transactions-body').locator('th[aria-sort]')).toHaveCount(0);
  await page.locator('#next-page').click();const pageLabel=await page.locator('#page-label').innerText();
  assert.ok(Math.abs(await width(description)-fitted)<1);
  await expect(page.locator('#transactions-reset-widths,#planned-reset-widths')).toHaveCount(0);
  await page.locator('[data-view=dashboard]').click();
  const planned=handle(page,'planned-body','description'),plannedProduct=heading(page,'planned-body','product');
  const plannedStart=await geometry(page,'planned-body');assertFilled(plannedStart,'Planned default fills the region');
  const productBefore=await width(plannedProduct);await drag(page,planned,60);
  assert.ok(Math.abs(await width(plannedProduct)-productBefore+60)<1,'Planned Description takes width from Product');
  await planned.scrollIntoViewIfNeeded();const touchBox=await planned.boundingBox(),touchWidth=await width(planned),touch=await page.context().newCDPSession(page);
  const point={x:touchBox.x+touchBox.width/2,y:touchBox.y+touchBox.height/2};
  await touch.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[point]});
  await touch.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{...point,x:point.x-30}]});
  await touch.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});await touch.detach();
  assert.ok(Math.abs(await width(planned)-touchWidth+30)<1,'Native touch drag uses the same width primitive');
  await planned.dblclick();const plannedWidth=await width(planned);
  assertSameFixed(plannedStart,await geometry(page,'planned-body'),'planned-body','Planned fixed columns stay in place');
  await page.locator('[data-view=transactions]').click();assert.ok(Math.abs(await width(description)-fitted)<1);
  assert.equal(await page.locator('#page-label').innerText(),pageLabel,'View navigation preserves the page');
  await page.locator('[data-view=dashboard]').click();assert.ok(Math.abs(await width(planned)-plannedWidth)<1,'Each table retains its own widths');
  await page.reload();await ready(page);
  await expect(page.locator('.table-custom-widths')).toHaveCount(0);
  await page.locator('[data-view=transactions]').click();
  assert.ok(Math.abs(await width(description)-original)<1&&Math.abs(await width(category)-originalCategory)<1,'Reload restores the default shares without a reset action');
  await page.locator('[data-view=transactions]').click();await page.locator('#filter-search').fill('Resize');await page.locator('#filter-search').press('Tab');
  await table(page,'transactions-body').locator('[data-table-sort=amount]').click();
  await page.locator('#toggle-bulk').click();await page.locator('#transactions-body [data-bulk-id]').first().check();
  const selected=await page.locator('#transactions-body [data-bulk-id]:checked').getAttribute('data-bulk-id'),summary=await page.locator('#filtered-summary').innerText();
  const {minimum}=await numeric(page,description,48);assert.ok(minimum>48&&Math.abs(await width(description)-minimum)<1,'Numeric width uses the same readable heading minimum');
  await expect(page.locator('#transactions-body [data-bulk-id="'+selected+'"]').first()).toBeChecked();
  await expect(table(page,'transactions-body').locator('th[aria-sort]')).toHaveAttribute('aria-sort','ascending');assert.equal(await page.locator('#filtered-summary').innerText(),summary);await expect(page.locator('#filter-search')).toHaveValue('Resize');
  assert.deepEqual(await runtime.control('ORACLE','oracle'),oracle);
  await numeric(page,description,160);await page.locator('#definitive-profile-trigger').click();
  await page.locator('#definitive-profile-menu').getByRole('button',{name:language==='it-IT'?'Cambia profilo':'Switch profile',exact:true}).click();
  await expect(page.locator('.definitive-access')).toBeVisible();await expect(page.locator('.table-custom-widths')).toHaveCount(0);
  await expect(page.locator('#transactions-reset-widths,#planned-reset-widths')).toHaveCount(0);await assertClean(page,observed);
 }finally{await v.close();}
});

test('Large filtered auto-fit measures strings without mounting rows, caps at the shared budget, and reload clears custom widths',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,observed}=v;
 try{
  await page.locator('[data-view=transactions]').click();
  await page.evaluate(async()=>{
   const {state}=await import('/state.js'),{renderTransactions}=await import('/transactions.js');
   const source=state.rows[0];state.rows=Array.from({length:50000},(_,index)=>({...source,id:'synthetic-'+index,description:index===49999?'W'.repeat(500):'Short',note:''}));renderTransactions();
  });
  const divider=handle(page,'transactions-body','description'),range=await bounds(page,divider),before=await geometry(page,'transactions-body');
  const calls=observed.calls.length;await divider.dblclick();
  assert.ok(Math.abs(await width(divider)-range.maximum)<1,'An over-long value is capped at the feasible maximum');
  for(const key of ['category','product'])assert.ok(Math.abs(await width(heading(page,'transactions-body',key))-(await bounds(page,heading(page,'transactions-body',key))).minimum)<1,'Other shared columns gave all their spare width: '+key);
  const after=await geometry(page,'transactions-body');assertFilled(after,'Capped fit keeps the table inside its region');assertSameFixed(before,after,'transactions-body','Capped fit keeps fixed columns');
  await expect(page.locator('#transactions-body tr')).toHaveCount(50);assert.equal(observed.calls.length,calls);
  await page.reload();await ready(page);await expect(page.locator('.table-custom-widths')).toHaveCount(0);await assertClean(page,observed);
 }finally{await v.close();}
});

test('XLSX preview retains physical column identities, numeric width and aligned data',async()=>{
 const v=await visit(browser,{scenario:'plain',hasTouch:true}),{page,runtime,observed}=v;
 try{
  const file=join(runtime.directory,'..','synthetic-positions.xlsx');
  const fixture={rows:[[null,'Date',null,'Amount','Description','Currency'],[null,'2026-11-28',null,'30.00','Synthetic position','USD']]};
  const result=require('node:child_process').spawnSync(require('node:path').resolve('.venv/Scripts/python.exe'),['-B','-E','-s','-m','tests.gui_file_fixtures','make-xlsx-positions',file],{input:JSON.stringify(fixture),encoding:'utf8',windowsHide:true});assert.equal(result.status,0,result.stderr);
  await page.locator('[data-view=import]').click();await page.locator('#import-file').setInputFiles(file);
  const head=page.locator('#custom-sample-head');await expect(head.locator('th').first()).toBeVisible();
  const mapping=await page.locator('#custom-mapping-panel select').evaluateAll(nodes=>nodes.map(node=>[node.id,node.value]));
  // Labels and data are the text of the real cells: a user-sized table also draws a decorative filler cell after the
  // last column (CSS only, outside the accessibility tree), which layout-based innerText would count as one more cell.
  const cellTexts=cells=>cells.allTextContents();
  const labels=await cellTexts(head.locator('th')),data=await cellTexts(page.locator('#custom-sample-body td')),divider=head.locator('.import-column-resize').first();
  await drag(page,divider,50);await head.locator('.table-column-width').first().tap();await page.locator('#table-column-width-dialog input').fill('180');await page.locator('#table-column-width-dialog [type=submit]').click();
  assert.ok(Math.abs(await width(divider)-180)<1);assert.deepEqual(await cellTexts(head.locator('th')),labels);assert.deepEqual(await cellTexts(page.locator('#custom-sample-body td')),data);
  assert.deepEqual(await page.locator('#custom-mapping-panel select').evaluateAll(nodes=>nodes.map(node=>[node.id,node.value])),mapping);
  assert.ok(await head.evaluate(node=>[...node.rows[0].cells].every((cell,index)=>Math.abs(cell.getBoundingClientRect().width-node.closest('table').tBodies[0].rows[0].cells[index].getBoundingClientRect().width)<1)));
  await assertClean(page,observed);
 }finally{await v.close();}
});

for(const language of ['it-IT','en-GB'])test('Sizing keeps readable headings and modal access at 320px and clears session widths '+language,async()=>{
 const v=await visit(browser,{scenario:'plain',hasTouch:true,language}),{page,runtime,observed}=v;
 try{
  await seed(page);
  await page.locator('[data-view=transactions]').click();
  const category=handle(page,'transactions-body','category');
  const categoryRange=await numeric(page,category,64);assert.ok(categoryRange.minimum>64,'Category keeps its full heading and controls');const badge=page.locator('#transactions-body .category-pill').first();
  await numeric(page,category,400);assert.ok(await badge.evaluate(node=>node.scrollWidth<=node.clientWidth+1));
  for(const theme of ['light','dark']){
   await page.evaluate(async({language,theme})=>{(await import('/theme.js')).Theme.set(theme);},{language,theme});
   await page.setViewportSize({width:320,height:900});
   for(const body of ['transactions-body','planned-body']){
    await page.locator('[data-view='+(body==='planned-body'?'dashboard':'transactions')+']').click();
    const divider=handle(page,body,'description'),before=await geometry(page,body);
    const {minimum,maximum}=await numeric(page,divider,160);
    assert.ok(maximum>=minimum,'The local width budget never invalidates its content minimum');
    const after=await geometry(page,body);
    assert.ok(Math.abs(after.width-before.width)<1&&after.scroll>after.frame,'Only the local region scrolls, and a resize does not widen it: '+JSON.stringify([before.width,after.width]));
    await widthButton(divider).tap();await overflow(page);await page.keyboard.press('Escape');
    await divider.focus();await page.keyboard.press('ArrowLeft');assert.ok(await width(divider)>=minimum);
    await page.keyboard.press('ArrowRight');assert.ok(Math.abs((await geometry(page,body)).width-before.width)<1);
    await divider.locator('..').screenshot({path:join(runtime.directory,'..',body+'-'+language+'-'+theme+'.png')});
   }
  }
  await page.evaluate(async()=>{(await import('/transactions.js')).clearTransactions();(await import('/plans.js')).clearPlans();});
  await expect(page.locator('.table-custom-widths')).toHaveCount(0);
  await expect(page.locator('#transactions-reset-widths,#planned-reset-widths')).toHaveCount(0);
  await assertClean(page,observed);
 }finally{await v.close();}
});

for(const language of ['it-IT','en-GB'])test('Only Description, Category and Product share a fixed width budget; fixed columns never move '+language,async()=>{
 const v=await visit(browser,{scenario:'plain',language,width:1920}),{page,runtime,observed}=v;
 try{
  await seed(page);
  for(const [view,body] of [['transactions','transactions-body'],['dashboard','planned-body']]){
   await page.locator('[data-view='+view+']').click();
   const shared=SHARED[body],last=shared.at(-1);
   // Only adjustable columns expose a width button and divider; fixed sortable headings keep only their sort control.
   assert.deepEqual(await table(page,body).locator('th').evaluateAll(nodes=>nodes.filter(node=>!node.hidden).map(node=>node.querySelectorAll('.table-column-width,.import-column-resize,.table-fit-divider').length)),
    (await table(page,body).locator('th').evaluateAll(nodes=>nodes.filter(node=>!node.hidden).map(node=>node.querySelector('[data-table-sort]')?.dataset.tableSort))).map(key=>shared.includes(key)?2:0));
   await expect(table(page,body).locator('.import-column-resize')).toHaveCount(shared.length-1);
   await expect(fitDivider(page,body,last)).toHaveCount(1);await expect(fitDivider(page,body,last)).toHaveAttribute('aria-hidden','true');
   assert.equal(await fitDivider(page,body,last).evaluate(node=>getComputedStyle(node).cursor),'auto','A fixed boundary does not look draggable');
   const start=await geometry(page,body);assertFilled(start,'Default fills');
   assert.ok(Math.abs(start.start-start.end)<1&&start.end>=start.padding-1,'Actions has balanced insets no smaller than the cell padding '+JSON.stringify(start));
   assert.ok(start.headingCentre<1,'Actions heading is centred');
   for(const key of shared){
    const column=heading(page,body,key),{minimum,maximum}=await numeric(page,column,Number.MAX_SAFE_INTEGER);
    assert.ok(Math.abs(await width(column)-maximum)<1,'Numeric maximum is effective for '+key);
    for(const other of shared.filter(other=>other!==key))assert.ok(Math.abs(await width(heading(page,body,other))-(await bounds(page,heading(page,body,other))).minimum)<1,'All spare width consumed from '+other);
    let g=await geometry(page,body);assertFilled(g,'Maximum stays within the region for '+key);assertSameFixed(start,g,body,'Maximum keeps fixed columns for '+key);
    await numeric(page,column,1);assert.ok(Math.abs(await width(column)-minimum)<1,'Numeric minimum is effective for '+key);
    g=await geometry(page,body);assertFilled(g,'Minimum still fills for '+key);assertSameFixed(start,g,body,'Minimum keeps fixed columns for '+key);
    await table(page,body).screenshot({path:join(runtime.directory,'..',body+'-'+key+'-minimum-'+language+'.png')});
   }
   // Give the first movable boundary room in both directions; no toolbar reset action exists.
   const first=handle(page,body,shared[0]),second=heading(page,body,shared[1]);
   const range=await bounds(page,first);await numeric(page,first,Math.round((range.minimum+range.maximum)/2));
   const firstWidth=await width(first),secondWidth=await width(second);
   await drag(page,first,-40);assert.ok(Math.abs(await width(first)-firstWidth+40)<1&&Math.abs(await width(second)-secondWidth-40)<1,'Shrinking releases width to the adjacent column '+body+' '+JSON.stringify([firstWidth,secondWidth,await width(first),await width(second)]));
   await drag(page,first,5000);let g=await geometry(page,body);assertFilled(g,'Dragging beyond the budget clamps');assertSameFixed(start,g,body,'Clamped drag keeps fixed columns');
   assert.ok(Math.abs(await width(first)-(await bounds(page,first)).maximum)<1,'Drag stops at the same maximum as the modal');
   if(shared.length===3){
    const category=handle(page,body,'category'),product=heading(page,body,'product');await numeric(page,category,300);
    const productWidth=await width(product);await drag(page,category,-40);assert.ok(Math.abs(await width(product)-productWidth-40)<1,'Product widens from its left edge');
   }
   await fitDivider(page,body,last).dblclick();g=await geometry(page,body);assertFilled(g,'Fit-only divider fits within the budget');assertSameFixed(start,g,body,'Product fit keeps fixed columns');
   await expect(table(page,body).locator('th[aria-sort]')).toHaveCount(0);await expect(page.locator('dialog[open]')).toHaveCount(0);
   // Viewport changes are recomputed from the stored request, so redistributed space never accumulates.
   const stored=Object.fromEntries(await Promise.all(shared.map(async key=>[key,await width(heading(page,body,key))])));
   for(const size of [1600,2100,1920]){
    await page.setViewportSize({width:size,height:1000});
    await expect.poll(async()=>{const current=await geometry(page,body);return Math.abs(current.width-current.frame)<1;}).toBe(true);
   }
   for(const key of shared)assert.ok(Math.abs(await width(heading(page,body,key))-stored[key])<1,'Viewport round trip restores '+key);
   if(body==='transactions-body'){
    const centres=await page.evaluate(()=>['filter-deduction','filter-unclassified'].map(id=>{const box=document.getElementById(id).getBoundingClientRect();return box.y+box.height/2;}));
    assert.ok(Math.max(...centres)-Math.min(...centres)<1,'The checkbox boxes share the actual vertical centre');
    await page.locator('#toggle-bulk').click();g=await geometry(page,body);assertFilled(g,'Bulk selection column comes out of the shared budget');
    assert.ok(Math.abs((await page.locator('#bulk-select-column').boundingBox()).width-38)<1,'Selection is not part of the Date/Actions pair');
    assert.ok(Math.abs(g.start-g.end)<1);await page.locator('#toggle-bulk').click();
   }
   await overflow(page);
  }
  await assertClean(page,observed);
 }finally{await v.close();}
});

for(const language of ['it-IT','en-GB'])test('Independent column controls, two-paragraph width modal and row action states '+language,async()=>{
 const v=await visit(browser,{scenario:'plain',language,width:1920,hasTouch:true}),{page,runtime,observed}=v;
 try{
  await seed(page);await page.locator('[data-view=transactions]').click();
  for(const name of ['arrow-right-up-box-line','expand-width-line']){
   const resource=await page.request.get(new URL('/assets/'+name+'.svg',page.url()).href);
   assert.equal(resource.status(),200);assert.match(resource.headers()['content-type'],/image\/svg\+xml/);
  }
  assert.equal((await page.request.get(new URL('/assets/arrow-left-up-box-line.svg',page.url()).href)).status(),404,'The replaced icon is no longer served');
  const divider=handle(page,'transactions-body','description'),trigger=widthButton(divider),column=divider.locator('..');
  await expect(trigger.locator('use')).toHaveAttribute('href','/assets/arrow-right-up-box-line.svg');
  await page.locator('#filter-search').focus();await page.mouse.move(0,0);
  assert.ok(await page.evaluate(()=>matchMedia('(hover:none)').matches),'Touch emulation has no hover');await expect(trigger).toHaveCSS('opacity','1');
  assert.equal(await trigger.evaluate(node=>getComputedStyle(node).color),await page.evaluate(()=>{const probe=document.createElement('span');probe.style.color='var(--muted)';document.body.append(probe);const value=getComputedStyle(probe).color;probe.remove();return value;}),'The width icon uses the muted secondary-action colour');
  const original=await width(divider);
  await divider.click();assert.equal(await width(divider),original);await expect(page.locator('dialog[open],.table-width-popover')).toHaveCount(0);
  await page.evaluate(()=>{window.widthDialogs=0;window.widthObserver=new MutationObserver(records=>{for(const record of records)for(const node of record.addedNodes)if(node.nodeName==='DIALOG')window.widthDialogs++;});window.widthObserver.observe(document.body,{childList:true});});
  await divider.dblclick();assert.equal(await page.evaluate(()=>window.widthDialogs),0,'Double-click never creates even a transient dialog');
  const fitted=await width(divider);
  await column.hover();await expect(trigger).toHaveCSS('opacity','1');
  const targets=await column.evaluate(node=>['.table-sort','.table-column-width','.import-column-resize'].map(selector=>{const rect=node.querySelector(selector).getBoundingClientRect();return {left:rect.left,right:rect.right,width:rect.width,height:rect.height};}));
  assert.ok(targets[0].right<=targets[1].left&&targets[1].right<=targets[2].left);assert.ok(targets[1].width>=24&&targets[1].height>=24&&targets[2].width>=24);
  await trigger.tap();const dialog=widthDialog(page),input=dialog.locator('input');await expect(input).toBeFocused();
  assert.ok(Math.abs(Number(await input.inputValue())-await width(divider))<=1,'Numeric field reports the effective width');
  const minimum=Number(await input.getAttribute('min')),maximum=Number(await input.getAttribute('max'));
  const paragraphs=dialog.locator('p.dialog-description');await expect(paragraphs).toHaveCount(2);
  const texts=await paragraphs.allInnerTexts(),name=await column.locator('.table-sort > span').first().textContent();
  assert.ok(texts[0].startsWith(name+':')&&texts[1].includes(String(minimum))&&texts[1].includes(String(maximum))&&!texts.join('').includes('\n'),JSON.stringify(texts));
  const gaps=await paragraphs.evaluateAll(nodes=>nodes.slice(1).map((node,index)=>node.getBoundingClientRect().top-nodes[index].getBoundingClientRect().bottom));
  assert.ok(gaps.every(gap=>gap>=8),'Paragraphs keep ordinary spacing '+JSON.stringify(gaps));
  assert.equal(await input.getAttribute('aria-describedby'),await paragraphs.evaluateAll(nodes=>nodes.map(node=>node.id).join(' ')));
  await input.fill(String(minimum-1));await dialog.locator('[type=submit]').click();await expect(dialog).toBeVisible();assert.ok(await input.evaluate(node=>node.validity.rangeUnderflow));
  await input.fill(String(minimum+0.5));assert.ok(await input.evaluate(node=>node.validity.stepMismatch));
  await input.fill(String(maximum+1));assert.ok(await input.evaluate(node=>node.validity.rangeOverflow));
  await input.fill(String(minimum));await page.keyboard.press('Escape');await expect(trigger).toBeFocused();
  await trigger.click();await widthDialog(page).locator('input').fill(String(maximum));await widthDialog(page).locator('.dialog-footer > .secondary').first().click();await expect(trigger).toBeFocused();
  assert.ok(Math.abs(await width(divider)-fitted)<1,'Cancel changes nothing');
  await numeric(page,divider,minimum);
  await trigger.click();await widthDialog(page).locator('input').fill(String(maximum));await widthDialog(page).locator('.table-column-fit').click();await expect(trigger).toBeFocused();assert.ok(Math.abs(await width(divider)-fitted)<1,'Fit ignores the uncommitted numeric edit');
  await trigger.click();await dialog.screenshot({path:join(runtime.directory,'..','width-modal-'+language+'.png'),animations:'disabled'});
  const footer=await dialog.locator('.dialog-footer').evaluate(node=>[...node.children].map(child=>{const rect=child.getBoundingClientRect();return {left:rect.left,right:rect.right};}));assert.ok(footer[1].left-footer[0].right>footer[2].left-footer[1].right,'Fit sits beside Confirm');
  await page.keyboard.press('Escape');
  await divider.focus();await page.keyboard.press('ArrowLeft');const narrowed=await width(divider);await drag(page,divider,-2000);assert.ok(await width(divider)>=minimum&&await width(divider)<=narrowed);
  await divider.scrollIntoViewIfNeeded();const box=await divider.boundingBox(),touch=await page.context().newCDPSession(page);
  const point={x:box.x+box.width/2,y:box.y+box.height/2};
  await touch.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[point]});
  await touch.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{...point,x:point.x-20}]});
  await touch.send('Input.dispatchTouchEvent',{type:'touchCancel',touchPoints:[]});await touch.detach();
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  await expect(table(page,'transactions-body').locator('th[aria-sort]')).toHaveCount(0);
  // Every heading still sorts independently, including the fixed ones without width controls.
  for(const key of ['date','kind','amount','description']){await heading(page,'transactions-body',key).locator('[data-table-sort]').click();await expect(heading(page,'transactions-body',key)).toHaveAttribute('aria-sort','ascending');}
  // Edit has a visible neutral hover in a highlighted row in both themes; Delete keeps its destructive hover.
  for(const theme of ['light','dark']){
   await page.evaluate(async theme=>{(await import('/theme.js')).Theme.set(theme);},theme);
   for(const [body,selector] of [['transactions-body','[data-edit]'],['planned-body','[data-plan-edit]']]){
    await page.locator('[data-view='+(body==='planned-body'?'dashboard':'transactions')+']').click();
    const edit=page.locator('#'+body+' '+selector).first();await edit.hover();
    await expect.poll(()=>edit.evaluate(node=>{const a=getComputedStyle(node).backgroundColor,b=getComputedStyle(node.closest('tr')).backgroundColor;return a!==b&&a!=='rgba(0, 0, 0, 0)';})).toBe(true);
    assert.notEqual(await edit.evaluate(node=>getComputedStyle(node).color),await page.locator('#'+body+' .danger-text').first().evaluate(node=>getComputedStyle(node).color),'Edit never looks destructive');
    await expect(edit).toHaveAccessibleName(/.+/);
    await page.locator('#'+body+' tr').first().locator('td:last-child').screenshot({path:join(runtime.directory,'..',body+'-edit-hover-'+language+'-'+theme+'.png')});
   }
  }
  await page.mouse.move(0,0);await page.locator('[data-view=transactions]').click();
  await trigger.click();await page.evaluate(async()=>{(await import('/transactions.js')).clearTransactions();});await expect(dialog).not.toBeVisible();
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Essential off-page values, dynamic fonts, deduction badges and clipped text remain readable and accessible',async()=>{
 const v=await visit(browser,{scenario:'plain',width:1920}),{page,runtime,observed}=v;
 try{
  await seed(page);await page.locator('[data-view=transactions]').click();
  const amount=heading(page,'transactions-body','amount'),amountWidth=await width(amount);
  await page.locator('#next-page').click();await expect(page.locator('#next-page')).toBeDisabled();
  const essential=await page.locator('#transactions-body td.number').evaluateAll(nodes=>nodes.map(node=>{const range=document.createRange();range.selectNodeContents(node);return {text:node.textContent,textWidth:range.getBoundingClientRect().width,available:node.clientWidth-parseFloat(getComputedStyle(node).paddingLeft)-parseFloat(getComputedStyle(node).paddingRight),whiteSpace:getComputedStyle(node).whiteSpace};}));
  assert.ok(essential.some(value=>value.text.includes('999')),JSON.stringify(essential));assert.ok(essential.every(value=>value.whiteSpace==='nowrap'&&value.textWidth<=value.available+1),JSON.stringify(essential));
  await page.locator('#previous-page').click();
  // Deduction badges hug their own content and stay inside the cell when Description is narrow.
  await page.evaluate(async()=>{
   const {state}=await import('/state.js'),{renderTransactions}=await import('/transactions.js');
   state.product_types=Object.fromEntries(Object.entries(state.product_types||{}).map(([key,value])=>[key,{...value,supports_deductions:true}]));
   const first=document.querySelector('#transactions-body [data-edit]').dataset.edit;
   state.rows=state.rows.map(row=>row.id===first?{...row,fiscal_deduction_enabled:true,fiscal_deduction_minor:999999999}:row);renderTransactions();
  });
  const badge=page.locator('#transactions-body .deduction-badge').first(),description=handle(page,'transactions-body','description');
  for(const target of [Number.MAX_SAFE_INTEGER,1]){
   await numeric(page,description,target);
   const shape=await badge.evaluate(node=>{const cell=node.closest('td'),box=node.getBoundingClientRect(),inner=cell.getBoundingClientRect(),range=document.createRange();range.selectNodeContents(node);const text=range.getBoundingClientRect();
    return {width:box.width,text:text.width,left:box.left-inner.left,right:inner.right-box.right,overflow:node.scrollWidth>node.clientWidth+1,role:node.getAttribute('role'),content:node.textContent};});
   // One line hugs its text; a wrapped badge can only take the cell's available width, never more.
   assert.ok((target===1||shape.width<=shape.text+20)&&shape.left>=0&&shape.right>=0&&!shape.overflow&&!shape.role&&shape.content.includes('9.999.999,99'),'Badge hugs and keeps its full amount '+JSON.stringify(shape));
   await badge.screenshot({path:join(runtime.directory,'..','deduction-badge-'+(target===1?'narrow':'wide')+'.png')});
  }
  await page.evaluate(async()=>{const {state}=await import('/state.js');state.rows=state.rows.map(row=>({...row,description:'W'.repeat(500),category:'Category '+ 'Long '.repeat(60),account:'Product '+ 'Long '.repeat(60)}));(await import('/transactions.js')).renderTransactions();});
  for(const selector of ['.description-text','.category-pill','.kind-label']){
   const clipped=page.locator('#transactions-body '+selector+'[role=button]').first();await expect(clipped).toBeVisible();
   await clipped.focus();await page.keyboard.press('Enter');await expect(page.locator('dialog[open] .table-full-value')).toHaveText(await clipped.textContent());await page.keyboard.press('Escape');await expect(clipped).toBeFocused();
  }
  const longDescription=page.locator('#transactions-body .description-text').first();assert.ok(await longDescription.evaluate(node=>node.clientHeight<=parseFloat(getComputedStyle(node).lineHeight)*2+1));
  const before=await geometry(page,'transactions-body');
  await page.evaluate(()=>{const style=new CSSStyleSheet();style.replaceSync('*{letter-spacing:.12em!important;word-spacing:.16em!important;line-height:1.5!important}');document.adoptedStyleSheets=[...document.adoptedStyleSheets,style];});
  await expect.poll(async()=>await width(amount)).toBeGreaterThan(amountWidth);
  const spaced=await geometry(page,'transactions-body');assertFilled(spaced,'Essential widths follow increased text spacing within the region');
  assert.ok(spaced.columns.amount.width>before.columns.amount.width,'Amount follows the actual increased text spacing');
  await page.setViewportSize({width:320,height:900});await overflow(page);await page.emulateMedia({forcedColors:'active'});
  await widthButton(description).focus();await page.keyboard.press('Enter');await widthDialog(page).screenshot({path:join(runtime.directory,'..','narrow-forced-colours-width-modal.png')});await page.keyboard.press('Escape');
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Auto-fit keeps the rendered font after pagination replaces the measured cells',async()=>{
 const v=await visit(browser,{scenario:'plain',width:2400}),{page,observed}=v;
 try{
  await seed(page);await page.locator('[data-view=transactions]').click();
  await page.evaluate(async()=>{
   const style=new CSSStyleSheet();style.replaceSync('.description-text{font:15px monospace!important}');document.adoptedStyleSheets=[...document.adoptedStyleSheets,style];
   (await import('/transactions.js')).renderTransactions();
  });
  const description=handle(page,'transactions-body','description'),range=await bounds(page,description);
  await description.dblclick();const expected=await width(description);assert.ok(expected<range.maximum,'The monospace fit is not capped');
  await handle(page,'transactions-body','category').dblclick();await page.locator('#next-page').click();await description.dblclick();
  assert.ok(Math.abs(await width(description)-expected)<1,'A cached font must survive detaching its original sample cell');
  await assertClean(page,observed);
 }finally{await v.close();}
});

// Paired fixed columns and the amount/status alignment, unsorted and with each relevant sort active.
async function pairs(page,body){
 return table(page,body).evaluate(node=>{
  const cells=[...node.tHead.rows[0].cells],find=key=>cells.find(cell=>cell.querySelector('[data-table-sort="'+key+'"]')),actions=cells.at(-1);
  const rect=element=>element.getBoundingClientRect(),textBox=element=>{const range=document.createRange();range.selectNodeContents(element);return range.getBoundingClientRect();};
  const amount=find('amount'),index=amount.cellIndex,rows=[...node.tBodies[0].rows].filter(row=>row.cells.length===cells.length);
  const status=find('status');
  return {shared:['description','category','product'].filter(key=>find(key)).map(key=>rect(find(key)).width),
   actionGroups:rows.map(row=>{const cell=row.cells[row.cells.length-1],group=cell.firstElementChild,a=rect(cell),b=rect(group);return (b.left+b.right-a.left-a.right)/2;}),
   actionHeading:(textBox(actions).left+textBox(actions).right-rect(actions).left-rect(actions).right)/2,
   dividers:cells.filter(cell=>!cell.hidden&&cell!==actions).map(cell=>{
    const divider=cell.querySelector(':scope > .import-column-resize,:scope > .table-fit-divider'),host=divider||cell,style=getComputedStyle(host,'::after');
    const x=rect(host).left+parseFloat(style.left);
    return {offset:x-rect(cell).right,colour:style.borderInlineStartColor,expected:getComputedStyle(rows[0].cells[cell.cellIndex]).borderBottomColor};
   }),date:rect(find('date')).width,actions:rect(actions).width,kind:find('kind')&&rect(find('kind')).width,amount:rect(amount).width,status:status&&rect(status).width,
   amountLabel:textBox(amount.querySelector('.table-sort > span')).right,amountValues:rows.map(row=>textBox(row.cells[index]).right),
   statusLabel:status&&(()=>{const box=textBox(status.querySelector('.table-sort > span')),cell=rect(status);return (box.left+box.right)/2-(cell.left+cell.right)/2;})(),
   statusBadges:status?rows.map(row=>{const badge=rect(row.cells[status.cellIndex].querySelector('.planned-status')),cell=rect(row.cells[status.cellIndex]);return (badge.left+badge.right)/2-(cell.left+cell.right)/2;}):[],
   clipped:rows.some(row=>[...row.querySelectorAll('.date-cell,td.number')].some(cell=>cell.scrollWidth>cell.clientWidth+1)),
   filled:Math.abs(rect(node).width-node.parentElement.clientWidth)<1};
 });
}
for(const language of ['it-IT','en-GB'])test('Paired fixed widths, amount label alignment and centred status hold in both themes and with sorting '+language,async()=>{
 const v=await visit(browser,{scenario:'plain',language,width:1600}),{page,runtime,observed}=v;
 try{
  await seed(page);
  for(const theme of ['light','dark']){
   await page.evaluate(async theme=>{(await import('/theme.js')).Theme.set(theme);},theme);
   for(const [view,body,sorts] of [['transactions','transactions-body',[null,'amount','date','kind']],['dashboard','planned-body',[null,'amount','status']]]){
    await page.locator('[data-view='+view+']').click();
    for(const key of sorts){
     if(key)await heading(page,body,key).locator('[data-table-sort]').click();
     const p=await pairs(page,body),message=body+' '+theme+' '+key+' '+JSON.stringify(p);
     assert.ok(p.filled&&!p.clipped,'Filled region and complete dates/amounts '+message);
     assert.ok(Math.abs(p.actionHeading)<1&&p.actionGroups.every(offset=>Math.abs(offset)<1),'Actions label and every button group share the actual cell centre '+message);
     assert.ok(p.dividers.every(d=>Math.abs(d.offset+1)<1&&d.colour===d.expected),'Dividers follow real cell boundaries in the table border colour '+message);
     await expect(page.locator('#transactions-reset-widths,#planned-reset-widths')).toHaveCount(0);
     assert.ok(p.amountValues.length&&p.amountValues.every(right=>Math.abs(right-p.amountLabel)<1),'Amounts end with the Amount heading text '+message);
     if(body==='transactions-body'){
      assert.ok(Math.max(...p.shared)-Math.min(...p.shared)<1,'Description, Category and Product have equal default widths '+message);
      assert.ok(Math.abs(p.date-p.actions)<1&&Math.abs(p.kind-p.amount)<1&&p.kind>p.date,'Date equals Actions; Type equals Amount and is wider '+message);
     }else{
      assert.ok(Math.abs(p.amount-p.status)<1,'Amount equals Status '+message);
      assert.ok(Math.abs(p.statusLabel)<1&&p.statusBadges.every(offset=>Math.abs(offset)<1),'Status heading and badges are centred '+message);
     }
     const shot=table(page,body);await shot.scrollIntoViewIfNeeded();await page.mouse.move(0,0);
     await page.screenshot({path:join(runtime.directory,'..','pairs-'+body+'-'+language+'-'+theme+'-'+(key||'unsorted')+'.png'),clip:await shot.evaluate(node=>{const box=node.getBoundingClientRect(),rows=node.tBodies[0].rows,last=rows[Math.min(2,rows.length-1)].getBoundingClientRect();return {x:box.x,y:box.y,width:box.width,height:last.bottom-box.y};})});
    }
   }
  }
  await overflow(page);await assertClean(page,observed);
 }finally{await v.close();}
});
