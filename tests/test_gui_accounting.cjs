/* Accounting contracts use the real engine and independent SQL oracles. */
'use strict';
const {settleMotion}=require('./gui_preview/motion.cjs');
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {chromium,expect}=require('playwright/test');
const {readFileSync}=require('node:fs');
const {visit,api,assertClean,overflow,PASSWORD}=require('./gui_preview/runtime.cjs');
let browser;
before(async()=>{browser=await chromium.launch();});
after(async()=>{await browser?.close();});

test('Native transfer plans keep per-side dates, require one actual date and reject invalid dates atomically',async()=>{
  for(const language of ['it-IT','en-GB']){
    const v=await visit(browser,{scenario:'plain',language,theme:language==='it-IT'?'light':'dark',width:language==='it-IT'?1440:390});
    const {page,runtime,observed}=v,oracle=()=>runtime.control('ORACLE','oracle');
    try{
      const initial=await oracle(),a=initial.products.find(row=>row.type==='checking'),b=initial.products.find(row=>row.type==='cash');
      const created=await api(page,observed.credentials,'/api/plans/save',{
        expected_revision:initial.revision,operation:'create_transfer',from_product_id:a.id,to_product_id:b.id,
        amount_minor:500,out_date:'2026-11-10',in_date:'2026-11-11',out_description:'Synthetic planned out',in_description:'Synthetic planned in'});
      assert.equal(created.status,200);assert.equal(created.body.outcome,'completed');
      const prepared=await oracle(),planned=prepared.planned.find(row=>row.description==='Synthetic planned out');
      await page.evaluate(async()=>{await (await import('/state.js')).refresh();});
      await page.locator('[data-plan-confirm="'+planned.id+'"]').click();
      const dialog=page.locator('dialog[open]'),date=dialog.locator('input[name=actual_date]'),amount=dialog.locator('input[name=actual_amount]');
      await expect(dialog).toContainText('Synthetic planned out');await expect(dialog).toContainText('Synthetic planned in');
      const plannedDates=await page.evaluate(async()=>{const {fmtDate}=await import('/ui.js');return ['2026-11-10','2026-11-11'].map(fmtDate);});
      for(const text of plannedDates)await expect(dialog).toContainText(text);
      await expect(date).toHaveValue('');await expect(amount).toHaveValue(language==='it-IT'?'5,00':'5.00');
      await expect(dialog.locator('input[name=actual_description],textarea')).toHaveCount(0);
      const consent=dialog.locator('input[name=consent]'),save=dialog.locator('button.primary');
      await expect(save).toBeDisabled();await date.fill('2026-11-28');
      const writesBefore=observed.calls.filter(call=>call.path==='/api/plans/confirm').length;
      for(const invalid of ['0','-1',language==='it-IT'?'1,123':'1.123']){await amount.fill(invalid);await consent.check();await save.click();await expect(dialog.locator('[role=alert]')).not.toBeEmpty();assert.equal(observed.calls.filter(call=>call.path==='/api/plans/confirm').length,writesBefore);assert.deepEqual(await oracle(),prepared);}
      await amount.fill(language==='it-IT'?'5,00':'5.00');await consent.check();
      await amount.fill(language==='it-IT'?'6,00':'6.00');await expect(consent).not.toBeChecked();
      await consent.check();await date.fill('2026-11-29');await expect(consent).not.toBeChecked();await expect(save).toBeDisabled();
      assert.deepEqual(await oracle(),prepared,'Future actual date cannot change any table');
      // The field carries the engine's first day as its minimum, so an earlier day is refused before any request.
      // The engine's own refusal of the same day is covered in tests/test_plans_confirm.py.
      await date.fill('1899-12-31');await consent.check();
      await save.click();await expect(date).toHaveAttribute('aria-invalid','true');await expect(date).toBeFocused();
      assert.equal(observed.calls.filter(call=>call.path==='/api/plans/confirm').length,writesBefore,'No request for a day before the range');
      await expect(dialog.locator('.field-validation[role=alert]')).not.toBeEmpty();assert.deepEqual(await oracle(),prepared);
      await date.fill('2026-11-28');await consent.check();await save.click();await expect(dialog).not.toBeVisible();
      const result=await oracle(),ids=prepared.planned.filter(row=>row.transfer_id===planned.transfer_id).map(row=>row.id);
      const matched=result.matches.filter(row=>ids.includes(row.planned_id));assert.equal(matched.length,2);
      const actual=result.transactions.filter(row=>matched.some(match=>match.transaction_id===row.id));
      assert.deepEqual(actual.map(row=>row.amount_minor).sort((x,y)=>x-y),[-600,600]);
      assert.ok(actual.every(row=>row.date==='2026-11-28'));assert.equal(result.revision,prepared.revision+1);
      assert.equal(new Set(actual.map(row=>row.transfer_id)).size,1);
      assert.equal(result.integrity,'ok');assert.deepEqual(result.foreign_keys,[]);
      for(const row of prepared.planned)assert.deepEqual(result.planned.find(saved=>saved.id===row.id),row,'Plans remain stored unchanged');
      await page.setViewportSize({width:320,height:800});await overflow(page);await assertClean(page,observed);
    }finally{await v.close();}
  }
});

test('Unlink cancellation keeps native pairs; confirmed unlink preserves amounts, products and balances',async()=>{
  const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v,oracle=()=>runtime.control('ORACLE','oracle');
  try{
    let prepared=await oracle();const checking=prepared.products.find(row=>row.type==='checking'),card=prepared.products.find(row=>row.type==='prepaid_card'),category=prepared.categories[0];
    for(const [product,kind,amount,name,categoryId]of [[checking,'expense',-123,'Synthetic restored category',category.id],[card,'income',123,'Synthetic unclassified category',null]]){
      const result=await api(page,observed.credentials,'/api/transactions/save',{expected_revision:prepared.revision,product_id:product.id,kind,amount_minor:amount,date:'2026-11-20',description:name,category_id:categoryId});
      assert.equal(result.status,200);
      assert.equal(result.body.outcome,'completed');
      prepared=await oracle();
    }
    const a=prepared.transactions.find(row=>row.description==='Synthetic restored category'),b=prepared.transactions.find(row=>row.description==='Synthetic unclassified category');
    const linked=await api(page,observed.credentials,'/api/transfers/link',{expected_revision:prepared.revision,a_id:a.id,b_id:b.id});
    assert.equal(linked.status,200);
    assert.equal(linked.body.outcome,'completed');
    await page.evaluate(async()=>{await(await import('/state.js')).refresh();});
    const before=await oracle(),out=before.transactions.find(row=>row.id===a.id),incoming=before.transactions.find(row=>row.id===b.id);
    assert.equal(out.category_before_transfer_id,category.id);assert.equal(incoming.category_before_transfer_id,null);
    await page.locator('[data-view=transactions]').click();await page.locator('#transactions-body [data-edit="'+out.id+'"]').click();
    await page.locator('#unlink-movement').click();
    const confirm=page.locator('dialog[open]').last();
    await expect(confirm).toContainText(out.description);await expect(confirm).toContainText(incoming.description);
    await page.keyboard.press('Escape');assert.deepEqual(await oracle(),before);
    await page.locator('#unlink-movement').click();
    await page.locator('dialog[open]').last().locator('input[name=consent]').check();
    await page.locator('dialog[open]').last().locator('button.primary').click();
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    const after=await oracle();assert.equal(after.revision,before.revision+1);
    for(const row of [out,incoming]){
      const saved=after.transactions.find(item=>item.id===row.id);
      assert.equal(saved.product_id,row.product_id);assert.equal(saved.amount_minor,row.amount_minor);
      assert.equal(saved.transfer_id,null);assert.equal(saved.kind,row.amount_minor<0?'expense':'income');
      assert.equal(saved.category_id,row.category_before_transfer_id);
      const expectedCategory=before.categories.find(category=>category.id===row.category_before_transfer_id)?.name||'Da classificare';
      await expect(page.locator('#transactions-body tr').filter({has:page.locator('[data-edit="'+row.id+'"]')}).locator('.category-pill')).toHaveText(expectedCategory);
    }
    for(const product of before.products){
      const sum=rows=>rows.filter(row=>row.product_id===product.id).reduce((sum,row)=>sum+BigInt(row.amount_minor),0n);
      assert.equal(sum(after.transactions),sum(before.transactions));
    }
    assert.deepEqual(after.planned,before.planned);assert.deepEqual(after.batches,before.batches);
    await assertClean(page,observed);
  }finally{await v.close();}
});


test('Deletion effects show exact native rows, surviving categories and numeric deltas before consent',async()=>{
  for(const selection of ['ordinary','one-side','both-sides']){
    const v=await visit(browser,{scenario:'plain',language:selection==='one-side'?'en-GB':'it-IT',theme:selection==='one-side'?'dark':'light',width:selection==='ordinary'?1440:390});
    const {page,runtime,observed}=v;
    try{
      const before=await runtime.control('ORACLE','oracle'),pair=before.transactions.filter(row=>row.transfer_id),ordinary=before.transactions.find(row=>!row.transfer_id&&row.kind==='expense');
      const selected=selection==='ordinary'?[ordinary.id]:selection==='one-side'?[pair[0].id]:pair.map(row=>row.id);
      await page.locator('[data-view=transactions]').click();await page.locator('#toggle-bulk').click();
      for(const id of selected)await page.locator('[data-bulk-id="'+id+'"]').check();
      const response=page.waitForResponse(r=>r.url().endsWith('/api/transactions/delete/preview'));
      await page.locator('#bulk-preview').click();const effects=(await (await response).json()).preview,dialog=page.locator('dialog[open]');
      assert.deepEqual(effects.movements_to_delete.map(row=>row.id).sort(),selected.sort());
      assert.deepEqual(effects.surviving_counterparts.map(row=>row.id).sort(),selection==='one-side'?[pair[1].id]:[]);
      for(const row of effects.movements_to_delete)await expect(dialog).toContainText(before.transactions.find(item=>item.id===row.id).description);
      for(const row of effects.surviving_counterparts){const original=before.transactions.find(item=>item.id===row.id);await expect(dialog).toContainText(original.description);assert.equal(row.becomes,original.amount_minor<0?'expense':'income');}
      const expected=await page.evaluate(async effects=>{
        const {money}=await import('/ui.js'),{t}=await import('/i18n.js');
        return {amounts:effects.balance_deltas_minor.map(row=>money(row.delta_minor)),totals:[money(effects.income_total_delta_minor),money(effects.expense_total_delta_minor)]};
      },effects);
      for(const amount of expected.amounts)await expect(dialog).toContainText(amount);
      assert.deepEqual(await dialog.locator('.deletion-effect-amount').allTextContents(),[...expected.amounts,...expected.totals]);
      await expect(dialog.locator('.deletion-effect-table tbody tr')).toHaveCount(selected.length);
      const expectedTypes=await page.evaluate(async rows=>{
        const {movementLabel}=await import('/ui.js');return rows.map(row=>movementLabel(row));
      },effects.movements_to_delete);
      assert.deepEqual(await dialog.locator('.deletion-effect-table tbody tr td:nth-child(4)').allTextContents(),expectedTypes);
      // Independent sums from persisted source rows, not a second call to the preview.
      for(const delta of effects.balance_deltas_minor){const removed=before.transactions.filter(row=>selected.includes(row.id)&&row.product_id===delta.product_id);assert.equal(delta.delta_minor,-removed.reduce((sum,row)=>sum+row.amount_minor,0));}
      await expect(dialog.locator('[name=consent]')).not.toBeChecked();await expect(dialog.locator('.primary')).toBeDisabled();
      assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await overflow(page);
      await page.keyboard.press('Escape');assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await expect(page.locator('#bulk-preview')).toBeFocused();
      await assertClean(page,observed);
    }finally{await v.close();}
  }
});

test('Deletion preview: keyboard scrolling reaches every row and expired plans use the shared review badge',async()=>{
  for(const [language,theme] of [['it-IT','light'],['en-GB','dark']]){
    const v=await visit(browser,{scenario:'plain',language,theme}),{page,runtime,observed}=v;
    const C=JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'));
    try{
      const before=await runtime.control('ORACLE','oracle');
      await page.locator('[data-view=transactions]').click();await page.locator('#toggle-bulk').click();
      await page.locator('#bulk-select-page').check();await page.locator('#bulk-preview').click();
      const dialog=page.locator('dialog[open]'),table=dialog.locator('.deletion-effect-table');
      await expect(table.locator('tbody tr')).toHaveCount(before.transactions.length);
      await expect(table).toHaveAttribute('role','region');await expect(table).toHaveAccessibleName(/.+/);
      assert.ok(await table.evaluate(node=>node.scrollHeight>node.clientHeight));
      await dialog.locator('.dialog-header button').focus();await page.keyboard.press('Tab');
      await expect(table).toBeFocused();
      await page.keyboard.press('Control+End');
      await expect.poll(()=>table.evaluate(node=>node.scrollTop+node.clientHeight>=node.scrollHeight-2)).toBe(true);
      await expect(table.locator('tbody tr').last()).toBeInViewport();
      await page.keyboard.press('Control+Home');
      await expect.poll(()=>table.evaluate(node=>node.scrollTop)).toBe(0);
      await expect(table.locator('tbody tr').first()).toBeInViewport();
      const review=dialog.locator('.profile-management-list .status-badge');
      await expect(review).toHaveText(C['plans.status.needs_review']);await expect(review).toHaveAttribute('data-status','warning');
      assert.ok(!C['transactions.delete.consent'].endsWith('.'));
      await expect(dialog.locator('label:has([name=consent])')).toHaveText(C['transactions.delete.consent']);
      await expect(dialog).toBeVisible();
      await settleMotion(page,'dialog.batch-deletion-dialog[open]');
      const separation=await dialog.locator('.deletion-effect-summary').evaluate(node=>node.getBoundingClientRect().top-node.previousElementSibling.getBoundingClientRect().bottom);
      assert.equal(separation,25);
      await expect(dialog.locator('[name=consent]')).not.toBeChecked();await expect(dialog.locator('.primary')).toBeDisabled();
      await page.setViewportSize({width:320,height:700});await overflow(page);
      await table.focus();await page.keyboard.press('Control+End');
      await expect.poll(()=>table.evaluate(node=>node.scrollTop+node.clientHeight>=node.scrollHeight-2)).toBe(true);
      await expect(table.locator('tbody tr').last()).toBeInViewport();
      await page.keyboard.press('Escape');
      assert.equal(observed.calls.filter(call=>call.path==='/api/transactions/delete/confirm').length,0);
      assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
      await expect(page.locator('#bulk-preview')).toBeFocused();await assertClean(page,observed);
    }finally{await v.close();}
  }
});

test('Bulk deletion: a selection change or a newer click supersedes an in-flight preview; only the latest selection reaches consent',async()=>{
  const v=await visit(browser,{scenario:'plain',language:'it-IT',theme:'light',width:1440}),{page,runtime,observed}=v;
  try{
    const before=await runtime.control('ORACLE','oracle'),ordinary=before.transactions.filter(row=>!row.transfer_id);
    const first=ordinary[0],second=ordinary.find(row=>row.description!==first.description);
    // Preview requests are held and released one at a time, so the order of responses is deterministic.
    const held=[];await page.route('**/api/transactions/delete/preview',route=>{held.push(route);});
    const release=async index=>{const finished=page.waitForEvent('requestfinished',request=>request===held[index].request());await held[index].continue();await finished;};
    const dialog=page.locator('dialog[open]');
    await page.locator('[data-view=transactions]').click();await page.locator('#toggle-bulk').click();
    // 1. The selection changes while the preview loads: the late response must not ask consent for the old selection.
    await page.locator('[data-bulk-id="'+first.id+'"]').check();await page.locator('#bulk-preview').click();await expect.poll(()=>held.length).toBe(1);
    await page.locator('[data-bulk-id="'+first.id+'"]').uncheck();await page.locator('[data-bulk-id="'+second.id+'"]').check();await release(0);
    // 2. Two overlapping requests for the current selection: only the latest one may open the consent dialog.
    await page.locator('#bulk-preview').click();await expect.poll(()=>held.length).toBe(2);
    await page.locator('#bulk-preview').click();await expect.poll(()=>held.length).toBe(3);
    await release(1);await release(2);
    await expect(dialog).toHaveCount(1);await expect(dialog).toContainText(second.description);await expect(dialog).not.toContainText(first.description);
    await expect(dialog.locator('[name=consent]')).not.toBeChecked();await expect(dialog.locator('.primary')).toBeDisabled();
    await page.keyboard.press('Escape');await expect(dialog).toHaveCount(0);await page.unroute('**/api/transactions/delete/preview');
    assert.equal(observed.calls.filter(call=>call.path==='/api/transactions/delete/confirm').length,0);
    assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
    await assertClean(page,observed);
  }finally{await v.close();}
});

test('Zero is an existing opening; removal has a native preview and cancellation preserves it',async()=>{
  const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
  try{
    let before=await runtime.control('ORACLE','oracle');const product=before.products.find(row=>row.type==='cash');
    await page.locator('[data-view=settings]').click();await page.locator('[data-open-opening="'+product.id+'"]').click();
    await expect(page.locator('.opening-enabled')).toHaveAccessibleName('Imposta saldo iniziale');
    await expect(page.locator('.opening-enabled')).not.toBeChecked();await page.locator('.opening-enabled').check();
    await page.locator('.opening-date').fill('2026-01-01');await page.locator('#opening-balance-amount').fill('0');
    await page.locator('#opening-form [type=submit]').click();let preview=page.locator('dialog[open]').last();
    await preview.locator('[name=consent]').check();await preview.locator('.primary').click();await expect(page.locator('dialog[open]')).toHaveCount(0);
    before=await runtime.control('ORACLE','oracle');assert.equal(before.products.find(row=>row.id===product.id).opening_balance_minor,0);
    await page.locator('[data-open-opening="'+product.id+'"]').click();await expect(page.locator('.opening-enabled')).toBeChecked();
    await page.locator('.opening-enabled').uncheck();await expect(page.locator('.opening-date')).toBeDisabled();await expect(page.locator('.opening-amount')).toBeDisabled();
    const submit=page.locator('#opening-form [type=submit]');
    await submit.click();
    preview=page.locator('dialog[open]').last();
    await expect(preview).toContainText('0,00');
    await expect(preview.locator('[name=consent]')).not.toBeChecked();
    await page.keyboard.press('Escape');
    assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
    await expect(page.locator('#opening-dialog')).toBeVisible();
    await expect(submit).toBeFocused();
    await expect(page.locator('.opening-enabled')).not.toBeChecked();
    await submit.click();
    await preview.locator('[name=consent]').check();
    await preview.locator('.primary').click();
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    const after=await runtime.control('ORACLE','oracle');assert.equal(after.products.find(row=>row.id===product.id).opening_balance_minor,null);
    assert.deepEqual(after.transactions,before.transactions);assert.deepEqual(after.planned,before.planned);await assertClean(page,observed);
  }finally{await v.close();}
});

test('Category and rule removal disclose known consequences and cancellation never changes balances',async()=>{
  const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
  try{
    const before=await runtime.control('ORACLE','oracle');await page.locator('[data-view=settings]').click();
    await page.locator('#add-rule').click();const draft=page.locator('.rule-row').last();await draft.locator('.rule-contains').fill('Synthetic rule');
    await draft.locator('.rule-category').selectOption({label:'Synthetic Category'});await draft.locator('[data-save-rule]').click();await expect(draft.locator('[data-save-rule]')).not.toBeVisible();
    const saved=await runtime.control('ORACLE','oracle');await draft.locator('.remove-rule').click();await expect(page.locator('#delete-confirm-dialog')).toContainText('Synthetic rule');
    await page.keyboard.press('Escape');assert.deepEqual(await runtime.control('ORACLE','oracle'),saved);
    const badge=page.locator('#settings-categories .settings-badge').filter({hasText:'Synthetic Category'});await badge.locator('[data-remove-badge]').click();
    await expect(page.locator('#delete-confirm-dialog')).toContainText('Synthetic Category');await page.keyboard.press('Escape');
    assert.deepEqual(await runtime.control('ORACLE','oracle'),saved);assert.deepEqual(saved.transactions,before.transactions);await assertClean(page,observed);
  }finally{await v.close();}
});


test('Real manual/imported provenance stays localised; genuine localisation failures still raise the banner',async()=>{
  for(const language of ['it-IT','en-GB']){
    const v=await visit(browser,{scenario:'plain',language}),{page,runtime,observed}=v;
    try{
      const initial=await runtime.control('ORACLE','oracle'),manual=initial.transactions.find(row=>!row.transfer_id);
      await page.locator('[data-view=transactions]').click();await page.locator('#transactions-body [data-edit="'+manual.id+'"]').click();
      await expect(page.locator('#edit-source-details')).toHaveText(language==='it-IT'?'Inserimento manuale':'Manual entry');await page.keyboard.press('Escape');
      await page.locator('[data-view=import]').click();await page.locator('#open-import-batches').click();await expect(page.locator('dialog[open]')).toBeVisible();
      await expect(page.locator('dialog[open] input[name=batch]')).toHaveCount(0);
      await page.keyboard.press('Escape');
      await expect(page.locator('dialog[open]')).toHaveCount(0);
      assert.deepEqual(await runtime.control('ORACLE','oracle'),initial);
      await page.locator('#import-file').setInputFiles({name:'synthetic-provenance.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Description;Amount;Currency\n2026-11-20;Synthetic provenance;12.34;EUR\n')});
      await expect(page.locator('#custom-mapping-panel')).toBeVisible();await page.selectOption('#custom-date-format','ymd');await page.selectOption('#custom-decimal','dot');
      for(const [key,value]of Object.entries({date:'1',description:'2',amount:'3',currency:'4'}))await page.selectOption('#custom-map-'+key,value);
      await page.locator('#custom-preview').click();await expect(page.locator('#preview-panel')).toBeVisible();await page.locator('#confirm-import').click();
      await expect(page.locator('#delete-confirm-dialog')).toBeVisible();await page.locator('#accept-delete-confirm').click();await expect(page.locator('#import-done')).toBeVisible();
      const saved=await runtime.control('ORACLE','oracle'),imported=saved.transactions.find(row=>row.description==='Synthetic provenance');assert.ok(imported.import_batch_id);
      await page.locator('[data-view=transactions]').click();await page.locator('#transactions-body [data-edit="'+imported.id+'"]').click();
      await expect(page.locator('#edit-source-details')).toContainText('synthetic-provenance.csv');await page.keyboard.press('Escape');await assertClean(page,observed);
      let release,received;const held=new Promise(resolve=>{received=resolve;}),released=new Promise(resolve=>{release=resolve;});
      await page.route('**/api/imports',async route=>{const response=await route.fetch();received();await released;await route.fulfill({response});});
      await page.locator('#transactions-body [data-edit="'+imported.id+'"]').click();await held;await page.keyboard.press('Escape');
      await page.locator('#transactions-body [data-edit="'+manual.id+'"]').click();release();
      await expect(page.locator('#edit-source-details')).toHaveText(language==='it-IT'?'Inserimento manuale':'Manual entry');
      await page.unrouteAll({behavior:'wait'});await page.keyboard.press('Escape');
      const negative=await page.evaluate(async language=>{
        const {createI18n,I18n}=await import('/i18n.js');
        const languages=await(await fetch('/locales/languages.json')).json();
        const catalogs=Object.fromEntries(await Promise.all(languages.languages.map(async ({code})=>[code,await(await fetch('/locales/'+code+'.json')).json()])));
        // A separate translator shares the actual warning component. Production
        // diagnostics remain independently checked by assertClean.
        const probe=createI18n({catalogs,languages,preference:language});probe.apply(document);probe.t('transactions.source.file',{});probe.t('provenance.nonexistent_probe_key');
        return {issues:probe.diagnostics(),production:I18n.diagnostics()};
      },language);
      await expect(page.locator('#localization-warning')).toBeVisible();
      assert.ok(negative.issues.some(issue=>issue.key==='transactions.source.file'&&issue.reason==='missing_parameter'));
      assert.ok(negative.issues.some(issue=>issue.key==='provenance.nonexistent_probe_key'&&issue.reason==='missing_key'));assert.deepEqual(negative.production,[]);
      assert.equal((await runtime.control('ORACLE','oracle')).revision,saved.revision);await assertClean(page,observed);
    }finally{await v.close();}
  }
});

test('Confirming after unmatch warns once about double counting; half-matched transfer pairs offer no confirm',async()=>{
  const count=(text,part)=>text.split(part).length-1;
  for(const language of ['it-IT','en-GB']){
    const catalog=JSON.parse(require('node:fs').readFileSync('web/locales/'+language+'.json','utf8'));
    const v=await visit(browser,{scenario:'plain',language}),{page,runtime,observed}=v,oracle=()=>runtime.control('ORACLE','oracle');
    const button=(kind,id)=>page.locator('[data-plan-'+kind+'="'+id+'"]');
    const confirm=async(id,day)=>{await button('confirm',id).click();const dialog=page.locator('dialog[open]');await dialog.locator('input[name=actual_date]').fill(day);
      await dialog.locator('input[name=consent]').check();await dialog.locator('button.primary').click();await expect(page.locator('dialog[open]')).toHaveCount(0);};
    const unlink=async id=>{await button('unlink',id).click();await page.locator('#accept-delete-confirm').click();await expect(page.locator('#delete-confirm-dialog')).not.toBeVisible();};
    try{
      let db=await oracle();const a=db.products.find(row=>row.type==='checking'),b=db.products.find(row=>row.type==='cash');
      for(const body of [{operation:'create',product_id:a.id,kind:'expense',amount_minor:-700,date:'2026-11-10',description:'D1 ordinary'},
        ...['D2 first','D2 second'].map(name=>({operation:'create_transfer',from_product_id:a.id,to_product_id:b.id,amount_minor:700,out_date:'2026-11-10',in_date:'2026-11-10',out_description:name+' out',in_description:name+' in'}))]){
        db=await oracle();const created=await api(page,observed.credentials,'/api/plans/save',{expected_revision:db.revision,...body});assert.equal(created.status,200);
      }
      await page.evaluate(async()=>{await(await import('/state.js')).refresh();});
      db=await oracle();const plan=name=>db.planned.find(row=>row.description===name);
      const ordinary=plan('D1 ordinary'),pairs=['D2 first','D2 second'].map(name=>[plan(name+' out'),plan(name+' in')]);
      // One intro, one double-counting warning, one effect line; consent required; cancel writes nothing.
      await confirm(ordinary.id,'2026-11-10');db=await oracle();const first=db.matches.find(row=>row.planned_id===ordinary.id).transaction_id;
      await unlink(ordinary.id);const unmatched=await oracle();assert.ok(unmatched.transactions.some(row=>row.id===first),'unmatch keeps the actual');
      await button('confirm',ordinary.id).click();let dialog=page.locator('dialog[open]'),text=await dialog.innerText();
      for(const key of ['plans.confirm.intro','plans.confirm.double_warning','plans.confirm.effect_matched'])assert.equal(count(text,catalog[key]),1,key);
      await expect(dialog.locator('input[name=consent]')).not.toBeChecked();await expect(dialog.locator('button.primary')).toBeDisabled();
      await page.keyboard.press('Escape');assert.deepEqual(await oracle(),unmatched,'cancel changes nothing');
      observed.expectHttpFailure('/api/plans/confirm',409);
      const stale=await api(page,observed.credentials,'/api/plans/confirm',{expected_revision:unmatched.revision-1,operation:'ordinary',planned_id:ordinary.id,date:'2026-11-10',amount_minor:-700,description:'D1 ordinary'});
      assert.equal(stale.status,409);assert.equal((await oracle()).revision,unmatched.revision);
      await button('match',ordinary.id).click();await page.locator('#planned-match-search').fill('D1 ordinary');await page.locator('[data-match-id="'+first+'"]').check();
      if(await page.locator('#engine-match-accept').isVisible())await page.locator('#engine-match-accept').check();
      await page.locator('#planned-match-save').click();await expect(page.locator('#planned-match-dialog')).not.toBeVisible();
      db=await oracle();assert.equal(db.matches.find(row=>row.planned_id===ordinary.id).transaction_id,first);assert.equal(db.transactions.length,unmatched.transactions.length,'no duplicate');
      // Unmatch only the out side of the first pair and only the in side of the second.
      for(const pair of pairs)await confirm(pair[0].id,'2026-11-10');
      await unlink(pairs[0][0].id);await unlink(pairs[1][1].id);const partial=await oracle();
      for(const [open,matched] of [[pairs[0][0],pairs[0][1]],[pairs[1][1],pairs[1][0]]]){
        await expect(button('confirm',open.id)).toHaveCount(0);await expect(page.locator('[data-plan-partial="'+open.id+'"]')).toHaveText(catalog['errors.plan.partial_match']);
        await expect(button('match',open.id)).toBeVisible();await expect(button('unlink',matched.id)).toBeVisible();
      }
      observed.expectHttpFailure('/api/plans/confirm',400);
      const refused=await api(page,observed.credentials,'/api/plans/confirm',{expected_revision:partial.revision,operation:'transfer',planned_id:pairs[0][0].id,date:'2026-11-11',amount_minor:700,description:'D2 first out'});
      assert.equal(refused.status,400);assert.deepEqual(await oracle(),partial,'refused confirm writes nothing');
      // Both sides unmatched again: confirm is offered with the warning and records a NEW actual transfer.
      await unlink(pairs[0][1].id);const before=await oracle();
      await button('confirm',pairs[0][0].id).click();dialog=page.locator('dialog[open]');text=await dialog.innerText();
      assert.equal(count(text,catalog['plans.confirm.double_warning']),1);await page.keyboard.press('Escape');
      await confirm(pairs[0][0].id,'2026-11-11');const after=await oracle();
      assert.equal(after.transactions.length,before.transactions.length+2);assert.equal(after.revision,before.revision+1);
      assert.ok(before.transactions.every(row=>after.transactions.some(kept=>kept.id===row.id)),'earlier actuals are kept');
      assert.equal(after.integrity,'ok');assert.deepEqual(after.foreign_keys,[]);
      await assertClean(page,observed);
    }finally{await v.close();}
  }
});


test('Category panel: native alphabetical create rename reread and single deletion, without sort command',async()=>{
 const v=await visit(browser,{scenario:'plain',language:'it-IT',theme:'light',width:1280}),{page,runtime,observed}=v;
 try{
  await page.locator('[data-view=settings]').click();
  await expect(page.locator('#sort-categories')).toHaveCount(0);
  await expect(page.locator('#sort-accounts')).toBeVisible();
  await expect(page.locator('#sort-models')).toHaveCount(0);
  await expect(page.locator('#delete-all-models')).toBeVisible();
  const initial=await runtime.control('ORACLE','oracle');
  // Foreign-language accessible names include a hidden copy; compare visible labels separately.
  const names=()=>page.locator('#settings-categories .badge-name').evaluateAll(nodes=>nodes.map(node=>{const visible=node.cloneNode(true);for(const hidden of visible.querySelectorAll('.sr-only'))hidden.remove();return visible.textContent;}));
  for(const name of ['Zeta synthetic','alpha synthetic','Bravo synthetic']){
   await page.locator('[data-add-badge=categories]').click();
   await page.locator('#badge-name').fill(name);
   await page.locator('#save-badge').click();
   await expect(page.locator('#badge-dialog')).not.toBeVisible();
  }
  await expect.poll(names).toEqual(['alpha synthetic','Bravo synthetic','Synthetic Category','Synthetic Salary','Zeta synthetic']);
  for(const name of await names())await expect(page.locator('#settings-categories .badge-name').filter({hasText:name})).toHaveAccessibleName(name);
  await page.locator('#settings-categories .badge-name').filter({hasText:'Zeta synthetic'}).click();
  await page.locator('#badge-name').fill('Aardvark synthetic');
  await page.locator('#save-badge').click();
  await expect(page.locator('#badge-dialog')).not.toBeVisible();
  await page.reload();await expect(page.locator('#definitive-profile-trigger')).toBeVisible();await page.locator('[data-view=settings]').click();
  const categories=(await page.evaluate(async()=>{const {native}=await import('/state.js');return native.settings.categories;})).map(row=>row.name);
  assert.deepEqual(categories,['Aardvark synthetic','alpha synthetic','Bravo synthetic','Synthetic Category','Synthetic Salary']);assert.deepEqual(await names(),categories);
  const panel=page.locator('article').filter({has:page.locator('#categories-heading')});await expect(panel).not.toContainText('trascina');await panel.scrollIntoViewIfNeeded();
  await page.screenshot({path:require('node:path').join(runtime.directory,'..','categories-it-light.png')});
  await page.locator('#settings-categories .settings-badge').filter({hasText:'Aardvark synthetic'}).locator('[data-remove-badge]').click();
  const removal=page.locator('dialog[open]');
  await expect(removal).toBeVisible();
  await expect(removal.locator('.primary')).toBeDisabled();
  await expect(removal.locator('[name=consent]')).not.toBeChecked();
  await removal.locator('[name=consent]').check();
  await removal.locator('.primary').click();
  await expect(removal).toHaveCount(0);
  const after=await runtime.control('ORACLE','oracle');
  assert.equal(after.categories.some(row=>row.name==='Aardvark synthetic'),false);
  assert.deepEqual(after.transactions,initial.transactions);
  assert.deepEqual(after.planned,initial.planned);
  assert.deepEqual(after.products,initial.products);
  assert.deepEqual(after.rules,initial.rules);
  await expect(page.locator('#view-settings')).toHaveAttribute('aria-busy','false');
  await expect.poll(()=>page.evaluate(async()=>(await import('/settings.js')).hasPendingSettings())).toBe(false);
  await page.selectOption('#settings-language','en-GB');
  await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  await page.selectOption('#settings-theme','dark');
  await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.setViewportSize({width:390,height:844});
  await panel.scrollIntoViewIfNeeded();
  await expect(panel.locator('p[data-i18n="categories.description"]')).toHaveText('Organise your transactions your way. Click a category to rename it.');
  await expect(panel).not.toContainText('drag');
  await expect(panel.getByRole('button')).toHaveCount(10);
  await overflow(page);
  await page.screenshot({path:require('node:path').join(runtime.directory,'..','categories-en-dark-mobile.png')});
  await assertClean(page,observed);
 }finally{await v.close();}
});


async function bulkCategoryPreview(page){
 const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/settings/preview');
 await page.locator('#delete-all-categories').click();const preview=(await(await response).json()).preview;
 await expect(page.locator('#delete-categories-dialog')).toBeVisible();return preview;
}
async function settingsIdle(page){await expect(page.locator('#view-settings')).toHaveAttribute('aria-busy','false');}
async function categoryShot(page,runtime,name){await page.screenshot({path:require('node:path').join(runtime.directory,'..',name+'.png')});}

test('Bulk categories: native effects, preserved drafts, single consent and atomic real commit',async()=>{
 const v=await visit(browser,{scenario:'plain',width:1280,theme:'light'}),{page,runtime,observed}=v;
 try{
  const oracle=()=>runtime.control('ORACLE','oracle');
  let db=await oracle();
  const category=db.categories[0],salary=db.categories[1],expense=db.transactions.find(row=>row.description==='Synthetic Card Expense'),cash=db.products.find(row=>row.type==='cash');
  const call=async(path,body)=>{const response=await api(page,observed.credentials,path,{expected_revision:(await oracle()).revision,...body});assert.equal(response.status,200);return response.body;};
  await call('/api/settings/save',{rules:[{pattern:'Synthetic rule',category_id:category.id}]});
  const received=await call('/api/transactions/save',{product_id:cash.id,kind:'income',amount_minor:90000,date:expense.date,description:'Synthetic transfer receipt',category_id:salary.id});
  await call('/api/transfers/link',{a_id:expense.id,b_id:received.id});
  await call('/api/plans/save',{operation:'create',product_id:cash.id,kind:'expense',amount_minor:-100,date:'2026-12-15',description:'Synthetic categorised plan',category_id:category.id});
  await page.reload();await expect(page.locator('#definitive-profile-trigger')).toBeVisible();await page.locator('[data-view=settings]').click();
  const before=await oracle(),stateBefore=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  await page.locator('#add-rule').click();const draft=page.locator('.rule-row').last();await draft.locator('.rule-contains').fill('Independent unsaved text');
  const search=page.locator('#category-search');
  await search.fill(category.name);
  await expect(page.locator('#settings-categories .settings-badge:not([hidden])')).toHaveCount(1);
  await expect(page.locator('#delete-all-categories')).toHaveAccessibleDescription(/tutte le categorie.*nascoste/i);
  const preview=await bulkCategoryPreview(page),dialog=page.locator('#delete-categories-dialog');
  await settleMotion(page);
  assert.equal(await dialog.evaluate(node=>node.getBoundingClientRect().width),480);
  assert.equal(preview.removed_categories.length,before.categories.length);
  for(const [field,table,column,key] of [['transaction_ids','transactions','category_id','movements'],['planned_ids','planned','category_id','plans'],['removed_rule_ids','rules','category_id','rules'],['previous_category_transaction_ids','transactions','category_before_transfer_id',null]]){
   const expected=new Set(before[table].filter(row=>row[column]!==null).map(row=>row.id)),actual=new Set(preview.removed_categories.flatMap(row=>row[field]));assert.deepEqual(actual,expected);
   if(key)await expect(dialog.locator('[data-category-effect='+key+']')).toHaveText(String(expected.size));else await expect(dialog).toContainText('categorie precedenti di '+expected.size);
  }
  await expect(dialog.locator('[data-category-effect=categories]')).toHaveText(String(before.categories.length));
  await expect(dialog.locator('[name=consent]')).not.toBeChecked();
  await expect(dialog.locator('.primary')).toBeDisabled();
  await dialog.locator('[name=consent]').focus();
  await page.keyboard.press('Enter');
  assert.deepEqual(await oracle(),before);
  await categoryShot(page,runtime,'bulk-categories-it-light');
  await dialog.press('Escape');
  await settingsIdle(page);
  await expect(page.locator('#delete-all-categories')).toBeFocused();
  await expect(draft.locator('.rule-contains')).toHaveValue('Independent unsaved text');
  assert.deepEqual(await oracle(),before);
  await search.fill('No category matches this text');
  await expect(page.locator('#category-search-status')).toHaveText('Nessuna categoria trovata');
  await expect(page.locator('#delete-all-categories')).toBeEnabled();
  assert.deepEqual(await bulkCategoryPreview(page),preview);
  await expect(dialog.locator('[name=consent]')).not.toBeChecked();
  await dialog.locator('.dialog-footer .secondary').click();
  await settingsIdle(page);
  assert.deepEqual(await oracle(),before);
  assert.deepEqual(await bulkCategoryPreview(page),preview);
  await dialog.locator('[name=consent]').check();const savesBefore=observed.calls.filter(row=>row.path==='/api/settings/save').length;
  const request=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/settings/save');
  await dialog.locator('.primary').dblclick();
  assert.deepEqual((await request).postDataJSON(),{expected_revision:before.revision,categories:[]});
  await expect(dialog).toHaveCount(0);
  await settingsIdle(page);
  assert.equal(observed.calls.filter(row=>row.path==='/api/settings/save').length,savesBefore+1);
  const after=await oracle();
  assert.equal(after.revision,before.revision+1);
  assert.deepEqual(after.categories,[]);
  assert.deepEqual(after.rules,[]);
  for(const key of ['products','groups','models','matches','batches'])assert.deepEqual(after[key],before[key]);
  for(const old of before.transactions){const row=after.transactions.find(row=>row.id===old.id);assert.deepEqual(row,{...old,category_id:null,category_before_transfer_id:null,change_count:old.change_count+Number(old.category_id!==null||old.category_before_transfer_id!==null)});}
  for(const old of before.planned)assert.deepEqual(after.planned.find(row=>row.id===old.id),{...old,category_id:null});
  const stateAfter=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  for(const key of ['balances','projected_balances','annual_report','savings_reports'])assert.deepEqual(stateAfter[key],stateBefore[key]);
  await expect(page.locator('#settings-categories .settings-badge')).toHaveCount(0);
  await expect(page.locator('#delete-all-categories')).toBeDisabled();
  await expect(search).toHaveValue('No category matches this text');
  await expect(page.locator('#category-search-status')).toHaveText('Non ci sono ancora categorie.');
  await expect(page.locator('.rule-row')).toHaveCount(1);
  await expect(draft.locator('.rule-contains')).toHaveValue('Independent unsaved text');
  await expect(draft.locator('.rule-category option')).toHaveCount(1);
  await categoryShot(page,runtime,'bulk-categories-empty-draft');
  // Resolve the independent draft explicitly before starting a new editing context.
  await draft.locator('.remove-rule').click();await page.locator('#accept-delete-confirm').click();await expect(page.locator('.rule-row')).toHaveCount(0);assert.deepEqual(await oracle(),after);
  await page.locator('[data-add-badge=categories]').click();
  await page.locator('#badge-name').fill('Synthetic after deletion');
  await page.locator('#save-badge').click();
  await expect(page.locator('#badge-dialog')).not.toBeVisible();
  await expect(page.locator('#delete-all-categories')).toBeEnabled();
  await bulkCategoryPreview(page);
  await expect(page.locator('#delete-categories-dialog')).toContainText("l'unica categoria");
  await expect(page.locator('#delete-categories-dialog [data-category-effect=categories]')).toHaveText('1');
  await page.locator('#delete-categories-dialog .dialog-header .icon-button').click();
  await settingsIdle(page);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Bulk categories: unused categories, zero counts, English dark mobile and empty no-op',async()=>{
 const v=await visit(browser,{scenario:'no-movements',language:'en-GB',theme:'dark',width:390}),{page,runtime,observed}=v;
 try{
  await page.locator('[data-view=settings]').click();const before=await runtime.control('ORACLE','oracle');await bulkCategoryPreview(page);const dialog=page.locator('#delete-categories-dialog');
  for(const key of ['movements','plans','rules'])await expect(dialog.locator('[data-category-effect='+key+']')).toHaveText('0');
  await expect(dialog).toContainText('cannot be undone');
  await expect(dialog.locator('.dialog-context')).toHaveText('SETTINGS');
  await overflow(page);
  await dialog.locator('.primary').scrollIntoViewIfNeeded();
  await expect(dialog.locator('.primary')).toBeInViewport();
  await categoryShot(page,runtime,'bulk-categories-en-dark-mobile');
  await dialog.locator('[name=consent]').check();
  await dialog.locator('.primary').click();
  await expect(dialog).toHaveCount(0);
  await settingsIdle(page);
  const after=await runtime.control('ORACLE','oracle');
  assert.equal(after.revision,before.revision+1);
  await expect(page.locator('#delete-all-categories')).toBeDisabled();
  const calls=observed.calls.length;
  await page.locator('#delete-all-categories').evaluate(button=>button.click());
  assert.equal(observed.calls.length,calls);
  assert.deepEqual(await runtime.control('ORACLE','oracle'),after);
  await categoryShot(page,runtime,'bulk-categories-en-empty');
  await assertClean(page,observed);
 }finally{await v.close();}
});

// Only one page operates Pecunia (single operational interface): the concurrent save and the revocation below are
// sent with this page's own credentials while its consent dialog or preview is open.
test('Bulk categories: dependent draft guard, stale concurrent consent and revoked late preview',async()=>{
 const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
 try{
  await page.locator('[data-view=settings]').click();
  await page.locator('#add-rule').click();
  const draft=page.locator('.rule-row').last();
  const search=page.locator('#category-search');
  await search.fill('Salary');
  await expect(page.locator('#settings-categories .settings-badge:not([hidden])')).toHaveCount(1);
  await draft.locator('.rule-contains').fill('Dependent draft');
  await draft.locator('.rule-category').selectOption({label:'Synthetic Category'});
  const calls=observed.calls.filter(row=>row.path==='/api/settings/preview').length;
  await page.locator('#delete-all-categories').click();
  await expect(draft.locator('.rule-error')).toContainText('dipende da una categoria');
  assert.equal(observed.calls.filter(row=>row.path==='/api/settings/preview').length,calls);
  await expect(page.locator('#delete-categories-dialog')).toHaveCount(0);
  await expect(draft.locator('.rule-contains')).toHaveValue('Dependent draft');
  await draft.locator('.rule-category').selectOption('');
  const preview=await bulkCategoryPreview(page);
  const categories=await runtime.control('ORACLE','oracle');
  const response=await api(page,observed.credentials,'/api/settings/save',{expected_revision:categories.revision,categories:[...categories.categories.map(row=>({id:row.id,name:row.name})),{name:'Concurrent category'}]});
  assert.equal(response.status,200);
  observed.expectHttpFailure('/api/settings/save',409);
  await page.locator('#delete-categories-dialog [name=consent]').check();
  await page.locator('#delete-categories-dialog .primary').click();
  const catalogIt=JSON.parse(readFileSync('web/locales/it-IT.json','utf8'));/* the refused sent write keeps its uncertainty and the reload action */await expect(page.locator('#settings-categories-error')).toHaveText(catalogIt['settings.reload.concurrent_write']);
  await settingsIdle(page);
  const concurrent=await runtime.control('ORACLE','oracle');
  assert.equal(concurrent.revision,preview.revision+1);
  assert.equal(concurrent.categories.length,categories.categories.length+1);
  assert.ok(concurrent.categories.some(row=>row.name==='Concurrent category'));
  await expect(draft.locator('.rule-contains')).toHaveValue('Dependent draft');
  await expect(page.locator('#reload-settings')).toBeVisible();
  // Before the reload no new attempt can start: the action is disabled, the reload message stays and nothing is sent.
  const previews=observed.calls.filter(row=>row.path==='/api/settings/preview').length;
  await expect(page.locator('#delete-all-categories')).toBeDisabled();
  await expect(page.locator('#settings-categories-error')).toHaveText(catalogIt['settings.reload.concurrent_write']);
  assert.equal(observed.calls.filter(row=>row.path==='/api/settings/preview').length,previews);
  assert.deepEqual(await runtime.control('ORACLE','oracle'),concurrent);
  await page.locator('#reload-settings').click();
  await settingsIdle(page);
  await expect(search).toHaveValue('Salary');
  await expect(page.locator('#settings-categories .settings-badge:not([hidden])')).toHaveCount(1);
  await bulkCategoryPreview(page);
  await expect(page.locator('#delete-categories-dialog [name=consent]')).not.toBeChecked();
  await page.locator('#delete-categories-dialog').press('Escape');
  await settingsIdle(page);
  // A route change also invalidates a delayed preview, without changing authority.
  let routeEntered,routeRelease;const routeArrived=new Promise(resolve=>routeEntered=resolve),routeReleased=new Promise(resolve=>routeRelease=resolve);
  await page.route('**/api/settings/preview',async route=>{const response=await route.fetch();routeEntered();await routeReleased;await route.fulfill({response});});
  await page.locator('#delete-all-categories').click();
  await routeArrived;
  await page.locator('[data-view=transactions]').click();
  routeRelease();
  await page.unrouteAll({behavior:'wait'});
  await settingsIdle(page);
  await expect(page.locator('#delete-categories-dialog')).toHaveCount(0);
  assert.deepEqual(await runtime.control('ORACLE','oracle'),concurrent);
  await page.locator('[data-view=settings]').click();
  // Hold a real read-only preview while the existing session is explicitly revoked.
  let entered,release;const arrived=new Promise(resolve=>entered=resolve),released=new Promise(resolve=>release=resolve);
  await page.route('**/api/settings/preview',async route=>{const response=await route.fetch();entered();await released;await route.fulfill({response});});
  await page.locator('#delete-all-categories').click();
  await arrived;
  // Revoke the session exactly as a profile change does: close it, then announce the invalidation.
  const revoked=observed.credentials.session;
  assert.equal((await api(page,observed.credentials,'/api/session/close',{})).status,200);
  await page.evaluate(previous=>{const channel=new BroadcastChannel('pecunia.runtime');channel.postMessage({kind:'invalidate',previous,sender:'synthetic-test'});channel.close();},revoked);
  await expect(page.locator('body')).toHaveClass(/definitive-locked/);
  release();
  await page.unrouteAll({behavior:'wait'});
  await expect(page.locator('#delete-categories-dialog')).toHaveCount(0);
  await expect(search).toHaveValue('');
  await page.locator('.definitive-access button.primary').click();
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  assert.notEqual(observed.credentials.session,revoked);
  assert.deepEqual(await runtime.control('ORACLE','oracle'),concurrent);
  await assertClean(page,observed);
 }finally{await v.close();}
});


test('Bulk categories: confirmed refresh failure and uncertain reply never repeat the write',async()=>{
 for(const mode of ['refresh','uncertain']){
  const v=await visit(browser,{scenario:'plain'}),{page,runtime,observed}=v;
  try{
   await page.locator('[data-view=settings]').click();
   await page.locator('#add-rule').click();
   const row=page.locator('.rule-row').last();
   await row.locator('.rule-contains').fill('Synthetic saved rule');
   await row.locator('.rule-category').selectOption({label:'Synthetic Category'});
   await row.locator('[data-save-rule]').click();
   await expect(row.locator('[data-save-rule]')).not.toBeVisible();
   await settingsIdle(page);
   const before=await runtime.control('ORACLE','oracle');let sent=0,committed=false;
   if(mode==='refresh')await page.route('**/api/state?*',async route=>{if(committed){observed.expectHttpFailure('/api/state',0);return route.abort('failed');}return route.continue();});
   await page.route('**/api/settings/save',async route=>{sent++;const response=await route.fetch();assert.equal(response.status(),200);committed=true;if(mode==='uncertain')return route.abort('failed');return route.fulfill({response});});
   await bulkCategoryPreview(page);
   await page.locator('#delete-categories-dialog [name=consent]').check();
   await page.locator('#delete-categories-dialog .primary').click();
   await expect(page.locator('#delete-categories-dialog')).toHaveCount(0);
   await settingsIdle(page);
   await expect(page.locator('#settings-categories-error')).toContainText(mode==='refresh'?'Operazione salvata':'potrebbe essere stata completata');
   const after=await runtime.control('ORACLE','oracle');
   assert.equal(after.revision,before.revision+1);
   assert.deepEqual(after.categories,[]);
   assert.deepEqual(after.rules,[]);
   assert.equal(sent,1);
   await expect(page.locator('#toast')).not.toContainText('Eliminate 2 categorie');
   if(mode==='refresh'){
    await expect(page.locator('#reload-settings')).toBeVisible();await page.unroute('**/api/state?*');await page.locator('#reload-settings').click();await settingsIdle(page);
   }
   await expect(page.locator('#settings-categories .settings-badge')).toHaveCount(0);
   await expect(page.locator('.rule-row')).toHaveCount(0);
   await expect(page.locator('#delete-all-categories')).toBeDisabled();
   assert.equal(sent,1);
   assert.deepEqual(observed.errors,[]);
  }finally{await v.close();}
 }
});

// Visible text would stretch the narrow action column and the entire planned row.
// Keep the accessible name while using the same icon-only markup as neighbouring actions.
test('Plan confirm is an icon-only row action with localised name, normal row height and keyboard access',async()=>{
  for(const [language,width] of [['it-IT',1440],['en-GB',390]]){
    const catalog=JSON.parse(require('node:fs').readFileSync('web/locales/'+language+'.json','utf8')),label=catalog['plans.confirm.title'];
    const v=await visit(browser,{scenario:'plain',language,width,theme:language==='it-IT'?'light':'dark'}),{page,runtime,observed}=v,oracle=()=>runtime.control('ORACLE','oracle');
    try{
      const db=await oracle(),plan=name=>db.planned.find(row=>row.description===name);
      const pending=plan('Synthetic Pending'),matched=plan('Synthetic Matched');
      const confirm=page.locator('[data-plan-confirm="'+pending.id+'"]'),match=page.locator('[data-plan-match="'+pending.id+'"]');
      await expect(page.locator('#planned-body [data-plan-confirm]')).toHaveCount(2);
      await expect(page.locator('[data-plan-confirm="'+matched.id+'"]')).toHaveCount(0);
      await expect(confirm).toHaveAttribute('type','button');await expect(confirm).toHaveAttribute('class','icon-button');
      await expect(confirm).toHaveAttribute('title',label);await expect(confirm).toHaveAttribute('aria-label',label);
      await expect(page.locator('#planned-body').getByRole('button',{name:label,exact:true})).toHaveCount(2);
      assert.equal((await confirm.innerText()).trim(),'','No visible text in the icon-only action');
      await expect(confirm.locator('svg use[href="/assets/checkbox-circle-line.svg"]')).toHaveCount(1);
      await confirm.scrollIntoViewIfNeeded();
      const geometry=await confirm.evaluate(node=>{const box=e=>e.getBoundingClientRect(),row=node.closest('tr');
        return {confirm:box(node),match:box(row.querySelector('[data-plan-match]')),row:box(row).height,actions:[...node.parentElement.children].map(e=>e.dataset&&Object.keys(e.dataset)[0])};});
      assert.ok(Math.abs(geometry.confirm.width-geometry.match.width)<0.5&&Math.abs(geometry.confirm.height-geometry.match.height)<0.5,'Same size as the match action: '+JSON.stringify(geometry));
      assert.ok(geometry.row<geometry.match.height*3,'Row keeps a normal height: '+JSON.stringify(geometry));
      assert.deepEqual(geometry.actions,['planEdit','planConfirm','planMatch','planDelete']);
      await overflow(page);
      await page.locator('table:has(#planned-body)').screenshot({path:require('node:path').join(runtime.directory,'..','plan-confirm-'+language+'-'+width+'.png')});
      // Keyboard: Enter on the focused action opens the real confirmation; Escape writes nothing.
      await confirm.focus();await page.keyboard.press('Enter');
      const dialog=page.locator('dialog[open]');await expect(dialog).toContainText('Synthetic Pending');await expect(dialog.locator('button.primary')).toBeDisabled();
      await page.keyboard.press('Escape');await expect(page.locator('dialog[open]')).toHaveCount(0);assert.deepEqual(await oracle(),db);
      await assertClean(page,observed);
    }finally{await v.close();}
  }
});

test('Ambiguous write: a refused copy of a committed save is reported as uncertain, never retried or rebased',async()=>{
 // Controlled equivalent of a browser resend after a lost reply: the page's ONE request reaches the real
 // server twice and the page receives the genuine reply to the second copy. The repetition is this test's,
 // not Chromium's; the server commits once and refuses the copy with 409 data.conflict.
 for(const language of ['it-IT','en-GB']){
  const catalog=JSON.parse(readFileSync('web/locales/'+language+'.json','utf8')),amount=value=>language==='it-IT'?value.replace('.',','):value;
  const v=await visit(browser,{scenario:'plain',language}),{page,runtime,observed}=v,oracle=()=>runtime.control('ORACLE','oracle');
  const saves=()=>observed.calls.filter(call=>call.path==='/api/transactions/save').length,error=page.locator('#edit-error');
  const draft=async(description,value)=>{
   await page.locator('[data-view=transactions]').click();await page.locator('#new-movement').click();
   await page.selectOption('#edit-kind','expense');await page.selectOption('#edit-account',{label:'Synthetic Checking'});
   await page.locator('#edit-date').fill('2026-11-20');await page.locator('#edit-amount').fill(amount(value));await page.locator('#edit-description').fill(description);
  };
  let copies=null,loseRead=false;
  // `held` (optional) keeps the refused reply until the test releases it, so the user can act while Save is pending.
  const duplicate=(held=null)=>page.route('**/api/transactions/save',async route=>{
   const first=await route.fetch(),second=await route.fetch();
   copies=[first.status(),second.status(),(await second.json()).error?.code];
   if(held){held.entered();await held.released;}
   await route.fulfill({response:second});
  },{times:1});
  observed.expectHttpFailure('/api/transactions/save',409);
  try{
   await expect(page.locator('html')).toHaveAttribute('lang',language);
   const before=await oracle();
   await duplicate();await draft('Synthetic ambiguous save','12.34');await page.locator('#edit-form [type=submit]').click();
   await expect(error).toHaveText(catalog['errors.data.conflict_write']);await expect(error).toHaveAttribute('role','alert');
   assert.deepEqual(copies,[200,409,'data.conflict']);assert.equal(saves(),1,'The application never sends a second write');
   let db=await oracle();
   assert.equal(db.revision,before.revision+1);assert.equal(db.transactions.length,before.transactions.length+1);
   assert.equal(db.transactions.filter(row=>row.description==='Synthetic ambiguous save').length,1);
   // The reread is real: the page's authoritative state and the list already hold the committed movement.
   await expect.poll(()=>page.evaluate(async()=>(await import('/state.js')).state.data_revision)).toBe(db.revision);
   await expect(page.locator('#transactions-body')).toContainText('Synthetic ambiguous save');
   await expect(page.locator('#edit-description')).toHaveValue('Synthetic ambiguous save');await expect(page.locator('#edit-amount')).toHaveValue(amount('12.34'));
   // Save is disabled while sending and Chromium's focus fixup moves focus to the
   // body; the still open editor gives it back to Save, so Tab and Shift+Tab move inside the dialog at once.
   await expect(page.locator('#edit-dialog')).toHaveAttribute('open','');
   const save=page.locator('#edit-form [type=submit]'),inEditor=()=>page.evaluate(()=>Boolean(document.activeElement?.closest('#edit-dialog')));
   await expect(save).toBeFocused();
   await page.keyboard.press('Shift+Tab');assert.equal(await inEditor(),true,'Shift+Tab stays in the editor');
   await page.keyboard.press('Tab');await expect(save).toBeFocused();
   // Save on the same stale draft, from the keyboard: the local revision check refuses it before sending, with the
   // stale-draft message, never a statement on the first send; the draft is never
   // rebased and the keyboard focus stays visible on Save.
   await page.keyboard.press('Enter');
   await expect(error).toHaveText(catalog['transactions.editor.stale_draft']);await expect(save).toBeEnabled();
   await expect(save).toBeFocused();assert.equal(await save.evaluate(e=>e.matches(':focus-visible')),true,'Keyboard focus is visible');
   assert.equal(saves(),1);assert.deepEqual(await oracle(),db,'A stale draft never writes');
   await assertClean(page,observed);
   await page.locator('#close-edit').click();
   // The same ambiguity when the reread also fails: the message says the data could not be reread,
   // the read failure keeps its own notice, and still nothing is retried.
   await page.route('**/api/state?**',route=>{if(!loseRead)return route.continue();loseRead=false;return route.abort('failed');});
   // While Save is pending the user moves focus to the note: the refusal never takes that focus away.
   let release;const held={entered:null,released:new Promise(resolve=>release=resolve)},arrived=new Promise(resolve=>held.entered=resolve);
   await duplicate(held);await draft('Synthetic ambiguous unread','5.67');
   loseRead=true;await page.locator('#edit-form [type=submit]').click();
   await arrived;await page.locator('#edit-note').focus();release();
   await expect(error).toHaveText(catalog['errors.data.conflict_write_unread']);await expect(page.locator('#edit-note')).toBeFocused();
   await expect(page.locator('#toast')).toHaveAttribute('data-type','error');
   await expect(page.locator('#toast-message')).not.toHaveText(catalog['errors.data.conflict_write_unread']);
   assert.equal(loseRead,false,'The reread was attempted and lost');assert.deepEqual(copies,[200,409,'data.conflict']);assert.equal(saves(),2);
   db=await oracle();
   assert.equal(db.revision,before.revision+2);
   for(const description of ['Synthetic ambiguous save','Synthetic ambiguous unread'])assert.equal(db.transactions.filter(row=>row.description===description).length,1);
   await expect(page.locator('#edit-description')).toHaveValue('Synthetic ambiguous unread');
   await page.unroute('**/api/state?**');assert.deepEqual(observed.errors,[]);
  }finally{await v.close();}
 }
});

test('Filtered category actions preserve original identities and consent in a protected profile',async()=>{
 const v=await visit(browser,{scenario:'protected'}),{page,runtime,observed}=v;
 const oracle=()=>runtime.control('ORACLE','oracle');
 const keys=['products','groups','transactions','planned','matches','rules','models','batches'];
 const categoryRows=rows=>rows.map(({id,name})=>({id,name})).sort((left,right)=>left.id.localeCompare(right.id));
 const requestSave=()=>page.waitForRequest(request=>new URL(request.url()).pathname==='/api/settings/save');
 const search=page.locator('#category-search');
 const categoryButton=name=>page.locator('#settings-categories').getByRole('button',{name,exact:true});
 const editor=page.locator('#badge-dialog');
 const nameField=page.locator('#badge-name');
 try{
  await page.locator('[name=unlock]').fill(PASSWORD);
  await page.locator('.definitive-access button.primary').click();
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  const initial=await oracle();
  const response=await api(page,observed.credentials,'/api/settings/save',{
   expected_revision:initial.revision,
   categories:[...categoryRows(initial.categories),{id:null,name:'Zeta proof'}],
   rules:[{pattern:'Keep independent rule',category_id:initial.categories[0].id}]
  });
  assert.equal(response.status,200);
  await page.evaluate(async()=>{await (await import('/state.js')).refresh();});
  await page.locator('[data-view=settings]').click();
  const before=await oracle(),original=before.categories.find(row=>row.name==='Zeta proof');
  const protectedState=(await api(page,observed.credentials,'/api/state?year=2026')).body.state;
  assert.equal(protectedState.profile.protected,true);
  await search.fill('ZeTa');
  const originalButton=categoryButton(original.name);
  await expect(originalButton).toHaveAttribute('data-badge-index','2');
  await expect(page.locator('#settings-categories .settings-badge:not([hidden])')).toHaveCount(1);

  await originalButton.click();
  await expect(nameField).toHaveValue(original.name);
  await nameField.fill('Discard this draft');
  await editor.press('Escape');
  await expect(originalButton).toBeFocused();
  assert.deepEqual(await oracle(),before);

  let expected=categoryRows(before.categories);
  for(const [oldName,newName,focus] of [
   ['Zeta proof','Zeta renamed',categoryButton('Zeta renamed')],
   ['Zeta renamed','Renamed proof',search]
  ]){
   await categoryButton(oldName).click();
   await expect(nameField).toHaveValue(oldName);
   const previous=await oracle();
   const sent=requestSave();
   await nameField.fill(newName);
   await page.locator('#save-badge').click();
   await expect(editor).not.toBeVisible();
   await expect(focus).toBeFocused();
   expected=expected.map(row=>row.id===original.id?{...row,name:newName}:row);
   const payload=(await sent).postDataJSON();
   assert.equal(payload.expected_revision,previous.revision);
   assert.deepEqual(categoryRows(payload.categories),expected);
   const saved=await oracle();
   assert.equal(saved.revision,previous.revision+1);
   assert.deepEqual(categoryRows(saved.categories),expected);
   await expect(search).toHaveValue('ZeTa');
  }

  await expect(page.locator('#category-search-status')).toHaveText('Nessuna categoria trovata');
  const previous=await oracle();
  await page.locator('[data-add-badge=categories]').click();
  await nameField.fill('Zeta new');
  const createdRequest=requestSave();
  await page.locator('#save-badge').click();
  await expect(categoryButton('Zeta new')).toBeFocused();
  const created=(await createdRequest).postDataJSON();
  assert.equal(created.expected_revision,previous.revision);
  assert.deepEqual(created.categories.filter(row=>row.id===null),[{id:null,name:'Zeta new'}]);
  assert.deepEqual(categoryRows(created.categories.filter(row=>row.id!==null)),expected);
  const afterCreate=await oracle();
  assert.equal(afterCreate.revision,previous.revision+1);
  assert.deepEqual(afterCreate.categories.filter(row=>row.name==='Zeta new').map(row=>row.name),['Zeta new']);
  assert.deepEqual(categoryRows(afterCreate.categories.filter(row=>row.name!=='Zeta new')),expected);
  await expect(search).toHaveValue('ZeTa');

  await search.fill('zeta new');
  const remove=page.locator('#settings-categories .settings-badge:not([hidden]) [data-remove-badge]');
  await expect(remove).toHaveAttribute('data-badge-index','3');
  const deletion=page.locator('dialog[open]');
  await remove.click();
  await expect(deletion).toContainText('Zeta new');
  await expect(deletion.locator('[name=consent]')).not.toBeChecked();
  await expect(deletion.locator('.primary')).toBeDisabled();
  await deletion.press('Escape');
  await expect(remove).toBeFocused();
  assert.deepEqual(await oracle(),afterCreate);

  await remove.click();
  await deletion.locator('[name=consent]').check();
  const deletedRequest=requestSave();
  await deletion.locator('.primary').click();
  await expect(deletion).toHaveCount(0);
  await expect(search).toBeFocused();
  const deleted=(await deletedRequest).postDataJSON();
  assert.equal(deleted.expected_revision,afterCreate.revision);
  assert.deepEqual(categoryRows(deleted.categories),expected);
  const afterDelete=await oracle();
  assert.equal(afterDelete.revision,afterCreate.revision+1);
  assert.deepEqual(categoryRows(afterDelete.categories),expected);
  for(const key of keys)assert.deepEqual(afterDelete[key],before[key],key);
  assert.equal(afterDelete.integrity,'ok');
  assert.deepEqual(afterDelete.foreign_keys,[]);

  // The pending editor and original revision survive a competing write and the refusal.
  await search.fill('renamed proof');
  await categoryButton('Renamed proof').click();
  await nameField.fill('Unsaved stale category text');
  const competing=await api(page,observed.credentials,'/api/settings/save',{
   expected_revision:afterDelete.revision,categories:[...expected,{id:null,name:'Another saved category'}]
  });
  assert.equal(competing.status,200);
  const afterCompeting=await oracle();
  observed.expectHttpFailure('/api/settings/preview',409);
  await page.locator('#save-badge').click();
  await expect(page.locator('#badge-error')).toBeVisible();
  await expect(nameField).toHaveValue('Unsaved stale category text');
  await expect(search).toHaveValue('renamed proof');
  assert.deepEqual(await oracle(),afterCompeting);
  await editor.locator('[data-reload-settings]').click();
  await expect(editor).not.toBeVisible();
  await expect(search).toHaveValue('renamed proof');
  await expect(categoryButton('Renamed proof')).toBeVisible();
  assert.deepEqual(await oracle(),afterCompeting);
  await assertClean(page,observed);
 }finally{await v.close();}
});
