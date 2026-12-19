/* Native CSS, palette, footer and focused WCAG contracts use synthetic runtimes only. */
'use strict';
const {settleMotion}=require('./gui_preview/motion.cjs');
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {visit,assertClean,overflow,artifactDirectory}=require('./gui_preview/runtime.cjs');
let browser;before(async()=>{browser=await chromium.launch();});after(async()=>{await browser?.close();});
// WCAG sRGB relative luminance, without rounding an insufficient value up to AA.
function colorChecks(){
 const root=getComputedStyle(document.documentElement),probe=document.createElement('span');document.body.append(probe);
 const rgb=value=>{probe.style.color=value;return getComputedStyle(probe).color.match(/[\d.]+/g).map(Number).slice(0,3);};
 const lum=c=>c.map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;}).reduce((n,v,i)=>n+v*[.2126,.7152,.0722][i],0);
 const ratio=(a,b)=>{a=lum(a);b=lum(b);return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);};
 const pairs=[['--status-inactive-text','--status-inactive-bg',4.5]];
 for(const prefix of ['product-checking','product-cash','product-prepaid','product-wallet','info','error','warning','success','unclassified','budget-neutral','budget-good','budget-over'])pairs.push(['--'+prefix+'-text','--'+prefix+'-bg',4.5]);
 for(const name of ['--focus-ring','--control-border','--input-border','--chart-income','--chart-expense','--chart-deduction'])pairs.push([name,'--surface',3]);
 for(const name of ['--input-border','--focus-ring'])pairs.push([name,'--input-bg',3],[name,'--paper',3]);
 for(const name of ['--ink','--muted','--label-text'])pairs.push([name,'--dialog-bg',4.5]);
 for(const name of ['--input-border','--focus-ring'])pairs.push([name,'--dialog-bg',3]);
 for(const name of ['--category-bar','--category-bar-secondary','--category-bar-tertiary'])pairs.push([name,'--surface-track',3]);
 const results=pairs.map(([foreground,background,minimum])=>({foreground,background,minimum,ratio:ratio(rgb(root.getPropertyValue(foreground)),rgb(root.getPropertyValue(background)))}));
 probe.remove();return results;
}
function visibleTextChecks(){
 const parse=s=>{const p=s.match(/[\d.]+/g)?.map(Number);return p?[...p.slice(0,3),p[3]??1]:null;};
 const blend=(a,b)=>a.slice(0,3).map((v,i)=>v*a[3]+b[i]*(1-a[3]));
 const lum=c=>c.map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;}).reduce((n,v,i)=>n+v*[.2126,.7152,.0722][i],0);
 const walk=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT),failures=[];
 while(walk.nextNode()){
  const node=walk.currentNode,e=node.parentElement;if(!e||!node.textContent.trim()||e.closest('script,style,[hidden],:disabled,[aria-disabled=true]')||!e.getClientRects().length)continue;
  const style=getComputedStyle(e);if(style.visibility!=='visible')continue;
  const backgrounds=[];
  let excluded=false;
  for(let parent=e;parent;parent=parent.parentElement){const s=getComputedStyle(parent);if(Number(s.opacity)!==1||s.backgroundImage!=='none'){excluded=true;break;}backgrounds.push(s.backgroundColor);}
  if(excluded)continue;
  let bg=[255,255,255];for(const value of backgrounds.reverse())bg=blend(parse(value),bg);
  const a=lum(blend(parse(style.color),bg)),b=lum(bg),value=(Math.max(a,b)+.05)/(Math.min(a,b)+.05),large=parseFloat(style.fontSize)>=24||parseFloat(style.fontSize)>=18.6667&&Number(style.fontWeight)>=700;
  if(value<(large?3:4.5))failures.push({id:e.id,classes:e.className,text:node.textContent.trim().slice(0,45),ratio:value});
 }
 return failures;
}

test('CSS palette: native text, semantic states, controls and essential chart colors meet their AA thresholds',{timeout:120000},async()=>{
 const v=await visit(browser,{scenario:'plain',width:1440,height:1000}),{page,runtime,observed}=v,out=artifactDirectory('css-contrast'),results={};
 try{
  const before=await runtime.control('ORACLE','oracle');
  for(const theme of ['light','dark']){
   await page.evaluate(async theme=>(await import('/theme.js')).Theme.set(theme),theme);await page.evaluate(()=>document.fonts.ready);
   const pairs=await page.evaluate(colorChecks);assert.deepEqual(pairs.filter(pair=>pair.ratio<pair.minimum),[],JSON.stringify(pairs.filter(pair=>pair.ratio<pair.minimum)));results[theme]=pairs;
   for(const route of ['dashboard','transactions','import','settings']){await page.locator('[data-view='+route+']').click();await expect(page.locator('.view:not([hidden])')).toBeVisible();await expect(page.locator('.sidebar')).toBeVisible();await settleMotion(page,'.view:not([hidden]), .sidebar');assert.deepEqual(await page.evaluate(visibleTextChecks),[],theme+'/'+route);}
   const search=page.locator('#category-search');
   await search.fill('No synthetic category matches');
   await expect(page.locator('#category-search-status')).toBeVisible();
   await expect(page.locator('#category-search-delete-scope')).toHaveClass('sr-only');
   assert.deepEqual(await page.evaluate(visibleTextChecks),[],theme+'/category-search');
   await page.locator('#clear-category-search').click();
   await page.locator('.sidebar-bottom').screenshot({path:path.join(out,'footer-'+theme+'.png')});
  }
  await page.locator('[data-view=transactions]').click();await page.keyboard.press('Tab');await page.locator('#new-movement').focus();await expect(page.locator('#new-movement')).toBeFocused();
  assert.ok(await page.locator('#new-movement').evaluate(node=>node.matches(':focus-visible')&&parseFloat(getComputedStyle(node).outlineWidth)>=2));
  await page.locator('#new-movement').click();
  await page.locator('#edit-dialog .dialog-footer').scrollIntoViewIfNeeded();
  await expect(page.locator('#edit-dialog [type=submit]')).toBeInViewport();
  await page.keyboard.press('Escape');
  await expect(page.locator('#new-movement')).toBeFocused();
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await assertClean(page,observed);fs.writeFileSync(path.join(out,'ratios.json'),JSON.stringify(results,null,2)+'\n',{flag:'wx'});
 }finally{await v.close();}
});

test('Inactive import badges use the measured semantic palette in both themes',{timeout:120000},async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  // Import once through the real consent flow; rereading the same bytes produces the actual existing-row badge.
  const file={name:'synthetic-inactive.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.23;Synthetic inactive badge;EUR\n')};
  const preview=async()=>{
   await page.locator('#import-file').setInputFiles(file);
   await expect(page.locator('#custom-mapping-panel')).toBeVisible();
   await page.selectOption('#custom-date-format','ymd');await page.selectOption('#custom-decimal','dot');
   for(const [field,column] of Object.entries({date:'1',amount:'2',description:'3',currency:'4'}))await page.selectOption('#custom-map-'+field,column);
   await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(1);
  };
  await page.locator('[data-view=import]').click();await preview();
  await page.locator('#confirm-import').click();await expect(page.locator('#delete-confirm-dialog')).toBeVisible();
  await page.locator('#accept-delete-confirm').click();await expect(page.locator('#import-done')).toBeVisible();
  const before=await runtime.control('ORACLE','oracle');
  await page.locator('#import-another').click();await preview();
  const badge=page.locator('#preview-body .status-badge[data-status=not_executable]');
  await expect(badge).toHaveCount(1);await expect(badge).toBeVisible();
  await expect(page.locator('#preview-body [data-file-select]')).toBeDisabled();
  await expect(page.locator('#confirm-import')).toBeDisabled();
  for(const theme of ['light','dark']){
   await page.evaluate(async theme=>(await import('/theme.js')).Theme.set(theme),theme);
   await expect(page.locator('.sidebar')).toBeVisible();
   await settleMotion(page,'#preview-body, .sidebar');
   const pairs=await page.evaluate(colorChecks);
   const inactive=pairs.filter(pair=>pair.foreground==='--status-inactive-text'&&pair.background==='--status-inactive-bg');
   assert.equal(inactive.length,1);assert.equal(inactive[0].minimum,4.5);
   assert.deepEqual(inactive.filter(pair=>pair.ratio<pair.minimum),[],theme+'/inactive tokens');
   const colours=await badge.evaluate(node=>{
    const probe=document.createElement('span');node.append(probe);
    probe.style.color='var(--status-inactive-text)';probe.style.backgroundColor='var(--status-inactive-bg)';
    const actual=getComputedStyle(node),expected=getComputedStyle(probe);
    const result={actual:[actual.color,actual.backgroundColor],expected:[expected.color,expected.backgroundColor]};probe.remove();return result;
   });
   assert.deepEqual(colours.actual,colours.expected,theme+'/rendered inactive badge');
   assert.deepEqual(await page.evaluate(visibleTextChecks),[],theme+'/inactive preview');
  }
  await page.locator('#cancel-preview').click();
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await assertClean(page,observed);
 }finally{await v.close();}
});

for(const language of ['it-IT','en-GB'])test('CSS reflow, text spacing, four-line footer and modal focus '+language,{timeout:120000},async()=>{
 const v=await visit(browser,{scenario:'plain',language,width:1440,height:1000}),{page,observed}=v,out=artifactDirectory('css-reflow-'+language.toLowerCase());
 try{
  await page.evaluate(()=>document.fonts.ready);
  for(const theme of ['light','dark']){
   await page.evaluate(async theme=>(await import('/theme.js')).Theme.set(theme),theme);
   const footer=page.locator('.sidebar-bottom');await footer.scrollIntoViewIfNeeded();
   assert.ok(await footer.evaluate(node=>{const children=[...node.children],s=getComputedStyle(node),a=node.getBoundingClientRect(),b=node.closest('.sidebar').getBoundingClientRect();return children.length===4&&children.every(child=>Math.abs(child.getBoundingClientRect().height-parseFloat(s.lineHeight))<1)&&Math.abs(a.left-b.left-(b.right-a.right))<=1&&Math.abs(parseFloat(s.lineHeight)/parseFloat(s.fontSize)-1.6)<.01;}),'Four logical footer lines use uniform rhythm and symmetric inset');
   await expect(footer.locator('a')).toHaveText(language==='it-IT'?'GNU GPL v3 o successiva':'GNU GPL v3 or later');await expect(footer.locator('a')).toHaveCSS('text-decoration-line','underline');
   for(const width of [320,390,640,1280]){
    await page.setViewportSize({width,height:900});
    for(const route of ['dashboard','transactions','import','settings']){await page.locator('[data-view='+route+']').click();await overflow(page);}
   }
   await page.setViewportSize({width:320,height:900});
   // These simultaneous user overrides are a test, never product defaults.
   await page.evaluate(()=>{const sheet=new CSSStyleSheet();sheet.replaceSync('*{line-height:1.5!important;letter-spacing:.12em!important;word-spacing:.16em!important}p{margin-block-end:2em!important}.sidebar-bottom,.sidebar-bottom *{line-height:1.6!important}');document.adoptedStyleSheets=[sheet];});
   for(const route of ['dashboard','transactions','import','settings']){await page.locator('[data-view='+route+']').click();await overflow(page);}
   await footer.locator('a').scrollIntoViewIfNeeded();
   await expect(footer.locator('a')).toBeInViewport();
   await footer.locator('a').focus();
   await expect(footer.locator('a')).toBeFocused();
   await page.screenshot({path:path.join(out,'text-spacing-320-'+theme+'.png')});
   await page.locator('[data-view=transactions]').click();
   await page.locator('#new-movement').click();
   await page.locator('#edit-dialog .dialog-footer').scrollIntoViewIfNeeded();
   await expect(page.locator('#edit-dialog [type=submit]')).toBeInViewport();
   await overflow(page);
   await page.screenshot({path:path.join(out,'modal-text-spacing-320-'+theme+'.png')});
   await page.keyboard.press('Escape');
   await expect(page.locator('#new-movement')).toBeFocused();
   await page.evaluate(()=>document.adoptedStyleSheets=[]);
   await page.setViewportSize({width:640,height:1000});
   await page.evaluate(()=>document.documentElement.style.zoom='2');
   await overflow(page);
   await page.locator('#new-movement').click();
   await page.locator('#edit-dialog .dialog-footer').scrollIntoViewIfNeeded();
   await expect(page.locator('#edit-dialog [type=submit]')).toBeInViewport();
   await page.keyboard.press('Escape');
   await page.evaluate(()=>document.documentElement.style.zoom='');
   await page.setViewportSize({width:1440,height:1000});
  }
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Avatar crop has equivalent single-click and keyboard steps without writing profile data',{timeout:120000},async()=>{
 const v=await visit(browser,{scenario:'empty',width:390,height:844}),{page,observed}=v,out=artifactDirectory('avatar-pointer');
 try{
  const png=await page.evaluate(async()=>{const canvas=new OffscreenCanvas(256,256),ctx=canvas.getContext('2d');ctx.fillStyle='#215a44';ctx.fillRect(0,0,128,256);ctx.fillStyle='#d5b16b';ctx.fillRect(128,0,128,256);return [...new Uint8Array(await(await canvas.convertToBlob({type:'image/png'})).arrayBuffer())];});
  await page.locator('.definitive-access input[type=file]').setInputFiles({name:'synthetic-avatar.png',mimeType:'image/png',buffer:Buffer.from(png)});
  const canvas=page.locator('.avatar-crop');
  await expect(canvas).toBeVisible();
  const dialog=page.locator('dialog[open]');
  await dialog.locator('[name=avatar_zoom]').fill('2');
  const initial=await canvas.evaluate(node=>node.toDataURL());
  await dialog.locator('[data-crop-move=right]').click();
  const shifted=await canvas.evaluate(node=>node.toDataURL());
  assert.notEqual(shifted,initial);
  await dialog.locator('[data-crop-move=left]').click();
  assert.equal(await canvas.evaluate(node=>node.toDataURL()),initial);
  await canvas.focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(await canvas.evaluate(node=>node.toDataURL()),shifted);
  for(const button of await dialog.locator('[data-crop-move]').all())assert.ok(await button.evaluate(node=>node.getBoundingClientRect().width>=24&&node.getBoundingClientRect().height>=24));
  await overflow(page);
  await page.screenshot({path:path.join(out,'crop-pointer-controls.png')});
  await page.keyboard.press('Escape');
  assert.equal(observed.calls.filter(call=>call.path==='/api/public/profiles/create').length,0);
  await assertClean(page,observed);
 }finally{await v.close();}
});


test('Import column widths: width button, drag, arrows and double-click fit preserve mappings and data in IT/EN',{timeout:120000},async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language,width:language==='it-IT'?1440:390,height:900,hasTouch:true}),{page,runtime,observed}=v,out=artifactDirectory('column-width-'+language.toLowerCase());
  try{
   await page.evaluate(async theme=>(await import('/theme.js')).Theme.set(theme),language==='it-IT'?'light':'dark');
   const before=await runtime.control('ORACLE','oracle');
   const file={name:'synthetic-columns.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;30.00;Synthetic width check;USD\n')};
   await page.locator('[data-view=import]').click();await page.locator('#import-file').setInputFiles(file);await expect(page.locator('#custom-sample-head th')).toHaveCount(4);
   const head=page.locator('#custom-sample-head'),handle=head.locator('.import-column-resize').first(),button=head.locator('.table-column-width').first(),cell=head.locator('th').first();
   // The data are the text of the real cells. A user-sized table also draws a decorative filler cell after the last
   // column (CSS only, outside the accessibility tree), which layout-based innerText would count as one more cell.
   const sampleCells=()=>page.locator('#custom-sample-body td').allTextContents();
   const originalText=await sampleCells();
   const mappings=await page.locator('#custom-mapping-panel select').evaluateAll(nodes=>nodes.map(node=>[node.id,node.value]));
   await handle.scrollIntoViewIfNeeded();const box=await handle.boundingBox(),initial=(await cell.boundingBox()).width;
   await page.mouse.move(box.x+box.width/2,box.y+box.height/2);await page.mouse.down();await page.mouse.move(box.x+box.width/2+32,box.y+box.height/2);await page.mouse.up();
   await expect(page.locator('#table-column-width-dialog')).toHaveCount(0);
   assert.ok(Math.abs((await cell.boundingBox()).width-initial-32)<1,'Dragging keeps its original delta and does not open a dialog');
   const dragged=(await cell.boundingBox()).width;
   await handle.click();await handle.tap();
   await expect(page.locator('#table-column-width-dialog')).toHaveCount(0);
   assert.ok(Math.abs((await cell.boundingBox()).width-dragged)<1,'A click or tap on the divider changes nothing and opens no dialog');
   await handle.focus();
   const start=(await cell.boundingBox()).width;
   await page.keyboard.press('ArrowRight');
   assert.ok(Math.abs((await cell.boundingBox()).width-start-16)<1,'Arrow resizing remains 16 CSS px');
   await page.keyboard.press('Enter');await expect(page.locator('#table-column-width-dialog')).toHaveCount(0);
   await button.focus();await page.keyboard.press('Enter');const dialog=page.locator('#table-column-width-dialog'),input=dialog.locator('[name=column_width]');await expect(input).toBeFocused();
   await expect(dialog.locator('.table-column-fit')).toBeVisible();
   await input.fill('47');await dialog.locator('[type=submit]').click();await expect(dialog).toBeVisible();assert.equal(await input.evaluate(node=>node.validity.rangeUnderflow),true);
   await input.fill('48.5');assert.equal(await input.evaluate(node=>node.validity.stepMismatch),true);
   await input.fill('9007199254740992');
   await dialog.locator('[type=submit]').click();
   await expect(dialog).toBeVisible();
   assert.equal(await input.evaluate(node=>node.validity.rangeOverflow),true,'Native maximum explains the safe-integer limit');
   await input.fill('192');
   await dialog.locator('[type=submit]').click();
   await expect(dialog).toHaveCount(0);
   await expect(button).toBeFocused();
   assert.ok(Math.abs((await cell.boundingBox()).width-192)<1,'Numeric confirmation reuses column resize');
   await button.tap();
   await expect(input).toBeFocused();
   await input.fill('240');
   await page.keyboard.press('Escape');
   await expect(dialog).toHaveCount(0);
   await expect(button).toBeFocused();
   assert.ok(Math.abs((await cell.boundingBox()).width-192)<1,'Escape preserves the current width');
   await button.click();
   await input.fill('260');
   await dialog.locator('.dialog-footer .secondary').first().click();
   await expect(button).toBeFocused();
   assert.ok(Math.abs((await cell.boundingBox()).width-192)<1,'Cancel preserves the current width');
   // Fit, from the dialog or by double-clicking the divider, gives the same width: the column's widest text.
   await button.click();await dialog.locator('.table-column-fit').click();await expect(dialog).toHaveCount(0);
   const fitted=(await cell.boundingBox()).width;
   assert.ok(fitted<192,'Fit narrows the wide column to its content: '+fitted);
   await handle.dblclick();await expect(dialog).toHaveCount(0);
   assert.ok(Math.abs((await cell.boundingBox()).width-fitted)<1,'Double-click fits like the Fit button');
   assert.equal(await head.locator('th').first().locator('.custom-sample-text').evaluate(node=>node.scrollWidth<=node.clientWidth),true,'The fitted heading is not clipped');
   assert.deepEqual(await sampleCells(),originalText);
   assert.deepEqual(await page.locator('#custom-mapping-panel select').evaluateAll(nodes=>nodes.map(node=>[node.id,node.value])),mappings);
   await button.tap();await page.screenshot({path:path.join(out,'numeric-width-'+language+'.png')});await page.keyboard.press('Escape');await overflow(page);
   // The same binding and dialog serve the model editor, not a second resize implementation.
   await page.locator('[data-view=settings]').click();
   await page.locator('#new-model').click();
   await page.locator('#model-preview-file').setInputFiles(file);
   await expect(page.locator('#model-preview-sample-head th')).toHaveCount(4);
   const modelButton=page.locator('#model-preview-sample-head .table-column-width').first();
   await modelButton.tap();
   await expect(input).toBeFocused();
   await input.fill('180');
   await dialog.locator('[type=submit]').click();
   await expect(modelButton).toBeFocused();
   await settleMotion(page);
   const modelWidth=await page.locator('#model-preview-sample-head th').first().boundingBox();
   assert.ok(Math.abs(modelWidth.width-180)<1,'Model editor shares the numeric resize control: '+JSON.stringify(modelWidth));
   await page.keyboard.press('Escape');
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await assertClean(page,observed);
  }finally{await v.close();}
 }
});


test('Visual palette: native filter sizing, necessary borders, decorative buttons and visible focus IT/EN',{timeout:120000},async()=>{
 for(const language of ['it-IT','en-GB']){
  const v=await visit(browser,{scenario:'plain',language,width:1440,height:1000,hasTouch:true}),{page,runtime,observed}=v,out=artifactDirectory('final-controls-'+language.toLowerCase());
  try{
   await page.evaluate(async()=>{const {native,refresh}=await import('/state.js'),{rpc}=await import('/api.js'),layout=structuredClone(native.settings.product_layout);layout.groups[0].name='Intesa San Paolo';layout.groups[1].name='Zeta servizi con un nome gruppo molto lungo';await rpc('/api/settings/save',{expected_revision:native.revision,product_layout:layout});await refresh();});
   const before=await runtime.control('ORACLE','oracle');
   // Measure rendered controls. A secondary button's text/icon identifies the
   // action independently of its decorative stroke; fields retain a >=3 boundary.
   const measurements=[];
   const measure=selector=>page.locator(selector).evaluate(node=>{
    const parse=value=>value.match(/[\d.]+/g).map(Number).slice(0,3),lum=rgb=>rgb.map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;}).reduce((n,v,i)=>n+v*[.2126,.7152,.0722][i],0),ratio=(a,b)=>{a=lum(parse(a));b=lum(parse(b));return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);};
    const s=getComputedStyle(node);let parent=node.parentElement;while(parent&&getComputedStyle(parent).backgroundColor==='rgba(0, 0, 0, 0)')parent=parent.parentElement;
    const bg=getComputedStyle(parent||document.body).backgroundColor;
    return {width:node.getBoundingClientRect().width,paddingRight:parseFloat(s.paddingRight),selector:node.id||node.className,border:s.borderTopColor,background:s.backgroundColor,parent:bg,borderInside:ratio(s.borderTopColor,s.backgroundColor),borderOutside:ratio(s.borderTopColor,bg),text:ratio(s.color,s.backgroundColor),outline:s.outlineColor,outlineWidth:parseFloat(s.outlineWidth),outlineOffset:parseFloat(s.outlineOffset),focusAgainstParent:ratio(s.outlineColor,bg),focusAgainstInside:ratio(s.outlineColor,s.backgroundColor),focusVisible:node.matches(':focus-visible')};
   });
   for(const theme of ['light','dark']){
    await page.evaluate(async theme=>(await import('/theme.js')).Theme.set(theme),theme);
    await page.locator('[data-view=dashboard]').click();
    await page.selectOption('#dashboard-group',{label:'Intesa San Paolo'});
    const filter=page.locator('#dashboard-group');
    assert.ok(await filter.evaluate(node=>{const s=getComputedStyle(node),c=document.createElement('canvas').getContext('2d');c.font=s.fontWeight+' '+s.fontSize+' '+s.fontFamily;return node.getBoundingClientRect().width+1>=c.measureText(node.selectedOptions[0].textContent).width+parseFloat(s.paddingLeft)+parseFloat(s.paddingRight)+parseFloat(s.borderLeftWidth)+parseFloat(s.borderRightWidth);}),'Desktop native select leaves room for selected text and the Remix arrow');
    await page.selectOption('#dashboard-group',{label:'Zeta servizi con un nome gruppo molto lungo'});
    assert.ok(await filter.evaluate(node=>{const s=getComputedStyle(node),c=document.createElement('canvas').getContext('2d');c.font=s.fontWeight+' '+s.fontSize+' '+s.fontFamily;return node.getBoundingClientRect().width+1>=c.measureText(node.selectedOptions[0].textContent).width+parseFloat(s.paddingLeft)+parseFloat(s.paddingRight)+2;}),'Native intrinsic sizing fits a long group at desktop without JS layout');
    await filter.focus();
    await page.keyboard.press('Home');
    await page.keyboard.press('ArrowDown');
    await expect(filter).not.toHaveValue('');
    const selected=await filter.inputValue();
    await filter.tap();
    await page.keyboard.press('Escape');
    await expect(filter).toHaveValue(selected);
    await page.keyboard.press('Tab');
    await filter.focus();
    let value=await measure('#dashboard-group');
    assert.ok(value.focusVisible&&value.outlineWidth>=2&&value.focusAgainstParent>=3,'Filter keyboard focus is visible against its actual surrounding surface');
    assert.ok(value.borderInside>=3&&value.borderOutside>=3,'Native field boundary has sufficient contrast on both sides');
    measurements.push({theme,kind:'filter',...value});
    for(const width of [390,320]){await page.setViewportSize({width,height:900});await overflow(page);await expect(filter).toBeInViewport();assert.ok(await filter.evaluate(node=>parseFloat(getComputedStyle(node).paddingRight)>=36),'Arrow padding survives reflow');}
    await page.setViewportSize({width:1440,height:1000});
    await page.locator('#new-plan').click();
    await expect(page.locator('#planned-dialog')).toBeVisible();
    await page.keyboard.press('Tab');
    await page.locator('#planned-description').focus();
    value=await measure('#planned-description');
    assert.ok(value.borderInside>=3&&value.borderOutside>=3,'Input contrast against white fill and actual modal surface');
    assert.ok(value.focusVisible&&value.focusAgainstParent>=3&&value.outlineWidth>=2,'Modal input retains visible keyboard focus');
    measurements.push({theme,kind:'modal-input',...value});
    const cancel=page.locator('#planned-dialog .dialog-footer .secondary').first();
    assert.ok((await cancel.innerText()).trim(),'Secondary action is identified by its visible localized text');
    await cancel.focus();
    value=await cancel.evaluate(node=>({border:getComputedStyle(node).borderTopColor,text:getComputedStyle(node).color,outline:getComputedStyle(node).outlineColor,offset:getComputedStyle(node).outlineOffset,visible:node.matches(':focus-visible')}));
    assert.ok(value.visible);
    if(theme==='dark')assert.equal(value.border,'rgb(113, 137, 121)','Dark secondary border is unchanged');
    measurements.push({theme,kind:'secondary-action',...value});
    const primary=page.locator('#planned-dialog .dialog-footer .primary');
    await primary.focus();
    value=await measure('#planned-dialog .dialog-footer .primary');
    assert.ok(value.focusVisible&&value.outlineOffset>0&&value.focusAgainstParent>=3,'Colored primary action keeps a contrasting ring separated by the existing surface gap');
    measurements.push({theme,kind:'primary-action',...value});
    const close=page.locator('#planned-dialog .dialog-header .icon-button');
    await close.focus();
    value=await measure('#planned-dialog .dialog-header .icon-button');
    assert.ok(value.focusVisible&&value.outlineOffset<0&&value.focusAgainstParent>=3,'Inset modal close focus remains visible on its actual modal background');
    measurements.push({theme,kind:'inset-close',...value});
    await page.setViewportSize({width:390,height:900});
    await overflow(page);
    await page.locator('#planned-dialog .dialog-footer').scrollIntoViewIfNeeded();
    await expect(cancel).toBeInViewport();
    await page.keyboard.press('Escape');
    await page.setViewportSize({width:1440,height:1000});
    await expect(page.locator('#new-plan')).toBeFocused();
    await page.locator('[data-view=settings]').click();
    await page.locator('#sort-accounts').scrollIntoViewIfNeeded();
    for(const button of await page.locator('#settings-products-panel .secondary:visible').all())assert.ok((await button.innerText()).trim()||await button.locator('svg use').count(),'Decorative borders never replace the visible action label/icon');
   }
   await page.emulateMedia({forcedColors:'active',colorScheme:'light'});
   await page.keyboard.press('Tab');
   await page.locator('#sort-accounts').focus();
   assert.ok(await page.locator('#sort-accounts').evaluate(node=>node.matches(':focus-visible')&&parseFloat(getComputedStyle(node).outlineWidth)>=2&&getComputedStyle(node).outlineColor!=='rgba(0, 0, 0, 0)'),'Native forced-colors focus remains visible');
   await page.emulateMedia({forcedColors:'none'});
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
   await assertClean(page,observed);
   fs.writeFileSync(path.join(out,'measurements.json'),JSON.stringify(measurements,null,2)+'\n',{flag:'wx'});
  }finally{await v.close();}
 }
});

// Measure actual foregrounds over every ancestor background, including alpha composition.
function measuredPalette(){
 const parse=value=>{const parts=value.match(/[\d.]+/g).map(Number);return [...parts.slice(0,3),parts[3]??1];};
 const blend=(a,b)=>a.slice(0,3).map((value,index)=>value*a[3]+b[index]*(1-a[3]));
 const luminance=rgb=>rgb.map(value=>{value/=255;return value<=.04045?value/12.92:((value+.055)/1.055)**2.4;}).reduce((sum,value,index)=>sum+value*[.2126,.7152,.0722][index],0);
 const selectors=['.nav-item > span[data-i18n]','.sidebar-bottom > p[data-i18n]','.sidebar-bottom a strong','#view-dashboard .page-header p','#dashboard-new-movement > span','#new-plan > span'];
 return [...document.querySelectorAll(selectors.join(','))].filter(node=>node.getClientRects().length).map(node=>{
  const ancestors=[];for(let parent=node;parent;parent=parent.parentElement)ancestors.push(getComputedStyle(parent));
  if(ancestors.some(style=>style.backgroundImage!=='none'||Number(style.opacity)!==1))throw Error('Unsupported background composition');
  let background=[255,255,255];for(const style of ancestors.reverse())background=blend(parse(style.backgroundColor),background);
  const foreground=blend(parse(getComputedStyle(node).color),background),a=luminance(foreground),b=luminance(background);
  return {element:node.closest('[data-view]')?.dataset.view||node.parentElement.id||node.parentElement.className,foreground,background,ratio:(Math.max(a,b)+.05)/(Math.min(a,b)+.05)};
 });
}

test('Global theme changes finish chromatic transitions synchronously and preserve interactive motion',{timeout:120000},async()=>{
 const v=await visit(browser,{scenario:'plain',width:1440,height:1000}),{page,observed}=v;
 try{
  await page.mouse.move(900,900);await page.locator('[data-view=settings]').focus();
  for(const reducedMotion of ['no-preference','reduce']){
   await page.emulateMedia({reducedMotion});
   for(const theme of ['dark','light','dark','light']){
    const result=await page.evaluate(async theme=>{
     const focused=document.activeElement;await(await import('/theme.js')).Theme.set(theme);
     // getAnimations forces the style update; observe within the same turn as Theme.set, before a frame can elapse.
     const running=document.documentElement.getAnimations({subtree:true}).filter(animation=>animation instanceof CSSTransition&&/(color|fill|stroke)$/.test(animation.transitionProperty)&&animation.playState!=='finished').map(animation=>animation.transitionProperty);
     return {running,theme:document.documentElement.dataset.theme,focusPreserved:focused===document.activeElement};
    },theme);
    assert.deepEqual(result,{running:[],theme,focusPreserved:true});
    assert.deepEqual((await page.evaluate(measuredPalette)).filter(value=>value.ratio<4.5),[]);
   }
  }
  await page.emulateMedia({reducedMotion:'no-preference'});
  await page.evaluate(async()=>{const {Theme}=await import('/theme.js');for(const theme of ['dark','light','dark','light']){await Theme.set(theme);if(document.documentElement.getAnimations({subtree:true}).some(animation=>animation instanceof CSSTransition&&/(color|fill|stroke)$/.test(animation.transitionProperty)&&animation.playState!=='finished'))throw Error('Rapid theme change left a colour transition');}});
  assert.equal(await page.locator('html').getAttribute('data-theme'),'light');
  // The actual hover still starts native colour transitions after repeated global changes.
  await page.locator('[data-view=settings]').hover();
  assert.ok(await page.evaluate(()=>document.querySelector('[data-view=settings]').getAnimations().some(animation=>animation instanceof CSSTransition&&animation.transitionProperty==='background-color')));
  await settleMotion(page,'.sidebar');
  await page.mouse.move(900,900);
  await page.evaluate(async()=>(await import('/theme.js')).Theme.set('system'));
  for(const colorScheme of ['dark','light']){
   await page.emulateMedia({colorScheme});await expect(page.locator('html')).toHaveAttribute('data-theme',colorScheme);
   assert.deepEqual(await page.evaluate(()=>document.documentElement.getAnimations({subtree:true}).filter(animation=>animation instanceof CSSTransition&&/(color|fill|stroke)$/.test(animation.transitionProperty)&&animation.playState!=='finished').map(animation=>animation.transitionProperty)),[]);
  }
  await page.reload();await expect(page.locator('html')).toHaveAttribute('data-theme-preference','system');
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Sidebar actual hover and focus retain text contrast throughout native transitions in both themes',{timeout:120000},async()=>{
 const v=await visit(browser,{scenario:'plain',width:1440,height:1000}),{page,observed}=v,out=artifactDirectory('sidebar-interaction'),results=[];
 try{
  for(const theme of ['light','dark']){
   await page.mouse.move(900,900);await page.evaluate(async theme=>(await import('/theme.js')).Theme.set(theme),theme);await settleMotion(page,'.sidebar');
   for(const route of ['settings','dashboard','transactions','import']){
    const item=page.locator('[data-view='+route+']');
    await page.mouse.move(900,900);await item.focus();
    assert.deepEqual((await page.evaluate(measuredPalette)).filter(value=>value.ratio<4.5),[],theme+'/'+route+'/normal-focus');
    await item.hover();
    // Seek the real browser-created transitions. Every sample is deterministic, including both endpoints.
    await item.evaluate(node=>{const animations=node.getAnimations().filter(animation=>animation instanceof CSSTransition);for(const animation of animations)animation.pause();return animations.map(animation=>animation.effect.getTiming().duration);});
    for(let step=0;step<=20;step++){
     await item.evaluate((node,progress)=>{for(const animation of node.getAnimations())if(animation instanceof CSSTransition)animation.currentTime=animation.effect.getTiming().duration*progress;},step/20);
     const readings=await page.evaluate(measuredPalette);results.push({theme,route,progress:step/20,readings});
    }
    await item.evaluate(node=>{for(const animation of node.getAnimations())animation.finish();});
    if(route==='settings')await page.locator('.sidebar').screenshot({path:path.join(out,'settings-hover-'+theme+'.png')});
    assert.deepEqual(results.filter(result=>result.theme===theme&&result.route===route).flatMap(result=>result.readings.filter(value=>value.ratio<4.5).map(value=>({...value,progress:result.progress}))),[],theme+'/'+route);
    await item.click();await settleMotion(page,'.sidebar');
    assert.deepEqual((await page.evaluate(measuredPalette)).filter(value=>value.ratio<4.5),[],theme+'/'+route+'/selected-hover');
    await page.mouse.move(900,900);
    await item.evaluate(node=>{for(const animation of node.getAnimations())if(animation instanceof CSSTransition)animation.pause();});
    for(let step=0;step<=20;step++){
     await item.evaluate((node,progress)=>{for(const animation of node.getAnimations())if(animation instanceof CSSTransition)animation.currentTime=animation.effect.getTiming().duration*progress;},step/20);
     const readings=await page.evaluate(measuredPalette);results.push({theme,route,exitProgress:step/20,readings});
     assert.deepEqual(readings.filter(value=>value.ratio<4.5),[],theme+'/'+route+'/hover-exit/'+step);
    }
    await item.evaluate(node=>{for(const animation of node.getAnimations())animation.finish();});
    assert.deepEqual((await page.evaluate(measuredPalette)).filter(value=>value.ratio<4.5),[],theme+'/'+route+'/selected-focus');
   }
  }
  await page.emulateMedia({forcedColors:'active'});
  for(const theme of ['light','dark']){
   await page.evaluate(async theme=>(await import('/theme.js')).Theme.set(theme),theme);
   await page.locator('[data-view=settings]').focus();await page.locator('[data-view=settings]').hover();await settleMotion(page,'.sidebar');
   assert.deepEqual((await page.evaluate(measuredPalette)).filter(value=>value.ratio<4.5),[],'forced colours/'+theme);
  }
  await assertClean(page,observed);
 }finally{fs.writeFileSync(path.join(out,'measurements.json'),JSON.stringify(results,null,2)+'\n',{flag:'wx'});await v.close();}
});
