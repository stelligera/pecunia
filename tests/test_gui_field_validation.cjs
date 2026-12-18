'use strict';
// Stable field names and descriptions in the real browser; this does not assert screen-reader speech.
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {visit,assertClean}=require('./gui_preview/runtime.cjs');

async function accessibleField(session,selector){
  const {root}=await session.send('DOM.getDocument');
  const {nodeId}=await session.send('DOM.querySelector',{nodeId:root.nodeId,selector});
  assert.ok(nodeId,'Field exists in the browser document');
  const {nodes}=await session.send('Accessibility.getPartialAXTree',{nodeId,fetchRelatives:false});
  assert.equal(nodes.length,1);
  return {name:nodes[0].name?.value,description:nodes[0].description?.value||'',properties:nodes[0].properties};
}

test('Opening balance date keeps the caption as its name without the calendar action or validation reason',{timeout:30000},async()=>{
  const browser=await chromium.launch();let run;
  try{
    run=await visit(browser,{scenario:'plain'});const page=run.page,session=await run.context.newCDPSession(page);
    await page.locator('[data-view=settings]').click();await page.locator('[data-open-opening]').first().click();
    const selector='#opening-balance-date',field=page.locator(selector);
    const caption=await page.locator('label[for=opening-balance-date]').textContent();
    const before=await accessibleField(session,selector);assert.equal(before.name,caption);
    await field.evaluate(async e=>{e.setCustomValidity('Synthetic correction reason');(await import('/ui.js')).showFieldValidation(e);});
    const invalid=await accessibleField(session,selector);assert.equal(invalid.name,caption);assert.match(invalid.description,/Synthetic correction reason/);
    await page.locator('label[for=opening-balance-date]').click();await expect(field).toBeFocused();
    await field.evaluate(async e=>{e.setCustomValidity('');(await import('/ui.js')).clearFieldValidation(e);});
    assert.equal((await accessibleField(session,selector)).name,caption);
    await page.keyboard.press('Escape');await assertClean(page,run.observed);
  }finally{if(run)await run.close();await browser.close();}
});

test('Shared validation keeps native caption names, author names and description references through cleanup',{timeout:60000},async()=>{
  const browser=await chromium.launch();let run;
  try{
    run=await visit(browser,{scenario:'plain'});
    const page=run.page,session=await run.context.newCDPSession(page);
    await page.locator('[data-view=settings]').click();
    await page.evaluate(async()=>{
      const {field,input,text}=await import('/ui.js');
      const form=document.createElement('form');form.id='validation-example';
      form.append(text('p','First description'),text('p','Second description'));
      form.children[0].id='description-one';form.children[1].id='description-two';
      for(const [id,type,key] of [
        ['name-example','text','profiles.name'],['copies-example','number','backups.automatic.copies'],
        ['password-example','password','profiles.password.label'],['checkbox-example','checkbox','transactions.delete.consent'],
        ['date-example','date','plans.confirm.actual_date'],['labelled-example','text','profiles.name'],
        ['label-example','text','profiles.name']
      ]){
        const control=input(type,id);control.id=id;
        control.setAttribute('aria-describedby','description-one description-two');
        control.setAttribute('aria-invalid','false');
        if(id==='labelled-example')control.setAttribute('aria-labelledby','description-one description-two');
        if(id==='label-example')control.setAttribute('aria-label','Author supplied name');
        form.append(field(key,control));
      }
      document.getElementById('view-settings').append(form);
    });
    const selectors=['#name-example','#copies-example','#password-example','#checkbox-example','#date-example','#labelled-example','#label-example'];
    for(const selector of selectors){
      const control=page.locator(selector),before=await accessibleField(session,selector);
      const names=await control.evaluate(e=>({label:e.getAttribute('aria-label'),labelled:e.getAttribute('aria-labelledby')}));
      await control.evaluate(async e=>{e.setCustomValidity('Synthetic correction reason');(await import('/ui.js')).showFieldValidation(e);});
      const invalid=await accessibleField(session,selector);
      assert.equal(invalid.name,before.name,'The error is not part of the name');
      assert.match(invalid.description,/First description.*Second description.*Synthetic correction reason/);
      await expect(control).toHaveAttribute('aria-invalid','true');
      assert.equal(await control.evaluate(e=>document.getElementById(e.getAttribute('aria-describedby').split(' ').at(-1)).getAttribute('role')),'alert');
      await control.evaluate(async e=>{e.setCustomValidity('');(await import('/ui.js')).clearFieldValidation(e);});
      assert.deepEqual(await accessibleField(session,selector),before);
      assert.deepEqual(await control.evaluate(e=>({label:e.getAttribute('aria-label'),labelled:e.getAttribute('aria-labelledby')})),names);
      await expect(control).toHaveAttribute('aria-describedby','description-one description-two');
      await expect(control).toHaveAttribute('aria-invalid','false');
    }
    // A native invalid event still focuses its first field; clicking the caption keeps native label targeting.
    await page.locator('#name-example').evaluate(e=>e.reportValidity());
    await expect(page.locator('#name-example')).toBeFocused();
    const caption=page.locator('label:has(#name-example) > [data-field-caption]');
    await page.locator('#copies-example').focus();await caption.click();await expect(page.locator('#name-example')).toBeFocused();
    await page.locator('#name-example').fill('Synthetic corrected name');
    await expect(page.locator('#name-example')).toHaveAttribute('aria-invalid','false');
    // Do not remove a legitimate replacement supplied by another owner while the error is displayed.
    await page.locator('#name-example').evaluate(async e=>{
      const ui=await import('/ui.js');e.setCustomValidity('Synthetic reason');ui.showFieldValidation(e);
      e.setAttribute('aria-labelledby','description-two');e.setCustomValidity('');ui.clearFieldValidation(e);
    });
    await expect(page.locator('#name-example')).toHaveAttribute('aria-labelledby','description-two');
    await page.locator('#validation-example').evaluate(e=>e.remove());
    await assertClean(page,run.observed);
  }finally{if(run)await run.close();await browser.close();}
});

test('Import field errors preserve caption names, first-error focus and shared reasons across file and dialog changes',{timeout:90000},async()=>{
  const browser=await chromium.launch();
  try{
    for(const language of ['it-IT','en-GB']){
      const run=await visit(browser,{scenario:'plain',language});
      const page=run.page,session=await run.context.newCDPSession(page);
      try{
        await page.locator('[data-view=import]').click();
        const file={name:'Synthetic.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description\n2026-11-28;-1.00;Synthetic\n')};
        await page.locator('#import-file').setInputFiles(file);
        await expect(page.locator('#custom-map-date')).toContainText('Date');
        const fields=['custom-map-date','custom-map-description','custom-map-amount'];
        for(const id of fields)await page.locator('#'+id).selectOption('');
        const names={};for(const id of fields)names[id]=(await accessibleField(session,'#'+id)).name;
        await page.locator('#custom-preview').click();
        await expect(page.locator('#custom-map-date')).toBeFocused();
        for(const id of fields){
          const invalid=await accessibleField(session,'#'+id);
          assert.equal(invalid.name,names[id]);assert.ok(invalid.description);
          await expect(page.locator('#'+id)).toHaveAttribute('aria-invalid','true');
        }
        await page.locator('#custom-map-date').selectOption('1');
        await expect(page.locator('#custom-map-date')).not.toHaveAttribute('aria-invalid');
        await expect(page.locator('#custom-map-description')).toHaveAttribute('aria-invalid','true');
        await page.locator('#custom-amount-mode').selectOption('split');
        await page.locator('#custom-map-income').selectOption('');await page.locator('#custom-map-expense').selectOption('');
        await page.locator('#custom-preview').click();
        const income=await accessibleField(session,'#custom-map-income'),expense=await accessibleField(session,'#custom-map-expense');
        assert.ok(income.description);assert.equal(expense.description,income.description,'Both columns describe the same single reason');
        assert.equal(await page.locator('#custom-map-income').evaluate(e=>e.closest('label').querySelectorAll('.field-validation').length),1);
        assert.equal(await page.locator('#custom-map-expense').evaluate(e=>e.closest('label').querySelectorAll('.field-validation').length),0);
        await page.locator('#custom-map-income').selectOption('2');
        await expect(page.locator('#custom-map-expense')).not.toHaveAttribute('aria-invalid');
        await page.locator('#custom-header').fill('10001');
        const headerName=(await accessibleField(session,'#custom-header')).name;
        await page.locator('#custom-preview').click();await expect(page.locator('#custom-header')).toBeFocused();
        assert.equal((await accessibleField(session,'#custom-header')).name,headerName);
        await page.locator('#custom-header').fill('1');await expect(page.locator('#custom-header')).not.toHaveAttribute('aria-invalid');
        await page.locator('#import-file').setInputFiles({...file,name:'Synthetic replacement.csv'});
        await expect(page.locator('#upload-status')).toContainText('Synthetic replacement.csv');
        await expect(page.locator('#custom-mapping-panel [aria-invalid=true]')).toHaveCount(0);
        await page.locator('[data-view=settings]').click();await page.locator('#new-model').click();
        await page.locator('#model-preview-file').setInputFiles(file);
        await expect(page.locator('#model-preview-map-date')).toContainText('Date');
        await page.locator('#model-preview-map-date').selectOption('');
        await page.locator('#model-name').fill('Synthetic model');
        const modelName=(await accessibleField(session,'#model-preview-map-date')).name;
        await page.locator('#apply-model-editor').click();
        await expect(page.locator('#model-preview-map-date')).toBeFocused();
        assert.equal((await accessibleField(session,'#model-preview-map-date')).name,modelName);
        await page.keyboard.press('Escape');await expect(page.locator('#model-editor-dialog')).toBeHidden();
        await page.locator('#new-model').click();
        await expect(page.locator('#model-preview-mapping-panel .field-validation')).toHaveCount(0);
        await page.keyboard.press('Escape');await assertClean(page,run.observed);
      }finally{await run.close();}
    }
  }finally{await browser.close();}
});
