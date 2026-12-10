"use strict";
// Presentation-only synthetic row fixtures below do not qualify financial writes.
// Product moves use the real runtime; lifecycle, accounting and file workflows retain independent SQL oracles.
const assert=require('node:assert/strict'),path=require('node:path');
const {test}=require('node:test');
const {expect}=require('playwright/test');
const {overflow}=require('./gui_preview/runtime.cjs');
const suite=require('./gui_preview/contract.cjs').createSuite('large-tables-accessibility');
const {view,shot,results,out}=suite;
const open=(scenario='plain',options={})=>suite.open(scenario==='plain'?'products':scenario,options);

async function consistent(page) {
  return page.evaluate(async()=>{
    const T=await import('/transactions.js'),U=await import('/ui.js'),{t}=await import('/i18n.js');
    const fresh=T.getFiltered(),view=T.currentTransactionView(true);
    // Independent integer oracle over the actual filtered rows, including refunds.
    let income=0n,expenses=0n,deduction=0n;
    for(const row of fresh){
      const amount=BigInt(row.amount_minor);
      if(row.kind==='income'||row.kind==='transfer'&&amount>0n)income+=amount;
      if(row.kind==='expense'||row.kind==='transfer'&&amount<0n)expenses-=amount;
      if(row.kind==='expense'&&amount<0n&&row.fiscal_deduction_enabled&&U.productSupports(row.account,'supports_deductions'))deduction+=BigInt(row.fiscal_deduction_minor);
    }
    const summary=t('transactions.list.totals',{count:fresh.length,income:U.formatMinor(income),expenses:U.formatMinor(expenses),deductions:U.formatMinor(deduction)});
    const current=Number(document.querySelector('#page-label').textContent.match(/\d+/)[0])-1;
    const visible=[...document.querySelectorAll('#transactions-body [data-edit]')].map(button=>button.dataset.edit);
    return {count:fresh.length,page:current,ok:JSON.stringify(view.filtered.map(row=>row.id))===JSON.stringify(fresh.map(row=>row.id))&&
      document.querySelector('#filtered-summary').textContent===summary&&
      JSON.stringify(visible)===JSON.stringify(fresh.slice(current*50,(current+1)*50).map(row=>row.id)),
      ids:fresh.map(row=>row.id)};
  });
}

test('Exact totals, selection, export and cache invalidation through 50000 presentation rows',async()=>{
  for(const n of [0,1,50,51,10000,50000]){
    const page=await open();await view(page,'transactions');await inject(page,n);
    assert.equal((await consistent(page)).ok,true,'Initial '+n);
    if(n>50){
      assert.equal(await page.evaluate(async()=>{
        const T=await import('/transactions.js'),before=T.currentTransactionView(true);
        document.querySelector('#next-page').click();return T.currentTransactionView(true)===before;
      }),true,'Page changes reuse the cache');
      assert.equal((await consistent(page)).ok,true);
      await page.locator('#previous-page').click();await page.locator('#toggle-bulk').click();
      await page.locator('#bulk-select-page').check();
      const first=await page.locator('#transactions-body [data-bulk-id]:checked').evaluateAll(nodes=>nodes.map(node=>node.dataset.bulkId));
      await page.locator('#next-page').click();await page.locator('#bulk-select-page').check();
      const second=await page.locator('#transactions-body [data-bulk-id]:checked').evaluateAll(nodes=>nodes.map(node=>node.dataset.bulkId));
      assert.deepEqual([...first,...second],(await consistent(page)).ids.slice(0,100));
      await expect(page.locator('#bulk-selection-count')).toContainText(String(Math.min(n,100)));
      await page.selectOption('#filter-kind','expense');
      await expect(page.locator('#transactions-body [data-bulk-id]:checked')).toHaveCount(0);
      assert.equal((await consistent(page)).ok,true);
      await page.locator('#toggle-bulk').click();
    }
    await page.evaluate(async()=>{
      const {state}=await import('/state.js'),T=await import('/transactions.js');
      const before=T.currentTransactionView(true);
      state.rows=state.rows.map((row,i)=>i%3?row:{...row,category:'',kind:row.kind==='transfer'?row.kind:'expense',amount_minor:-Math.abs(row.amount_minor)-1});
      T.renderTransactions({reuse:true});
      if(T.currentTransactionView(true)===before)throw Error('A replaced row array must invalidate the cache');
    });
    assert.equal((await consistent(page)).ok,true,'Changed data '+n);
    await page.locator('#filter-deduction').check();
    const beforeTypes=await consistent(page);
    await page.evaluate(async()=>{
      const {state}=await import('/state.js'),{productTypes}=await import('/ui.js'),T=await import('/transactions.js');
      state.product_types=Object.fromEntries(Object.entries(productTypes()).map(([key,value])=>[key,{...value,supports_deductions:false}]));
      T.renderTransactions({reuse:true});
    });
    assert.equal((await consistent(page)).ok,true);
    if(n>=50)assert.ok(beforeTypes.count>0);
    assert.equal((await consistent(page)).count,0);
    await page.locator('#filter-deduction').uncheck();await page.locator('#filter-search').fill('nota');
    await page.locator('#export').click();
    await expect(page.locator('dialog[open]')).toContainText(String((await consistent(page)).count));
    await page.keyboard.press('Escape');await page.close();
  }
});

test('A same-task search and first action cannot use a stale row or selection',async()=>{
  const page=await open();await view(page,'transactions');await inject(page,10000);
  await page.locator('#toggle-bulk').click();await page.locator('#bulk-select-page').check();
  await page.evaluate(()=>{
    const search=document.querySelector('#filter-search');search.value='alfa';search.dispatchEvent(new Event('input',{bubbles:true}));
    document.querySelector('#next-page').click();
  });
  await expect.poll(async()=>(await consistent(page)).ok).toBe(true);
  await expect(page.locator('#transactions-body [data-bulk-id]:checked')).toHaveCount(0);
  await page.evaluate(()=>{
    const search=document.querySelector('#filter-search');search.value='does-not-exist';search.dispatchEvent(new Event('input',{bubbles:true}));
    document.querySelector('#export').click();
  });
  await expect.poll(async()=>(await consistent(page)).count).toBe(0);
  assert.equal(page.observed.calls.some(call=>call.path==='/api/transactions/save'),false);
  await page.close();
});

test('REG-LEG: native mouse/group/keyboard moves persist; rejected moves preserve data and focus',async()=>{
  const page=await open('plain',{height:1600});await view(page,'settings');
  const oracle=()=>page.runtime.control('ORACLE','oracle');
  const before=await oracle(),card=before.products.find(product=>product.type==='prepaid_card');
  const handle=()=>page.locator('[data-product-handle=product][data-move-id="'+card.id+'"]');
  for(const item of await page.locator('[data-product-handle]').all()){
    await expect(item).toHaveAttribute('role','button');await expect(item).toHaveAttribute('tabindex','0');
    assert.ok(await item.getAttribute('aria-label'));await expect(item).toHaveAttribute('aria-expanded','false');
  }
  await handle().dragTo(page.locator('.product-section[data-drop-group=""] .product-section-heading'));
  await expect.poll(async()=>(await oracle()).products.find(product=>product.id===card.id).group_id).toBe(null);
  assert.equal(await page.locator('.product-drop-before,.product-drop-after,.product-drop-group').count(),0);
  await handle().press('Alt+ArrowLeft');
  await expect.poll(async()=>(await oracle()).products.find(product=>product.id===card.id).group_id).toBe(before.groups[0].id);
  await expect(handle()).toBeFocused();
  const group=page.locator('[data-product-handle=group][data-move-id="'+before.groups[0].id+'"]');
  await group.dragTo(page.locator('.product-section[data-drop-group=""] .product-section-heading'),{targetPosition:{x:10,y:30}});
  await expect.poll(async()=>(await oracle()).meta[0].ungrouped_position).toBe(0);
  const saved=await oracle();
  for(const key of ['transactions','planned','matches','batches'])assert.deepEqual(saved[key],before[key],key+' unchanged by ordering');
  await view(page,'dashboard');await view(page,'settings');
  const native=await page.evaluate(async()=>(await import('/state.js')).native.settings.product_layout);
  assert.equal(native.ungrouped_position,0);
  const refused=await oracle();let writes=0;
  page.observed.expectHttpFailure('/api/settings/save',409);
  await page.route('**/api/settings/save',route=>{writes++;return route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:{code:'data.conflict'}})});});
  await handle().press('Alt+ArrowUp');
  await expect.poll(()=>writes).toBe(1);
  await expect(page.locator('#view-settings')).not.toHaveAttribute('aria-busy','true');
  assert.deepEqual(await oracle(),refused,'A refused move never changes the saved layout or revision');
  await expect(handle()).toBeFocused();
  assert.equal(writes,1,'No automatic retry');
  await page.unroute('**/api/settings/save');
  await page.close();
});

test('REG-LEG touch: Chromium touch input moves a product without leaving a move menu',async()=>{
  const page=await open('plain',{height:1600,hasTouch:true});await view(page,'settings');
  await page.locator('#settings-products-panel').scrollIntoViewIfNeeded();
  const before=await page.runtime.control('ORACLE','oracle'),product=before.products.find(row=>row.type==='checking');
  const from=await page.locator('[data-product-handle=product][data-move-id="'+product.id+'"]').boundingBox();
  const to=await page.locator('.product-section[data-drop-group=""] .product-section-heading').boundingBox();
  const cdp=await page.context().newCDPSession(page);
  try{
    await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:from.x+from.width/2,y:from.y+from.height/2,id:1}]});
    await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:to.x+to.width/2,y:to.y+to.height/2,id:1}]});
    await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
  }finally{await cdp.detach();}
  await expect.poll(async()=>(await page.runtime.control('ORACLE','oracle')).products.find(row=>row.id===product.id).group_id).toBe(null);
  await expect(page.locator('.product-move-menu')).toHaveCount(0);
  await expect(page.locator('.product-drop-before,.product-drop-after,.product-drop-group')).toHaveCount(0);
  const after=await page.runtime.control('ORACLE','oracle');
  for(const key of ['transactions','planned','matches','batches'])assert.deepEqual(after[key],before[key]);
  await page.close();
});
const inject = (page, n) => page.evaluate(async(n) => {
  const {state}=await import('/state.js'),{clearTransactions,renderTransactions}=await import('/transactions.js');
  let seed = 12345; const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
  const base = state.rows[0], accounts = state.config.products.map((p) => p.name), cats = ["Spesa esempio", "Stipendio esempio", ""];
  const words = ["alfa", "Àlfa", "spesa", "bonifico", "affitto", "nota", "café", "ricarica"];
  const rows = Array.from({ length: n }, (_, i) => { const kind = ["income", "expense", "expense", "transfer"][Math.floor(rnd() * 4)];
    const amount = Math.round(rnd() * 200000) * (kind === "income" ? 1 : kind === "expense" ? (rnd() < 0.1 ? 1 : -1) : (rnd() < 0.5 ? 1 : -1));
    const d = new Date(Date.UTC(2026, Math.floor(rnd() * 12), 1 + Math.floor(rnd() * 28)));
    return { ...base, id: "syn-" + i, date: d.toISOString().slice(0, 10), description: words[i % words.length] + " " + i,
      note: i % 5 === 0 ? "nota " + words[(i + 3) % words.length] : "", raw_description: "RAW " + words[(i + 1) % words.length],
      account: accounts[i % accounts.length], category: kind === "transfer" ? "" : cats[Math.floor(rnd() * cats.length)], kind,
      amount_minor: amount, fiscal_deduction_enabled: kind === "expense" && amount < 0 && i % 7 === 0, fiscal_deduction_minor: i % 7 === 0 ? Math.round(-amount / 5) : 0 }; });
  rows.sort((a, b) => b.date.localeCompare(a.date) || a.id.localeCompare(b.id));
  state.rows=rows;clearTransactions();renderTransactions();
}, n);
test("Product index returns exactly what find() returned, and follows product changes", async () => {
  const page = await open();
  const r = await page.evaluate(async() => {
    const {state}=await import('/state.js'),{productFor,productsForConfig}=await import('/ui.js');
    const oracle = (a) => productsForConfig().find((p) => p.name === a || p.id === a);
    const probe = () => { const keys = [...productsForConfig().flatMap((p) => [p.name, p.id]), "Unknown", "", undefined, null];
      return keys.every((k) => productFor(k) === oracle(k)); };
    const steps = { initial: probe() };
    const products = state.config.products;
    // rename, type change, creation, removal and reordering: every refresh replaces the products array
    const variants = {
      renamed: products.map((p, i) => i === 0 ? { ...p, name: "Rinominato" } : p),
      type_changed: products.map((p, i) => i === 1 ? { ...p, type: "cash" } : p),
      created: [...products, { ...products[0], id: "new-product-id", name: "Nuovo prodotto sintetico" }],
      removed: products.slice(1),
      moved: [...products].reverse(),
      duplicate_name_first_wins: [{ ...products[0], id: "dup-1" }, { ...products[0], id: "dup-2" }, ...products.slice(1)],
    };
    for (const [k, list] of Object.entries(variants)) { state.config={...state.config,products:list}; steps[k] = probe(); }
    state.config={...state.config,products};
    return steps;
  });
  await page.close();
  results.P16_A = r;
  for (const [k, ok] of Object.entries(r)) assert.equal(ok, true, k);
});

// WCAG 1.4.13 "persistent": the tooltip stays while hover or focus stays. Elapsed time is the behaviour under test, so
// this bounded window is intentional, not a wait for an event: no event marks "still shown later". The tooltip is
// pure CSS (:hover, :focus-visible) with no timer of its own, so a fake clock would not exercise anything more.
const TOOLTIP_PERSISTENCE_MS = 2000;
test("W-1413: chart tooltip is hoverable, dismissible with Escape and persistent (mouse and keyboard)", async () => {
  const page = await open();
  const bar = page.locator(".chart-bar-hit").last(), tip = bar.locator(".chart-tooltip");
  await bar.scrollIntoViewIfNeeded();
  const shown = () => tip.evaluate((t) => getComputedStyle(t).display !== "none");
  const r = {};
  const b = await bar.boundingBox();
  await page.mouse.move(b.x + b.width / 2, b.y + b.height - 5); r.hover_shows = await shown();
  const t = await tip.boundingBox();
  r.obscures_other_content = await tip.evaluate((el) => { const rect = el.getBoundingClientRect(); el.style.visibility = "hidden"; const under = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2); el.style.visibility = ""; return Boolean(under && !el.parentElement.contains(under)); });
  await page.mouse.move(t.x + t.width / 2, t.y + t.height / 2, { steps: 12 }); r.hoverable = await shown();
  await shot(page, "w1413-tooltip-hovered", { clip: { x: Math.max(0, b.x - 200), y: Math.max(0, t.y - 20), width: 420, height: b.y + b.height - t.y + 40 } });
  await page.mouse.move(b.x + b.width / 2, b.y + b.height - 5, { steps: 6 }); await page.keyboard.press("Escape");
  r.escape_hides_mouse = !(await shown()); r.pointer_not_moved = await bar.evaluate((e) => e.matches(":hover"));
  await page.mouse.move(5, 5); await page.mouse.move(b.x + b.width / 2, b.y + b.height - 5, { steps: 4 }); r.rehover_shows = await shown();
  await page.waitForTimeout(TOOLTIP_PERSISTENCE_MS); r.persistent_mouse = await shown(); await page.mouse.move(5, 5);
  await bar.focus(); await page.keyboard.press("Shift+Tab"); await page.keyboard.press("Tab");
  r.focus_shows = await shown(); await page.keyboard.press("Escape"); r.escape_hides_keyboard = !(await shown());
  r.focus_kept = await bar.evaluate((e) => e === document.activeElement);
  await page.keyboard.press("Tab"); await page.keyboard.press("Shift+Tab"); r.refocus_shows = await shown();
  await page.waitForTimeout(TOOLTIP_PERSISTENCE_MS); r.persistent_keyboard = await shown();
  r.errors = page.errors;
  await page.close();
  results.W_1413 = r;
  assert.deepEqual(r, { hover_shows: true, obscures_other_content: true, hoverable: true, escape_hides_mouse: true, pointer_not_moved: true, rehover_shows: true,
    persistent_mouse: true, focus_shows: true, escape_hides_keyboard: true, focus_kept: true, refocus_shows: true, persistent_keyboard: true, errors: [] });
});


test("W-320: group titles never split a word that fits a row; 390/768/1440 unchanged; IT/EN; no overflow", async () => {
  const res = {};
  for (const lang of ["it-IT", "en-GB"]) for (const names of [null, ["Investimenti a lungo termine e risparmi"], ["Supercalifragilistichespiralidosoxxxxxxxxxxxxxxxx"]]) for (const width of [320, 360, 390, 768, 1440]) {
    const page = await open("plain", { width, lang }); await view(page, "settings");
    if(names){
      await page.locator('[data-edit-product-group]').first().click();
      await page.locator('#group-name').fill(names[0]);
      await page.locator('#group-form [type=submit]').click();
      await expect(page.locator('#group-dialog')).not.toBeVisible();
    }
    const r = await page.evaluate(() => [...document.querySelectorAll(".product-section-label")].map((lab) => {
      const node = [...lab.childNodes].find((n) => n.nodeType === 3), text = node.textContent, row = lab.parentElement.clientWidth - 48; let idx = 0; const broken = [];
      for (const wd of text.split(/(\s+)/)) { if (wd.trim()) { const rg = document.createRange(); rg.setStart(node, idx); rg.setEnd(node, idx + wd.length);
        const c = document.createElement("canvas").getContext("2d");
        c.font = getComputedStyle(lab).font;
        const w = c.measureText(wd).width;
        if (rg.getClientRects().length > 1) broken.push({ word: wd.slice(0, 12), longer_than_row: w >= row }); }
        idx += wd.length; }
      return { broken, overflow: lab.parentElement.scrollWidth - lab.parentElement.clientWidth, labelW: Math.round(lab.getBoundingClientRect().width) }; }));
    r.doc = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    if (!names && (width === 320 || width === 390)) await page.locator(".product-section-heading").first().screenshot({ path: out(path.join("large-table-shots", `w320-${lang}-${width}.png`)) });
    res[`${lang}-${names ? names[0].slice(0, 8) : "default"}-${width}`] = r;
    await page.close();
  }
  results.W_320 = res;
  for (const [k, r] of Object.entries(res)) {
    assert.equal(r.doc, 0, k);
    for (const label of r) { assert.equal(label.overflow, 0, k); for (const b of label.broken) assert.equal(b.longer_than_row, true, k + JSON.stringify(b)); }
  }
  // 390/768/1440 keep the control label widths (the rule applies only below 375 px)
  for (const lang of ["it-IT", "en-GB"]) for (const width of [390, 768, 1440]) assert.ok(res[`${lang}-default-${width}`][0].labelW < (width === 390 ? 200 : 2000), `${lang} ${width}`);
  assert.equal(res["it-IT-default-390"][0].labelW, 138);
});


for(const language of ['it-IT','en-GB'])test('Group sorting: global groups only, virtual group, native persistence and local products '+language,async()=>{
  const page=await suite.open('plain',{language,height:1200});
  const oracle=()=>page.runtime.control('ORACLE','oracle');
  const layout=()=>page.evaluate(async()=>structuredClone((await import('/state.js')).native.settings.product_layout));
  const refresh=()=>page.evaluate(async()=>(await import('/state.js')).refresh());
  const global=page.locator('#sort-accounts');
  // The global and per-group commands have distinct names: the global command reads 'Ordina A-Z' / 'Sort A-Z'; each group has its own named command.
  const labels=language==='it-IT'?{sort:'Ordina A-Z',named:'Ordina i prodotti di Intesa San Paolo dalla A alla Z',virtual:'Senza gruppo',done:'Gruppi ordinati dalla A alla Z.'}:{sort:'Sort A-Z',named:'Sort products in Intesa San Paolo from A to Z',virtual:'Ungrouped',done:'Groups sorted from A to Z.'};
  try{
    await page.evaluate(async()=>{
      const {native,refresh}=await import('/state.js'),{rpc}=await import('/api.js'),layout=structuredClone(native.settings.product_layout);
      const products=[...layout.groups.flatMap(g=>g.products),...layout.ungrouped_products];
      ['Zebra demo','Beta demo','Delta demo','Alpha demo'].forEach((name,index)=>products[index].name=name);
      const first=layout.groups[0],last=layout.groups[1];first.name='Intesa San Paolo';first.products=products;last.name='Zeta servizi con un nome gruppo molto lungo';last.products=[];
      layout.groups=[last,first];layout.ungrouped_products=[];layout.ungrouped_position=0;
      await rpc('/api/settings/save',{expected_revision:native.revision,product_layout:layout});await refresh();
    });
    await view(page,'settings');await expect(global).toHaveAccessibleName(labels.sort);
    const before=await oracle(),original=await layout(),mode=await page.locator('#accounts-order').inputValue();
    const order=()=>page.locator('.product-section').evaluateAll(nodes=>nodes.map(node=>node.dataset.dropGroup));
    const ids=[original.groups[1].id,'',original.groups[0].id];
    const request=page.waitForRequest(r=>r.method()==='POST'&&new URL(r.url()).pathname==='/api/settings/save');
    await global.click();await request;await expect.poll(order).toEqual(ids);await expect(global).toBeFocused();
    await expect(page.locator('#badge-order-status')).toHaveText(labels.done);
    const after=await oracle(),sorted=await layout();assert.equal(after.revision,before.revision+1);
    assert.deepEqual(after.products,before.products,'Sorting group headings preserves every native product field and position');
    for(const key of ['transactions','planned','matches','batches','categories','rules','models','integrity','foreign_keys'])assert.deepEqual(after[key],before[key],key+' unchanged');
    assert.deepEqual(sorted.groups.find(g=>g.id===original.groups[1].id).products,original.groups[1].products);
    assert.equal(await page.locator('#accounts-order').inputValue(),mode);
    await page.reload();
    await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
    await expect(page.locator('#definitive-profile-trigger')).toBeVisible();
    await view(page,'settings');
    await expect(page.locator('#definitive-profile')).toBeVisible();
    await expect.poll(order).toEqual(ids);
    await page.locator('#definitive-profile').getByRole('button',{name:language==='it-IT'?'Cambia profilo':'Switch profile',exact:true}).click();
    await expect(page.locator('.definitive-access')).toBeVisible();
    await page.locator('.definitive-access button.primary').click();
    await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
    await expect(page.locator('#definitive-profile-trigger')).toBeVisible();
    await view(page,'settings');
    await expect(page.locator('#definitive-profile')).toBeVisible();
    await expect.poll(order).toEqual(ids);
    const calls=page.observed.calls.filter(r=>r.method==='POST'&&r.path==='/api/settings/save').length;
    await global.click();
    await expect(global).toBeFocused();
    assert.deepEqual(await oracle(),after,'Already sorted groups produce no write');
    assert.equal(page.observed.calls.filter(r=>r.method==='POST'&&r.path==='/api/settings/save').length,calls);
    // The group's own command, by role and accessible name inside its section: never the global one, never another button.
    const inside=page.locator('.product-section[data-drop-group="'+ids[0]+'"]').getByRole('button',{name:labels.named,exact:true});await inside.click();
    await expect.poll(async()=>(await layout()).groups.find(g=>g.id===ids[0]).products.map(p=>p.name)).toEqual(['Alpha demo','Beta demo','Delta demo','Zebra demo']);
    await expect.poll(order).toEqual(ids);
    const local=await layout();assert.deepEqual(local.groups.find(g=>g.id===ids[2]),sorted.groups.find(g=>g.id===ids[2]));
    // Repeat with the virtual group populated. The existing native layout carries its position.
    await page.evaluate(async()=>{
      const {native,refresh}=await import('/state.js'),{rpc}=await import('/api.js'),layout=structuredClone(native.settings.product_layout);
      layout.ungrouped_products.push(layout.groups[0].products.pop());layout.groups.reverse();layout.ungrouped_position=0;
      await rpc('/api/settings/save',{expected_revision:native.revision,product_layout:layout});await refresh();
    });
    await view(page,'settings');
    const populated=await oracle(),popLayout=await layout();
    await global.click();
    await expect.poll(order).toEqual(ids);
    await expect(global).toBeFocused();
    assert.deepEqual((await layout()).ungrouped_products,popLayout.ungrouped_products);
    assert.deepEqual((await oracle()).products,populated.products);
    // A native refusal must not claim success or optimistically reorder the headings.
    await page.evaluate(async()=>{const {native,refresh}=await import('/state.js'),{rpc}=await import('/api.js'),layout=structuredClone(native.settings.product_layout);layout.groups.reverse();layout.ungrouped_position=0;await rpc('/api/settings/save',{expected_revision:native.revision,product_layout:layout});await refresh();});
    await view(page,'settings');
    const refused=await oracle(),priorOrder=await order();
    let writes=0;
    await page.locator('#badge-order-status').evaluate(node=>node.textContent='');
    page.observed.expectHttpFailure('/api/settings/save',409);
    await page.route('**/api/settings/save',route=>{writes++;return route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:{code:'data.conflict'}})});});
    await global.click();
    await expect(page.locator('#settings-products-error')).toBeVisible();
    assert.equal(writes,1);
    assert.deepEqual(await oracle(),refused);
    assert.deepEqual(await order(),priorOrder);
    await expect(global).toBeFocused();
    await expect(page.locator('#badge-order-status')).toHaveText('');
    await page.unroute('**/api/settings/save');
    results['group-sort-'+language]={before:original,after:sorted,productsUnchanged:true,financialRowsUnchanged:true,virtualPopulatedPreserved:true,refusalPreserved:true};
  }finally{await page.close();}
});

test('WCAG-01: goal amounts keep every digit and currency with text spacing', async () => {
  const configurations = [
    ['it-IT','light',320], ['it-IT','dark',320], ['en-GB','light',320],
    ['en-GB','dark',320], ['it-IT','light',1440], ['it-IT','dark',1440]
  ];
  for (const [language, theme, width] of configurations) {
    const page = await suite.open('plain', {lang:language, theme, width, height:1000});
    try {
      await page.waitForFunction(() => document.fonts.status === 'loaded');
      const figures = page.locator('#savings-panel .budget-figures');
      const original = await figures.locator('strong').allTextContents();
      const checkText = async () => {
        const clipped = await figures.evaluate(figures => {
          const bounds = figures.closest('.goal-slide-viewport').getBoundingClientRect();
          return [...figures.querySelectorAll('span,strong')].flatMap(element => {
            const range = document.createRange(); range.selectNodeContents(element);
            return [...range.getClientRects()].filter(rect => rect.left < bounds.left - 1 || rect.right > bounds.right + 1)
              .map(rect => ({text:element.textContent, left:rect.left, right:rect.right, bounds:{left:bounds.left,right:bounds.right}}));
          });
        });
        assert.deepEqual(clipped, [], language + '/' + theme + '/' + width);
        await overflow(page);
      };
      await checkText();
      const columns = await figures.evaluate(e => new Set([...e.children].filter(c => Math.abs(c.offsetTop-e.firstElementChild.offsetTop)<1).map(c=>c.offsetLeft)).size);
      assert.equal(columns, width === 320 ? 2 : 4, 'Approved ordinary arrangement');
      await page.evaluate(() => {
        const spacing = new CSSStyleSheet();
        spacing.replaceSync('*{line-height:1.5!important;letter-spacing:.12em!important;word-spacing:.16em!important}p{margin-bottom:2em!important}');
        document.adoptedStyleSheets = [...document.adoptedStyleSheets,spacing];
      });
      await checkText();
      assert.deepEqual(await figures.locator('strong').allTextContents(),original,'No abbreviated amount/currency');
      if (width === 320) await page.locator('#savings-panel').screenshot({path:out('goal-spacing-'+language+'-'+theme+'.png')});
      // Presentation boundary only: real formatter, synthetic in-range signed minor units.
      await figures.evaluate(async e => {
        const {money}=await import('/ui.js');
        [...e.querySelectorAll('strong')].forEach((value,i)=>value.textContent=money(i%2?-9999999999999:9999999999999));
      });
      await checkText();
      if (width===320 && language==='it-IT' && theme==='dark') await page.locator('#savings-panel').screenshot({path:out('goal-long-signed.png')});
      results['goal-'+language+'-'+theme+'-'+width]={columns,original,spacingAndLongAmountsFit:true};
    } finally { await page.close(); }
  }
});
