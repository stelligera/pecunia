'use strict';
const {settleMotion}=require('./gui_preview/motion.cjs');
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {expect}=require('playwright/test');
const suite=require('./gui_preview/contract.cjs').createSuite('accessible-layout');
const {open,view,results}=suite;
const settled=page=>settleMotion(page);

test('Forced colors first and repeated activation retain native controls',async()=>{
 const p=await open('plain');try{
  const states=[];
  for(const scheme of ['light','dark'])for(const forcedColors of ['none','active','none','active']){
   await p.emulateMedia({colorScheme:scheme,forcedColors});
   const state=await p.evaluate(()=>{
    const select=document.querySelector('#annual-account'),primary=document.querySelector('#new-movement');
    const a=getComputedStyle(select),b=getComputedStyle(primary),logo=getComputedStyle(document.querySelector('.brand'),'::before');
    return {forced:matchMedia('(forced-colors:active)').matches,appearance:a.appearance,outline:b.outlineStyle,width:b.outlineWidth,mask:logo.maskImage};
   });
   if(forcedColors==='active'){assert.equal(state.appearance,'auto');assert.notEqual(state.outline,'none');assert.ok(parseFloat(state.width)>=1);assert.match(state.mask,/logo-light/);}
   states.push(state);
  }
  await p.emulateMedia({forcedColors:'active'});await view(p,'transactions');await p.locator('#new-movement').click();
  await expect(p.locator('dialog[open] [type=submit]')).toBeVisible();await p.keyboard.press('Escape');
  results.first_activation={emulated:true,states,physical:false};
 }finally{await p.close();}
});

test('Forced-color bars and legends have visible distinct system treatments',async()=>{
 const p=await open('plain');try{
  const before=await p.runtime.control('ORACLE','oracle');
  const text=await p.locator('#dashboard-charts').textContent();
  for(const colorScheme of ['light','dark']){
   await p.emulateMedia({colorScheme,forcedColors:'active'});
   const state=await p.evaluate(()=>{
    const styles=selector=>[...document.querySelectorAll(selector)].map(e=>{const s=getComputedStyle(e),r=e.getBoundingClientRect();return {background:s.backgroundColor,image:s.backgroundImage,border:s.borderTopStyle,adjust:s.forcedColorAdjust,w:r.width,h:r.height};});
    const probe=document.createElement('span');probe.style.color='Canvas';document.body.append(probe);
    const canvas=getComputedStyle(probe).color;probe.style.color='CanvasText';const ink=getComputedStyle(probe).color;probe.remove();
    return {bars:styles('.bar-fill,.month-bar'),income:styles('.income-dot')[0],expense:styles('.expense-dot')[0],deduction:styles('.deduction-dot')[0],canvas,ink,zero:[...document.querySelectorAll('.month-bar[data-height="0"]')].every(e=>e.getBoundingClientRect().height===0)};
   });
   assert.ok(state.bars.some(s=>s.w>0&&s.h>0));
   assert.ok(state.bars.filter(s=>s.w>0&&s.h>0).every(s=>s.adjust==='none'),'Only graph marks retain explicit system colors under forced adjustment');
   assert.notDeepEqual(state.income,state.expense);assert.notDeepEqual(state.expense,state.deduction);
   const luminance=color=>color.match(/[\d.]+/g).slice(0,3).map(Number).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
   const a=luminance(state.canvas),b=luminance(state.ink);assert.ok((Math.max(a,b)+.05)/(Math.min(a,b)+.05)>=3);
   assert.equal(state.income.background,state.ink);assert.equal(state.expense.background,state.canvas);assert.match(state.deduction.image,/repeating-linear-gradient/);assert.equal(state.zero,true);
  }
  await p.emulateMedia({forcedColors:'none'});
  assert.equal(await p.locator('#dashboard-charts').textContent(),text);
  assert.deepEqual(await p.runtime.control('ORACLE','oracle'),before);
 }finally{await p.close();}
 const empty=await open('no-movements');try{
  await empty.emulateMedia({forcedColors:'active'});await expect(empty.locator('#category-chart .bar-fill')).toHaveCount(0);await expect(empty.locator('#month-chart .month-bar')).toHaveCount(0);
 }finally{await empty.close();}
});

test('Short modal viewport scrolls the heading with its content',async()=>{
 for(const language of ['it-IT','en-GB']){
  const p=await open('plain',{language});try{
   await view(p,'settings');
   const c=require('../web/locales/'+language+'.json');
   await p.getByRole('button',{name:c['profiles.protect.title'],exact:true}).click();await settled(p);
   const d=p.locator('dialog[open]');
   assert.equal(await d.evaluate(e=>getComputedStyle(e).display),'flex');
   for(const width of [320,258]){
    await p.setViewportSize({width,height:227});
    const geometry=await d.evaluate(e=>{
     e.scrollTop=0;const header=e.querySelector('.dialog-header'),before=header.getBoundingClientRect().top;
     e.scrollTop=e.scrollHeight;
     return {scroll:e.scrollTop,shift:before-header.getBoundingClientRect().top,bodyOverflow:getComputedStyle(e.querySelector('.dialog-scroll')).overflowY,globalOverflow:document.documentElement.scrollWidth>innerWidth};
    });
    assert.ok(geometry.scroll>0&&geometry.shift>0,'Dialog itself must scroll the header away');
    assert.equal(geometry.bodyOverflow,'visible');assert.equal(geometry.globalOverflow,false);
    await d.locator('input[name=password]').focus();await expect(d.locator('input[name=password]')).toBeInViewport();
    await p.keyboard.press('Shift+Tab');await p.keyboard.press('Tab');
    await d.locator('.dialog-header button').focus();await expect(d.locator('.dialog-header button')).toBeInViewport();
   }
   await p.keyboard.press('Escape');
   await settled(p);await p.locator('[data-open-opening]').first().click();
   const amount=p.locator('#opening-balance-amount'),value=language==='it-IT'?'123,45':'123.45';await amount.fill(value);
   const before=await p.runtime.control('ORACLE','oracle');
   await p.locator('#opening-form [type=submit]').click();await expect(p.locator('#opening-dialog')).toBeHidden();
   await expect(p.locator('dialog[open]:not([hidden]) table')).toHaveCount(2);
   await p.keyboard.press('Escape');await expect(amount).toHaveValue(value);
   await p.keyboard.press('Escape');assert.deepEqual(await p.runtime.control('ORACLE','oracle'),before);
  }finally{await p.close();}
 }
});

test('Recovery has one voluntary named region and no secret in names or live output',async()=>{
 for(const language of ['it-IT','en-GB']){
  const p=await open('plain',{language});try{
   const before=await p.runtime.control('ORACLE','oracle'),c=require('../web/locales/'+language+'.json');
   await view(p,'settings');await p.getByRole('button',{name:c['profiles.protect.title'],exact:true}).click();
   const secret='Synthetic-Only-Recovery-42';
   await p.locator('dialog[open] [name=password]').fill(secret);await p.locator('dialog[open] [name=confirmation]').fill(secret);
   await p.getByRole('button',{name:c['profiles.recovery.create'],exact:true}).click();await settled(p);
   const d=p.locator('.recovery-dialog'),sheet=d.locator('.recovery-sheet'),include=d.locator('[name=include_password]');
   const cdp=await p.context().newCDPSession(p);
   const containsAX=async()=>{const tree=await cdp.send('Accessibility.getFullAXTree');return tree.nodes.some(n=>!n.ignored&&n.name?.value?.includes(secret));};
   assert.equal(await containsAX(),false);
   await include.check();assert.equal(await containsAX(),true);
   const safe=await d.evaluate((e,secret)=>({attrs:[...e.querySelectorAll('*')].every(n=>[...n.attributes].every(a=>!a.value.includes(secret))),live:[...e.querySelectorAll('[aria-live],[role=alert],[role=status]')].every(n=>!n.textContent.includes(secret)),focus:document.activeElement.name==='include_password'}),secret);
   assert.deepEqual(safe,{attrs:true,live:true,focus:true});
   await expect(sheet).toHaveAttribute('tabindex','0');await expect(sheet).toHaveAccessibleName(c['profiles.recovery.sheet_title']);
   await p.keyboard.press('Tab');await expect(sheet).toBeFocused();
   await include.uncheck();assert.equal(await containsAX(),false);
   await include.check();await p.keyboard.press('Escape');await expect(d).toHaveCount(0);
   assert.equal(await p.evaluate(secret=>document.body.textContent.includes(secret),secret),false);
   await cdp.detach();assert.deepEqual(await p.runtime.control('ORACLE','oracle'),before);
   await p.getByRole('button',{name:c['profiles.recovery.create'],exact:true}).click();await p.locator('.recovery-dialog [name=include_password]').check();
   await p.evaluate(async()=>{await(await import('/profiles.js')).sessionLost();});
   assert.equal(await p.evaluate(secret=>document.body.textContent.includes(secret),secret),false);
   await expect(p.locator('.recovery-sheet')).toHaveCount(0);
  }finally{await p.close();}
 }
});

test('Four autonomous views are reachable from the home map without writes',async()=>{
 const p=await open('plain');try{
  const before=await p.runtime.control('ORACLE','oracle');
  for(const name of ['dashboard','transactions','import','settings']){
   await p.locator('.brand').click();await expect(p.locator('#view-dashboard')).toBeVisible();
   await expect(p.locator('[data-view="'+name+'"]').first()).toBeVisible();await view(p,name);
   await expect(p.locator('#view-'+name)).toBeVisible();await expect(p.locator('.brand')).toHaveAttribute('href','#dashboard');
  }
  // Only canonical fragments can restore a view. Unknown values use the same safe default.
  const routes=['dashboard','transactions','import','settings'];
  for(const input of [...routes,'unknown','riepilogo','movimenti','importa','impostazioni','__proto__']){
   const canonical=routes.includes(input)?input:'dashboard';
   const result=await p.evaluate(async input=>{
    const length=history.length;
    (await import('/ui.js')).setView(input);
    return {length,after:history.length,hash:location.hash,route:JSON.parse(sessionStorage.getItem('pecunia.session')).route};
   },input);
   assert.equal(result.after,result.length,'Navigation replaces the current history entry');
   assert.equal(result.hash,'#'+canonical);assert.equal(result.route,canonical);
   await expect(p.locator('.view:not([hidden])')).toHaveCount(1);
   await expect(p.locator('#view-'+canonical)).toBeVisible();
   await expect(p.locator('[data-view="'+canonical+'"]')).toHaveClass(/active/);
   await p.evaluate(input=>history.replaceState(null,'','#'+input),input);
   await p.reload();await expect(p.locator('#view-'+canonical)).toBeVisible();
   await expect(p).toHaveURL(new RegExp('#'+canonical+'$'));
  }
  await p.evaluate(async()=>{(await import('/ui.js')).setView('import');history.replaceState(null,'',location.pathname);});
  await p.reload();await expect(p.locator('#view-import')).toBeVisible();
  // A real Back traversal must retain its entry, and reloading must restore that entry's view.
  await p.evaluate(async()=>{(await import('/ui.js')).setView('transactions');history.pushState(null,'','#settings');});
  await p.reload();await expect(p.locator('#view-settings')).toBeVisible();
  await p.goBack();await expect(p).toHaveURL(/#transactions$/);
  await p.reload();await expect(p.locator('#view-transactions')).toBeVisible();
  await expect(p).toHaveTitle(/Pecunia/);
  const cdp=await p.context().newCDPSession(p);const tree=await cdp.send('Accessibility.getFullAXTree');
  assert.equal(tree.nodes.some(n=>!n.ignored&&n.name?.value==='Columns'),false,'No literal Columns label in the synthetic Italian app state');
  await cdp.detach();assert.deepEqual(await p.runtime.control('ORACLE','oracle'),before);
 }finally{await p.close();}
});

test('Retained nodes clear synchronously and late close cannot affect a new sheet',async()=>{
 for(const reduced of [false,true]){
  const p=await open('plain');try{
   await p.emulateMedia({reducedMotion:reduced?'reduce':'no-preference'});
   const c=require('../web/locales/it-IT.json');await view(p,'settings');
   await p.getByRole('button',{name:c['profiles.protect.title'],exact:true}).click();
   const generated=require('node:crypto').randomUUID();
   await p.locator('dialog[open] [name=password]').fill(generated);await p.locator('dialog[open] [name=confirmation]').fill(generated);
   await p.getByRole('button',{name:c['profiles.recovery.create'],exact:true}).click();await p.locator('.recovery-dialog [name=include_password]').check();await settled(p);
   const proof=await p.evaluate(label=>{
    const old=document.querySelector('.recovery-dialog'),value=old.querySelector('.recovery-password-value'),include=old.querySelector('[name=include_password]');
    window.oldRecoveryClosed=new Promise(resolve=>old.addEventListener('close',()=>resolve(!value.textContent),{once:true}));
    old.close();const cleared=!value.textContent;
    include.checked=true;include.dispatchEvent(new Event('change'));const closureCleared=!value.textContent;
    [...document.querySelectorAll('dialog[open]:not([hidden]) button')].find(button=>button.textContent.trim()===label).click();
    const next=document.querySelector('.recovery-dialog[open]'),consent=next.querySelector('[name=include_password]');
    consent.checked=true;consent.dispatchEvent(new Event('change'));
    return {cleared,closureCleared,newPopulated:!!next.querySelector('.recovery-password-value').textContent};
   },c['profiles.recovery.create']);
   assert.deepEqual(proof,{cleared:true,closureCleared:true,newPopulated:true});
   assert.equal(await p.evaluate(()=>window.oldRecoveryClosed),true);
   assert.equal(await p.locator('.recovery-dialog[open] .recovery-password-value').evaluate((e,s)=>e.textContent===s,generated),true);
   const immediate=await p.evaluate(async()=>{
    const d=document.querySelector('.recovery-dialog[open]'),held=d.querySelector('.recovery-password-value');
    (await import('/ui.js')).closeDialogsImmediately();
    return !held.textContent;
   });
   assert.equal(immediate,true,'Immediate shared teardown must clear even retained DOM references');
   await settled(p);await expect(p.locator('.recovery-dialog')).toHaveCount(0);
  }finally{await p.close();}
 }
});


test('Dashboard, profile and pagination retain readable geometry',async()=>{
 const samples=[];
 for(const lang of ['it-IT','en-GB'])for(const width of [320,1440]){
  const p=await open('large',{lang,width,height:width===320?236:1000});try{
   const oracle=await p.runtime.control('ORACLE','oracle');
   const measure=selector=>p.locator(selector).evaluateAll(nodes=>nodes.map(e=>{
    const r=e.getBoundingClientRect(),range=document.createRange();range.selectNodeContents(e.querySelector('span')||e);
    const text=range.getBoundingClientRect();
    return {x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,overflow:e.scrollWidth>e.clientWidth+1,textWidth:text.width,textX:text.x,textRight:text.right,textY:text.y,textBottom:text.bottom};
   }));
   const filters=await measure('#dashboard-group,#dashboard-year,#dashboard-month');
   const months=await measure('.month-label');
   const chosen=await p.locator('#dashboard-year').inputValue();await p.locator('#dashboard-year').selectOption(chosen);
   await view(p,'settings');const profile=await measure('.definitive-profile-layout > .header-actions > button');
   await view(p,'transactions');const pager=await measure('#previous-page,#page-label,#next-page');
   await expect(p.locator('#previous-page')).toBeDisabled();await expect(p.locator('#next-page')).toBeEnabled();
   const first=await p.locator('#transactions-body').textContent();await p.locator('#next-page').click();
   await expect(p.locator('#previous-page')).toBeEnabled();assert.notEqual(await p.locator('#transactions-body').textContent(),first);
   await p.locator('#previous-page').click();await expect(p.locator('#previous-page')).toBeDisabled();
   assert.equal(await p.locator('#transactions-body').textContent(),first);
   assert.deepEqual(await p.runtime.control('ORACLE','oracle'),oracle);
   samples.push({lang,width,filters,months,profile,pager});
  }finally{await p.close();}
 }
 results.css320=samples;
 for(const sample of samples){
  for(const item of [...sample.filters,...sample.profile,...sample.pager])assert.equal(item.overflow,false,'Controls must not clip their content');
  if(sample.width===320){
   assert.ok([...sample.filters,...sample.profile,...sample.pager].every(r=>r.x>=0&&r.right<=320),'Controls stay inside viewport');
   assert.ok(sample.filters.every((r,i,a)=>i===0||r.y>=a[i-1].y+a[i-1].h),'Dashboard selects stack');
   assert.ok(sample.profile.every((r,i,a)=>i===0||r.y>=a[i-1].y+a[i-1].h),'Profile buttons stack');
   assert.ok(sample.pager[1].y<sample.pager[0].y&&sample.pager[1].y<sample.pager[2].y,'Page status above buttons');
  }
  assert.ok(sample.months.every((r,i,a)=>i===0||(r.textY>=a[i-1].textBottom||r.textX>=a[i-1].textRight-1)),'Month labels do not overlap');
 }
});


// Compare each action with its own usable container, not the global page width.
async function compactActions(page,selector){
 return page.locator(selector).evaluateAll(nodes=>nodes.filter(e=>e.getClientRects().length).map(e=>{
  const r=e.getBoundingClientRect(),parent=getComputedStyle(e.parentElement).display==='contents'?e.parentElement.parentElement:e.parentElement;
   const pr=parent.getBoundingClientRect(),s=getComputedStyle(parent);
  return {id:e.id,tag:e.tagName,cls:e.className,w:r.width,x:r.x,y:r.y,h:r.height,right:r.right,
   usable:pr.width-parseFloat(s.paddingLeft)-parseFloat(s.paddingRight)-parseFloat(s.borderLeftWidth)-parseFloat(s.borderRightWidth),
   clipped:e.scrollWidth>e.clientWidth+1,disabled:e.disabled===true};
 }));
}
const compactGroups={
 dashboard:'#new-plan,#show-deduction-movements,#view-dashboard [data-go="transactions"],.annual-scope',
 settings:'.settings-section-actions > button,.badge-panel-actions > button,.model-header-actions > button,.model-exchange-actions > button,#definitive-profile .panel-heading .header-actions > button,.product-card-buttons > button,#settings-categories > .settings-badge',
 import:'#view-import .steps > .step,#custom-reinspect,#save-custom-template,#custom-preview,#cancel-preview'
};
test('Main actions use their containers without changing data',async()=>{
 const samples=[];
 for(const lang of ['it-IT','en-GB']){
  const p=await open('plain',{lang});try{
   const oracle=await p.runtime.control('ORACLE','oracle');
   for(const width of [320,600,601,1440]){
    await p.setViewportSize({width,height:width===320?236:1000});
    const groups={};
    for(const route of ['dashboard','settings','import']){
     await view(p,route);groups[route]=await compactActions(p,compactGroups[route]);
     if(route==='dashboard'){
      groups.annual=await compactActions(p,'#annual-account');
      groups.goal=await p.locator('#savings-panel .eyebrow').evaluateAll(ns=>ns.map(e=>({display:getComputedStyle(e).display,text:e.textContent,html:e.innerHTML})));
     }
    }
    await view(p,'transactions');groups.filters=await compactActions(p,'#reset-filters,#toggle-bulk');
    samples.push({lang,width,groups});
   }
   assert.deepEqual(await p.runtime.control('ORACLE','oracle'),oracle);
  }finally{await p.close();}
 }
 results.compactGroups=samples;
 for(const s of samples)if(s.width<=600){
  for(const key of ['dashboard','settings','import','filters'])for(const r of s.groups[key]){
   assert.ok(Math.abs(r.w-r.usable)<2,'Main action must fill its usable container');assert.equal(r.clipped,false);
  }
  assert.ok(s.groups.goal.every(g=>g.display==='block'),'Goal heading uses natural inline text flow');
 }
});
test('Native short scroll frees the footer and preserves drafts',async()=>{
 const samples=[];
 for(const lang of ['it-IT','en-GB']){
  const p=await open('plain',{lang});try{
   const oracle=await p.runtime.control('ORACLE','oracle');await view(p,'transactions');
   for(const [width,height]of [[320,236],[600,1000],[601,1000],[1440,236],[1440,1000]]){
    await p.setViewportSize({width,height});await p.locator('#new-movement').click();await settled(p);
    const d=p.locator('#edit-dialog');
    const state=await d.evaluate(e=>{
     e.scrollTop=0;const header=e.querySelector('.dialog-header'),before=header.getBoundingClientRect().y;
     e.scrollTop=e.scrollHeight;
     return {footer:getComputedStyle(e.querySelector('.dialog-footer')).position,body:getComputedStyle(e.querySelector('.dialog-scroll')).overflowY,scroll:e.scrollTop,shift:before-header.getBoundingClientRect().y};
    });
    const actions=await compactActions(p,'#edit-form > .dialog-footer > button,#edit-form .preview-movement-footer-actions > button');
    await p.locator('#edit-amount').fill(await p.evaluate(async()=>(await import('/ui.js')).formatAmountInput(1200)));
    await p.locator('#edit-deduction-enabled').check();
    await p.locator('#copy-deduction-amount').click();
    assert.equal(await p.locator('#edit-deduction-amount').inputValue(),await p.locator('#edit-amount').inputValue());
    const deduction=await compactActions(p,'#edit-deduction-amount,#copy-deduction-amount');
    await p.locator('#edit-description').focus();await expect(p.locator('#edit-description')).toBeInViewport();
    await p.keyboard.press('Tab');assert.equal(await p.evaluate(()=>document.activeElement?.closest('#edit-dialog')!==null),true);
    await p.locator('#edit-form [type=submit]').focus();await expect(p.locator('#edit-form [type=submit]')).toBeInViewport();
    await p.locator('#edit-form [data-cancel-via]').focus();await expect(p.locator('#edit-form [data-cancel-via]')).toBeInViewport();
    await p.locator('#edit-form [data-cancel-via]').click();await settled(p);
    samples.push({lang,width,height,state,actions,deduction});
   }
   await view(p,'dashboard');await p.setViewportSize({width:320,height:236});await p.locator('#new-plan').click();
   const planned=await compactActions(p,'#edit-form[data-planned] .dialog-footer button');await p.locator('#close-edit').click();await settled(p);
   samples.push({lang,width:320,height:236,planned});
   assert.deepEqual(await p.runtime.control('ORACLE','oracle'),oracle);
  }finally{await p.close();}
 }
 results.compactEditors=samples;
 for(const s of samples){
  if(s.state&&s.height<=480){assert.equal(s.state.footer,'static');assert.equal(s.state.body,'visible');assert.ok(s.state.scroll>0&&s.state.shift>0);}
  if(s.width<=600)for(const r of [...(s.actions||[]),...(s.deduction||[]),...(s.planned||[])]){assert.ok(Math.abs(r.w-r.usable)<2,'Editor action fills container');assert.equal(r.clipped,false);}
 }
});


test('Import preview, fiscal action and small controls preserve semantics',async()=>{
 const samples=[];
 for(const lang of ['it-IT','en-GB']){
  const p=await open('plain',{lang,width:320,height:236});try{
   const oracle=await p.runtime.control('ORACLE','oracle');
   const fiscal=p.locator('#show-deduction-movements');await expect(fiscal).toHaveAttribute('type','button');
   await fiscal.focus();await p.keyboard.press('Tab');await p.keyboard.press('Shift+Tab');
   assert.notEqual(await fiscal.evaluate(e=>getComputedStyle(e).outlineStyle),'none');
   await p.emulateMedia({forcedColors:'active'});
   assert.ok(await fiscal.evaluate(e=>parseFloat(getComputedStyle(e).borderTopWidth)>=1));await p.emulateMedia({forcedColors:'none'});
   await fiscal.click();await expect(p.locator('#filter-deduction')).toBeChecked();
   await view(p,'settings');
   const small=await compactActions(p,'.product-delete,#settings-categories .badge-remove,.product-card .product-type-badge');
   assert.ok(small.length>0);
   for(const r of small)if(r.cls.includes('product-type-badge')){assert.ok(r.w<=r.usable);assert.equal(r.clipped,false);}else assert.ok(r.w<r.usable/2,'Small destructive controls remain separate');
   const trash=await p.locator('.product-card-actions').first().evaluate(e=>{const d=e.querySelector('.product-delete').getBoundingClientRect(),a=e.getBoundingClientRect();return Math.abs(d.x+d.width/2-a.x-a.width/2)<1;});
   assert.equal(trash,true);
   await view(p,'transactions');await p.locator('#new-movement').click();
   const amount=p.locator('#edit-amount');
   await amount.fill('12');
   await p.locator('#edit-kind').selectOption('transfer');
   assert.equal(await amount.inputValue(),'12');
   await expect(p.locator('.deduction-fields')).toBeHidden();
   await p.locator('#close-edit').click();
   await settled(p);
   await view(p,'import');
   await p.locator('#import-file').setInputFiles({name:'compact-synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;-1.23;Synthetic compact;EUR\n')});
   await expect(p.locator('#custom-mapping-panel')).toBeVisible();
   await p.selectOption('#custom-date-format','ymd');await p.selectOption('#custom-decimal','dot');
   for(const[field,column]of Object.entries({date:'1',amount:'2',description:'3',currency:'4'}))await p.selectOption('#custom-map-'+field,column);
   const mapping=await compactActions(p,'#custom-reinspect,#save-custom-template,#custom-preview');assert.equal(mapping.length,3);
   const steps=await p.locator('.steps').innerText();await p.locator('#custom-preview').click();await expect(p.locator('#preview-body tr')).toHaveCount(1);
   const preview=await compactActions(p,'#cancel-preview');assert.equal(preview.length,1);
   await p.locator('#cancel-preview').click();
   await expect(p.locator('#preview-panel')).toBeHidden();
   await expect(p.locator('#custom-mapping-panel')).toBeHidden();
   assert.equal(await p.locator('#import-file').inputValue(),'');
   for(const r of [...mapping,...preview]){assert.ok(Math.abs(r.w-r.usable)<2,'Import main action fills container');assert.equal(r.clipped,false);}
   assert.deepEqual(await p.runtime.control('ORACLE','oracle'),oracle);
   samples.push({lang,small,mapping,preview,steps});
  }finally{await p.close();}
 }
 results.compactStates=samples;
});


async function annualControlGeometry(page){
 return page.locator('#annual-account').evaluate(e=>{
  const box=n=>{const r=n.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,bottom:r.bottom};};
  const parent=e.closest('label'),s=getComputedStyle(parent),label=parent.querySelector('span');
  const children=[...e.querySelectorAll('selectedcontent .product-type-badge,selectedcontent .annual-name')].map(n=>({box:box(n),clipped:n.scrollWidth>n.clientWidth+1}));
  return {label:box(label),control:box(e),parent:box(parent),display:s.display,columns:s.gridTemplateColumns,
   usable:parent.clientWidth-parseFloat(s.paddingLeft)-parseFloat(s.paddingRight),value:e.value,children,clipped:e.scrollWidth>e.clientWidth+1};
 });
}
test('Annual label above the visible enriched select',async()=>{
 const samples=[];
 for(const lang of ['it-IT','en-GB']){
  const p=await open('plain',{lang});try{
   const oracle=await p.runtime.control('ORACLE','oracle');
   for(const width of [320,600,601,1440]){
    await p.setViewportSize({width,height:width===320?236:1000});await view(p,'dashboard');
    const select=p.locator('#annual-account'),values=await select.locator('option').evaluateAll(ns=>ns.map(n=>n.value));assert.ok(values.length>=2);
    const states=[];
    for(const value of [values[0],values[1]]){
     await select.selectOption(value);await expect(select).toHaveValue(value);
     await select.focus();await expect(select).toBeInViewport();
     states.push(await annualControlGeometry(p));
    }
    await select.press('Space');await expect(select.locator('option').first()).toBeVisible();await select.press('Escape');
    samples.push({lang,width,states});
   }
   assert.deepEqual(await p.runtime.control('ORACLE','oracle'),oracle);
  }finally{await p.close();}
 }
 results.finalAnnual=samples;
 for(const sample of samples)if(sample.width<=600)for(const s of sample.states){
  assert.ok(s.label.bottom<=s.control.y+1,'Visible label must be above visible select');
  assert.ok(Math.abs(s.label.x-s.control.x)<2,'Label and control align left');
  assert.ok(Math.abs(s.control.w-s.usable)<2,'Visible select fills usable label container');
  assert.equal(s.clipped,false);
  for(const c of s.children){assert.equal(c.clipped,false);assert.ok(c.box.x>=s.control.x-1&&c.box.right<=s.control.right+1,'Name and badge stay inside closed control');}
 }
});
test('Product type badges return to intrinsic width',async()=>{
 const samples=[];
 for(const lang of ['it-IT','en-GB']){
  const p=await open('plain',{lang});try{
   const oracle=await p.runtime.control('ORACLE','oracle');await view(p,'settings');
   for(const width of [320,600,601,1440]){
    await p.setViewportSize({width,height:width===320?236:1000});
    const badges=await p.locator('.product-card .product-type-badge').evaluateAll(ns=>ns.map(e=>{
     const r=e.getBoundingClientRect(),parent=e.parentElement,s=getComputedStyle(e),range=document.createRange();range.selectNodeContents(e);const text=range.getBoundingClientRect();
     return {text:e.textContent,w:r.width,h:r.height,x:r.x,y:r.y,parentW:parent.clientWidth,clipped:e.scrollWidth>e.clientWidth+1,
      fits:text.left>=r.left-1&&text.right<=r.right+1&&text.top>=r.top-1&&text.bottom<=r.bottom+1,
      padding:parseFloat(s.paddingLeft)+parseFloat(s.paddingRight),textW:text.width};
    }));
    assert.ok(new Set(badges.map(x=>x.text)).size>=2);
    const controls=await compactActions(p,'.product-card-buttons > button,.product-delete');samples.push({lang,width,badges,controls});
   }
   assert.deepEqual(await p.runtime.control('ORACLE','oracle'),oracle);
  }finally{await p.close();}
 }
 results.finalBadges=samples;
 for(const s of samples)for(const badge of s.badges){assert.equal(badge.clipped,false);assert.equal(badge.fits,true);if(s.width<=600)assert.ok(badge.w<badge.parentW-2,'Badge must not stretch to full header width');}
});

test('Planned movement editor keeps a full-width Cancel when narrow, also below 320px, and Cancel never writes',async()=>{
 const samples=[];
 for(const lang of ['it-IT','en-GB']){
  const p=await open('plain',{lang});try{
   const oracle=await p.runtime.control('ORACLE','oracle');
   for(const width of [1440,601,600,320,300,280]){
    await p.setViewportSize({width,height:900});
    const invoker=p.locator('#new-plan');
    await invoker.click();await settled(p);
    const footer=await p.locator('#edit-form > .dialog-footer').evaluate(f=>{
     const box=e=>e.getBoundingClientRect(),cancel=f.querySelector('[data-cancel-via]'),save=f.querySelector('[type=submit]');
     return {footer:box(f).width,cancel:box(cancel).width,save:box(save).width,cancelTop:box(cancel).top,saveTop:box(save).top,
      first:f.firstElementChild===cancel,clipped:[cancel,save].some(e=>e.scrollWidth>e.clientWidth+1)};
    });
    samples.push({lang,width,footer});
    const cancel=p.locator('#edit-form [data-cancel-via]');
    await cancel.focus();await expect(cancel).toBeInViewport();
    await p.keyboard.press('Enter');await settled(p);
    await expect(p.locator('#edit-dialog')).toBeHidden();await expect(invoker).toBeFocused();
   }
   assert.deepEqual(await p.runtime.control('ORACLE','oracle'),oracle,'Cancel writes nothing');
  }finally{await p.close();}
 }
 results.plannedFooter=samples;
 for(const {width,footer} of samples){
  assert.equal(footer.first,true,'Cancel keeps its place before Save');assert.equal(footer.clipped,false);
  if(width<=600){
   assert.ok(Math.abs(footer.cancel-footer.footer)<1,'Cancel fills the narrow footer at '+width);
   assert.ok(Math.abs(footer.save-footer.footer)<1,'Save fills the narrow footer at '+width);
   assert.ok(footer.cancelTop<footer.saveTop,'Stacked actions at '+width);
  }else{
   assert.ok(Math.abs(footer.cancelTop-footer.saveTop)<1,'Wide footer keeps one row at '+width);
   assert.ok(footer.cancel<footer.footer/2,'Wide Cancel keeps its own width at '+width);
  }
 }
});

test('Copy movement amount is a standard secondary action and copies the exact amount',async()=>{
 const samples=[];
 for(const [lang,scheme] of [['it-IT','light'],['en-GB','dark']]){
  const p=await open('plain',{lang,scheme});try{
   await view(p,'transactions');
   await p.locator('#new-movement').click();await settled(p);
   const copy=p.locator('#copy-deduction-amount');
   await expect(copy).toHaveClass(/\bsecondary\b/);
   await expect(copy).toHaveClass(/\bdeduction-copy\b/);
   await expect(copy).not.toHaveClass(/\bsmall\b/);
   await expect(copy).toBeDisabled();
   const amount=await p.evaluate(async()=>(await import('/ui.js')).formatAmountInput(123456));
   await p.locator('#edit-amount').fill(amount);
   await expect(copy).toBeDisabled();
   await p.locator('#edit-deduction-enabled').check();await expect(copy).toBeEnabled();
   await copy.click();
   assert.equal(await p.locator('#edit-deduction-amount').inputValue(),amount);
   const geometry=await copy.evaluate(button=>{
    const field=document.querySelector('#edit-deduction-amount');
    const box=button.getBoundingClientRect(),input=field.getBoundingClientRect();
    return {height:box.height,minHeight:getComputedStyle(button).minHeight,
     beside:box.left>=input.right,bottomAligned:box.bottom===input.bottom};
   });
   samples.push({lang,scheme,...geometry});
   assert.equal(geometry.minHeight,'40px');
   assert.ok(geometry.height>=40,'The ordinary action may grow with its text');
   assert.equal(geometry.beside,true);
   assert.equal(geometry.bottomAligned,true);
   await p.locator('#edit-deduction-enabled').uncheck();await expect(copy).toBeDisabled();
   await p.keyboard.press('Escape');await settled(p);
  }finally{await p.close();}
 }
 results.copyDeduction=samples;
});
