/* Interface workflows exercise ES modules and the real, isolated engine.
 * Responsibilities and current test names are mapped in tests/gui_preview/COVERAGE.md.
 */
'use strict';
const {settleMotion}=require('./gui_preview/motion.cjs');
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {expect}=require('playwright/test');
const {createSuite}=require('./gui_preview/contract.cjs');
const {ready,api,PASSWORD}=require('./gui_preview/runtime.cjs');
const {open,view,shot}=createSuite('preview');
async function run(options,scenario,callback){
  const page=await open(scenario,{language:options.locale==='en-GB'?'en-GB':'it-IT',scheme:options.colorScheme||'light',
    width:options.viewport.width,height:options.viewport.height});
  try{await callback(page);}finally{await page.close();}
}
const oracle=page=>page.runtime.control('ORACLE','oracle');
const dialog=page=>page.locator('dialog[open]').last();
const it=require('../web/locales/it-IT.json');
async function noOverflow(page){
  const layout=await page.evaluate(()=>{
    const root=document.documentElement;
    return {scroll:root.scrollWidth,client:root.clientWidth,width:innerWidth,zoom:getComputedStyle(root).zoom,
      out:[...document.querySelectorAll("body *")].filter(el=>!el.closest(".table-scroll")&&el.getBoundingClientRect().right>innerWidth+1)
        .slice(0,12).map(el=>[el.tagName,el.id||String(el.className),el.parentElement.id||String(el.parentElement.className),Math.round(el.getBoundingClientRect().right)])};
  });
  assert.ok(layout.scroll<=layout.client+1,JSON.stringify(layout));
}
async function checkOnboardingAvatar(container,selector='.definitive-access'){
  const avatar=container.locator(".definitive-avatar");
  await settleMotion(avatar.page(),selector);
  const box=await avatar.boundingBox();
  assert.equal(box.width,96);
  assert.equal(box.height,96);
  assert.equal(await avatar.evaluate(el=>getComputedStyle(el).fontSize),"44px");
  return box;
}
async function checkSelectChevron(control){
  const style=await control.evaluate(el=>{
    const css=getComputedStyle(el);
    return {image:css.backgroundImage,size:css.backgroundSize,position:css.backgroundPosition};
  });
  assert.match(style.image,/\/assets\/arrow-down-s-line\.svg/);
  assert.equal(style.size,"12px 12px");
  assert.equal(style.position,"calc(100% - 12px) 50%");
}
async function checkCornerClose(dialog,button){
  await settleMotion(dialog.page(),'dialog');
  const frame=await dialog.boundingBox();
  const target=await button.boundingBox();
  const top=target.y-frame.y,right=frame.x+frame.width-target.x-target.width;
  assert.ok(top>=10 && top<=16 && right>=10 && right<=16,JSON.stringify({top,right}));
  assert.ok(target.width>=34 && target.height>=34);
}
test("IT and EN profile states, abusive whitespace, themes and layout",async()=>{
  for(const [locale,theme,width,height] of [["it-IT","light",1280,800],["en-GB","dark",390,844],["it-IT","dark",320,844]]){
    await run({locale,colorScheme:theme,viewport:{width,height}},"empty",async page=>{
      const access=page.locator(".definitive-access");
      await access.waitFor();
      await noOverflow(page);
      assert.equal(await page.locator("html").getAttribute("data-theme"),theme);
      await page.emulateMedia({colorScheme:theme==="dark"?"light":"dark"});
      await page.locator(`html[data-theme="${theme==="dark"?"light":"dark"}"]`).waitFor();
      await page.emulateMedia({colorScheme:theme});
      await page.locator(`html[data-theme="${theme}"][data-theme-preference="system"]`).waitFor();
      assert.equal(await access.locator("select").count(),1);
      assert.equal(await access.getByRole("button",{name:/chiudi|close/i}).count(),0);
      assert.equal(await access.locator(".profile-onboarding-management").count(),0);
      await access.locator('input[name=name]').fill("Sintetico");
      assert.equal(await access.locator(".definitive-avatar").innerText(),"S");
      await checkOnboardingAvatar(access);
      assert.equal(await access.locator("select").last().inputValue(),"EUR");
      await access.locator('input[name=protect]').check();
      for(const name of ["password","confirmation"])await access.locator(`input[name=${name}]`).fill("synthetic\u00a0value");
      await access.locator("button.primary").click();
      await access.getByRole("alert").filter({hasText:/password.*(spazi|spaces)/i}).waitFor();
      await access.locator('input[name=protect]').uncheck();
      await shot(page,"new-profile-"+locale+"-"+width);
      await access.locator("button.primary").click();
      await page.locator("#definitive-profile-trigger").waitFor();
      await page.locator("#dashboard-empty").waitFor();
    });
  }
  await run({locale:"en-GB",viewport:{width:768,height:900}},"protected",async page=>{
    await page.locator("input[name=unlock]").waitFor();assert.equal(await page.locator("main").isVisible(),false);
    assert.equal(await page.locator(".definitive-access select:visible").count(),0);
    await shot(page,"protected-en-768");
  });
});

test('Initial profile windows use the historical layout and preserve chooser and dialog actions',async()=>{
  for(const [language,theme,width] of [['it-IT','dark',1920],['en-GB','light',1280],['it-IT','dark',390],['en-GB','light',320]]){
    const page=await open('multiple',{language,scheme:theme,width,height:917});
    try{
      const access=page.locator('.definitive-access'),chooser=access.locator('select[name=profile]');
      await expect(access.locator('.eyebrow')).toHaveText(language==='it-IT'?'ACCESSO':'SIGN IN');
      await expect(chooser.locator('option')).toHaveText(['Alba','Bruno']);
      await expect(access).not.toContainText(/Anteprima GUI|GUI preview|demonstration/);
      assert.equal((await access.boundingBox()).width,Math.min(width,480));await checkOnboardingAvatar(access);await checkSelectChevron(chooser);
      const button=access.locator('button.primary');assert.ok(Math.abs((await chooser.boundingBox()).width-(await button.boundingBox()).width)<1);
      const actions=access.locator('.definitive-access-actions button'),[left,right]=await Promise.all([actions.nth(0).boundingBox(),actions.nth(1).boundingBox()]);
      assert.equal(left.y,right.y);assert.ok(Math.abs(left.width-right.width)<1&&Math.abs(left.height-right.height)<1);
      await chooser.selectOption({label:'Bruno'});await expect(access.locator('[name=unlock]')).toBeVisible();
      await chooser.selectOption({label:'Alba'});await expect(access.locator('[name=unlock]')).not.toBeVisible();
      await actions.first().focus();await page.keyboard.press('Enter');const create=dialog(page),name=create.locator('[name=name]');
      await expect(create).toBeVisible();await checkOnboardingAvatar(create,'dialog.definitive-onboarding-dialog[open]');await checkSelectChevron(create.locator('select'));
      await checkCornerClose(create,create.locator('.dialog-header > .icon-button'));assert.equal(await create.locator('.dialog-footer').count(),0);
      if(width>=1280)assert.equal((await create.boundingBox()).width,480);
      for(const [value,initials] of [['Mario','M'],['Mario Rossi','MR'],['Mario Fantastico Rossi Ultimo','MFR'],['  E\u0301loi  Rossi  ','E\u0301R'],['','?']]){
        await name.fill(value.replaceAll('\\u0301','\u0301'));await expect(create.locator('.definitive-avatar')).toHaveText(initials.replaceAll('\\u0301','\u0301'));
      }
      assert.ok(Math.abs((await name.boundingBox()).width-(await create.locator('.primary').boundingBox()).width)<1);
      await create.locator('[name=protect]').check();await expect(create.locator('[name=password]')).toBeVisible();
      // The recovery-sheet action sits between the confirmation and Create.
      await create.locator('[name=confirmation]').focus();await page.keyboard.press('Tab');await expect(create.locator('.recovery-create')).toBeFocused();
      await page.keyboard.press('Tab');await expect(create.locator('.primary')).toBeFocused();
      await noOverflow(page);await page.keyboard.press('Escape');await expect(actions.first()).toBeFocused();
      await actions.last().click();const restore=dialog(page);await expect(restore.locator('[name=backup_file]')).toHaveAttribute('accept','.pecunia');
      await expect(restore.locator('button.primary')).toBeDisabled();await checkCornerClose(restore,restore.locator('.dialog-header > .icon-button'));
      await noOverflow(page);await page.keyboard.press('Escape');await expect(actions.last()).toBeFocused();
      await expect(chooser.locator('option')).toHaveCount(2);
    }finally{await page.close();}
  }
});

test('Dashboard menus, goal navigation and Remix comboboxes',async()=>{
  for(const language of ['it-IT','en-GB']){
    const page=await open('products',{language,width:language==='it-IT'?1440:390,scheme:language==='it-IT'?'light':'dark'});
    try{
      const avatar=page.locator('#definitive-profile-trigger');assert.equal(await avatar.evaluate(el=>getComputedStyle(el).borderTopWidth),'0px');
      await avatar.click();const menu=page.locator('#definitive-profile-menu');await expect(menu).toBeVisible();
      await expect(menu.locator('button').last()).toHaveText(language==='it-IT'?'Esci da Pecunia':'Exit Pecunia');
      await page.keyboard.press('Escape');await expect(menu).not.toBeVisible();await expect(avatar).toBeFocused();
      const toggle=page.locator('[aria-controls=definitive-theme-menu]');await toggle.click();const themes=page.locator('#definitive-theme-menu');
      assert.equal(await themes.locator('button').count(),3);await expect(themes.locator('[aria-pressed=true]')).toHaveCount(1);
      await themes.locator('button').last().click();await expect(page.locator('html')).toHaveAttribute('data-theme','dark');await expect(toggle).toBeFocused();
      await toggle.click();await themes.locator('button').first().click();await page.emulateMedia({colorScheme:'light'});
      await expect(page.locator('html')).toHaveAttribute('data-theme','light');await page.emulateMedia({colorScheme:'dark'});await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
      for(const control of ['#dashboard-group','#dashboard-year','#dashboard-month'])await checkSelectChevron(page.locator(control));
      const dots=page.locator('#savings-panel .goal-pagination button');await expect(dots).toHaveCount(2);
      await dots.last().click();await expect(dots.last()).toHaveAttribute('aria-pressed','true');await expect(page.locator('.goal-slide')).toContainText(/Portafoglio digitale/i);
      await dots.first().click();await expect(dots.first()).toHaveAttribute('aria-pressed','true');
      const annual=page.locator('.definitive-annual-select'),options=annual.locator('option');
      assert.ok(await options.count()>=4);
      await annual.selectOption(await options.filter({hasText:'Portafoglio digitale'}).getAttribute('value'));
      await expect(page.locator('#annual-description')).toContainText(/Portafoglio digitale/i);
      await expect(page.locator('.goal-slide-outgoing')).toHaveCount(0);await noOverflow(page);
    }finally{await page.close();}
  }
});

test('Settings: type accents, profile layout, backup preferences and interface controls',async()=>{
  for(const protectedProfile of [false,true]){
    const page=await open(protectedProfile?'protected':'plain',{width:1280});
    try{
      if(protectedProfile){await page.locator('[name=unlock]').fill(PASSWORD);await page.locator('.definitive-access .primary').click();await ready(page,'Bruno');}
      await view(page,'settings');const panel=page.locator('#definitive-profile');
      await expect(panel.locator('h2 use')).toHaveAttribute('href','/assets/user-settings-line.svg');
      await expect(panel.locator('.status-badge')).toHaveAttribute('data-status',protectedProfile?'verified':'error');
      const avatar=panel.locator('.profile-settings-avatar'),box=await avatar.boundingBox();assert.equal(box.width,72);assert.equal(box.height,72);
      const profile=await page.evaluate(async()=>(await import('/state.js')).native.profile);
      assert.equal(profile.protected,protectedProfile);await expect(panel).toContainText(protectedProfile?'CHF':'EUR');
      const initial=await oracle(page);await panel.getByRole('button',{name:'Backup automatici',exact:true}).click();const controls=dialog(page);
      await expect(controls.locator('[name=automatic]')).not.toBeChecked();
      await expect(controls.locator('[name=frequency]')).toHaveValue('weekly');
      await expect(controls.locator('[name=copies]')).toHaveValue('3');
      await expect(controls.locator('[name=folder]')).toHaveValue('');await page.keyboard.press('Escape');assert.deepEqual(await oracle(page),initial);
      const tokens=await page.locator('.product-card').evaluateAll(cards=>cards.map(card=>{const handle=card.querySelector('[data-product-handle]'),c=getComputedStyle(card),h=getComputedStyle(handle);return [card.dataset.productTone,c.borderTopColor,h.borderRightColor,c.backgroundColor];}));
      assert.ok(tokens.length>=4);for(const [,border,handle]of tokens)assert.equal(border,handle);
      assert.ok(new Set(tokens.map(row=>row[1])).size>=3);assert.equal(new Set(tokens.map(row=>row[3])).size,1);
      // The automatic lock dialog uses the approved native numeric range; no-write Escape is preserved.
      if(protectedProfile){await panel.getByRole('button',{name:it['profiles.lock.title'],exact:true}).click();const lockDialog=dialog(page),lock=lockDialog.locator('[name=lock_minutes]');
        await expect(lock).toHaveValue('15');assert.deepEqual(await lock.evaluate(e=>({type:e.type,min:e.min,max:e.max,step:e.step})),{type:'number',min:'5',max:'240',step:'1'});
        await page.keyboard.press('Escape');await expect(lockDialog).toHaveCount(0);assert.deepEqual(await oracle(page),initial);}
      await page.setViewportSize({width:320,height:800});
      await noOverflow(page);
      await page.setViewportSize({width:1280,height:900});
      await page.evaluate(()=>document.documentElement.style.zoom='2');
      await noOverflow(page);
    }finally{await page.close();}
  }
});

test('Transfer-link preview follows exact selection and rejects incompatible pairs',async()=>{
  const page=await open('plain');
  try{
    const initial=await oracle(page),ordinary=initial.transactions.filter(row=>!row.transfer_id),pair=initial.transactions.filter(row=>row.transfer_id);
    await view(page,'transactions');await page.locator('#toggle-bulk').click();
    const choose=async ids=>{for(const box of await page.locator('#transactions-body [data-bulk-id]').all())await box.setChecked(ids.includes(await box.getAttribute('data-bulk-id')));};
    const link=page.locator('#bulk-link-transfer'),unlink=page.locator('#bulk-unlink-transfer');
    await expect(link).toBeDisabled();await choose([ordinary[0].id]);await expect(link).toBeDisabled();
    await choose([ordinary[0].id,ordinary[1].id]);await expect(link).toBeDisabled();
    const expectedSides=await page.evaluate(async rows=>{
      const {fmtDate,money}=await import('/ui.js'),{t}=await import('/i18n.js');
      return rows.map(row=>[fmtDate(row.date),row.description,row.account,
        t(row.amount_minor<0?'transactions.kinds.expense':'transactions.kinds.income'),money(row.amount_minor)]);
    },pair.map(row=>({...row,account:initial.products.find(product=>product.id===row.product_id).name})));
    const checkSides=async()=>{
      const table=dialog(page).locator('.transfer-unlink-table');
      await expect(table).toBeVisible();await expect(table).toHaveAttribute('role','region');
      await expect(table).toHaveAttribute('tabindex','0');await expect(table).toHaveAccessibleName(it['transactions.unlink.movements']);
      await expect(table.locator('tbody tr')).toHaveCount(2);
      assert.deepEqual(await table.locator('thead th').allTextContents(),['Data','Descrizione','Prodotto','Tipo','Importo']);
      const rows=await table.locator('tbody tr').evaluateAll(nodes=>nodes.map(node=>[...node.children].map(cell=>cell.textContent)));
      assert.deepEqual(rows.sort((a,b)=>a.join('|').localeCompare(b.join('|'))),expectedSides.slice().sort((a,b)=>a.join('|').localeCompare(b.join('|'))));
      await expect(table.locator('tbody th[scope=row]')).toHaveCount(2);
      await expect(dialog(page).locator('[name=consent]')).not.toBeChecked();
      await expect(dialog(page).locator('button.primary')).toBeDisabled();
    };
    await choose(pair.map(row=>row.id));await expect(unlink).toBeEnabled();await unlink.click();await checkSides();
    await expect(dialog(page)).toContainText(it['transactions.unlink.categories_restored']);await page.keyboard.press('Escape');await expect(unlink).toBeFocused();
    await choose([pair[0].id]);await expect(unlink).toBeEnabled();await unlink.click();await checkSides();await page.keyboard.press('Escape');
    await choose([pair[0].id,ordinary[0].id]);await unlink.click();await expect(page.locator('dialog[open]')).toHaveCount(0);
    // A local validation refusal keeps its persistent contextual alert, not a transient toast.
    const notice=page.locator('#global-error');
    await expect(notice).toBeVisible();
    await expect(notice).toHaveAttribute('role','alert');
    await expect(notice).toHaveText(it['errors.transfer.unlink_mixed']);
    const expense=ordinary.find(row=>row.product_id!==ordinary[0].product_id&&row.amount_minor<0);
    // Eligibility derives from the real selected products, sign and amount, not demo IDs.
    await choose([ordinary[0].id,expense.id]);await expect(link).toBeDisabled();
    assert.deepEqual(await oracle(page),initial);
  }finally{await page.close();}
});

test('Chooser, profile menu, filters, pagination, backup and synthetic import',async()=>{
  const page=await open('large');
  try{
    await view(page,'transactions');await page.locator('#filter-search').fill('Synthetic Page');await page.locator('#filter-search').press('Tab');
    await expect(page.locator('#transactions-body tr')).toHaveCount(50);await page.locator('#toggle-bulk').click();await page.locator('#bulk-select-page').check();
    await expect(page.locator('#bulk-selection-count')).toContainText('50');await page.locator('#next-page').click();await expect(page.locator('#bulk-select-page')).not.toBeChecked();
    await expect(page.locator('#bulk-selection-count')).toContainText('50');
    await page.locator('#filter-search').fill('no synthetic match');
    await page.locator('#filter-search').press('Tab');
    await expect(page.locator('#bulk-preview')).toBeDisabled();
    await view(page,'import');
    const initial=await oracle(page);
    await page.locator('#import-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Description;Amount;Currency\n27/11/2026;Synthetic;1.00;EUR\n')});
    await expect(page.locator('#custom-mapping-panel')).toBeVisible();await expect(page.locator('#dropzone')).not.toBeVisible();
    const mapping=page.locator('#custom-mapping-panel');await expect(mapping.locator('#custom-map-value_date')).toHaveCount(0);
    await expect(mapping.locator('#custom-amount-mode option')).toHaveText([it['models.values.signed_hint'],it['models.values.split_hint'],it['models.values.split_negative_expense_hint']]);
    await noOverflow(page);assert.deepEqual(await oracle(page),initial);
  }finally{await page.close();}
});

test('Model editor shares the import mapping and edits a split model on mobile',async()=>{
  const page=await open('plain',{language:'en-GB',scheme:'dark',width:390});
  try{
    await view(page,'settings');const initial=await oracle(page);await page.locator('#new-model').click();const editor=page.locator('#model-editor-dialog');
    await expect(editor).toBeVisible();await expect(editor.locator('.dialog-footer button')).toHaveCount(2);
    await expect(page.locator('#apply-model-editor')).toBeDisabled();
    await page.locator('#model-preview-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Description;Expense;Income;Currency\n27/11/2026;Synthetic;1.00;0.00;EUR\n')});
    await expect(page.locator('#model-preview-mapping-panel')).toBeVisible();
    await page.locator('#model-name').fill('Synthetic unsaved model');
    await page.locator('#model-preview-amount-mode').selectOption('split');
    await expect(page.locator('#model-preview-map-expense')).toBeVisible();
    await expect(page.locator('#model-preview-map-income')).toBeVisible();
    await expect(page.locator('#model-preview-map-amount')).not.toBeVisible();
    await noOverflow(page);await page.keyboard.press('Escape');assert.deepEqual(await oracle(page),initial);
  }finally{await page.close();}
});

test('Native avatar file input, session chooser and authorized transport to the application API',async()=>{
  const page=await open('multiple');
  try{
    const chooser=page.locator('.definitive-access [name=profile]');await chooser.selectOption({label:'Bruno'});await expect(page.locator('main')).not.toBeVisible();
    await expect(page.locator('[name=unlock]')).toBeVisible();await chooser.selectOption({label:'Alba'});await page.locator('.definitive-access .primary').click();await ready(page);
    assert.equal(new URL(page.url()).hash,'#dashboard');assert.ok(page.observed.calls.some(call=>call.path==='/api/public/handshake'));
    const privateKeys=await page.evaluate(()=>Object.keys(localStorage).filter(key=>/profile|password|token|session|draft/i.test(key)));assert.deepEqual(privateKeys,[]);
    // Per-tab slots only: the instance token and the session reference used after a reload (test_gui_session_refresh).
    // The reference carries identifiers only, never a password or financial data.
    assert.deepEqual(await page.evaluate(()=>Object.keys(sessionStorage).sort()),['pecunia.instance','pecunia.session']);
    assert.deepEqual(await page.evaluate(()=>Object.keys(JSON.parse(sessionStorage.getItem('pecunia.session'))).sort()),['activity','instance','profile','route','session']);
    await view(page,'settings');await expect(page.locator('input[name=avatar]')).toHaveAttribute('accept','image/png,image/jpeg');
    // Native filechooser, keyboard activation and pixel results are tested in test_gui_avatar_png.cjs and test_gui_avatar_remove.cjs.
  }finally{await page.close();}
});

test('Synthetic one-profile dark dashboard and 200% CSS reflow',async()=>{
  const page=await open('plain',{scheme:'dark',width:1440});
  try{
    await expect(page.locator('html')).toHaveAttribute('data-theme','dark');await shot(page,'native-dashboard-dark');
    for(const width of [390,320]){await page.setViewportSize({width,height:844});for(const route of ['dashboard','transactions','import','settings']){await view(page,route);await noOverflow(page);}await shot(page,'native-settings-dark-'+width);}
    await page.setViewportSize({width:1280,height:900});await page.evaluate(()=>document.documentElement.style.zoom='2');
    for(const route of ['dashboard','transactions','import','settings']){await view(page,route);await noOverflow(page);}
  }finally{await page.close();}
});
test("Date inputs expose the Remix calendar button, which alone opens the native picker; a field click keeps typing",async()=>{
  await run({locale:"it-IT",viewport:{width:390,height:844},colorScheme:"dark"},"multiple",async page=>{
    await page.evaluate(()=>{
      window.datePickerCalls=[];
      const showNativePicker=HTMLInputElement.prototype.showPicker;
      HTMLInputElement.prototype.showPicker=function(){
        // Exercise the real picker once, then record routing without leaving other popups open.
        if(!window.datePickerCalls.length)showNativePicker.call(this);
        window.datePickerCalls.push(this.id||this.className);
      };
    });
    await page.locator(".definitive-access button.primary").click();
    const check=async(field,key)=>{
      const button=field.locator("..").getByRole("button",{name:"Apri calendario"});
      assert.equal(await button.locator("use").getAttribute("href"),"/assets/calendar-2-line.svg");
      assert.equal(await button.isVisible(),true);
      // A click in the field leaves the keyboard to the field: no picker, and typed digits reach the segments.
      const previous=await page.evaluate(()=>window.datePickerCalls.length);
      await field.click({position:{x:8,y:12}});
      assert.deepEqual(await page.evaluate(n=>window.datePickerCalls.slice(n),previous),[]);
      await expect(field).toBeFocused();
      await page.keyboard.type("11052026");
      assert.match(await field.inputValue(),/^2026-(05-11|11-05)$/,"The browser's own field order decides day or month first");
      await button.press("Enter");
      assert.deepEqual(await page.evaluate(n=>window.datePickerCalls.slice(n),previous),[key]);
      if(!previous)await page.keyboard.press("Escape");
    };
    await page.locator("[data-view=transactions]").click();
    await check(page.locator("#filter-from"),"filter-from");
    await check(page.locator("#filter-to"),"filter-to");
    await page.locator("#new-movement").click();
    await check(page.locator("#edit-date"),"edit-date");
    await page.keyboard.press("Escape");
    await page.locator("[data-view=dashboard]").click();
    await page.locator("#new-plan").click();
    await check(page.locator("#planned-date"),"planned-date");
    await page.keyboard.press("Escape");
    await page.locator("[data-view=settings]").click();
    await page.locator("[data-open-opening]").first().click();
    await check(page.locator("#opening-balance-date"),"opening-balance-date");
    await noOverflow(page);
  });
});
test("Planned and actual transfer forms keep distinct products and responsive field order",async()=>{
  for(const [width,theme] of [[1280,"dark"],[320,"light"]]){
    await run({locale:"it-IT",viewport:{width,height:844},colorScheme:theme},"multiple",async page=>{
      await page.locator(".definitive-access button.primary").click();
      const checkLayout=async prefix=>{
        const field=id=>page.locator("#"+prefix+"-"+id);
        const kind=field("kind"),origin=field(prefix==="planned"?"product":"account"),dest=field("destination");
        const original=await kind.evaluate(el=>[...el.closest(".form-grid").children].map(label=>label.querySelector("input, select")?.id));
        for(const type of ["income","expense"]){
          await kind.selectOption(type);
          assert.equal(await field("category").isVisible(),true);
          assert.equal(await dest.isVisible(),false);
          assert.equal(await field("product-label").innerText(),type==="income"?"Prodotto destinatario":"Prodotto di origine");
          const order=await kind.evaluate(el=>[...el.closest(".form-grid").children]
            .filter(label=>label.getClientRects().length).map(label=>label.querySelector("input, select, textarea")?.id));
          assert.deepEqual(order.slice(0,6),[prefix+"-kind",prefix==="planned"?"planned-product":"edit-account",
            prefix+"-date",prefix+"-amount",prefix+"-category",prefix+"-description"]);
          const box=input=>input.locator("xpath=ancestor::*[self::label or contains(concat(' ',@class,' '),' date-field ')][1]").boundingBox();
          const [typeBox,product,date,amount,category,description]=await Promise.all(
            [kind,origin,field("date"),field("amount"),field("category"),field("description")].map(box));
          assert.ok(typeBox.width>product.width&&Math.abs(typeBox.width-description.width)<1);
          for(const [left,right] of [[product,date],[amount,category]]){
            assert.ok(left.x+left.width<=right.x&&Math.abs(left.y-right.y)<1&&Math.abs(left.width-right.width)<1);
          }
          assert.ok(product.y+product.height<=amount.y&&amount.y+amount.height<=description.y);
          if(prefix==="edit"){
            assert.ok(description.y+description.height<=(await box(field("note"))).y);
            assert.equal(await page.locator("#edit-form .deduction-fields").isVisible(),type==="expense");
          }
        }
        await kind.selectOption("transfer");
        assert.equal(await field("category").isVisible(),false);
        assert.equal(await field("product-label").innerText(),"Prodotto di origine");
        assert.deepEqual(await kind.evaluate(el=>[...el.closest(".form-grid").children].slice(0,5).map(label=>label.querySelector("input, select")?.id)),
          [prefix+"-kind",prefix==="planned"?"planned-product":"edit-account",prefix+"-destination",prefix+"-date",prefix+"-amount"]);
        const [source,target,date,amount]=await Promise.all([origin,dest,field("date"),field("amount")].map(input=>input.locator("xpath=ancestor::*[self::label or contains(concat(' ',@class,' '),' date-field ')][1]").boundingBox()));
        for(const [left,right] of [[source,target],[date,amount]]){
          assert.ok(left.x+left.width<=right.x&&Math.abs(left.y-right.y)<1&&Math.abs(left.width-right.width)<1,
            JSON.stringify({prefix,width,left,right}));
        }
        const [sourceInput,targetInput]=await Promise.all([origin.boundingBox(),dest.boundingBox()]);
        assert.ok(Math.abs(sourceInput.y-targetInput.y)<1);
        assert.ok(source.y+source.height<=date.y);
        const previousOrigin=await origin.inputValue();
        assert.equal(await dest.locator("option:disabled").evaluateAll(options=>options.map(option=>option.value)).then(values=>values.includes(previousOrigin)),true);
        const other=await dest.locator('option:not([disabled])[value]:not([value=""])').first().getAttribute("value");
        await dest.selectOption(other);
        await origin.selectOption(other);
        assert.equal(await dest.inputValue(),"");
        assert.deepEqual(await dest.locator("option:disabled").evaluateAll(options=>options.map(option=>option.value)),[other]);
        await noOverflow(page);
        await shot(page,`transfer-fields-${prefix}-${width}`);
        await kind.selectOption("expense");
        assert.equal(await field("category").isVisible(),true);
        assert.deepEqual(await kind.evaluate(el=>[...el.closest(".form-grid").children].map(label=>label.querySelector("input, select")?.id)),original);
      };
      await page.locator("#new-plan").click();
      await expect(page.locator("#planned-suggestions")).toBeChecked();
      await expect(page.locator("#planned-transfer-help")).toHaveCount(0);
      await expect(page.locator("#planned-status-help")).toHaveCount(0);
      await checkLayout("planned");
      await page.keyboard.press("Escape");
      await page.locator("#planned-body [data-plan-edit]").first().click();
      await page.locator("#planned-kind").selectOption("transfer");
      assert.equal(await page.locator("#planned-destination").isVisible(),true);
      await page.keyboard.press("Escape");
      await page.locator("[data-view=transactions]").click();
      await page.locator("#new-movement").click();
      assert.equal(await page.locator("#delete-movement").isVisible(),false);
      await checkLayout("edit");
      await page.keyboard.press("Escape");
      await page.locator('#transactions-body [data-edit]').first().click();
      const remove=page.locator("#delete-movement"),save=page.locator('#edit-form button[type="submit"]');
      await save.scrollIntoViewIfNeeded();
      const [removeBox,saveBox]=await Promise.all([remove.boundingBox(),save.boundingBox()]);
      assert.ok(removeBox.x+removeBox.width<=saveBox.x&&Math.abs(removeBox.y-saveBox.y)<1
        &&removeBox.width<saveBox.width&&Math.abs(removeBox.height-saveBox.height)<1,
      JSON.stringify({width,removeBox,saveBox}));
      await noOverflow(page);
      await shot(page,`movement-footer-${width}`);
      await page.keyboard.press("Escape");
      await page.locator("#filter-kind").selectOption("transfer");
      await page.locator('#transactions-body [data-edit]').first().click();
      assert.notEqual(await page.locator("#edit-account").inputValue(),await page.locator("#edit-destination").inputValue());
      assert.notEqual(await page.locator("#edit-destination").inputValue(),"");
      assert.equal(await page.locator("#edit-category").isVisible(),false);
    });
  }
});
test("Planned row distinguishes pointer hover from restored keyboard focus",async()=>{
  await run({locale:"it-IT",viewport:{width:1280,height:900}},"multiple",async page=>{
    await page.locator(".definitive-access button.primary").click();
    const edit=page.locator("#planned-body [data-plan-edit]").first();
    const row=edit.locator("xpath=ancestor::tr");
    const dialog=page.locator("#planned-dialog");
    const background=()=>row.evaluate(el=>getComputedStyle(el).backgroundColor);
    await edit.hover();
    await settleMotion(page,'#planned-body tr');
    assert.notEqual(await background(),"rgba(0, 0, 0, 0)");
    await edit.click();
    await settleMotion(page);
    assert.equal((await dialog.boundingBox()).width,640);
    assert.equal(await dialog.locator(".dialog-scroll > p:first-child").innerText(),"Indica tipo, data e importo del movimento che vuoi pianificare.");
    await shot(page,"planned-edit-it-light");
    await dialog.locator("#close-planned").click();
    await expect(edit).toBeFocused();
    const state=await row.evaluate(el=>({
      hover:el.matches(":hover"), focus:el.matches(":focus-within"),
      keyboard:el.matches(":has(:focus-visible)")
    }));
    assert.deepEqual(state,{hover:false,focus:true,keyboard:false});
    // Let the CSS transition finish before checking the paint.
    await settleMotion(page,'#planned-body tr');
    assert.equal(await background(),"rgba(0, 0, 0, 0)");
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    assert.equal(await edit.evaluate(el=>el.matches(":focus-visible")),true);
    await edit.press("Enter");
    await page.keyboard.press("Escape");
    await expect(edit).toBeFocused();
    assert.equal(await edit.evaluate(el=>el.matches(":focus-visible")),true);
    await page.locator("#new-plan").click();
    await settleMotion(page);
    assert.equal((await dialog.boundingBox()).width,640);
    await page.keyboard.press("Escape");
    await row.locator("[data-plan-match]").click();
    // The real candidate reader is asynchronous; measure only the opened dialog.
    await expect(page.locator("#planned-match-dialog")).toBeVisible();
    await settleMotion(page);
    assert.equal((await page.locator("#planned-match-dialog").boundingBox()).width,640);
    assert.match(await page.locator("#planned-match-dialog .dialog-scroll > p:first-child").innerText(),/^Collega il movimento previsto/);
    await shot(page,"planned-match-it-light");
  });
});
