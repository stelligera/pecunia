'use strict';
// Manual date entry over real, isolated native profiles. The native date control takes its field order from the
// browser's own language, not from Pecunia's, so each language runs in a browser started with that language.
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {readFileSync}=require('node:fs');
const {chromium,expect}=require('playwright/test');
const {visit,assertClean,overflow}=require('./gui_preview/runtime.cjs');

const catalogs=Object.fromEntries(['it-IT','en-GB'].map(language=>[language,JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'))]));
const dateReason=(language,first,last)=>catalogs[language]['validation.date_invalid'].replace('{first}',first).replace('{last}',last);
const cases=[
 {language:'it-IT',scheme:'light',width:1280,height:900,amount:'1,00'},
 {language:'en-GB',scheme:'dark',width:390,height:844,amount:'1.00'}
];

// Records every native picker request, then opens the real picker so keyboard selection inside it can be tested.
function recordPickers(page){
 return page.addInitScript(()=>{
  window.__pickers=[];
  const native=HTMLInputElement.prototype.showPicker;
  HTMLInputElement.prototype.showPicker=function(){window.__pickers.push(this.id||this.className);return native.call(this);};
 });
}
const pickers=page=>page.evaluate(()=>window.__pickers.slice());
// A pointer click on the first segment, then real key presses: the way a user corrects a date in place.
async function typeDate(page,field,digits){
 await field.click({position:{x:14,y:12}});
 await page.keyboard.type(digits);
}
// Tab moves through the day, month and year segments first, so it is pressed until focus has left the field.
async function leave(page,field){
 for(let press=0;press<3&&await field.evaluate(node=>document.activeElement===node);press++)await page.keyboard.press('Tab');
 assert.equal(await field.evaluate(node=>document.activeElement===node),false,'Focus left the date field');
}
async function expectDateReason(field,reason){
 const id=await field.evaluate(node=>node.getAttribute('aria-describedby').split(' ').find(token=>token.startsWith('field-validation-')));
 const message=field.page().locator('#'+id);
 await expect(message).toHaveText(reason);await expect(message).toHaveAttribute('role','alert');
 await expect(field).toHaveAttribute('aria-invalid','true');
}

for(const options of cases){
 test('Typed dates after a click reach every date field, are stored as ISO days and refuse invalid days '+options.language,{timeout:180000},async()=>{
  const browser=await chromium.launch({args:['--lang='+options.language]});
  try{
   const v=await visit(browser,{scenario:'plain',language:options.language,scheme:options.scheme,width:options.width,height:options.height,beforeVisit:recordPickers});
   const {page,runtime,observed}=v,oracle=()=>runtime.control('ORACLE','oracle'),language=options.language;
   // Read when needed, so a missing catalogue entry cannot hide an earlier behavioural failure.
   const engineRange=()=>dateReason(language,'01/01/1900','31/12/2199');
   try{
    // Movement filters: typing after a click filters by the typed day; an incomplete day is reported and not applied.
    await page.locator('[data-view=transactions]').click();
    const from=page.locator('#filter-from'),rows=page.locator('#transactions-body tr:has([data-edit])');
    const all=await rows.count(),fromFifth=await page.evaluate(async()=>(await import('/state.js')).state.rows.filter(row=>row.date>='2026-11-05').length);
    assert.ok(fromFifth>0&&fromFifth<all,'The fixture has movements on both sides of the typed day');
    await typeDate(page,from,'05112026');
    await expect(from).toHaveValue('2026-11-05');await expect(rows).toHaveCount(fromFifth);
    assert.deepEqual(await pickers(page),[],'A click in the field leaves the keyboard to the field');
    await page.keyboard.press('Backspace');
    await expect(from).toHaveValue('');await expect(rows).toHaveCount(all);
    await leave(page,from);await expectDateReason(from,engineRange());
    await typeDate(page,from,'05111850');
    await expect(from).toHaveValue('1850-11-05');await expect(rows).toHaveCount(all);
    await leave(page,from);await expectDateReason(from,engineRange());
    // The reason sits inside the filter panel without widening it, down to 320 CSS px.
    if(options.width<=390){
     for(const width of [options.width,320]){
      await page.setViewportSize({width,height:options.height});await overflow(page);
      await page.locator('.filter-panel').screenshot({path:require('node:path').join(runtime.directory,'..','filter-reason-'+options.language+'-'+width+'.png')});
     }
     await page.setViewportSize({width:options.width,height:options.height});
    }
    await typeDate(page,from,'05112026');
    await expect(from).not.toHaveAttribute('aria-invalid');await expect(page.locator('.filter-panel .field-validation')).toHaveCount(0);
    await expect(rows).toHaveCount(fromFifth);
    await page.locator('#reset-filters').click();await expect(from).toHaveValue('');await expect(rows).toHaveCount(all);
    await expect(page.locator('.filter-panel .field-validation')).toHaveCount(0);
    await page.locator('#open-filter-to').press('Enter');assert.deepEqual(await pickers(page),['filter-to'],'The calendar button opens the picker');
    await page.keyboard.press('Escape');

    // Actual movement: a typed leap day is saved; an impossible day is refused and the previous day is not sent.
    const saved=async description=>(await oracle()).transactions.filter(row=>row.description===description).map(row=>row.date);
    await page.locator('#new-movement').click();
    const date=page.locator('#edit-date');await expect(date).toHaveValue('2026-11-28');
    await typeDate(page,date,'29022024');await expect(date).toHaveValue('2024-02-29');
    await page.locator('#edit-amount').fill(options.amount);await page.locator('#edit-description').fill('Synthetic typed leap day');
    await page.locator('#edit-form [type=submit]').click();await expect(page.locator('#edit-dialog')).not.toBeVisible();
    assert.deepEqual(await saved('Synthetic typed leap day'),['2024-02-29']);
    await page.locator('#new-movement').click();
    await typeDate(page,date,'2902');await page.keyboard.type('2025');await expect(date).toHaveValue('');
    await page.locator('#edit-amount').fill(options.amount);await page.locator('#edit-description').fill('Synthetic refused day');
    const before=await oracle();
    await page.locator('#edit-form [type=submit]').click();
    await expect(date).toBeFocused();await expectDateReason(date,engineRange());
    assert.deepEqual(await oracle(),before,'An impossible day writes nothing');
    // Corrected in place by keyboard, then moved by one day inside the native picker opened from the button.
    await typeDate(page,date,'28022026');await expect(date).toHaveValue('2026-02-28');await expect(date).not.toHaveAttribute('aria-invalid');
    await page.locator('#open-edit-date').press('Enter');await page.keyboard.press('ArrowRight');await page.keyboard.press('Enter');
    await expect(date).toHaveValue('2026-03-01');
    await page.locator('#edit-form [type=submit]').click();await expect(page.locator('#edit-dialog')).not.toBeVisible();
    assert.deepEqual(await saved('Synthetic refused day'),['2026-03-01']);

    // Planned movement: the engine's last day is accepted, the next year is refused before any request.
    await page.locator('[data-view=dashboard]').click();await page.locator('#new-plan').click();
    const planned=page.locator('#planned-date');
    await page.locator('#planned-amount').fill(options.amount);await page.locator('#planned-description').fill('Synthetic last day');
    await typeDate(page,planned,'01012200');await expect(planned).toHaveValue('2200-01-01');
    const beforePlan=await oracle();
    await page.locator('#planned-form [type=submit]').click();await expectDateReason(planned,engineRange());
    assert.deepEqual(await oracle(),beforePlan);
    await typeDate(page,planned,'31122199');await expect(planned).toHaveValue('2199-12-31');
    await page.locator('#planned-form [type=submit]').click();await expect(page.locator('#planned-dialog')).not.toBeVisible();
    assert.deepEqual((await oracle()).planned.filter(row=>row.description==='Synthetic last day').map(row=>row.date),['2199-12-31']);

    // Plan confirmation: its range ends today; a typed past day is the actual date written.
    const pending=(await oracle()).planned.find(row=>row.description==='Synthetic Pending');
    await page.locator('[data-plan-confirm="'+pending.id+'"]').click();
    const dialog=page.locator('dialog[open]'),actual=dialog.locator('input[type=date]');
    await typeDate(page,actual,'01122026');await expect(actual).toHaveValue('2026-12-01');
    await dialog.locator('[name=consent]').check();const beforeConfirm=await oracle();
    await dialog.locator('button.primary').click();await expectDateReason(actual,dateReason(language,'01/01/1900','28/11/2026'));
    assert.deepEqual(await oracle(),beforeConfirm);
    await typeDate(page,actual,'20112026');await expect(actual).toHaveValue('2026-11-20');
    await dialog.locator('[name=consent]').check();await dialog.locator('button.primary').click();
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    assert.deepEqual((await oracle()).transactions.filter(row=>row.description==='Synthetic Pending').map(row=>row.date),['2026-11-20']);

    // Opening date: typed day reaches the engine preview; a year before the range is refused before any preview.
    await page.locator('[data-view=settings]').click();
    const product=(await page.evaluate(async()=>(await import('/state.js')).native)).settings.product_layout.groups[0].products[0];
    const trigger=page.locator('[data-open-opening="'+product.id+'"]'),opening=page.locator('.opening-date');
    const previews=[];page.on('request',request=>{if(new URL(request.url()).pathname==='/api/settings/preview')previews.push(request.postDataJSON());});
    await trigger.click();await page.locator('.opening-enabled').check();
    await typeDate(page,opening,'01011899');await expect(opening).toHaveValue('1899-01-01');
    await page.locator('#opening-form [type=submit]').click();await expectDateReason(opening,engineRange());
    assert.equal(previews.length,0,'No preview for a day outside the range');
    await typeDate(page,opening,'01102026');await expect(opening).toHaveValue('2026-10-01');
    await page.locator('.opening-amount').fill(options.amount);
    await page.locator('#opening-form [type=submit]').click();
    const confirm=page.locator('dialog[open]:visible');await expect(confirm.locator('[name=consent]')).toBeVisible();
    await confirm.locator('[name=consent]').check();await confirm.locator('button.primary').click();await expect(page.locator('#opening-dialog')).not.toBeVisible();
    const openings=previews.flatMap(body=>JSON.stringify(body).match(/2026-10-01/g)||[]);
    assert.ok(openings.length>0,'The preview carries the typed ISO day');
    await expect.poll(async()=>(await page.evaluate(async()=>(await import('/state.js')).native)).settings.product_layout.groups[0].products[0].opening_date).toBe('2026-10-01');
    assert.deepEqual(await pickers(page),['filter-to','edit-date'],'Only the calendar buttons opened the picker');
    await assertClean(page,observed);
   }finally{await v.close();}
  }finally{await browser.close();}
 });
}

test('Export waits until both date filters are valid or empty; the list keeps its dynamic behaviour',{timeout:120000},async()=>{
 const language='it-IT',browser=await chromium.launch({args:['--lang='+language]});
 try{
  const v=await visit(browser,{scenario:'plain',language,scheme:'light',width:1280,height:900});
  const {page,observed}=v,engineRange=()=>dateReason(language,'01/01/1900','31/12/2199');
  const exports=[];page.on('request',request=>{if(new URL(request.url()).pathname==='/api/export')exports.push(request.postDataJSON().ids.length);});
  try{
   await page.locator('[data-view=transactions]').click();
   const from=page.locator('#filter-from'),to=page.locator('#filter-to'),rows=page.locator('#transactions-body tr:has([data-edit])'),dialog=page.locator('dialog[open]');
   const all=await rows.count(),fromFifth=await page.evaluate(async()=>(await import('/state.js')).state.rows.filter(row=>row.date>='2026-11-05').length);
   // Empty optional filters are accepted.
   await page.locator('#export').click();await expect(dialog).toHaveCount(1);await page.keyboard.press('Escape');await expect(dialog).toHaveCount(0);
   // A valid day exports exactly the filtered movements.
   await typeDate(page,from,'05112026');await expect(rows).toHaveCount(fromFifth);
   await page.locator('#export').click();await page.selectOption('dialog[open] select[name=export_scope]','filtered');
   const downloaded=page.waitForEvent('download');await page.locator('dialog[open] .primary').click();await downloaded;
   assert.deepEqual(exports,[fromFifth]);
   // Incomplete, impossible and out-of-range days: the list shows no bound as before, but no export dialog opens.
   const refused=async field=>{
    await page.locator('#export').click();
    await expect(dialog).toHaveCount(0);await expect(field).toBeFocused();await expectDateReason(field,engineRange());
    assert.deepEqual(exports,[fromFifth],'No export request');
   };
   await from.click({position:{x:14,y:12}});await page.keyboard.press('Backspace');await expect(from).toHaveValue('');await expect(rows).toHaveCount(all);
   await refused(from);
   await typeDate(page,from,'05112026');await expect(from).not.toHaveAttribute('aria-invalid');
   await typeDate(page,to,'31022026');await expect(to).toHaveValue('');await expect(rows).toHaveCount(fromFifth);
   await refused(to);
   await typeDate(page,to,'01012200');await expect(to).toHaveValue('2200-01-01');await expect(rows).toHaveCount(fromFifth);
   await refused(to);
   // Valid again: the reason goes and the export opens.
   await typeDate(page,to,'31122026');await expect(to).not.toHaveAttribute('aria-invalid');
   await page.locator('#export').click();await expect(dialog).toHaveCount(1);await page.keyboard.press('Escape');
   await assertClean(page,observed);
  }finally{await v.close();}
 }finally{await browser.close();}
});
