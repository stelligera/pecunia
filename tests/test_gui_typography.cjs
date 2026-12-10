/* Official local typefaces and project logo. Real loopback runtime, synthetic data only. */
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {visit,assertClean,overflow,artifactDirectory}=require('./gui_preview/runtime.cjs');
let browser;before(async()=>{browser=await chromium.launch();});after(async()=>{await browser?.close();});
async function loadedFonts(page){
 await page.evaluate(async()=>{await Promise.all([document.fonts.load('400 13px Inter'),document.fonts.load('600 36px Literata')]);await document.fonts.ready;});
 const loaded=await page.evaluate(()=>[...document.fonts].map(face=>({family:face.family,weight:face.weight,status:face.status,style:face.style})));
 assert.deepEqual(loaded,[{family:'Literata',weight:'200 900',status:'loaded',style:'normal'},{family:'Inter',weight:'100 900',status:'loaded',style:'normal'}]);
}
async function platformFonts(page,selector){
 const client=await page.context().newCDPSession(page);
 try{await client.send('DOM.enable');await client.send('CSS.enable');const {root}=await client.send('DOM.getDocument');const {nodeId}=await client.send('DOM.querySelector',{nodeId:root.nodeId,selector});assert.ok(nodeId,selector);return (await client.send('CSS.getPlatformFontsForNode',{nodeId})).fonts;}
 finally{await client.detach();}
}
async function assertLogo(page,theme){
 const visible=page.locator('.brand-logo-'+theme),other=page.locator('.brand-logo-'+(theme==='light'?'dark':'light'));
 if(await page.evaluate(()=>matchMedia('(forced-colors: active)').matches)){
  await expect(visible).toBeHidden();await expect(other).toBeHidden();
  const mono=await page.locator('.brand').evaluate(node=>{const style=getComputedStyle(node,'::before'),probe=document.createElement('span');probe.style.color='LinkText';node.append(probe);const expected=getComputedStyle(probe).color;probe.remove();return {mask:style.maskImage,width:style.width,height:style.height,color:style.backgroundColor,expected};});
  assert.match(mono.mask,/logo-light\.svg/);assert.equal(mono.width,'38px');assert.equal(mono.height,'38px');assert.equal(mono.color,mono.expected);
 }else{
  await expect(visible).toBeVisible();await expect(other).not.toBeVisible();await expect(visible).toHaveAttribute('src','/assets/logo-'+theme+'.svg');
  assert.deepEqual(await visible.evaluate(node=>({width:node.getBoundingClientRect().width,height:node.getBoundingClientRect().height,loaded:node.complete&&node.naturalWidth>0})),{width:38,height:38,loaded:true});
 }
 await expect(page.getByRole('link',{name:'Pecunia',exact:true})).toHaveCount(1);
 await expect(page.locator('.brand')).toHaveText('Pecunia');
 await expect(page.locator('.brand-mark,.brand-dot')).toHaveCount(0);
}
function loopbackOnly(page,remote,fonts){
 page.on('response',response=>{if(new URL(response.url()).pathname.startsWith('/fonts/'))fonts.push({url:new URL(response.url()).pathname,status:response.status()});});
 return page.route('**/*',route=>{const url=new URL(route.request().url());if(url.protocol==='http:'&&url.hostname==='127.0.0.1')return route.continue();remote.push(url.origin);return route.abort('blockedbyclient');});
}

test('Typography: actual local fonts offline, exact brand, theme authority and unchanged native data',{timeout:120000},async()=>{
 const screenshots=artifactDirectory('typography-desktop'),remote=[],fontRequests=[];
 const v=await visit(browser,{scenario:'plain',width:1280,height:1000,scheme:'light',beforeVisit:page=>loopbackOnly(page,remote,fontRequests)}),{page,runtime,observed}=v;
 try{
  const before=await runtime.control('ORACLE','oracle');await loadedFonts(page);await assertLogo(page,'light');
  for(const [selector,name]of [['#dashboard-greeting','Literata'],['.brand > span','Literata'],['.nav-item','Inter']]){
   const actual=await platformFonts(page,selector);assert.ok(actual.some(font=>font.isCustomFont&&font.familyName.startsWith(name)&&font.glyphCount>0),JSON.stringify(actual));
  }
  assert.deepEqual(new Set(fontRequests.map(row=>decodeURI(row.url))),new Set(['/fonts/InterVariable.woff2','/fonts/Literata[opsz,wght].woff2']));assert.ok(fontRequests.every(row=>row.status===200));
  const probe='Élise Łukasz Ångström Ελληνικά Кириллица · € $ £ CHF −12.345,67';
  await page.evaluate(value=>{const node=document.createElement('p');node.id='typeface-probe';node.textContent=value;document.querySelector('main').append(node);},probe);
  await page.locator('#typeface-probe').scrollIntoViewIfNeeded();
  await expect.poll(async()=>(await platformFonts(page,'#typeface-probe')).some(font=>font.isCustomFont&&font.familyName.startsWith('Inter'))).toBe(true);
  await expect(page.locator('#typeface-probe')).toHaveText(probe);
  await page.locator('#typeface-probe').evaluate(node=>node.remove());
  await page.evaluate(()=>scrollTo(0,0));
  await page.screenshot({path:path.join(screenshots,'dashboard-it-light.png')});
  for(const [selector,name]of [['#dashboard-charts','charts'],['#annual-table','month-by-month'],['#planned-body','planned-movements']]){await page.locator(selector).scrollIntoViewIfNeeded();await page.screenshot({path:path.join(screenshots,name+'-it-light.png')});}
  await page.evaluate(()=>scrollTo(0,0));
  await page.locator('[data-view=transactions]').click();
  await page.locator('#transactions-body').scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(screenshots,'transactions-it-light.png')});
  await page.locator('#new-movement').click();
  await expect(page.locator('#edit-dialog')).toBeVisible();
  assert.ok((await platformFonts(page,'#edit-dialog h2')).some(font=>font.isCustomFont&&font.familyName==='Literata'));
  assert.ok((await platformFonts(page,'#edit-dialog label')).some(font=>font.isCustomFont&&font.familyName.startsWith('Inter')));
  await page.screenshot({path:path.join(screenshots,'movement-it-light.png')});await page.keyboard.press('Escape');
  await page.locator('[data-view=settings]').click();
  await page.locator('#settings-theme').selectOption('system');
  await page.emulateMedia({colorScheme:'dark'});
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await assertLogo(page,'dark');
  await page.locator('[data-view=dashboard]').click();
  await page.screenshot({path:path.join(screenshots,'dashboard-it-dark.png')});
  await page.locator('[data-view=settings]').click();
  await page.locator('#settings-theme').selectOption('light');
  await assertLogo(page,'light');
  await page.emulateMedia({colorScheme:'light'});
  await page.emulateMedia({colorScheme:'dark'});
  await assertLogo(page,'light');
  await page.locator('#settings-theme').selectOption('dark');
  await page.emulateMedia({colorScheme:'light'});
  await assertLogo(page,'dark');
  await page.locator('#settings-theme').selectOption('system');
  await assertLogo(page,'light');
  for(const selector of ['#settings-accounts','#settings-categories','#rules-list','#models-heading']){await page.locator(selector).scrollIntoViewIfNeeded();await page.screenshot({path:path.join(screenshots,selector.slice(1)+'.png')});}
  await page.locator('.sidebar-bottom').scrollIntoViewIfNeeded();await expect(page.locator('.sidebar-bottom')).toBeVisible();
  await page.locator('.brand').focus();
  await expect(page.locator('.brand')).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.locator('#view-dashboard')).toBeVisible();
  await overflow(page);
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);assert.deepEqual(remote,[]);await assertClean(page,observed);
  fs.writeFileSync(path.join(screenshots,'fonts.json'),JSON.stringify({fontRequests,remote,body:await platformFonts(page,'.nav-item'),title:await platformFonts(page,'#dashboard-greeting')},null,2)+'\n',{flag:'wx'});
 }finally{await v.close();}
});

test('Typography: English dark mobile, forced colors and reduced space keep controls reachable',{timeout:120000},async()=>{
 const screenshots=artifactDirectory('typography-mobile'),v=await visit(browser,{scenario:'plain',language:'en-GB',theme:'dark',width:390,height:844}),{page,runtime,observed}=v;
 try{
  const before=await runtime.control('ORACLE','oracle');
  await loadedFonts(page);
  await assertLogo(page,'dark');
  await overflow(page);
  await page.screenshot({path:path.join(screenshots,'dashboard-en-dark-mobile.png')});
  await page.locator('[data-view=transactions]').click();
  await page.locator('#new-movement').click();
  await expect(page.locator('#edit-dialog')).toBeVisible();
  await page.locator('#edit-description').fill('Synthetic readable Ångström account '+('long text '.repeat(15)));
  await page.locator('#edit-dialog .dialog-footer').scrollIntoViewIfNeeded();
  await expect(page.locator('#edit-dialog [type=submit]')).toBeInViewport();
  await page.screenshot({path:path.join(screenshots,'movement-en-dark-mobile-footer.png')});
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:1280,height:1000});
  await page.evaluate(()=>document.documentElement.style.zoom='2');
  await page.locator('#new-movement').click();
  await page.locator('#edit-dialog .dialog-footer').scrollIntoViewIfNeeded();
  await expect(page.locator('#edit-dialog [type=submit]')).toBeInViewport();
  await overflow(page);
  await page.screenshot({path:path.join(screenshots,'movement-en-dark-css-zoom-200.png')});
  await page.keyboard.press('Escape');
  await page.evaluate(()=>document.documentElement.style.zoom='');
  await page.setViewportSize({width:390,height:844});
  await page.emulateMedia({forcedColors:'active',colorScheme:'light'});
  await page.locator('[data-view=dashboard]').click();
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await assertLogo(page,'light');
  await page.locator('.brand').focus();
  await expect(page.locator('.brand')).toBeFocused();
  await page.screenshot({path:path.join(screenshots,'brand-en-forced-colors-light.png')});
  await overflow(page);
  await page.emulateMedia({colorScheme:'dark'});
  await assertLogo(page,'dark');
  await page.screenshot({path:path.join(screenshots,'brand-en-forced-colors-dark.png')});
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Typography: unavailable local fonts retain readable native fallbacks',{timeout:120000},async()=>{
 const screenshots=artifactDirectory('typography-fallback'),blocked=[];
 const v=await visit(browser,{scenario:'plain',width:1280,height:1000,beforeVisit:page=>page.route('**/fonts/**',route=>{blocked.push(new URL(route.request().url()).pathname);return route.abort('failed');})}),{page,observed}=v;
 try{
  await page.evaluate(()=>document.fonts.ready);assert.equal(new Set(blocked).size,2);
  for(const selector of ['#dashboard-greeting','.nav-item']){const fonts=await platformFonts(page,selector);assert.ok(fonts.length>0&&fonts.every(font=>!font.isCustomFont),JSON.stringify(fonts));}
  await expect(page.locator('#dashboard-greeting')).toContainText('Alba');
  await assertLogo(page,'light');
  await overflow(page);
  await page.screenshot({path:path.join(screenshots,'dashboard-local-fonts-unavailable.png')});
  assert.deepEqual(observed.errors,[]);
  assert.deepEqual(await page.evaluate(()=>__cspViolations),[]);
 }finally{await v.close();}
});
