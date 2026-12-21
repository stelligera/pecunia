/* Profile and recovery contracts. Only isolated synthetic runtimes and credentials. */
'use strict';
const {settleMotion}=require('./gui_preview/motion.cjs');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {start,ready,watch,visit,assertClean,overflow,artifactDirectory,api,PASSWORD}=require('./gui_preview/runtime.cjs');
let browser;
before(async()=>{browser=await chromium.launch();});
after(async()=>{await browser?.close();});
const catalog=language=>JSON.parse(fs.readFileSync('web/locales/'+language+'.json','utf8'));

test('Page titles follow rendered year, route, language and session context without personal names',async()=>{
  const v=await visit(browser,{scenario:'plain'}),{page}=v;
  try{
    const c=catalog('it-IT');
    const year=await page.locator('#dashboard-year').inputValue();
    await expect(page).toHaveTitle('Pecunia - '+c['app.titles.balance'].replace('{year}',year));
    await page.locator('#dashboard-year').selectOption('2026');
    await expect(page).toHaveTitle('Pecunia - '+c['app.titles.balance'].replace('{year}','2026'));
    for(const route of ['transactions','import','settings']){
      await page.locator('[data-view='+route+']').click();
      await expect(page).toHaveTitle('Pecunia - '+await page.locator('#view-'+route+' h1').textContent());
    }
    await page.locator('#settings-language').selectOption('en-GB');
    await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
    await expect(page.locator('.definitive-access')).toHaveCount(0);
    await expect(page).toHaveTitle('Pecunia - '+catalog('en-GB')['settings.title']);
    await expect(page.locator('#definitive-profile-trigger')).toBeVisible();
    await page.locator('[data-view=settings]').click();
    await expect(page).toHaveTitle('Pecunia - '+catalog('en-GB')['settings.title']);
    await page.locator('#definitive-profile-trigger').click();
    await page.locator('#definitive-profile-menu').getByRole('button',{name:catalog('en-GB')['profiles.switch'],exact:true}).click();
    await expect(page.locator('.definitive-access')).toBeVisible();
    await expect(page).toHaveTitle('Pecunia - '+catalog('en-GB')['profiles.access.title']);
    assert.equal((await page.title()).includes('Alba'),false);
    await page.locator('.definitive-access button.primary').click();
    await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
    await page.evaluate(async()=>{await (await import('/profiles.js')).sessionLost();});
    await expect(page.locator('.definitive-access')).toBeVisible();
    await expect(page).toHaveTitle('Pecunia - '+catalog('en-GB')['profiles.access.title']);
    await assertClean(page,v.observed);
  }finally{await v.close();}
});

for(const [language,theme,width] of [['it-IT','light',1440],['en-GB','dark',390]]){
  test('New profile layout, live NFC comparison, meter and tooltip '+language,async()=>{
    const v=await visit(browser,{scenario:'empty',language,theme,width,hasTouch:width<400}),{page}=v,c=catalog(language);
    try{
      await expect(page).toHaveTitle('Pecunia - '+c['profiles.create.title']);
      const form=page.locator('.definitive-access form'),password=form.locator('[name=password]'),confirmation=form.locator('[name=confirmation]');
      await form.locator('[name=name]').fill('Synthetic profile');await form.locator('[name=protect]').check();
      await expect(form.locator('.password-feedback')).toBeHidden();
      const meter=form.getByRole('meter');await expect(meter).toHaveAttribute('aria-valuenow','0');
      await expect(meter).toHaveText('');
      const help=form.locator('.password-help'),tooltip=form.getByRole('tooltip');
      await expect(help.locator('use')).toHaveAttribute('href','/assets/information-fill.svg');
      const normal=await help.evaluate(e=>({color:getComputedStyle(e).color,bg:getComputedStyle(e).backgroundColor}));
      await help.hover();await expect(tooltip).toBeVisible();
      assert.deepEqual(await help.evaluate(e=>({color:getComputedStyle(e).color,bg:getComputedStyle(e).backgroundColor})),normal);
      assert.equal(await help.evaluate(e=>[e,...e.querySelectorAll('*')].every(n=>!n.hasAttribute('title'))),true,'No native duplicate');
      await expect(help).toHaveAttribute('aria-describedby',await tooltip.getAttribute('id'));
      const target=await help.boundingBox();assert.ok(target.width>=24&&target.height>=24);
      const tip=await tooltip.boundingBox();assert.ok(tip.y+tip.height<=target.y,'Tooltip above control');
      await page.mouse.move(tip.x+tip.width/2,tip.y+tip.height/2,{steps:10});await expect(tooltip).toBeVisible();
      await page.keyboard.press('Escape');await expect(tooltip).toBeHidden();await page.mouse.move(0,0);
      await help.focus();await page.keyboard.press('Tab');await page.keyboard.press('Shift+Tab');
      await expect(tooltip).toBeVisible();await page.keyboard.press('Escape');await expect(tooltip).toBeHidden();
      await expect(help).toBeFocused();
      if(width<400){await help.tap();await expect(tooltip).toBeVisible();await page.locator('.definitive-access h1').tap();await expect(tooltip).toBeHidden();}
      for(const [value,score] of [['abc','1'],['abcdefgh','2'],['abcdefghijkl','3'],['abcdefghijklmnop','4']]){
        await password.fill(value);await expect(meter).toHaveAttribute('aria-valuenow',score);
      }
      await confirmation.fill('mismatch');await expect(form.locator('.password-feedback')).toHaveText(c['profiles.password.mismatch']);
      await password.fill('mismatch');await expect(form.locator('.password-feedback')).toBeHidden();
      await password.fill('e\u0301'.repeat(8));await confirmation.fill('\u00e9'.repeat(8));
      await expect(form.locator('.password-feedback')).toBeHidden();
      await password.fill('abcdefgh');await expect(form.locator('.password-feedback')).toBeVisible();
      await confirmation.fill('abcdefgh');await expect(form.locator('.password-feedback')).toBeHidden();
      await confirmation.fill('');await expect(form.locator('.password-feedback')).toBeHidden();
      await expect(form.locator('.definitive-onboarding-passwords .notice')).toHaveCount(1);
      assert.equal(await form.evaluate(f=>{
        const p=f.querySelector('[name=confirmation]'),feedback=f.querySelector('.password-feedback'),meter=f.querySelector('.password-strength'),recovery=f.querySelector('.recovery-create'),submit=f.querySelector('button.primary');
        return Boolean(p.compareDocumentPosition(feedback)&Node.DOCUMENT_POSITION_FOLLOWING)&&Boolean(feedback.compareDocumentPosition(meter)&Node.DOCUMENT_POSITION_FOLLOWING)&&Boolean(recovery.compareDocumentPosition(submit)&Node.DOCUMENT_POSITION_FOLLOWING);
      }),true);
      await password.fill('abc');await confirmation.fill('abc');await form.locator('button.primary').click();
      await expect(password).toHaveAttribute('aria-invalid','true');
      assert.equal(await password.evaluate(e=>e.value.length===3),true,'Invalid draft retained');
      assert.equal(v.observed.calls.some(c=>c.path==='/api/public/profiles/create'),false);
      // Screenshots never include a recovery-sheet credential, even a synthetic one.
      await password.fill('abcdefghijklmnop');await confirmation.fill('abcdefghijklmnop');
      const shots=artifactDirectory('profile-review');
      await help.hover();await expect(tooltip).toBeVisible();
      await page.screenshot({path:path.join(shots,language+'-password-rules.png'),fullPage:true});
      await page.mouse.move(0,0);await password.fill('');await confirmation.fill('');await overflow(page);
      await page.screenshot({path:path.join(shots,language+'-new-profile.png'),fullPage:true});
      await page.setViewportSize({width:1280,height:1000});
      await page.evaluate(()=>document.documentElement.style.zoom='2');
      await help.focus();await page.keyboard.press('Tab');await page.keyboard.press('Shift+Tab');
      await expect(tooltip).toBeVisible();await overflow(page);
      const zoomBounds=await tooltip.boundingBox();assert.ok(zoomBounds.x>=0&&zoomBounds.x+zoomBounds.width<=1280);
      await page.screenshot({path:path.join(shots,language+'-tooltip-css-zoom.png'),fullPage:true});
      await page.keyboard.press('Escape');
      await assertClean(page,v.observed);
    }finally{await v.close();}
  });

  test('Recovery sheet monochrome print, labelled values and safe wrapping '+language,async()=>{
    const v=await visit(browser,{scenario:'empty',language,theme,width}),{page}=v,c=catalog(language);
    try{
      const name='Synthetic \u2013 profile \u2014 '+('\u540d\u524d'.repeat(15));
      await page.locator('[name=name]').fill(name);await page.locator('[name=protect]').check();
      const password=page.locator('[name=password]'),confirmation=page.locator('[name=confirmation]');
      const credential='e\u0301'.repeat(58)+'<&>abc';
      await password.fill(credential);await confirmation.fill(credential.normalize('NFC'));
      await page.getByRole('button',{name:c['profiles.recovery.create'],exact:true}).click();
      const dialog=page.locator('dialog.recovery-dialog'),sheet=dialog.locator('.recovery-sheet');
      await expect(dialog.locator('[name=include_password]')).not.toBeChecked();
      assert.equal(await sheet.locator('.recovery-value').first().textContent(),name,'User punctuation unchanged');
      await expect(sheet.locator('.recovery-password-value')).toHaveText('');
      assert.equal(await sheet.locator('.recovery-value').first().evaluate(e=>getComputedStyle(e).fontFamily.includes('monospace')),true);
      await dialog.locator('[name=include_password]').check();
      assert.equal(await sheet.locator('.recovery-password-value').evaluate((e,expected)=>e.textContent===expected,credential.normalize('NFC')),true);
      const aligned=async()=>sheet.evaluate(e=>{
        const values=[...e.querySelectorAll('.recovery-value')];
        return Math.abs(values[0].getBoundingClientRect().left-values[1].getBoundingClientRect().left)<1&&values.every(v=>v.scrollWidth<=v.clientWidth+1);
      });
      assert.equal(await aligned(),true,'Shared value column, screen');
      await page.emulateMedia({media:'print'});
      await page.evaluate(()=>document.documentElement.classList.add('printing-recovery'));
      assert.equal(await aligned(),true,'Shared value column, print with explicit consent');
      assert.equal(await sheet.locator('.recovery-password-value').evaluate((e,expected)=>e.textContent===expected,credential.normalize('NFC')),true);
      await page.evaluate(()=>document.documentElement.classList.remove('printing-recovery'));
      await page.emulateMedia({media:'screen'});
      await dialog.locator('[name=include_password]').uncheck();
      await overflow(page);const shots=artifactDirectory('recovery-review');
      await page.screenshot({path:path.join(shots,language+'-recovery.png'),fullPage:true});
      // Activate only the same print class used by window.print(); no password is present.
      await page.emulateMedia({media:'print'});
      await page.evaluate(()=>document.documentElement.classList.add('printing-recovery'));
      assert.equal(await aligned(),true,'Shared value column, print');
      const printed=await sheet.evaluate(e=>({
        background:getComputedStyle(e).backgroundColor,color:getComputedStyle(e).color,
        body:getComputedStyle(document.body).backgroundColor,width:e.getBoundingClientRect().width,
        font:getComputedStyle(e).fontSize,lines:[...e.querySelectorAll('.recovery-line')].every(r=>getComputedStyle(r).borderBottomStyle==='solid'),
        controls:[...e.closest('dialog').querySelectorAll('button,input')].some(e=>e.checkVisibility())
      }));
      assert.equal(printed.background,'rgb(255, 255, 255)');assert.equal(printed.body,'rgb(255, 255, 255)');
      assert.equal(printed.color,'rgb(0, 0, 0)');assert.equal(printed.font,'16px');assert.ok(printed.lines);assert.equal(printed.controls,false);
      assert.ok(printed.width>=width-2,'Print sheet uses available page width');
      await page.screenshot({path:path.join(shots,language+'-print-media.png'),fullPage:true});
      await page.pdf({path:path.join(shots,language+'-print-a4.pdf'),format:'A4',printBackground:false});
      await page.pdf({path:path.join(shots,language+'-print-letter.pdf'),format:'Letter',printBackground:false});
      for(const size of ['a4','letter']){
        const pdf=fs.readFileSync(path.join(shots,language+'-print-'+size+'.pdf'));
        assert.equal((pdf.toString('latin1').match(/\/Type\s*\/Page\b/g)||[]).length,1,'One unclipped print page');
      }
      await page.evaluate(()=>document.documentElement.classList.remove('printing-recovery'));await page.emulateMedia({media:'screen'});
      await page.keyboard.press('Escape');await expect(dialog).toHaveCount(0);
      await assertClean(page,v.observed);
    }finally{await v.close();}
  });
}

test('Authored active frontend text contains no em dash or en dash',()=>{
  for(const name of fs.readdirSync('web').filter(n=>/\.(js|html)$/.test(n))){
    assert.equal(/[\u2013\u2014]/u.test(fs.readFileSync('web/'+name,'utf8')),false,name);
  }
  for(const language of ['it-IT','en-GB'])assert.equal(/[\u2013\u2014]/u.test(JSON.stringify(catalog(language))),false,language);
});

test('Real profile creation keeps protected and unprotected flows and recovery revocation clears the secret',async()=>{
  for(const protectedProfile of [false,true]){
    const v=await visit(browser,{scenario:'empty'}),{page}=v;
    try{
      await page.locator('[name=name]').fill('Synthetic local profile');
      if(protectedProfile){
        await page.locator('[name=protect]').check();
        await page.locator('[name=password]').fill('Synthetic-Only-Password42');
        await page.locator('[name=confirmation]').fill('Synthetic-Only-Password42');
      }
      await page.locator('.definitive-access button.primary').click();
      await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
      await expect(page.locator('#definitive-profile .definitive-profile-name')).toHaveText('Synthetic local profile');
      assert.equal(v.observed.calls.filter(c=>c.path==='/api/public/profiles/create').length,1);
      await page.locator('[data-view=settings]').click();
      const c=catalog('it-IT');
      await page.getByRole('button',{name:c[protectedProfile?'profiles.password.change_title':'profiles.protect.title'],exact:true}).click();
      await page.locator('dialog [name=password]').fill('Synthetic-Only-Password42');
      await page.locator('dialog [name=confirmation]').fill('Synthetic-Only-Password42');
      await page.getByRole('button',{name:c['profiles.recovery.create'],exact:true}).click();
      await page.locator('[name=include_password]').check();
      await page.evaluate(async()=>{await (await import('/profiles.js')).sessionLost();});
      await expect(page.locator('dialog[open]')).toHaveCount(0);
      await expect(page.locator('.recovery-password-value')).toHaveCount(0);
      assert.equal(await page.evaluate(()=>document.body.textContent.includes('Synthetic-Only-Password42')),false);
      await assertClean(page,v.observed);
    }finally{await v.close();}
  }
});

for(const [language,theme] of [['it-IT','light'],['en-GB','dark']]){
  test('Access/dashboard refinements '+language,async()=>{
    const c=catalog(language),v=await visit(browser,{scenario:'protected',language,theme,width:language==='en-GB'?390:1440}),{page}=v;
    try{
      v.runtime.expectCredentialFailure();
      v.observed.expectHttpFailure('/api/public/open',403);
      await page.locator('[name=unlock]').fill('Synthetic-Wrong-Password42');
      await page.locator('.definitive-access button.primary').click();
      const error=page.locator('.definitive-access [role=alert]');await expect(error).toBeVisible();
      const spacing=await page.locator('.definitive-access form').evaluate(f=>{
        // The shared password frame owns the field's visible border and its outer spacing.
        const password=f.querySelector('[name=unlock]').closest('.password-control').getBoundingClientRect(),error=f.querySelector('[role=alert]').getBoundingClientRect(),button=f.querySelector('button.primary').getBoundingClientRect();
        return [error.top-password.bottom,button.top-error.bottom];
      });
      assert.ok(Math.abs(spacing[0]-spacing[1])<1&&spacing.every(n=>n>0&&n<=16),'Equal compact access-error gaps');
      assert.equal(await error.evaluate(e=>e.previousElementSibling.contains(document.querySelector('[name=unlock]'))),true);
      await expect(page.locator('[name=unlock]')).toHaveAttribute('aria-describedby','profile-open-error');
      await expect(page.getByRole('button',{name:c['backups.restore.action'],exact:true})).toBeVisible();
      const shots=artifactDirectory('access-dashboard');
      await page.screenshot({path:path.join(shots,language+'-access-error.png'),fullPage:true});
      await page.locator('[name=unlock]').fill(PASSWORD);await page.locator('.definitive-access button.primary').click();
      await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
      const snapshot=(await api(page,v.observed.credentials,'/api/state?year=2026')).body.state;
      const cash=snapshot.settings.product_layout.ungrouped_products[0];
      assert.equal((await api(page,v.observed.credentials,'/api/transactions/save',{expected_revision:snapshot.revision,transaction_id:null,product_id:cash.id,kind:'income',amount_minor:1,date:'2001-01-01',description:'Selectable sparse year'})).status,200);
      await page.evaluate(async()=>{await (await import('/state.js')).refresh();});
      await page.locator('#dashboard-group').selectOption({label:'Synthetic Group A'});
      await page.locator('#dashboard-year').selectOption('2001');
      await expect(page).toHaveTitle('Pecunia - '+c['app.titles.balance'].replace('{year}','2001'));
      await expect(page.locator('#month-chart .chart-empty')).toHaveText(c['dashboard.chart.year_empty']);
      await expect(page.locator('#annual-account').locator('..')).toBeVisible();
      await expect(page.locator('#planned-summary')).toBeVisible();
      await page.screenshot({path:path.join(shots,language+'-dashboard.png'),fullPage:true});
      await page.locator('[data-view=transactions]').click();await page.locator('[data-view=dashboard]').click();
      await expect(page).toHaveTitle('Pecunia - '+c['app.titles.balance'].replace('{year}','2001'));
      await page.locator('#dashboard-group').selectOption('');
      await page.locator('#dashboard-year').selectOption('2026');
      await expect(page.locator('#month-chart .month-column')).toHaveCount(12);
      await assertClean(page,v.observed);
    }finally{await v.close();}
  });
  test('Empty products and field hover '+language,async()=>{
    const c=catalog(language),v=await visit(browser,{scenario:'empty',language,theme,width:language==='en-GB'?390:1440,hasTouch:language==='en-GB'}),{page}=v;
    try{
      const shots=artifactDirectory('empty-hover');
      const field=page.locator('[name=name]');await page.mouse.move(0,0);
      const border=e=>e.evaluate(n=>getComputedStyle(n).borderColor);
      const normal=await border(field);
      await page.screenshot({path:path.join(shots,language+'-field-normal.png'),fullPage:true});
      await field.hover();
      await page.screenshot({path:path.join(shots,language+'-field-hover.png'),fullPage:true});
      assert.notEqual(await border(field),normal);
      await field.focus();const focused=await border(field);await field.hover();assert.equal(await border(field),focused);
      await page.screenshot({path:path.join(shots,language+'-field-focus.png'),fullPage:true});
      await field.fill('Synthetic empty');await page.locator('.definitive-access button.primary').click();
      await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
      await expect(page.locator('#annual-title')).toHaveText(c['dashboard.annual.title']);
      await expect(page.locator('#annual-account').locator('..')).toBeHidden();
      await expect(page.locator('#annual-empty')).toHaveText(c['dashboard.annual.no_products']);
      await expect(page.locator('#month-chart .chart-empty')).toHaveText(c['dashboard.chart.year_empty']);
      await expect(page.locator('#planned-body .chart-empty')).toHaveText(c['plans.list.empty']);
      const placeholder=await page.locator('#planned-body .chart-empty').boundingBox();
      assert.ok(placeholder.x>=0&&placeholder.x+placeholder.width<=await page.evaluate(()=>innerWidth),'Empty plan text fits viewport');
      await page.screenshot({path:path.join(shots,language+'-no-products.png'),fullPage:true});
      await page.locator('[data-view=transactions]').click();
      // Probe the same existing fields in a real modal; their behaviour remains native.
      await page.evaluate(async()=>{(await import('/ui.js')).modal('profiles.create.title','profiles.create.description',parent=>{
        const select=document.createElement('select');select.name='hover-select';select.add(new Option('Synthetic','one'));
        const area=document.createElement('textarea');area.name='hover-area';parent.append(select,area);
      });});
      for(const name of ['hover-select','hover-area']){
        const e=page.locator('[name='+name+']');await page.mouse.move(0,0);const plain=await border(e);await e.hover();assert.notEqual(await border(e),plain);
        await e.evaluate(e=>e.setAttribute('aria-invalid','true'));const invalid=await border(e);await page.mouse.move(0,0);assert.equal(await border(e),invalid);
        await e.evaluate(e=>{e.removeAttribute('aria-invalid');e.disabled=true;});const disabled=await border(e);await e.hover({force:true});assert.equal(await border(e),disabled);
      }
      await page.screenshot({path:path.join(shots,language+'-modal-hover.png'),fullPage:true});await page.keyboard.press('Escape');
      await page.locator('[data-view=settings]').click();await page.locator('[data-add-badge=accounts]').click();
      await page.locator('#badge-name').fill('Synthetic first product');await page.locator('#save-badge').click();
      // A new product without opening balance has no consequence that needs a second consent.
      await expect(page.locator('#badge-dialog')).not.toBeVisible();
      await expect(page.getByRole('dialog',{name:c['common.actions.confirm_changes'],exact:true})).toHaveCount(0);
      const created=(await api(page,v.observed.credentials,'/api/state?year=2026')).body.state.settings.product_layout;
      assert.deepEqual([...created.groups.flatMap(g=>g.products),...created.ungrouped_products].map(p=>p.name),['Synthetic first product']);
      await page.locator('[data-view=dashboard]').click();
      await expect(page.locator('#annual-account').locator('..')).toBeVisible();
      await expect(page.locator('#annual-empty')).toBeHidden();
      await expect(page.locator('#month-chart .chart-empty')).toBeVisible();
      await assertClean(page,v.observed);
    }finally{await v.close();}
  });
}

test('Zero-net actual movements are still chart data',async()=>{
 const v=await visit(browser,{scenario:'no-movements'}),{page}=v;
 try{
  let value=(await api(page,v.observed.credentials,'/api/state?year=2026')).body.state;
  const product=value.settings.product_layout.groups[0].products[0];
  for(const [kind,amount] of [['income',500],['expense',-500]]){
   const result=await api(page,v.observed.credentials,'/api/transactions/save',{expected_revision:value.revision,transaction_id:null,product_id:product.id,kind,amount_minor:amount,date:'2026-11-20',description:'Synthetic zero net',category_id:null,note:'',deduction_minor:null});
   assert.equal(result.status,200);value=(await api(page,v.observed.credentials,'/api/state?year=2026')).body.state;
  }
  await page.evaluate(async()=>{await (await import('/state.js')).refresh();});
  await expect(page.locator('#month-chart .chart-empty')).toHaveCount(0);await expect(page.locator('#month-chart .month-column')).toHaveCount(12);
 }finally{await v.close();}
});

for(const [language,theme,width] of [['it-IT','light',1440],['en-GB','dark',390]]){
  test('Access/profile/backup refinement drafts, persistence, errors and revocation '+language,async()=>{
    const v=await visit(browser,{scenario:'protected',language,theme,width}),{page,observed}=v,c=catalog(language),shots=artifactDirectory('profile-backup-refinements');
    const writes=endpoint=>observed.calls.filter(r=>r.path===endpoint&&r.method==='POST').length;
    const state=async()=>(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
    const dialog=page.locator('dialog[open]');
    try{
      await expect(page.locator('#profile-open-error')).toBeHidden();
      const gap=await page.locator('.definitive-access form').evaluate(f=>f.querySelector('button.primary').getBoundingClientRect().top-f.querySelector('[name=unlock]').getBoundingClientRect().bottom);
      assert.ok(gap>0&&gap<=16,'Hidden error leaves only the normal form gap');
      await page.screenshot({path:path.join(shots,language+'-access-clean.png'),fullPage:true});
      await page.locator('[name=unlock]').fill(PASSWORD);await page.locator('.definitive-access button.primary').click();
      await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);await page.locator('[data-view=settings]').click();
      const trigger=page.locator('#profile-lock-settings'),initial=await state(),lockWrites=writes('/api/profile/lock-minutes');
      await trigger.click();await expect(dialog).toHaveClass(/modal-standard/);
      for(let i=0;i<6;i++){
        await page.keyboard.press('Tab');
        // Native dialogs also permit Tab to browser chrome, never to inert page controls.
        assert.equal(await dialog.evaluate(e=>!document.hasFocus()||e.contains(document.activeElement)),true,'Page focus stays in the modal');
      }
      await expect(dialog.locator('[name=lock_minutes]')).toHaveValue(String(initial.lock_minutes));
      assert.deepEqual(await dialog.locator('[name=lock_minutes]').evaluate(e=>({type:e.type,min:e.min,max:e.max,step:e.step,required:e.required})),{type:'number',min:'5',max:'240',step:'1',required:true});
      await dialog.locator('[name=lock_minutes]').fill('5');await dialog.press('Escape');await expect(trigger).toBeFocused();
      assert.equal(writes('/api/profile/lock-minutes'),lockWrites);assert.equal((await state()).lock_minutes,initial.lock_minutes);
      for(const close of ['cancel','x']){
        await trigger.click();await dialog.locator('[name=lock_minutes]').fill('5');
        if(close==='cancel')await dialog.locator('.dialog-footer button').first().click();else await dialog.locator('.dialog-header button').click();
        await expect(trigger).toBeFocused();assert.equal(writes('/api/profile/lock-minutes'),lockWrites);
      }
      await trigger.click();await dialog.locator('[name=lock_minutes]').fill('5');
      await overflow(page);await page.screenshot({path:path.join(shots,language+'-lock.png'),fullPage:true});
      await dialog.locator('button.primary').click();await expect(dialog).toHaveCount(0);await expect(trigger).toBeFocused();
      assert.equal(writes('/api/profile/lock-minutes'),lockWrites+1);assert.equal((await state()).lock_minutes,5);
      await trigger.click();await expect(dialog.locator('[name=lock_minutes]')).toHaveValue('5');
      await dialog.locator('[name=lock_minutes]').fill('30');
      observed.expectHttpFailure('/api/profile/lock-minutes',409);
      await page.route('**/api/profile/lock-minutes',route=>route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:{code:'data.conflict'}})}));
      await dialog.locator('button.primary').click();await expect(dialog.locator('[role=alert]')).toBeVisible();
      await expect(dialog.locator('[name=lock_minutes]')).toHaveValue('30');assert.equal((await state()).lock_minutes,5);
      await page.unroute('**/api/profile/lock-minutes');await dialog.press('Escape');

      await page.locator('#definitive-profile').getByRole('button',{name:c['profiles.password.change_title'],exact:true}).click();
      const form=dialog.locator('form');
      assert.equal(await dialog.locator('.dialog-scroll > .notice.warning').textContent(),c['profiles.password.old_backups']);
      assert.equal(await dialog.locator('.dialog-scroll > .notice.warning').evaluate(e=>e.previousElementSibling.classList.contains('definitive-onboarding-copy')),true);
      assert.deepEqual(await form.locator('input[type=password]').evaluateAll(nodes=>nodes.map(n=>n.name)),['old','password','confirmation']);
      await expect(form.locator('.notice.info')).toHaveText(c['profiles.password.keep_safe']);
      // The dialog is open (its text was checked above), so its entrance scale(.98) transition is already listed:
      // measure after it ends, because the two boxes below are read at different moments.
      await settleMotion(page);
      const recovery=form.getByRole('button',{name:c['profiles.recovery.create'],exact:true});
      assert.ok(Math.abs((await recovery.boundingBox()).width-(await form.boundingBox()).width)<1,'Full-width recovery action');
      await expect(form.locator('button.primary')).not.toHaveClass(/danger-action/);
      const fieldGaps=await form.evaluate(f=>{
        // Compare complete field groups, including the new password's taller
        // label with its native help button, rather than only input rectangles.
        const groups=[...f.querySelectorAll('input[type=password]')].map(e=>e.closest('.password-group'));
        if(new Set(groups).size!==3||!f.querySelector('[role=meter]'))throw Error('Three password groups and their strength meter are required');
        const boxes=groups.map(e=>e.getBoundingClientRect());
        return [boxes[1].top-boxes[0].bottom,boxes[2].top-boxes[1].bottom];
      });
      assert.ok(Math.abs(fieldGaps[0]-fieldGaps[1])<=3,'Password field groups have uniform spacing');
      await overflow(page);await page.screenshot({path:path.join(shots,language+'-password-clean.png'),fullPage:true});
      await form.locator('[name=old]').fill(PASSWORD);await form.locator('[name=password]').fill(PASSWORD+'V2');await form.locator('[name=confirmation]').fill('Synthetic mismatch');
      const passwordWrites=writes('/api/profile/password');await form.locator('[name=confirmation]').press('Enter');assert.equal(writes('/api/profile/password'),passwordWrites);
      await form.locator('button.primary').click();await expect(form.locator('[role=alert]').first()).toBeVisible();assert.equal(writes('/api/profile/password'),passwordWrites);
      await form.locator('.password-help').focus();
      await page.keyboard.press('Tab');
      await page.keyboard.press('Shift+Tab');
      await expect(form.getByRole('tooltip')).toBeVisible();
      await page.keyboard.press('Escape');
      await overflow(page);await page.screenshot({path:path.join(shots,language+'-password.png'),fullPage:true});await dialog.press('Escape');

      const backup=page.locator('#definitive-profile').getByRole('button',{name:c['backups.automatic.title'],exact:true});
      const saved=(await state()).backup_settings,backupWrites=writes('/api/backups/settings');
      await backup.click();await expect(dialog.locator('.notice.info')).toHaveText(c['backups.automatic.no_success']);
      await expect(dialog.locator('.notice.warning')).toBeHidden();await expect(dialog.locator('.definitive-backup-options')).toBeHidden();
      await page.screenshot({path:path.join(shots,language+'-backup-off.png'),fullPage:true});
      await dialog.locator('[name=automatic]').check();await expect(dialog.locator('.notice.warning')).toBeVisible();
      assert.equal(await dialog.locator('.notice.warning').evaluate(e=>e.previousElementSibling.contains(document.querySelector('dialog[open] [name=automatic]'))),true);
      const pathCode=dialog.locator('.backup-default-folder code');await expect(pathCode).toHaveCount(1);
      assert.match(await pathCode.textContent(),/^%LOCALAPPDATA%\\Pecunia\\backups\\\[/);
      const fonts=await pathCode.evaluate(e=>[getComputedStyle(e).fontFamily,getComputedStyle(e.parentElement).fontFamily]);assert.notEqual(fonts[0],fonts[1]);
      assert.equal(await dialog.locator('.backup-default-folder').textContent(),c['backups.automatic.default_folder']);
      assert.equal(writes('/api/backups/settings'),backupWrites);assert.deepEqual((await state()).backup_settings,saved);
      await overflow(page);await page.screenshot({path:path.join(shots,language+'-backup-on.png'),fullPage:true});
      await dialog.press('Escape');assert.deepEqual((await state()).backup_settings,saved);
      await backup.click();await expect(dialog.locator('[name=automatic]')).not.toBeChecked();await dialog.locator('[name=automatic]').check();
      await dialog.locator('button.primary').click();await expect(dialog).toHaveCount(0);assert.equal(writes('/api/backups/settings'),backupWrites+1);
      await backup.click();await expect(dialog.locator('.notice.warning')).toBeVisible();await expect(dialog.locator('.definitive-backup-options')).toBeVisible();
      await dialog.locator('[name=automatic]').uncheck();await expect(dialog.locator('.notice.warning')).toBeHidden();await dialog.press('Escape');
      assert.equal((await state()).backup_settings.auto_enabled,true);
      await trigger.click();await page.evaluate(async()=>{await(await import('/profiles.js')).sessionLost();});
      await expect(dialog).toHaveCount(0);await expect(page.locator('.definitive-access')).toBeVisible();
      assert.equal(writes('/api/profile/lock-minutes'),lockWrites+2);await assertClean(page,observed);
    }finally{await v.close();}
  });
}

for(const [language,theme,width] of [['it-IT','light',1440],['en-GB','dark',390]]){
  test('Dashboard introduction uses whole-profile state and empty charts align '+language,async()=>{
    const c=catalog(language),shots=artifactDirectory('dashboard-introduction');
    for(const scenario of ['empty','no-movements','plain']){
      const v=await visit(browser,{scenario,language,theme,width}),{page}=v;
      try{
        if(scenario==='empty'){
          await page.locator('.definitive-access [name=name]').fill('Synthetic Empty');
          await page.locator('.definitive-access button.primary').click();
          await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
        }
        const intro=page.locator('#dashboard-empty'),headerImport=page.locator('#view-dashboard .dashboard-sticky-controls [data-go=import]');
        const headerNew=page.locator('#dashboard-new-movement');
        if(scenario==='empty'){
          await expect(intro).toBeVisible();await expect(intro.locator('h2')).toHaveText(c['dashboard.intro.products_title']);
          await expect(intro.locator('p')).toHaveText(c['dashboard.intro.products_description']);
          await expect(headerImport).toBeHidden();await expect(headerNew).toBeHidden();await expect(intro.locator('button use')).toHaveAttribute('href','/assets/add-circle-line.svg');
        }else{
          await expect(headerImport).toBeVisible();await expect(headerNew).toBeVisible();
          await expect(headerNew).toHaveText(c['transactions.editor.new_title']);
          if(scenario==='no-movements'){
            await expect(intro).toBeVisible();await expect(intro.locator('h2')).toHaveText(c['dashboard.intro.transactions_title']);
            await expect(intro.locator('p > span')).toHaveText([c['dashboard.intro.transactions_description'],c['dashboard.intro.edit_after_import']]);
            for(const span of await intro.locator('p > span').all())await expect(span).toHaveAttribute('lang',language);
            await expect(intro.locator('button')).toHaveAttribute('data-go','import');
          }else await expect(intro).toBeHidden();
        }
        if(scenario==='plain')await page.locator('#dashboard-group').selectOption({label:'Synthetic Group B'});
        await page.locator('#dashboard-year').selectOption('2026');
        await expect(page.locator('#dashboard-year option')).toHaveText(['2026']);
        await expect(page).toHaveTitle('Pecunia - '+c['app.titles.balance'].replace('{year}','2026'));
        await expect(page.locator('#month-chart .chart-empty')).toBeVisible();
        if(scenario==='plain')await expect(intro).toBeHidden();else await expect(intro).toBeVisible();
        const positions=await page.locator('#dashboard-charts > article').evaluateAll(panels=>panels.map(panel=>{
          const box=panel.querySelector('.chart-empty').getBoundingClientRect(),heading=panel.querySelector('.panel-heading').getBoundingClientRect();
          return {offset:box.top+box.height/2-heading.bottom,center:box.top+box.height/2};
        }));
        assert.ok(Math.abs(positions[0].offset-positions[1].offset)<1,'Shared empty-chart vertical alignment');
        if(width>1000)assert.ok(Math.abs(positions[0].center-positions[1].center)<1,'Desktop placeholders share a baseline');
        await overflow(page);await page.locator('#dashboard-charts').screenshot({path:path.join(shots,language+'-'+scenario+'-charts.png')});
        await page.screenshot({path:path.join(shots,language+'-'+scenario+'-dashboard.png')});
        if(scenario==='empty'){
          // Without a product the shared entry path opens no editor, also from Movements, where the action stays.
          await page.locator('[data-view=transactions]').click();await page.locator('#new-movement').click();
          await expect(page.locator('#global-error')).toHaveText(c['transactions.editor.product_required']);
          await expect(page.locator('#edit-dialog')).toBeHidden();
          await page.locator('[data-view=dashboard]').click();
          await intro.getByRole('button',{name:c['dashboard.intro.create_product'],exact:true}).click();
          await expect(page.locator('#view-settings')).toBeVisible();
          assert.equal(await page.locator('#settings-products-panel').evaluate(e=>e.contains(document.activeElement)),true);
          // Native scrolling clamps at the document end when there is too little content below the section.
          const scroll=await page.locator('#settings-products-panel').evaluate(e=>({top:e.getBoundingClientRect().top+scrollY,maximum:document.documentElement.scrollHeight-innerHeight,actual:scrollY}));
          assert.ok(Math.abs(scroll.actual-Math.min(scroll.top,scroll.maximum))<1,'Products section reaches its exact attainable scroll position '+JSON.stringify(scroll));
        }
        if(scenario==='no-movements'){
          // A product without movements is enough for the first manual movement.
          await headerNew.click();await expect(page.locator('#edit-dialog')).toBeVisible();
          await expect(page.locator('#edit-account')).not.toHaveValue('');
          await page.keyboard.press('Escape');await expect(page.locator('#edit-dialog')).toBeHidden();await expect(headerNew).toBeFocused();
          await intro.locator('button').click();await expect(page.locator('#view-import')).toBeVisible();
        }
        await assertClean(page,v.observed);
      }finally{await v.close();}
    }
  });
}

for(const [browserLanguage,otherLanguage] of [['it-IT','en-GB'],['en-GB','it-IT']]){
  test('Without a saved choice the language preference is System and follows the browser '+browserLanguage,async()=>{
    const runtime=await start({scenario:'plain',language:browserLanguage}),file=path.join(runtime.directory,'preferences.json');
    // A new installation has no preferences file: remove the one the synthetic setup wrote for this instance only.
    fs.rmSync(file);
    const context=await browser.newContext({locale:browserLanguage}),page=await context.newPage(),observed=watch(page);
    const shown=()=>page.evaluate(async()=>{const {I18n}=await import('/i18n.js');return {preference:I18n.preference,language:I18n.language,lang:document.documentElement.lang,selected:document.getElementById('settings-language').value};});
    const saved=()=>JSON.parse(fs.readFileSync(file,'utf8')).language;
    try{
      await page.goto(runtime.url);await ready(page);
      assert.deepEqual(await shown(),{preference:'system',language:browserLanguage,lang:browserLanguage,selected:'system'});
      assert.equal((await api(page,observed.credentials,'/api/public/bootstrap',undefined,{publicCall:true})).body.preferences.language,'system');
      assert.equal(fs.existsSync(file),false,'Reading the preference never writes it');
      // An explicit choice is saved and survives a reload.
      await page.locator('[data-view=settings]').click();await page.selectOption('#settings-language',otherLanguage);
      await expect(page.locator('html')).toHaveAttribute('lang',otherLanguage);await ready(page);
      assert.equal(saved(),otherLanguage);
      await page.reload();await ready(page);
      assert.deepEqual(await shown(),{preference:otherLanguage,language:otherLanguage,lang:otherLanguage,selected:otherLanguage});
      // Returning to System is saved as System and shows the browser's language again.
      await page.locator('[data-view=settings]').click();await page.selectOption('#settings-language','system');
      await expect(page.locator('html')).toHaveAttribute('lang',browserLanguage);await ready(page);
      assert.equal(saved(),'system');
      await page.reload();await ready(page);
      assert.deepEqual(await shown(),{preference:'system',language:browserLanguage,lang:browserLanguage,selected:'system'});
      await assertClean(page,observed);
    }finally{await context.close();await runtime.stop();}
  });
}

for(const language of ['it-IT','en-GB']){
  test('Empty states show only catalogue text in every view '+language,async()=>{
    // Placeholders of a programming value, never a translation or user data.
    const leaked=/\[object Object\]|\bundefined\b|\bNaN\b/;
    for(const scenario of ['empty','no-movements']){
      const v=await visit(browser,{scenario,language}),{page}=v;
      try{
        if(scenario==='empty'){
          await page.locator('.definitive-access [name=name]').fill('Synthetic Empty');
          await page.locator('.definitive-access button.primary').click();
          await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
        }
        for(const route of ['dashboard','transactions','import','settings']){
          await page.locator('[data-view='+route+']').click();await expect(page.locator('#view-'+route)).toBeVisible();
          const shown=await page.locator('#view-'+route).innerText();
          assert.doesNotMatch(shown,leaked,scenario+' '+route+' shows a programming placeholder');
        }
        await assertClean(page,v.observed);
      }finally{await v.close();}
    }
  });
}

for(const [language,theme,width] of [['it-IT','light',1440],['en-GB','dark',390]]){
 test('Settings confirmations cancellation and safe reload '+language,async()=>{
  const v=await visit(browser,{scenario:'empty',language,theme,width}),{page,observed}=v,c=catalog(language),shots=artifactDirectory('settings-confirmations');
  const snapshot=async()=>(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  const savedProducts=s=>[...s.settings.product_layout.groups.flatMap(g=>g.products),...s.settings.product_layout.ungrouped_products];
  const saveCalls=()=>observed.calls.filter(r=>r.path==='/api/settings/save'&&r.method==='POST').length;
  const submit=()=>page.locator('#save-badge').click();
  const openNew=()=>page.locator('[data-add-badge=accounts]').click();
  const reload=async()=>{await page.locator('#badge-dialog [data-reload-settings]').click();await expect(page.locator('#delete-confirm-dialog')).not.toBeVisible();await expect(page.locator('#toast')).toHaveText(c['settings.reload.done']);};
  const competing=async(body)=>{const s=await snapshot(),result=await api(page,observed.credentials,'/api/settings/save',{expected_revision:s.revision,...body});assert.equal(result.status,200);};
  try{
   await page.locator('[name=name]').fill('Synthetic Settings');
   await page.locator('.definitive-access button.primary').click();
   await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
   await page.locator('[data-view=settings]').click();
   for(const goal of [false,true]){
    await openNew();await expect(page.locator('#badge-dialog [data-reload-settings]')).toBeHidden();await page.locator('#badge-name').fill(goal?'Goal product':'Plain product');
    if(goal)await page.locator('#product-savings-enabled').check();
    const before=await snapshot(),calls=saveCalls();await submit();await expect(page.locator('#badge-dialog')).not.toBeVisible();
    const after=await snapshot();assert.equal(after.revision,before.revision+1);assert.equal(saveCalls(),calls+1);assert.equal(savedProducts(after).length,goal?2:1);
   }
   await openNew();await page.locator('#badge-name').fill('Draft product');await page.locator('#product-savings-enabled').check();await page.locator('#settings-target').fill('0');
   const beforeInvalid=await snapshot();
   await submit();
   await expect(page.locator('#badge-error')).toBeVisible();
   await expect(page.locator('#badge-dialog [data-reload-settings]')).toBeHidden();
   assert.equal((await snapshot()).revision,beforeInvalid.revision);
   await page.locator('#settings-target').fill('25');
   await page.locator('#badge-dialog').screenshot({path:path.join(shots,language+'-new-product.png')});
   const current=await snapshot();await competing({categories:[...current.settings.categories,{id:null,name:'Concurrent category'}]});
   observed.expectHttpFailure('/api/settings/preview',409);
   await submit();
   await expect(page.locator('#badge-dialog [data-reload-settings]')).toBeVisible();
   await expect(page.locator('#badge-error')).toContainText(c['settings.reload.concurrent']);
   const rev=(await snapshot()).revision;await page.locator('#badge-dialog').screenshot({path:path.join(shots,language+'-conflict.png')});
   await reload();
   await expect(page.locator('#badge-dialog')).not.toBeVisible();
   assert.equal((await snapshot()).revision,rev);
   await openNew();
   await expect(page.locator('#badge-name')).toHaveValue('');
   await page.locator('#badge-name').fill('Draft product');
   await page.locator('#product-savings-enabled').check();
   await page.locator('#settings-target').fill('25');
   await page.locator('#badge-dialog').screenshot({path:path.join(shots,language+'-reloaded.png')});
   await submit();
   await expect(page.locator('#badge-dialog')).not.toBeVisible();
   assert.ok((await snapshot()).settings.categories.some(x=>x.name==='Concurrent category'));
   const product=savedProducts(await snapshot()).find(p=>p.name==='Plain product');
   await page.locator('[data-drop-product="'+product.id+'"] [data-rename-badge]').click();
   await page.locator('#badge-name').fill('Renamed product');
   await submit();
   await expect(page.locator('#badge-dialog')).not.toBeVisible();
   await page.locator('[data-drop-product="'+product.id+'"] [data-rename-badge]').click();
   await page.locator('#product-savings-enabled').check();
   await page.locator('#settings-target').fill('31');
   await submit();
   await expect(page.locator('#badge-dialog')).not.toBeVisible();
   assert.equal(savedProducts(await snapshot()).find(p=>p.id===product.id).savings_bps,3100);
   await page.locator('[data-drop-product="'+product.id+'"] [data-rename-badge]').click();await page.locator('#badge-name').fill('Stale name');
   const concurrent=await snapshot(),layout=structuredClone(concurrent.settings.product_layout);
   layout.ungrouped_products.find(p=>p.id===product.id).name='Competing name';
   await competing({product_layout:layout});
   await submit();await expect(page.locator('#badge-dialog [data-reload-settings]')).toBeVisible();await reload();await expect(page.locator('#badge-dialog')).not.toBeVisible();
   assert.equal(savedProducts(await snapshot()).find(p=>p.id===product.id).name,'Competing name');
   // A real zero-value opening DATE change still needs consent.
   await page.locator('[data-open-opening="'+product.id+'"]').click();
   await page.locator('.opening-enabled').check();
   await page.locator('.opening-date').fill('2026-01-01');
   await page.locator('#opening-balance-amount').fill('0');
   const beforeOpening=await snapshot();
   await page.locator('#opening-form [type=submit]').click();
   await expect(page.locator('dialog[open]').last().locator('[name=consent]')).toBeVisible();
   await page.locator('dialog[open]').last().press('Escape');
   await expect(page.locator('#opening-error')).toBeHidden();await expect(page.locator('.opening-date')).toHaveValue('2026-01-01');assert.equal((await snapshot()).revision,beforeOpening.revision);
   await page.locator('#opening-dialog').screenshot({path:path.join(shots,language+'-cancelled.png')});
   await page.locator('#opening-form [type=submit]').click();
   const confirm=page.locator('dialog[open]').last();
   await confirm.locator('[name=consent]').check();
   await confirm.locator('button.primary').click();
   await expect(page.locator('#opening-dialog')).not.toBeVisible();
   assert.equal(savedProducts(await snapshot()).find(p=>p.id===product.id).opening_balance_minor,0);
   await overflow(page);await assertClean(page,observed);
  }finally{await v.close();}
 });
}

test('Settings reload preserves missing references and rejects failed or revoked reads',async()=>{
 const v=await visit(browser,{scenario:'no-movements'}),{page,observed}=v,c=catalog('it-IT');
 const snapshot=async()=>(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
 const update=async(body)=>{const s=await snapshot(),r=await api(page,observed.credentials,'/api/settings/save',{expected_revision:s.revision,...body});assert.equal(r.status,200);};
 const reloadButton=page.locator('#badge-dialog [data-reload-settings]');
 const startReload=async()=>{await reloadButton.click();await expect(page.locator('#delete-confirm-dialog')).not.toBeVisible();};
 try{
  await page.locator('[data-view=settings]').click();await page.locator('[data-add-badge=accounts]').click();await page.locator('#badge-name').fill('Missing group draft');
  const state=await snapshot(),group=state.settings.product_layout.groups[0].id;await page.locator('#product-group').selectOption(group);
  const layout=structuredClone(state.settings.product_layout);
  layout.ungrouped_products.push(...layout.groups[0].products);
  layout.groups.shift();
  layout.ungrouped_position=0;
  await update({product_layout:layout});
  observed.expectHttpFailure('/api/settings/preview',409);await page.locator('#save-badge').click();await expect(reloadButton).toBeVisible();
  // Failed reread does not discard the editor or mark the conflict resolved.
  observed.expectHttpFailure('/api/state',503);
  await page.route('**/api/state?**',route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:{code:'engine.failed'}})}));
  await startReload();
  await expect(page.locator('#badge-error')).not.toHaveText('');
  await expect(reloadButton).toBeVisible();
  await expect(page.locator('#badge-name')).toHaveValue('Missing group draft');
  await page.unroute('**/api/state?**');
  await startReload();
  await expect(page.locator('#toast')).toHaveText(c['settings.reload.done']);
  await expect(page.locator('#badge-dialog')).not.toBeVisible();
  assert.equal((await snapshot()).settings.product_layout.groups.some(g=>g.id===group),false);
  await page.locator('[data-add-badge=accounts]').click();await page.locator('#badge-name').fill('Late draft');
  const s=await snapshot();await update({categories:[...s.settings.categories,{id:null,name:'Late category'}]});await page.locator('#save-badge').click();await expect(reloadButton).toBeVisible();
  let release,held;const gate=new Promise(ok=>release=ok),started=new Promise(ok=>held=ok);
  await page.route('**/api/state?**',async route=>{const response=await route.fetch();held();await gate;await route.fulfill({response});});
  await startReload();
  await started;
  await page.evaluate(async()=>{await(await import('/profiles.js')).sessionLost();});
  release();
  await expect(page.locator('.definitive-access')).toBeVisible();
  await expect(page.locator('#badge-dialog')).not.toBeVisible();
  await page.unroute('**/api/state?**');assert.equal(await page.locator('#badge-name').inputValue(),'','Revocation clears abandoned draft');
  await assertClean(page,observed);
 }finally{await v.close();}
});

for(const [language,theme,width] of [['it-IT','light',1440],['en-GB','dark',390]]){
 test('Last unused product deletion, empty consumers and contextual refusals '+language,async()=>{
  const v=await visit(browser,{scenario:'empty',language,theme,width}),{page,observed}=v,c=catalog(language),shots=artifactDirectory('last-product');
  const snapshot=async()=>(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  const products=s=>[...s.settings.product_layout.groups.flatMap(g=>g.products),...s.settings.product_layout.ungrouped_products];
  const create=async name=>{await page.locator('[data-add-badge=accounts]').click();await page.locator('#badge-name').fill(name);await page.locator('#product-savings-enabled').check();await page.locator('#save-badge').click();await expect(page.locator('#badge-dialog')).not.toBeVisible();};
  const remove=async()=>{await page.locator('#settings-products-panel [data-remove-badge]').click();await expect(page.locator('#delete-confirm-dialog')).not.toBeVisible();};
  try{
   await page.locator('[name=name]').fill('Synthetic last product');
   await page.locator('.definitive-access button.primary').click();
   await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
   await page.locator('[data-view=settings]').click();
   await create('Last goal product');
   await page.locator('[data-view=dashboard]').click();
   await expect(page.locator('#dashboard-new-movement')).toBeVisible();
   await expect(page.locator('#view-dashboard .dashboard-sticky-controls [data-go=import]')).toBeVisible();
   await page.locator('[data-view=settings]').click();
   const before=await snapshot(),id=products(before)[0].id;
   await remove();
   const consent=page.locator('dialog[open]').last();
   await expect(consent.locator('[name=consent]')).toBeVisible();
   await consent.press('Escape');
   assert.equal((await snapshot()).revision,before.revision);
   assert.equal(products(await snapshot()).length,1);
   await expect(page.locator('#settings-products-error')).toBeHidden();
   await expect(page.locator('#global-error')).toBeHidden();
   await remove();
   const confirmation=page.locator('dialog[open]').last();
   await confirmation.locator('[name=consent]').check();
   await confirmation.locator('button.primary').click();
   await expect(page.locator('#settings-products-panel .product-card')).toHaveCount(0);
   assert.equal((await snapshot()).revision,before.revision+1);
   await page.locator('[data-view=dashboard]').click();
   await expect(page.locator('#dashboard-new-movement')).toBeHidden();
   await expect(page.locator('#view-dashboard .dashboard-sticky-controls [data-go=import]')).toBeHidden();
   await page.reload();
   await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
   await page.locator('[data-view=dashboard]').click();
   await expect(page.locator('#dashboard-empty')).toBeVisible();
   await expect(page.locator('#dashboard-empty h2')).toHaveText(c['dashboard.intro.products_title']);
   await expect(page.locator('#view-dashboard .dashboard-sticky-controls [data-go=import]')).toBeHidden();
   await expect(page.locator('#dashboard-new-movement')).toBeHidden();
   await page.screenshot({path:path.join(shots,language+'-empty-dashboard.png'),fullPage:true});
   for(const view of ['transactions','import','settings']){await page.locator('[data-view='+view+']').click();await expect(page.locator('#global-error')).toBeHidden();}
   await create('Replacement');const state=await snapshot(),replacement=products(state)[0].id;assert.notEqual(replacement,id);
   await page.locator('[data-view=dashboard]').click();await expect(page.locator('#dashboard-new-movement')).toBeVisible();
   // Two actual movements sum to zero. A zero balance never makes the product unused.
   for(const amount of [100,-100]){
    const s=await snapshot(),result=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:s.revision,transaction_id:null,product_id:replacement,kind:amount>0?'income':'expense',amount_minor:amount,date:'2026-11-25',description:'Synthetic zero net'});
    assert.equal(result.status,200);
   }
   await page.reload();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);await page.locator('[data-view=settings]').click();
   const used=await snapshot();await remove();await expect(page.locator('#settings-products-error')).toBeHidden();
   // The refusal is one essential error outcome, outside the ordinary toast, closed individually.
   const refusal=page.locator('.essential-notice').filter({hasText:c['errors.product.in_use']});
   await expect(refusal).toHaveCount(1);await expect(refusal).toBeVisible();await expect(refusal).toHaveAttribute('data-type','error');
   await expect(refusal.locator('.essential-message')).toHaveText(c['errors.product.in_use']);await expect(refusal.locator('.essential-message')).toHaveAttribute('role','alert');
   await expect(page.locator('dialog[open]')).toHaveCount(0);
   await expect(page.locator('#global-error')).toBeHidden();
   assert.equal((await snapshot()).revision,used.revision);
   assert.equal((await snapshot()).movements.length,2);
   await refusal.locator('.toast-close').click();
   await expect(refusal).toHaveCount(0);
   // Sort orders groups, not products. Two reversed groups make this a real
   // write attempt; a single ungrouped product would correctly be a no-op.
   for(const name of ['Z synthetic group','A synthetic group']){
    await page.locator('#new-group').click();await page.locator('#group-name').fill(name);
    await page.locator('#group-dialog button[type=submit]').click();await expect(page.locator('#group-dialog')).not.toBeVisible();
   }
   const beforeSort=await snapshot();assert.deepEqual(beforeSort.settings.product_layout.groups.map(g=>g.name),['Z synthetic group','A synthetic group']);
   // A refused reorder is attributed to Products, not the global banner.
   const previewCalls=()=>observed.calls.filter(c=>c.path==='/api/settings/preview').length;
   const callsBeforeSort=previewCalls();
   observed.expectHttpFailure('/api/settings/preview',400);
   await page.route('**/api/settings/preview',route=>route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:{code:'data.invalid'}})}));
   await page.locator('#sort-accounts').click();
   await expect(page.locator('#settings-products-error')).toBeVisible();
   await expect(page.locator('#settings-products-error')).not.toHaveText('');
   await expect(page.locator('#global-error')).toBeHidden();
   assert.equal(previewCalls(),callsBeforeSort+1);assert.deepEqual(await snapshot(),beforeSort,'Rejected reorder changes no native state');
   assert.equal(await page.locator('#settings-products-error').evaluate(e=>e.previousElementSibling.classList.contains('panel-heading')),true);
   await page.locator('#settings-products-panel').screenshot({path:path.join(shots,language+'-contextual-error.png')});await page.unroute('**/api/settings/preview');
   await page.locator('#sort-accounts').click();await expect(page.locator('#settings-products-error')).toBeHidden();
   await expect.poll(async()=>(await snapshot()).revision).toBe(beforeSort.revision+1);
   const sorted=await snapshot();assert.equal(sorted.revision,beforeSort.revision+1);assert.deepEqual(sorted.settings.product_layout.groups.map(g=>g.name),['A synthetic group','Z synthetic group']);
   // Categories have no sort command: a refused category removal is attributed to Categories instead.
   await page.locator('[data-add-badge=categories]').click();
   await page.locator('#badge-name').fill('Synthetic refused category');
   await page.locator('#save-badge').click();
   await expect(page.locator('#badge-dialog')).not.toBeVisible();
   const categorized=await snapshot();
   await page.route('**/api/settings/preview',route=>route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:{code:'data.invalid'}})}));
   await page.locator('#settings-categories .settings-badge').filter({hasText:'Synthetic refused category'}).locator('[data-remove-badge]').click();
   await expect(page.locator('#settings-categories-error')).toBeVisible();
   await expect(page.locator('#settings-categories-error')).not.toHaveText('');
   await expect(page.locator('#global-error')).toBeHidden();
   await expect(page.locator('dialog[open]')).toHaveCount(0);
   await page.unroute('**/api/settings/preview');
   assert.equal((await snapshot()).revision,categorized.revision);await expect(page.locator('#settings-categories .badge-name').filter({hasText:'Synthetic refused category'})).toHaveCount(1);
   await overflow(page);await assertClean(page,observed);
  }finally{await v.close();}
 });
}

// Only one page operates Pecunia (single operational interface). The competing changes are therefore settings saves
// sent with this page's own credentials while its draft stays open: they replay the exact body the page itself sent
// for a rename, changed only in the name or without the product.
test('A concurrent change keeps a conflicting or deleted product draft blocked after reload',async()=>{
 const v=await visit(browser,{scenario:'no-movements'}),{page,observed}=v,shots=artifactDirectory('two-tabs');
 try{
  const revisionNow=async()=>(await api(page,observed.credentials,'/api/state?year=2026')).body.state.revision;
  const concurrentSave=async body=>(await api(page,observed.credentials,'/api/settings/save',{...body,expected_revision:await revisionNow()})).status;
  const state=(await api(page,observed.credentials,'/api/state?year=2026')).body.state,id=state.settings.product_layout.groups[0].products[0].id;
  const renameDraft=async()=>{await page.locator('[data-view=settings]').click();await page.locator('[data-drop-product="'+id+'"] [data-rename-badge]').click();};
  await renameDraft();
  const sent=page.waitForRequest('**/api/settings/save');
  await page.locator('#badge-name').fill('Synthetic first name');await page.locator('#save-badge').click();await expect(page.locator('#badge-dialog')).not.toBeVisible();
  const renameBody=(await sent).postDataJSON();
  // 1. The product is renamed concurrently while this page's own rename draft is open.
  await renameDraft();
  await page.locator('#badge-name').fill('Unsaved competing draft');
  assert.equal(await concurrentSave(JSON.parse(JSON.stringify(renameBody).replaceAll('Synthetic first name','Other tab name'))),200);
  observed.expectHttpFailure('/api/settings/preview',409);
  await page.locator('#save-badge').click();
  await expect(page.locator('#badge-dialog [data-reload-settings]')).toBeVisible();
  await expect(page.locator('#badge-error')).toHaveText(catalog('it-IT')['settings.reload.concurrent']);
  const button=page.locator('#badge-dialog [data-reload-settings]');
  const sizes=await button.evaluate(e=>{const parent=e.parentElement,style=getComputedStyle(parent);return {button:e.getBoundingClientRect().width,available:parent.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight)};});
  assert.ok(Math.abs(sizes.button-sizes.available)<2,JSON.stringify(sizes));
  await page.locator('#badge-dialog').screenshot({path:path.join(shots,'same-product-conflict.png')});
  const revision=await revisionNow();
  await button.click();await expect(page.locator('#delete-confirm-dialog')).not.toBeVisible();await expect(page.locator('#badge-dialog')).not.toBeVisible();
  assert.equal(await revisionNow(),revision);
  await page.locator('#settings-products-panel').screenshot({path:path.join(shots,'after-reload.png')});
  await page.locator('[data-drop-product="'+id+'"] [data-rename-badge]').click();await expect(page.locator('#badge-name')).toHaveValue('Other tab name');
  // 2. The now-unused product is deleted concurrently while the draft is open.
  const withoutProduct=value=>Array.isArray(value)?value.filter(item=>item?.id!==id).map(withoutProduct):
   value&&typeof value==='object'?Object.fromEntries(Object.entries(value).map(([key,item])=>[key,withoutProduct(item)])):value;
  assert.equal(await concurrentSave(withoutProduct(renameBody)),200);
  await page.locator('#save-badge').click();
  await page.locator('#badge-dialog [data-reload-settings]').click();
  await expect(page.locator('#badge-dialog')).not.toBeVisible();
  await expect(page.locator('[data-drop-product="'+id+'"]')).toHaveCount(0);
  assert.equal((await api(page,observed.credentials,'/api/state?year=2026')).body.state.settings.product_layout.groups.flatMap(g=>g.products).some(p=>p.id===id),false);
  await assertClean(page,observed);
 }finally{await v.close();}
});

for(const [language,theme,width] of [['it-IT','light',1440],['en-GB','dark',390]]){
 test('Single informed deletion keeps cancellation, consequences and stale-preview protection '+language,async()=>{
  const v=await visit(browser,{scenario:'no-movements',language,theme,width}),{page,observed}=v,c=catalog(language),shots=artifactDirectory('single-delete');
  const snapshot=async()=>(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  const writes=()=>observed.calls.filter(r=>r.path==='/api/settings/save').length;
  try{
   await page.locator('[data-view=settings]').click();const s=await snapshot(),product=s.settings.product_layout.groups[0].products[0];
   const start=async()=>{await page.locator('[data-drop-product="'+product.id+'"] [data-remove-badge]').click();await expect(page.locator('#delete-confirm-dialog')).not.toBeVisible();const d=page.locator('dialog[open]');await expect(d).toHaveCount(1);return d;};
   for(const close of ['cancel','x','escape']){
    const before=writes(),d=await start();
    await expect(d.locator('h2')).toHaveText(c['products.delete.title']);
    await expect(d.locator('.dialog-context')).toHaveText(c['settings.dialog_context']);
    await expect(d.locator('button.primary')).toBeDisabled();
    await expect(d.locator('button.primary')).toHaveClass(/danger-action/);
    await expect(d).toContainText(c['products.delete.unused']);
    await expect(d).toContainText(c['products.delete.goal_removed']);
    await expect(d.locator('.notice.info')).toHaveCount(1);
    await expect(d).toContainText(c['products.delete.question'].replace('{name}',product.name));
    if(close==='cancel')await d.locator('.dialog-footer button').first().click();else if(close==='x')await d.locator('.dialog-header button').click();else await d.press('Escape');
    await expect(d).toHaveCount(0);assert.equal(writes(),before);assert.equal((await snapshot()).revision,s.revision);
   }
   const d=await start();await d.screenshot({path:path.join(shots,language+'-informed-delete.png')});
   const competing=await api(page,observed.credentials,'/api/settings/save',{expected_revision:s.revision,categories:[...s.settings.categories,{id:null,name:'Concurrent safety category'}]});
   assert.equal(competing.status,200);
   const revision=(await snapshot()).revision;
   observed.expectHttpFailure('/api/settings/save',409);
   await d.locator('[name=consent]').check();
   await d.locator('button.primary').click();
   await expect(page.locator('#settings-products-error')).toBeVisible();
   assert.equal((await snapshot()).revision,revision);
   assert.ok((await snapshot()).settings.product_layout.groups.flatMap(g=>g.products).some(p=>p.id===product.id));
   await page.reload();await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);await page.locator('[data-view=settings]').click();
   const row=page.locator('#settings-categories [data-remove-badge]').first();
   await row.click();
   const categoryDialog=page.locator('dialog[open]');
   await expect(categoryDialog).toHaveCount(1);
   await expect(categoryDialog.locator('h2')).toHaveText(c['categories.delete.title']);
   await expect(categoryDialog.locator('button.primary')).toBeDisabled();
   const previous=await snapshot();
   await categoryDialog.locator('[name=consent]').check();
   await categoryDialog.locator('button.primary').click();
   await expect(categoryDialog).toHaveCount(0);
   assert.equal((await snapshot()).revision,previous.revision+1);
   assert.equal((await snapshot()).settings.categories.length,previous.settings.categories.length-1);
   const fresh=await snapshot(),spare=fresh.settings.product_layout.groups.flatMap(g=>g.products).find(p=>p.savings_mode==='none'&&p.opening_date===null);
   await page.locator('[data-drop-product="'+spare.id+'"] [data-remove-badge]').click();
   const plain=page.locator('dialog[open]');
   await expect(plain.locator('.notice.info')).toHaveCount(1);
   await expect(plain.locator('.notice.info')).toHaveText(c['products.delete.unused']);
   await expect(plain.locator('.notice.warning')).toHaveCount(0);
   await plain.screenshot({path:path.join(shots,language+'-unused-no-goal.png')});await plain.press('Escape');assert.equal((await snapshot()).revision,fresh.revision);
   await overflow(page);await assertClean(page,observed);
  }finally{await v.close();}
 });
}

test('Group conflict reload closes only after a successful read',async()=>{
 const v=await visit(browser,{scenario:'no-movements'}),{page,observed}=v;
 try{
  await page.locator('[data-view=settings]').click();await page.locator('#new-group').click();await page.locator('#group-name').fill('Discarded group draft');
  const s=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  const result=await api(page,observed.credentials,'/api/settings/save',{expected_revision:s.revision,categories:[...s.settings.categories,{id:null,name:'Group read competitor'}]});
  assert.equal(result.status,200);
  observed.expectHttpFailure('/api/settings/preview',409);
  await page.locator('#group-form [type=submit]').click();
  await expect(page.locator('#group-error')).toHaveText(catalog('it-IT')['settings.reload.concurrent']);
  await page.locator('#group-dialog [data-reload-settings]').click();await expect(page.locator('#group-dialog')).not.toBeVisible();
  assert.equal((await api(page,observed.credentials,'/api/state?year=2026')).body.state.settings.product_layout.groups.some(g=>g.name==='Discarded group draft'),false);
  assert.equal(await page.locator('#settings-products-panel').evaluate(e=>e.contains(document.activeElement)),true);await assertClean(page,observed);
 }finally{await v.close();}
});

for(const [language,theme,width] of [['it-IT','light',1440],['en-GB','dark',390]]){
 test('External SVG assets preserve runtime icons, favicon, themes and forced colors '+language,async()=>{
  const v=await visit(browser,{scenario:'plain',language,theme,width}),{page,observed}=v,shots=artifactDirectory('external-assets');
  try{
   const link=page.locator('link[rel=icon]');await expect(link).toHaveAttribute('href','/assets/favicon.svg');
   const favicon=await page.evaluate(async()=>{const r=await fetch(document.querySelector('link[rel=icon]').href);return {status:r.status,type:r.headers.get('content-type')};});
   assert.deepEqual(favicon,{status:200,type:'image/svg+xml'});
   const icons=await page.locator('svg use').evaluateAll(nodes=>nodes.map(e=>e.getAttribute('href')));assert.ok(icons.length>20);assert.ok(icons.every(s=>/^\/assets\/[a-z0-9-]+\.svg$/.test(s)));
   assert.equal(await page.locator('svg path,svg symbol').count(),0,'No embedded static geometry');
   // The ICO is a packaging input; only SVGs belong to the runtime asset contract.
   for(const name of fs.readdirSync('web/assets').filter(name=>name.endsWith('.svg'))){
    const r=await page.request.get(new URL('/assets/'+name,page.url()).href);assert.equal(r.status(),200,name);assert.equal(r.headers()['content-type'],'image/svg+xml');
   }
   const icon=await page.request.get(new URL('/assets/pecunia.ico',page.url()).href);
   assert.equal(icon.status(),404);assert.equal((await icon.json()).error.code,'request.invalid');
   await expect(page.locator('#metrics')).not.toBeEmpty();await page.screenshot({path:path.join(shots,language+'-dashboard.png')});
   await page.locator('[data-view=transactions]').click();
   await page.locator('#new-movement').click();
   await expect(page.locator('dialog[open]')).toBeVisible();
   await page.screenshot({path:path.join(shots,language+'-movement.png')});
   await page.keyboard.press('Escape');
   await page.locator('[data-view=import]').click();await page.screenshot({path:path.join(shots,language+'-import.png')});
   await page.locator('[data-view=settings]').click();
   const c=catalog(language);
   await page.locator('#definitive-profile').getByRole('button',{name:c['profiles.switch'],exact:true}).click();
   await expect(page.locator('.definitive-access')).toBeVisible();
   await page.getByRole('button',{name:c['profiles.create.title'],exact:true}).click();
   const create=page.locator('dialog[open]');
   await expect(create).toBeVisible();
   await create.locator('[name=protect]').check();
   await create.locator('.definitive-avatar').hover();await expect(create.locator('.avatar-camera')).toHaveCSS('opacity','1');
   await create.locator('.password-help').focus();
   await page.keyboard.press('Tab');
   await page.keyboard.press('Shift+Tab');
   await expect(create.getByRole('tooltip')).toBeVisible();
   await page.keyboard.press('Escape');
   await page.screenshot({path:path.join(shots,language+'-profile-icons.png')});
   await page.emulateMedia({forcedColors:'active'});await page.screenshot({path:path.join(shots,language+'-forced-colors.png')});await page.emulateMedia({forcedColors:'none'});
   await overflow(page);await assertClean(page,observed);
  }finally{await v.close();}
 });
}
