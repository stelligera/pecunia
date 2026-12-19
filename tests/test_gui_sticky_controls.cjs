'use strict';
const {settleMotion}=require('./gui_preview/motion.cjs');
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
// The pinned Dashboard keeps the forecast checkbox for keyboard users only (:focus-visible): after a mouse click a
// scripted focus() is not keyboard focus. Reach the checkbox the way a keyboard user does, backwards and forwards.
async function keyboardFocus(page,locator){
 await locator.focus();await page.keyboard.press('Shift+Tab');await page.keyboard.press('Tab');
 await expect(locator).toBeFocused();
 assert.equal(await locator.evaluate(node=>node.matches(':focus-visible')),true,'Keyboard focus is visible');
}
const {join}=require('node:path');
const {writeFileSync}=require('node:fs');
const {visit,assertClean,overflow}=require('./gui_preview/runtime.cjs');
let browser;
before(async()=>{browser=await chromium.launch();});
after(async()=>{await browser?.close();});
const region=page=>page.locator('#view-transactions .table-scroll');
const panel=page=>page.locator('#view-transactions > .table-panel');
const actions=page=>page.locator('.transaction-sticky-actions');
const head=page=>page.locator('#view-transactions thead');
const bounds=locator=>locator.evaluate(element=>{const r=element.getBoundingClientRect();return {top:r.top,bottom:r.bottom,left:r.left,right:r.right,height:r.height,width:r.width};});
const shot=(v,name)=>v.page.screenshot({path:join(v.runtime.directory,'..',name+'.png')});
const scroll=(page,top)=>page.evaluate(top=>window.scrollTo(0,top),top);
async function finishTransitions(page){
 await settleMotion(page,'dialog, .dashboard-sticky-controls, .transaction-sticky-actions, #view-transactions thead');
}
async function aligned(page){
 const pairs=await page.locator('#transactions-body').evaluate(body=>{
  const headings=[...body.closest('table').tHead.rows[0].cells].filter(e=>!e.hidden),cells=[...body.rows[0].cells].filter(e=>!e.hidden);
  return headings.map((heading,index)=>({header:heading.getBoundingClientRect().left,cell:cells[index].getBoundingClientRect().left,width:heading.getBoundingClientRect().width,cellWidth:cells[index].getBoundingClientRect().width}));
 });
 for(const pair of pairs)assert.ok(Math.abs(pair.header-pair.cell)<1&&Math.abs(pair.width-pair.cellWidth)<1,'Actual header and cell edges agree');
}
async function geometry(page){
 return page.evaluate(()=>{
  const view=document.querySelector('#view-transactions'),table=view.querySelector('table');
  const box=e=>{const r=e.getBoundingClientRect();return {top:r.top,bottom:r.bottom,left:r.left,right:r.right,height:r.height,width:r.width};};
  const region=view.querySelector('.table-scroll');
  return {scrollY,documentHeight:document.scrollingElement.scrollHeight,viewport:innerHeight,pageWidth:document.documentElement.scrollWidth,
   actions:box(view.querySelector('.transaction-sticky-actions')),title:box(view.querySelector('h1')),filters:box(view.querySelector('.filter-panel')),
   header:box(table.tHead),row:table.tBodies[0].rows[0]?box(table.tBodies[0].rows[0]):null,table:box(table),pagination:box(view.querySelector('.pagination')),
   region:{...box(region),clientHeight:region.clientHeight,scrollHeight:region.scrollHeight,scrollTop:region.scrollTop,clientWidth:region.clientWidth,scrollWidth:region.scrollWidth}};
 });
}
async function pinned(page){
 await expect(actions(page)).toHaveAttribute('data-stuck');
 await finishTransitions(page);
 await expect.poll(async()=>Math.abs((await bounds(head(page))).top-(await bounds(actions(page))).bottom)).toBeLessThan(1);
}
function natural(g){
 assert.ok(g.documentHeight>g.viewport,'The document really scrolls vertically');
 assert.ok(Math.abs(g.region.clientHeight-g.region.scrollHeight)<=1&&g.region.scrollTop===0,'There is no internal vertical table scroll');
}
for(const [language,theme] of [['it-IT','light'],['en-GB','dark']])test('Natural page scrolling pins actions and the fitting real header; dashboard compacts without losing forecast state '+language,async()=>{
 const v=await visit(browser,{scenario:'large',language,theme,width:1600,height:900}),{page}=v,observations=[];
 try{
  const controls=page.locator('.dashboard-sticky-controls'),checkbox=page.locator('#include-planned');
  await expect(checkbox).toBeVisible();await checkbox.check();
  await expect(page.locator('body')).toHaveClass(/forecast-active/);
  // Checking focuses the checkbox. Leave it before testing the ordinary hidden state; focused use is separate.
  await page.locator('#dashboard-group').focus();
  const metrics=await page.locator('#metrics').textContent();
  const top=await bounds(controls.locator('.header-actions')),card=await bounds(page.locator('#metrics'));
  const normalButtonHeights=await controls.locator('.header-actions > button').evaluateAll(buttons=>buttons.map(button=>button.getBoundingClientRect().height));
  const documentCard=card.top+await page.evaluate(()=>scrollY);
  await scroll(page,0);await shot(v,'dashboard-top');
  for(const distance of [top.top+2,600,1400]){
   await scroll(page,distance);await expect(controls).toHaveAttribute('data-stuck');await finishTransitions(page);
   await expect(checkbox).toBeHidden();await expect(checkbox).toBeChecked();
   assert.ok(Math.abs((await bounds(controls.locator('.header-actions'))).top)<1,'Actual controls pin at the viewport top');
   assert.ok((await bounds(page.locator('#dashboard-group'))).top>=5,'The focused selector outline fits inside the viewport');
   // Compact: one button row and the pinned padding above and below, nothing more. The forecast badge stays with the
   // checkbox in the ordinary controls; the outlined summary cards keep showing that planned movements are included.
   const parts=await controls.evaluate(e=>{
    const padding=parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sticky-bar-padding-block'));
    const button=e.querySelector('.header-actions > button').getBoundingClientRect().height;
    return {height:e.getBoundingClientRect().height,limit:button+2*padding+1};
   });
   assert.ok(parts.height<=parts.limit,'Pinned dashboard stays compact, without the forecast badge');
   await expect(page.locator('#forecast-note')).toBeHidden();await expect(page.locator('body')).toHaveClass(/forecast-active/);
   assert.ok(Math.abs((await bounds(page.locator('#metrics'))).top+await page.evaluate(()=>scrollY)-documentCard)<1,'Compaction preserves card flow position');
   assert.equal(await page.locator('#metrics').textContent(),metrics,'Scrolling never changes authoritative figures');
  }
  await shot(v,'dashboard-sticky');
  // Extra pinned top spacing offsets the button-height reduction, so the whole action row need not shrink.
  const compactButtonHeights=await controls.locator('.header-actions > button').evaluateAll(buttons=>buttons.map(button=>button.getBoundingClientRect().height));
  assert.ok(compactButtonHeights.every((height,index)=>height<normalButtonHeights[index]),'Pinned buttons are measurably more compact');
  assert.match(await controls.evaluate(e=>getComputedStyle(e,'::after').backgroundImage),/linear-gradient/);
  await scroll(page,0);await expect(controls).not.toHaveAttribute('data-stuck');await expect(checkbox).toBeVisible();await expect(checkbox).toBeChecked();
  await expect(page.locator('#forecast-note')).toBeVisible();
  await keyboardFocus(page,checkbox);await scroll(page,600);await expect(controls).toHaveAttribute('data-stuck');
  await expect(checkbox).toBeFocused();await expect(checkbox).toBeVisible();await expect(page.locator('#forecast-note')).toBeVisible();
  await page.keyboard.press('Space');await expect(checkbox).not.toBeChecked();
  await page.keyboard.press('Tab');
  observations.push(await page.evaluate(()=>({stage:'forecast-focus-after-tab',focus:document.activeElement.id,scrollY,
   stuck:document.querySelector('.dashboard-sticky-controls').hasAttribute('data-stuck'),checkboxFocus:document.querySelector('#include-planned').matches(':focus')})));
  // Native Tab may reveal an earlier dashboard control and leave the sticky state. Test hiding after pinning again.
  await expect(checkbox).not.toBeFocused();await finishTransitions(page);
  await scroll(page,600);await expect(controls).toHaveAttribute('data-stuck');
  await expect(checkbox).toBeHidden();
  await scroll(page,0);await expect(checkbox).toBeVisible();await expect(checkbox).not.toBeChecked();
  await page.locator('#dashboard-group').selectOption({index:1});await expect(page.locator('#dashboard-group')).not.toHaveValue('');
  await page.locator('#dashboard-group').selectOption('');
  await page.locator('[data-view=transactions]').click();await scroll(page,0);
  await expect(page.locator('#transactions-body [data-edit]')).toHaveCount(50);
  await expect(panel(page)).toHaveAttribute('data-table-fits');
  const initial=await geometry(page);observations.push({stage:'initial',...initial});natural(initial);
  for(const id of ['export','new-movement'])assert.ok(await page.locator('#'+id).evaluate(button=>{const r=button.getBoundingClientRect();return button.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));}),'Initial action hit target is clear: '+id);
  assert.ok(initial.header.top>initial.actions.bottom,'Header is not pinned before reaching the table');
  await shot(v,'movements-top');
  await scroll(page,initial.actions.top+2);await expect(actions(page)).toHaveAttribute('data-stuck');await finishTransitions(page);
  const beforeTable=await geometry(page);observations.push({stage:'before-table',...beforeTable});
  assert.ok(Math.abs(beforeTable.actions.top)<1,'Compaction does not move the native action pinning threshold');
  assert.notEqual(await actions(page).evaluate(e=>getComputedStyle(e).backgroundColor),'rgba(0, 0, 0, 0)','Pinned action bar has an opaque theme background');
  assert.ok(await page.locator('#export').evaluate(button=>{const r=button.getBoundingClientRect();return button.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));}),'The scrolling title cannot intercept a pinned action');
  await shot(v,'movements-actions-only');
  await page.locator('#export').click();await expect(page.locator('[name=export_scope]')).toBeVisible();
  await page.keyboard.press('Escape');await expect(page.locator('#export')).toBeFocused();
  assert.ok(beforeTable.header.top>beforeTable.actions.bottom+50,'Only actions pin before reaching the table');
  assert.ok(beforeTable.filters.top<initial.filters.top-50&&beforeTable.title.top<initial.title.top-50,'Title and filters scroll naturally');
  for(const distance of [initial.header.top+300,initial.header.top+1200]){
   await scroll(page,distance);await pinned(page);await aligned(page);
   const current=await geometry(page);natural(current);observations.push({stage:'header-reached',...current});
   assert.ok(current.row.top<current.header.top,'Rows pass beneath the real header');
   assert.ok(current.filters.bottom<0,'Filters and totals do not stay pinned');
   await expect(page.locator('#export')).toBeFocused();
   assert.ok(await page.locator('#export').evaluate(button=>{const r=button.getBoundingClientRect(),s=getComputedStyle(button);return r.top-parseFloat(s.outlineWidth)-parseFloat(s.outlineOffset)>=0;}),'The entire keyboard focus outline stays inside the viewport');
  }
  await shot(v,'movements-sticky');
  await page.locator('#view-transactions [data-table-sort=amount]').click();
  await expect(page.locator('#view-transactions th[aria-sort]')).toHaveAttribute('aria-sort','ascending');
  await pinned(page);
  const description=page.locator('#view-transactions th:has([data-table-sort=description])'),widthButton=description.locator('.table-column-width');
  await widthButton.focus();await page.keyboard.press('Enter');await expect(page.locator('#table-column-width-dialog input')).toBeFocused();
  await page.keyboard.press('Escape');await expect(widthButton).toBeFocused();
  const control=await bounds(widthButton);assert.ok(control.top>=(await bounds(actions(page))).bottom,'Width dialog trigger remains uncovered');
  await description.locator('.import-column-resize').focus();await page.keyboard.press('ArrowRight');await aligned(page);
  await description.locator('.import-column-resize').dblclick();await aligned(page);
  await expect(page.locator('#view-transactions th[aria-sort]')).toHaveAttribute('aria-sort','ascending');
  await expect(panel(page)).toHaveAttribute('data-table-fits');
  await page.locator('#toggle-bulk').click();await page.locator('#transactions-body [data-bulk-id]').nth(15).check();
  await expect(page.locator('#bulk-selection-count')).toContainText('1');
  const edit=page.locator('#transactions-body [data-edit]').last();await edit.focus();
  const editBox=await bounds(edit);assert.ok(editBox.top>=(await bounds(head(page))).bottom&&editBox.bottom<=900,'Native focus reaches the row without sticky overlap');
  await page.keyboard.press('Enter');await expect(page.locator('#edit-dialog')).toBeVisible();
  await page.keyboard.press('Escape');await expect(edit).toBeFocused();
  await page.locator('#next-page').focus();await page.keyboard.press('Enter');await expect(page.locator('#page-label')).toContainText('2');
  await page.locator('#filter-search').fill('No synthetic match');await expect(page.locator('#transactions-body [data-edit]')).toHaveCount(0);
  await expect(page.locator('#view-transactions thead')).toHaveCount(1);
  await expect(page.locator('#bulk-selection-count')).toContainText('0');
  await page.locator('#reset-filters').click();await expect(page.locator('#transactions-body [data-edit]')).toHaveCount(50);
  await scroll(page,100000);await pinned(page);await aligned(page);
  const end=await geometry(page);observations.push({stage:'document-end',...end});natural(end);
  assert.ok(end.pagination.top>=end.header.bottom,'Real header does not cover pagination');
  await shot(v,'movements-end');
  // Additional flow content lets the real table end pass the sticky threshold, exposing orphan-header defects.
  await page.evaluate(()=>{const spacer=document.createElement('div');spacer.style.height='1000px';spacer.setAttribute('aria-hidden','true');document.querySelector('#view-transactions').append(spacer);});
  await scroll(page,end.table.bottom+end.scrollY-20);await finishTransitions(page);
  const afterTable=await geometry(page);observations.push({stage:'past-table-end',...afterTable});
  assert.ok(afterTable.header.bottom<=afterTable.table.bottom+1&&afterTable.header.top<afterTable.actions.bottom-1,'Real header stops at its own table end');
  await overflow(page);await assertClean(page,v.observed);
 }finally{
  observations.push(await page.evaluate(()=>({stage:'final-focus-state',focus:document.activeElement.id,scrollY,
   roomy:document.querySelector('main').hasAttribute('data-roomy-viewport'),stuck:document.querySelector('.dashboard-sticky-controls').hasAttribute('data-stuck')})));
  writeFileSync(join(v.runtime.directory,'..','geometry.json'),JSON.stringify(observations,null,2)+'\n');await v.close();
 }
});

test('Compact, short and CSS-zoom layouts keep natural page flow and keyboard access',async()=>{
 for(const [width,height,zoom] of [[320,844,1],[768,900,1],[1600,600,1],[1600,900,2]]){
  const v=await visit(browser,{scenario:'large',language:'en-GB',theme:'dark',width,height}),{page}=v;
  try{
   if(zoom!==1)await page.evaluate(zoom=>{document.body.style.zoom=zoom;},zoom);
   await page.locator('[data-view=transactions]').click();
   await expect(page.locator('main')).not.toHaveAttribute('data-roomy-viewport');
   const first=await bounds(head(page));await scroll(page,600);
   assert.ok((await bounds(head(page))).top<first.top-300,'Header stays in normal flow');
   assert.equal(await actions(page).evaluate(e=>getComputedStyle(e).position),'static');
   natural(await geometry(page));
   await page.locator('#next-page').focus();await page.keyboard.press('Shift+Tab');await page.keyboard.press('Tab');
   await expect(page.locator('#next-page')).toBeFocused();await page.keyboard.press('Enter');await expect(page.locator('#page-label')).toContainText('2');
   await page.locator('#new-movement').click();await expect(page.locator('#edit-dialog')).toBeVisible();
   await page.keyboard.press('Escape');await expect(page.locator('#new-movement')).toBeFocused();
   await overflow(page);await shot(v,'compact-'+width+'-'+height+'-'+zoom);
   await page.locator('[data-view=dashboard]').click();await scroll(page,600);
   await expect(page.locator('.dashboard-sticky-controls')).not.toHaveAttribute('data-stuck');
   await expect(page.locator('#include-planned')).toBeVisible();
   await page.locator('#include-planned').check();await expect(page.locator('#include-planned')).toBeChecked();
   await overflow(page);await shot(v,'compact-dashboard-'+width+'-'+height+'-'+zoom);await assertClean(page,v.observed);
  }finally{await v.close();}
 }
});

test('Actual horizontal overflow releases the real header and restores pinning after fit, resize and zoom',async()=>{
 for(const [width,spacing] of [[1100,false],[1280,true]]){
  const v=await visit(browser,{scenario:'large',language:'it-IT',width,height:900}),{page}=v,observations=[];
  try{
   await page.locator('[data-view=transactions]').click();
   if(spacing){
    await page.evaluate(()=>{globalThis.spacingSheet=new CSSStyleSheet();spacingSheet.replaceSync('*{letter-spacing:.12em!important;word-spacing:.16em!important}');document.adoptedStyleSheets=[...document.adoptedStyleSheets,spacingSheet];});
    await page.locator('[data-view=dashboard]').click();await page.locator('[data-view=transactions]').click();
   }
   await expect(panel(page)).not.toHaveAttribute('data-table-fits');
   assert.ok(await region(page).evaluate(e=>e.scrollWidth>e.clientWidth),'Genuine horizontal overflow');
   const initial=await geometry(page);await scroll(page,initial.header.top+400);
   await expect(actions(page)).toHaveAttribute('data-stuck');
   assert.ok((await bounds(head(page))).bottom<0,'Overflowing table header scrolls out normally');
   await region(page).evaluate(e=>{e.scrollLeft=400;});assert.ok(await region(page).evaluate(e=>e.scrollLeft>0));
   await aligned(page);natural(await geometry(page));await overflow(page);await shot(v,'horizontal-'+width);
   observations.push({stage:'horizontal',...await geometry(page)});
   await page.setViewportSize({width:1920,height:1200});
   await expect(panel(page)).toHaveAttribute('data-table-fits');
   await pinned(page);await aligned(page);
   const description=page.locator('#view-transactions th:has([data-table-sort=description])');
   await description.locator('.import-column-resize').focus();await page.keyboard.press('ArrowRight');
   await expect(panel(page)).toHaveAttribute('data-table-fits');await aligned(page);
   await description.locator('.table-column-width').click();await expect(page.locator('#table-column-width-dialog input')).toBeFocused();
   await page.locator('#table-column-width-dialog .dialog-footer button[aria-label]').click();
   await expect(description.locator('.table-column-width')).toBeFocused();
   await expect(panel(page)).toHaveAttribute('data-table-fits');
   // Native focus restoration may scroll the real header into ordinary flow. Reach its threshold again.
   const restored=await geometry(page);await scroll(page,restored.scrollY+restored.header.top+200);await pinned(page);
   await page.evaluate(()=>{document.body.style.zoom='2';});
   await expect(page.locator('main')).not.toHaveAttribute('data-roomy-viewport');
   assert.notEqual(await head(page).evaluate(e=>getComputedStyle(e).position),'sticky');
   await overflow(page);
   await page.evaluate(()=>{document.body.style.zoom='';});
   await expect(page.locator('main')).toHaveAttribute('data-roomy-viewport');await expect(panel(page)).toHaveAttribute('data-table-fits');
   await page.setViewportSize({width,height:900});await expect(panel(page)).not.toHaveAttribute('data-table-fits');
   await region(page).evaluate(e=>{e.scrollLeft=400;});await aligned(page);await overflow(page);
   observations.push({stage:'restored-horizontal',...await geometry(page)});
   await assertClean(page,v.observed);
  }finally{writeFileSync(join(v.runtime.directory,'..','geometry.json'),JSON.stringify(observations,null,2)+'\n');await v.close();}
 }
});

test('Natural flow keeps date errors reachable, respects reduced motion and scrolls from the keyboard',async()=>{
 const v=await visit(browser,{scenario:'large',language:'en-GB',width:1600,height:900}),{page}=v;
 try{
  await page.emulateMedia({reducedMotion:'reduce'});await page.locator('[data-view=transactions]').click();await page.locator('#toggle-bulk').click();
  for(const id of ['filter-from','filter-to']){
   const field=page.locator('#'+id);await field.fill('2200-01-01');await field.focus();await page.locator('#filter-search').click();
   await expect(field).toHaveAttribute('aria-invalid','true');
  }
  await scroll(page,1000);await expect(actions(page)).toHaveAttribute('data-stuck');
  assert.equal(await actions(page).evaluate(e=>getComputedStyle(e,'::after').transitionDuration),'0s');
  await page.locator('#export').click();await expect(page.locator('#filter-from')).toBeFocused();
  assert.equal(await page.locator('dialog[open]').count(),0,'Invalid dates still refuse export');
  const field=await bounds(page.locator('#filter-from'));
  assert.ok(field.top>=(await bounds(actions(page))).bottom&&field.bottom<=900,'Focused date and feedback stay reachable');
  natural(await geometry(page));await page.setViewportSize({width:1600,height:600});
  await expect(page.locator('main')).not.toHaveAttribute('data-roomy-viewport');
  await page.setViewportSize({width:1600,height:900});await expect(page.locator('main')).toHaveAttribute('data-roomy-viewport');
  await page.locator('#reset-filters').click();await expect(page.locator('#filter-from')).not.toHaveAttribute('aria-invalid');
  await scroll(page,0);await page.locator('#view-transactions [data-table-sort=date]').focus();
  const before=await page.evaluate(()=>scrollY);await page.keyboard.press('PageDown');
  await expect.poll(()=>page.evaluate(()=>scrollY)).toBeGreaterThan(before);natural(await geometry(page));
  await shot(v,'validation-keyboard');await assertClean(page,v.observed);
 }finally{await v.close();}
});

test('Dashboard returns from compact pinning without a generated layer covering the forecast context',async()=>{
 const records=[];
 for(const theme of ['light','dark']){
  const v=await visit(browser,{scenario:'large',language:'it-IT',theme,width:1920,height:1080}),{page}=v;
  try{
   const controls=page.locator('.dashboard-sticky-controls'),checkbox=page.locator('#include-planned');
   const measure=()=>controls.evaluate(e=>{
    const r=e.getBoundingClientRect(),actions=e.querySelector('.header-actions'),buttons=[...actions.querySelectorAll(':scope > button')];
    const note=document.querySelector('#dashboard-scope-note'),range=document.createRange();range.selectNodeContents(note);
    const text=range.getBoundingClientRect(),after=getComputedStyle(e,'::after');
    return {scrollY,stuck:e.hasAttribute('data-stuck'),bottom:r.bottom,groupHeight:r.height,
     controlsTop:actions.getBoundingClientRect().top,buttonTop:buttons[0].getBoundingClientRect().top,
     gap:parseFloat(getComputedStyle(actions).gap),padding:parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sticky-bar-padding-block')),buttonHeights:buttons.map(b=>b.getBoundingClientRect().height),
     transition:getComputedStyle(buttons[0]).transitionDuration,noteTop:text.top,noteBottom:text.bottom,
     metricsTop:document.querySelector('#metrics').getBoundingClientRect().top+scrollY,
     after:{content:after.content,opacity:after.opacity,height:after.height,background:after.backgroundImage}};
   });
   for(const checked of [false,true]){
    await checkbox.setChecked(checked);await page.locator('#dashboard-group').focus();await finishTransitions(page);
    const initial=await measure(),figures=await page.locator('#metrics').textContent();
    for(let cycle=0;cycle<2;cycle++){
     await scroll(page,1400);await expect(controls).toHaveAttribute('data-stuck');await finishTransitions(page);
     const pinned=await measure();
     await expect(checkbox).toBeHidden();assert.equal(await checkbox.isChecked(),checked);
     if(!checked&&cycle===0)await page.screenshot({path:join(v.runtime.directory,'..',theme+'-sticky.png'),clip:{x:280,y:0,width:1600,height:220}});
     await scroll(page,0);await expect(controls).not.toHaveAttribute('data-stuck');
     // Freeze a genuine outgoing pseudo transition if one exists: it must never paint in ordinary flow.
     await controls.evaluate(e=>{for(const a of e.getAnimations({subtree:true}))if(a.effect.pseudoElement==='::after'){a.pause();a.currentTime=0;}});
     const returned=await measure();records.push({theme,checked,cycle,initial,pinned,returned});
     assert.equal(returned.after.content,'none','Ordinary flow has no outgoing decorative layer over the note');
     assert.ok(returned.noteTop>=returned.bottom,'The actual controls and reserve do not cover the note text');
     if(!checked&&cycle===0)await page.screenshot({path:join(v.runtime.directory,'..',theme+'-return.png'),clip:{x:280,y:120,width:1600,height:240}});
     await finishTransitions(page);await expect(checkbox).toBeVisible();assert.equal(await checkbox.isChecked(),checked);
     const normal=await measure();
     assert.ok(pinned.padding>0&&Math.abs(pinned.buttonTop-pinned.padding)<1,'Pinned top spacing matches the pinned bar padding token');
     assert.ok(pinned.buttonHeights.every(height=>height>=36),'Compact controls keep their existing target size');
     assert.ok(pinned.buttonTop>=5,'The complete focus outline remains inside the viewport');
     assert.ok(Math.abs(normal.metricsTop-initial.metricsTop)<1,'Returning restores the original content geometry');
     assert.deepEqual(normal.buttonHeights,initial.buttonHeights,'Normal control dimensions stay unchanged');
     assert.equal(normal.transition,initial.transition,'Control transitions are preserved');
     assert.equal(await page.locator('#metrics').textContent(),figures,'Scrolling preserves financial figures');
    }
   }
   await keyboardFocus(page,checkbox);await scroll(page,1400);await expect(controls).toHaveAttribute('data-stuck');
   await expect(checkbox).toBeVisible();await expect(checkbox).toBeFocused();
   await scroll(page,0);await expect(controls).not.toHaveAttribute('data-stuck');await expect(checkbox).toBeFocused();
   await page.emulateMedia({reducedMotion:'reduce'});
   assert.equal(await controls.evaluate(e=>getComputedStyle(e,'::after').transitionDuration),'0s');
   await assertClean(page,v.observed);
  }finally{
   writeFileSync(join(v.runtime.directory,'..','refinement-geometry.json'),JSON.stringify(records,null,2)+'\n');await v.close();
  }
 }
});

