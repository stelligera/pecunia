'use strict';
const assert=require('node:assert/strict');
const {test}=require('node:test');
const net=require('node:net');
const {expect}=require('playwright/test');
const {settleMotion}=require('./gui_preview/motion.cjs');
const {start,ready,watch,assertClean,overflow}=require('./gui_preview/runtime.cjs');
const suite=require('./gui_preview/contract.cjs').createSuite('sidebar');
const {open,view,shot,results}=suite;
async function closePage(page){
 try{await page.close();}
 catch(error){
  const describe=value=>({message:value.message,stack:value.stack,errors:value.errors?.map(describe)});
  results['cleanup-failure-'+Object.keys(results).length]=describe(error);
  throw error;
 }
}
const shell=page=>page.locator('.app-shell');
async function collapsed(page,value=true){
 if(await shell(page).evaluate(e=>e.hasAttribute('data-sidebar-collapsed'))!==value)await page.locator('#sidebar-toggle').click();
 await expect(page.locator('#sidebar-toggle')).toHaveAttribute('aria-expanded',String(!value));
}
const geometry=page=>page.evaluate(()=>({
 width:document.querySelector('.sidebar').getBoundingClientRect().width,
 main:document.querySelector('main').getBoundingClientRect().width,
 scroller:document.scrollingElement===document.documentElement,
 overflow:document.documentElement.scrollWidth>innerWidth,
}));

for(const language of ['it-IT','en-GB'])test('Sidebar preserves destinations, names, count and footer '+language,{timeout:60000},async()=>{
 const page=await open('plain',{language,theme:language==='it-IT'?'light':'dark'});
 let stage='initial';
 page.on('pageerror',failure=>{results['browser-error-'+language]={stage,message:failure.message,stack:failure.stack};});
 try{
  const c=require('../web/locales/'+language+'.json');
  await expect(page.locator('#sidebar-toggle')).toHaveAccessibleName(c['app.sidebar.collapse']);
  assert.equal((await geometry(page)).width,240);
  const expanded=await geometry(page),count=await page.locator('#nav-count').textContent();
  await shot(page,language+'-expanded');
  await page.locator('#sidebar-toggle').focus();await page.keyboard.press('Enter');
  await expect(page.locator('#sidebar-toggle')).toHaveAttribute('aria-expanded','false');
  await expect(page.locator('#sidebar-toggle')).toBeFocused();
  await expect(page.locator('#sidebar-toggle')).toHaveAccessibleName(c['app.sidebar.expand']);
  const compact=await geometry(page);assert.equal(compact.width,64);assert.ok(compact.main>expanded.main);
  assert.equal(compact.scroller,true);assert.equal(compact.overflow,false);
  await shot(page,language+'-collapsed');
  for(const [route,key] of [['transactions','transactions.title'],['import','app.navigation.import'],['settings','settings.title'],['dashboard','app.navigation.dashboard']]){
   const button=page.locator('[data-view='+route+']');
   await expect(button).toHaveAccessibleName(new RegExp(c[key]));
   await view(page,route);await expect(button).toHaveAttribute('aria-current','page');
   assert.equal(await button.evaluate(e=>e.getBoundingClientRect().width>=24&&e.getBoundingClientRect().height>=24),true);
  }
  assert.equal(await page.locator('#nav-count').textContent(),count);
  stage='footer-open';await page.locator('#sidebar-info').click();
  await expect(page.locator('#sidebar-details')).toBeVisible();
  assert.match(await page.locator('#sidebar-details').textContent(),/Pecunia.*1\.0\.0/s);
  await expect(page.locator('#sidebar-details a')).toHaveAttribute('href','https://github.com/stelligera/pecunia');
  await page.locator('#sidebar-details a').focus();await expect(page.locator('#sidebar-details a')).toBeFocused();
  await shot(page,language+'-footer');
  stage='footer-escape';await page.keyboard.press('Escape');await expect(page.locator('#sidebar-details')).toBeHidden();
  stage='reload';await page.reload();await ready(page);await expect(page.locator('#sidebar-toggle')).toHaveAttribute('aria-expanded','false');
  await page.evaluate(async()=>{const {Theme}=await import('/theme.js');await Theme.set(Theme.preference==='dark'?'light':'dark');});
  await expect(page.locator('#sidebar-toggle')).toHaveAttribute('aria-expanded','false');
  stage='repeated-toggle';for(let i=0;i<4;i++)await collapsed(page,i%2!==0);
  await collapsed(page,false);await expect(page.locator('#sidebar-details')).toBeVisible();
  results[language]={expanded,compact,count};
 }finally{await closePage(page);}
});

test('Sidebar responsive boundaries restore desktop choice and keep focus and short-window access',{timeout:60000},async()=>{
 const page=await open('plain');
 try{
  await collapsed(page);
  for(const width of [1150,1000,801,800,390,320]){
   await page.setViewportSize({width,height:480});
   await overflow(page);
   if(width>800){assert.equal((await geometry(page)).width,64);await expect(page.locator('#sidebar-info')).toBeVisible();}
   else{await expect(page.locator('#sidebar-toggle')).toBeHidden();await expect(page.locator('#sidebar-details')).toBeVisible();}
   await shot(page,'responsive-'+width);
  }
  await page.setViewportSize({width:1150,height:480});
  await expect(page.locator('#sidebar-toggle')).toHaveAttribute('aria-expanded','false');
  await page.locator('#sidebar-toggle').focus();await page.setViewportSize({width:800,height:480});
  await expect(page.locator('.brand')).toBeFocused();
  await page.setViewportSize({width:1000,height:227});
  await page.locator('#sidebar-info').focus();await expect(page.locator('#sidebar-info')).toBeInViewport();
  await page.keyboard.press('Enter');await expect(page.locator('#sidebar-details a')).toBeVisible();
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:1150,height:900});await collapsed(page,false);
  assert.equal((await geometry(page)).width,205);
  await overflow(page);
  // The toggle sits in the footer, after the information details, 10 px above the sidebar's bottom edge. Its centre
  // keeps the same distance from the sidebar's right edge in both modes, which in compact mode is the icon column's
  // centre line. It overlaps neither the logo, the navigation nor the details.
  const footerToggle=()=>page.evaluate(()=>{
   const box=element=>{const r=element.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height,centre:r.left+r.width/2};};
   const toggle=document.getElementById('sidebar-toggle'),footer=document.querySelector('.sidebar-footer');
   const items=[...document.querySelectorAll('.sidebar nav .nav-item')];
   return {inFooterAfterDetails:toggle.parentElement===footer&&document.getElementById('sidebar-details').compareDocumentPosition(toggle)===Node.DOCUMENT_POSITION_FOLLOWING,
    toggle:box(toggle),sidebar:box(document.querySelector('.sidebar')),brand:box(document.querySelector('.brand')),
    lastItem:box(items.at(-1)),details:document.getElementById('sidebar-details').checkVisibility()?box(document.getElementById('sidebar-details')):null,
    icon:box(items[0].querySelector('.nav-icon'))};
  });
  const apart=(a,b)=>a.right<=b.left||b.right<=a.left||a.bottom<=b.top||b.bottom<=a.top;
  const expandedFooter=await footerToggle();
  assert.equal(expandedFooter.inFooterAfterDetails,true,'Toggle follows the footer details');
  for(const [name,other] of [['logo',expandedFooter.brand],['navigation',expandedFooter.lastItem],['details',expandedFooter.details]]){
   if(other)assert.ok(apart(expandedFooter.toggle,other),'Toggle and '+name+' do not overlap');
  }
  assert.ok(expandedFooter.toggle.width>=24&&expandedFooter.toggle.height>=24,'Toggle target size');
  assert.ok(Math.abs(expandedFooter.sidebar.bottom-expandedFooter.toggle.bottom-10)<=1,'Toggle 10 px above the sidebar bottom');
  await collapsed(page);
  const compactFooter=await footerToggle();
  assert.ok(Math.abs(compactFooter.toggle.centre-compactFooter.icon.centre)<=1,'Compact toggle on the icon column');
  assert.ok(Math.abs((expandedFooter.sidebar.right-expandedFooter.toggle.centre)-(compactFooter.sidebar.right-compactFooter.toggle.centre))<=1,'Same toggle inset from the right edge in both modes');
  assert.ok(Math.abs(compactFooter.sidebar.bottom-compactFooter.toggle.bottom-10)<=1,'Compact toggle 10 px above the sidebar bottom');
  await collapsed(page,false);
  await page.setViewportSize({width:800,height:900});await page.locator('#sidebar-details a').focus();
  // The desktop preference remains expanded here, so a footer link must stay visible after the breakpoint.
  await page.setViewportSize({width:1000,height:900});await expect(page.locator('#sidebar-details a')).toBeFocused();
  await collapsed(page);await page.setViewportSize({width:800,height:900});await page.locator('#sidebar-details a').focus();
  await page.setViewportSize({width:1000,height:900});await expect(page.locator('#sidebar-info')).toBeFocused();
  await collapsed(page,false);
  await page.setViewportSize({width:1151,height:900});assert.equal((await geometry(page)).width,240);
 }finally{await page.close();}
});

test('Collapsed sidebar keeps fitting table headers sticky and print output free of navigation',{timeout:60000},async()=>{
 const page=await open('large',{width:1600,height:900});
 try{
  await collapsed(page);await view(page,'transactions');
  const header=page.locator('#transactions-body').locator('xpath=ancestor::table').locator('thead');
  await expect(header).toBeVisible();await overflow(page);
  const styles=await page.evaluate(()=>({
   main:getComputedStyle(document.querySelector('main')).overflowY,
   shell:getComputedStyle(document.querySelector('.app-shell')).overflowY,
  }));
  assert.equal(styles.main,'visible');assert.equal(styles.shell,'visible');
  await expect(page.locator('#view-transactions > .table-panel')).toHaveAttribute('data-table-fits','');
  await page.evaluate(()=>window.scrollTo(0,700));
  await expect(header).toHaveAttribute('data-stuck','');
  assert.equal(await header.evaluate(e=>getComputedStyle(e).position),'sticky');
  await shot(page,'collapsed-transactions');
  await page.emulateMedia({media:'print'});
  // Native movement printing isolates its document from the whole application shell.
  await page.evaluate(()=>document.documentElement.classList.add('printing-movements'));
  await expect(page.locator('.sidebar')).toBeHidden();await expect(page.locator('#sidebar-tooltip')).toBeHidden();
  await page.evaluate(()=>document.documentElement.classList.remove('printing-movements'));
  await page.emulateMedia({media:'screen'});
  await expect(page.locator('#sidebar-toggle')).toBeVisible();
 }finally{await closePage(page);}
});

test('Sidebar tooltips support hover, focus, Escape and forced colours without layout motion',{timeout:60000},async()=>{
 const page=await open('plain');
 try{
  await collapsed(page);const control=page.locator('[data-view=transactions]'),tooltip=page.locator('#sidebar-tooltip');
  await control.hover();await expect(tooltip).toBeVisible();await expect(tooltip).toContainText('Movimenti');
  await expect(page.locator('[aria-describedby="sidebar-tooltip"]')).toHaveCount(1);
  const box=await tooltip.boundingBox(),owner=await control.boundingBox();
  assert.ok(box.x>=owner.x+owner.width);assert.ok(box.x+box.width<=1440);
  await tooltip.hover();await expect(tooltip).toBeVisible();
  await page.keyboard.press('Escape');await expect(tooltip).toBeHidden();
  await expect(page.locator('[aria-describedby="sidebar-tooltip"]')).toHaveCount(0);
  await page.keyboard.press('Tab');await control.focus();await expect(tooltip).toBeVisible();
  await page.keyboard.press('Escape');await expect(tooltip).toBeHidden();await expect(control).toBeFocused();
  for(const colorScheme of ['light','dark']){
   await page.emulateMedia({forcedColors:'none',reducedMotion:'reduce'});
   await page.evaluate(async value=>(await import('/theme.js')).Theme.set(value),colorScheme);
   // The preceding toggle used a pointer. Enter keyboard modality before checking a focus-visible tooltip.
   await control.focus();await page.keyboard.press('Shift+Tab');await page.keyboard.press('Tab');
   await expect(control).toBeFocused();
   assert.equal(await control.evaluate(e=>e.matches(':focus-visible')),true);
   await expect(tooltip).toBeVisible();
   await settleMotion(page,'.sidebar');
   const colors=await page.evaluate(()=>{
    const tip=getComputedStyle(document.getElementById('sidebar-tooltip'));
    const button=getComputedStyle(document.getElementById('sidebar-toggle'));
    return {text:tip.color,surface:tip.backgroundColor,icon:button.color,sidebar:getComputedStyle(document.querySelector('.sidebar')).backgroundColor};
   });
   const luminance=color=>color.match(/[\d.]+/g).slice(0,3).map(Number).map(value=>{
    value/=255;return value<=.04045?value/12.92:((value+.055)/1.055)**2.4;
   }).reduce((sum,value,index)=>sum+value*[.2126,.7152,.0722][index],0);
   const ratio=(a,b)=>(Math.max(luminance(a),luminance(b))+.05)/(Math.min(luminance(a),luminance(b))+.05);
   assert.ok(ratio(colors.text,colors.surface)>=4.5,'Tooltip text contrast');
   assert.ok(ratio(colors.icon,colors.sidebar)>=3,'Sidebar control icon contrast');
   await page.emulateMedia({forcedColors:'active',reducedMotion:'reduce'});
   await expect(page.locator('[aria-current=page]')).toBeVisible();
   // The compact current item keeps a non-colour cue in forced colours: a solid underline at least 2 px thick,
   // centred under the item's icon, in the item's own (system) text colour.
   const underline=await page.locator('[aria-current=page]').evaluate(e=>{
    const mark=getComputedStyle(e,'::after'),item=e.getBoundingClientRect(),icon=e.querySelector('.nav-icon').getBoundingClientRect();
    return {content:mark.content,style:mark.borderBottomStyle,thickness:parseFloat(mark.borderBottomWidth),length:parseFloat(mark.width),
     centre:item.left+parseFloat(mark.left)+parseFloat(mark.width)/2,icon:icon.left+icon.width/2,
     colour:mark.borderBottomColor,text:getComputedStyle(e).color};
   });
   assert.notEqual(underline.content,'none','Current item underline is rendered');
   assert.equal(underline.style,'solid');
   assert.ok(underline.thickness>=2&&underline.length>0,'Current item underline size');
   assert.ok(Math.abs(underline.centre-underline.icon)<=1,'Underline centred under the icon');
   assert.equal(underline.colour,underline.text,'Underline uses the forced text colour');
   assert.equal(await shell(page).evaluate(e=>getComputedStyle(e).transitionProperty.includes('grid-template-columns')),false);
   await collapsed(page,false);
   // Expanded, forced colours remove the current item's background, so its name is underlined instead (at least 2 px,
   // in the item's own system text colour); the other names are not. The ordinary appearance has no underline.
   const names=()=>page.locator('.sidebar nav .nav-item > [data-i18n]').evaluateAll(list=>list.map(e=>{
    const style=getComputedStyle(e);
    return {current:e.parentElement.getAttribute('aria-current')==='page',line:style.textDecorationLine,
     thickness:parseFloat(style.textDecorationThickness),colour:style.textDecorationColor,text:getComputedStyle(e.parentElement).color};
   }));
   const forcedNames=await names(),currentName=forcedNames.find(name=>name.current);
   assert.equal(forcedNames.filter(name=>name.current).length,1);
   assert.equal(currentName.line,'underline','Expanded current item is underlined in forced colours');
   assert.ok(currentName.thickness>=2,'Expanded current item underline thickness');
   assert.equal(currentName.colour,currentName.text,'Expanded underline uses the forced text colour');
   assert.ok(forcedNames.filter(name=>!name.current).every(name=>name.line==='none'),'Only the current item is underlined');
   await page.emulateMedia({forcedColors:'none',reducedMotion:'reduce'});
   assert.ok((await names()).every(name=>name.line==='none'),'No underline in the ordinary appearance');
   await page.emulateMedia({forcedColors:'active',reducedMotion:'reduce'});
   await collapsed(page);await overflow(page);
   await shot(page,'forced-colors-'+colorScheme);
  }
 }finally{await page.close();}
});

test('Close UI preference requests never overwrite an unrelated pending change',{timeout:60000},async()=>{
 const page=await open('plain');
 try{
  const outcomes=await page.evaluate(async()=>{
   const {savePreferences,bootstrap}=await import('/api.js');
   const results=await Promise.allSettled([savePreferences({sidebar_collapsed:true}),savePreferences({theme:'dark'})]);
   return {results:results.map(result=>({status:result.status,code:result.reason?.code})),preferences:(await bootstrap()).preferences};
  });
  assert.deepEqual(outcomes.results,[{status:'fulfilled',code:undefined},{status:'rejected',code:'data.conflict'}]);
  assert.equal(outcomes.preferences.sidebar_collapsed,true);assert.equal(outcomes.preferences.theme,'system');
  await page.reload();await ready(page);await expect(page.locator('#sidebar-toggle')).toHaveAttribute('aria-expanded','false');
 }finally{await closePage(page);}
});

test('Sidebar save failure and uncertain response show an alert and reconcile without claiming success',{timeout:60000},async()=>{
 const page=await open('plain');
 try{
  page.observed.expectedHttpFailures.add('/api/public/preferences:400');
  await page.route('**/api/public/preferences',route=>route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:{code:'storage.io'}})}));
  await page.locator('#sidebar-toggle').click();
  await expect(page.locator('#sidebar-error')).toBeVisible();await expect(page.locator('#sidebar-toggle')).toHaveAttribute('aria-expanded','true');
  await expect(page.locator('#sidebar-error')).toContainText('confermare');
  await page.unroute('**/api/public/preferences');
  await page.route('**/api/public/preferences',async route=>{await route.fetch();await route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:{code:'storage.io'}})});});
  await page.locator('#sidebar-toggle').click();
  await expect(page.locator('#sidebar-error')).toBeVisible();await expect(page.locator('#sidebar-toggle')).toHaveAttribute('aria-expanded','false');
  await page.unroute('**/api/public/preferences');await collapsed(page,false);await expect(page.locator('#sidebar-error')).toBeHidden();
 }finally{await page.close();}
});

test('Sidebar preference survives a real engine shutdown and restart on a different port',{timeout:60000},async()=>{
 const page=await open('plain',{theme:'dark',language:'en-GB'});
 let runtime,restarted,reservation;
 try{
  await collapsed(page);
  const directory=page.runtime.directory,port=page.runtime.address().port;
  await page.close();
  // Hold the old port ourselves so the restarted engine must select another, without changing its binding code.
  reservation=net.createServer();await new Promise((resolve,reject)=>{reservation.once('error',reject);reservation.listen(port,'127.0.0.1',resolve);});
  runtime=await start({scenario:null,directory});assert.notEqual(runtime.address().port,port);
  restarted=await suite.blankPage();const observed=watch(restarted);
  await restarted.goto(runtime.url);await ready(restarted);
  await expect(restarted.locator('#sidebar-toggle')).toHaveAttribute('aria-expanded','false');
  await expect(restarted.locator('html')).toHaveAttribute('lang','en-GB');await expect(restarted.locator('html')).toHaveAttribute('data-theme','dark');
  await assertClean(restarted,observed);
  results.restart={differentPort:true,restored:true};
 }finally{
  if(restarted)await restarted.close();if(runtime)await runtime.stop();
  if(reservation)await new Promise((resolve,reject)=>reservation.close(error=>error?reject(error):resolve()));
  if(!page.isClosed())await page.close();
 }
});

test('Synthetic restart refuses a directory that this test process did not create',async()=>{
 await assert.rejects(start({scenario:null,directory:suite.out('unowned-private')}),/owned synthetic runtime/);
});
