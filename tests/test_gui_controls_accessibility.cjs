"use strict";
// Control accessibility includes target size, reordering and password guidance.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {test}=require('node:test');
const {expect}=require('playwright/test');
const {overflow}=require('./gui_preview/runtime.cjs');
const suite=require('./gui_preview/contract.cjs').createSuite('controls-accessibility');
const {view,shot,results,out}=suite,context={newPage:()=>suite.blankPage()},allErrors=[];
const open=async(...args)=>{const page=await suite.open(args[0],{...args[1],dpr:2});allErrors.push(page.errors);return page;};
const IT=JSON.parse(fs.readFileSync('web/locales/it-IT.json','utf8')),EN=JSON.parse(fs.readFileSync('web/locales/en-GB.json','utf8'));
const TARGETS = "a[href],button,input:not([type=hidden]),select,textarea,[tabindex]:not([tabindex='-1']),label[for]";

// WCAG 2.5.8 spacing test: a 24 px circle centred on the undersized target must not intersect another target
// (or the circle of another undersized target).
const spacing = (selector) => `(()=>{const el=document.querySelector(${JSON.stringify(selector)});const r=el.getBoundingClientRect();
  const cx=r.left+r.width/2,cy=r.top+r.height/2;let min=1e9,who="";
  for(const o of document.querySelectorAll(${JSON.stringify(TARGETS)})){if(o===el||o.contains(el)||el.contains(o))continue;const q=o.getBoundingClientRect();if(!q.width||!q.height)continue;
    const small=q.width<24||q.height<24;const d=small?Math.hypot(q.left+q.width/2-cx,q.top+q.height/2-cy)-12:Math.hypot(Math.max(q.left-cx,0,cx-q.right),Math.max(q.top-cy,0,cy-q.bottom));
    if(d<min){min=d;who=o.tagName+"."+String(o.className).slice(0,30);}}
  return {width:Math.round(r.width),height:Math.round(r.height),inline_in_sentence:Boolean(el.closest("p,li")),clearance:Math.round(min),nearest:who,passes_spacing:r.width>=24&&r.height>=24||min>=12};})()`;

test("Target size: chart bars, import drop zone, GPLv3 link", async () => {
  const res = {};
  const page = await open("plain");
  const bar = page.locator(".chart-bar-hit").first();
  await bar.scrollIntoViewIfNeeded();
  const before = await page.evaluate(() => document.querySelector("main")?.innerHTML.length ?? document.body.innerHTML.length);
  // A window listener, registered before the click, runs after every listener of the bar and its ancestors:
  // when it fires, the click has been handled and the DOM below reflects it. The wait is bounded by waitForFunction.
  await page.evaluate(() => { window.__barClicked = false; addEventListener("click", () => { window.__barClicked = true; }, { once: true }); });
  await bar.click();
  await page.waitForFunction(() => window.__barClicked === true);
  res.chart_bar = { role: await bar.getAttribute("role"), tabindex: await bar.getAttribute("tabindex"),
    dom_unchanged_after_click: before === await page.evaluate(() => document.querySelector("main")?.innerHTML.length ?? document.body.innerHTML.length),
    view_after_click: await page.evaluate(() => document.querySelector("[data-view].active,[aria-current=page]")?.dataset.view || null),
    tooltip_on_hover: await bar.locator(".chart-tooltip").evaluate((t) => getComputedStyle(t).display) };
  await view(page, "import");
  const zone = await page.locator("#dropzone").boundingBox(), input = await page.locator("#import-file").boundingBox();
  const chooser = page.waitForEvent("filechooser", { timeout: 3000 }).then(() => true, () => false);
  await page.locator("#dropzone strong").click();
  res.import = { dropzone: [Math.round(zone.width), Math.round(zone.height)], input: [Math.round(input.width), Math.round(input.height)],
    input_inside_dropzone: input.x >= zone.x && input.y >= zone.y && input.x + input.width <= zone.x + zone.width && input.y + input.height <= zone.y + zone.height,
    dropzone_opens_chooser: await chooser };
  await page.close();
  res.gpl = {};
  for (const [width, height] of [[320, 640], [390, 844], [768, 1024], [1440, 900]]) {
    const p = await open("plain", { width, height });
    const link = p.locator(".sidebar-bottom a[href='https://github.com/stelligera/pecunia']");
    if (!(await link.isVisible())) { const menu = p.locator(".mobile-menu-toggle,[aria-controls=sidebar],#menu-toggle").first();
      if (await menu.count() && await menu.isVisible()) { await menu.click(); await link.waitFor(); } }   // the menu shows the link
    res.gpl[width] = (await link.isVisible()) ? await p.evaluate(spacing("a[href*='github.com/stelligera/pecunia']")) : { visible: false };
    await p.close();
  }
  results.target_size = res;
  assert.equal(res.chart_bar.dom_unchanged_after_click, true);
  assert.ok(res.import.dropzone[0] >= 24 && res.import.dropzone[1] >= 24 && res.import.input_inside_dropzone && res.import.dropzone_opens_chooser, JSON.stringify(res.import));
  for (const [w, g] of Object.entries(res.gpl)) assert.ok(g.passes_spacing, w + " " + JSON.stringify(g));
});

const productOrder = (page) => page.evaluate(() => [...document.querySelectorAll(".product-section")].map((s) =>
  [s.querySelector(".product-section-label")?.textContent.split(" · ")[0].trim(), ...[...s.querySelectorAll(".product-card h3")].map((h) => h.textContent.trim())]));
const menuState = (page) => page.evaluate(() => {
  for(const handle of document.querySelectorAll("[data-product-handle]")){
    const id=handle.getAttribute("aria-controls");
    if(handle.getAttribute("aria-expanded")==="true"){if(!id||!document.getElementById(id))throw Error("Expanded product handle must control its live menu");}
    else if(id)throw Error("Closed product handle must not retain aria-controls");
  }
  const m = document.querySelector(".product-move-menu"); if (!m) return null;
  return { label: m.getAttribute("aria-label"), buttons: [...m.querySelectorAll("button")].map((b) => [b.textContent, b.disabled]),
    focused: document.activeElement?.dataset.productMoveKey || (document.activeElement?.matches("[data-product-handle]") ? "handle" : null),
    unclipped: [...m.querySelectorAll("button")].every((b) => { const r = b.getBoundingClientRect(); const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return r.height >= 24 && top && (top === b || b.contains(top)); }),
    inside_viewport: (() => { const r = m.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; })() }; });
const settle=page=>expect(page.locator("#view-settings")).not.toHaveAttribute("aria-busy","true");
async function choose(page, label) {
  await page.locator(".product-move-menu button", { hasText: label }).click();
  await settle(page);
}
const handle = (page, type, name) => page.locator(`.product-move-handle[data-product-handle="${type}"][data-move-name="${name}"]`);

test("Dragging alternative: single-click move commands for products and groups", async () => {
  const res = {};
  for (const [width, height] of [[1440, 900], [390, 844], [320, 640], [768, 1024]]) {
    const page = await open("products", { width, height });
    await view(page, "settings");
    const r = { start: await productOrder(page) };
    const first = handle(page, "product", "Conto corrente");
    await first.scrollIntoViewIfNeeded();
    r.handle = { role: await first.getAttribute("role"), expanded: await first.getAttribute("aria-expanded") };
    await first.click();
    r.menu_first = await menuState(page);
    if (width === 1440 || width === 320) await shot(page, `product-menu-${width}`);
    await choose(page, IT["products.move.later"]);
    r.after_one = await productOrder(page); r.menu_after_one = await menuState(page);
    await choose(page, IT["products.move.later"]);
    r.after_two = await productOrder(page); r.menu_at_end = await menuState(page);
    await page.keyboard.press("Escape");
    r.escape_focus = await page.evaluate(() => document.activeElement?.dataset.moveName || null);
    r.menu_after_escape = await menuState(page);
    // groups: first group cannot move up; move it down
    const group = handle(page, "group", "Quotidiano");
    await group.click(); r.group_menu = await menuState(page);
    await choose(page, IT["products.move.down"]);
    r.after_group = await productOrder(page); r.group_menu_at_end = await menuState(page);
    // product to the next group (Contanti is now in the first group "Senza gruppo")
    await page.locator("body").click({ position: { x: 2, y: 2 } });
    await handle(page, "product", "Contanti").click();
    r.contanti_menu = await menuState(page);
    await choose(page, IT["products.move.next_group"]);
    r.after_next_group = await productOrder(page);
    await page.locator("body").click({ position: { x: 2, y: 2 } });
    r.menu_after_outside_click = await menuState(page);
    // persistence of the order across navigation
    await view(page, "dashboard"); await view(page, "settings");
    r.after_navigation = await productOrder(page);
    // keyboard: Enter opens the commands, Alt+Arrow still moves directly
    const wallet = handle(page, "product", "Portafoglio digitale");
    await wallet.focus(); await page.keyboard.press("Enter"); r.enter_menu = await menuState(page);
    await page.keyboard.press("Escape");
    const beforeAlt = await productOrder(page);
    await wallet.focus(); await page.keyboard.press("Alt+ArrowUp"); await settle(page);
    r.alt_arrow_changed = JSON.stringify(beforeAlt) !== JSON.stringify(await productOrder(page));
    r.overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    if (width === 1440) {
      // native dragging is preserved
      const beforeDrag = await productOrder(page);
      await handle(page, "product", "Carta prepagata").dragTo(page.locator(".product-card", { hasText: "Contanti" }).first(), { targetPosition: { x: 260, y: 40 } });
      await settle(page);
      r.drag_changed = JSON.stringify(beforeDrag) !== JSON.stringify(await productOrder(page));
      r.drag_after = await productOrder(page);
    }
    res[width] = r;
    await page.close();
  }
  results.dragging_alternative = res;
  for (const [w, r] of Object.entries(res)) {
    assert.deepEqual(r.start, [["Quotidiano", "Conto corrente", "Carta prepagata", "Portafoglio digitale"], ["Senza gruppo", "Contanti"]], w);
    assert.deepEqual(r.handle, { role: "button", expanded: "false" }, w);
    assert.deepEqual(r.menu_first.buttons, [[IT["products.move.earlier"], true], [IT["products.move.later"], false], [IT["products.move.previous_group"], true], [IT["products.move.next_group"], false]], w);
    assert.ok(r.menu_first.unclipped && r.menu_first.inside_viewport, w + JSON.stringify(r.menu_first));
    assert.deepEqual(r.after_one[0], ["Quotidiano", "Carta prepagata", "Conto corrente", "Portafoglio digitale"], w);
    assert.equal(r.menu_after_one.focused, "ArrowDown", w);
    assert.deepEqual(r.after_two[0], ["Quotidiano", "Carta prepagata", "Portafoglio digitale", "Conto corrente"], w);
    assert.equal(r.menu_at_end.buttons[1][1], true, w);
    assert.equal(r.escape_focus, "Conto corrente"); assert.equal(r.menu_after_escape, null);
    assert.deepEqual(r.group_menu.buttons, [[IT["products.move.up"], true], [IT["products.move.down"], false]], w);
    assert.deepEqual(r.after_group.map((g) => g[0]), ["Senza gruppo", "Quotidiano"], w);
    assert.deepEqual(r.group_menu_at_end.buttons, [[IT["products.move.up"], false], [IT["products.move.down"], true]], w);
    assert.deepEqual(r.contanti_menu.buttons.map((b) => b[1]), [true, true, true, false], w);
    assert.deepEqual(r.after_next_group, [["Senza gruppo"], ["Quotidiano", "Carta prepagata", "Portafoglio digitale", "Conto corrente", "Contanti"]], w);
    assert.equal(r.menu_after_outside_click, null, w);
    assert.deepEqual(r.after_navigation, r.after_next_group, w);
    assert.ok(r.enter_menu && r.enter_menu.focused === "ArrowUp", w + JSON.stringify(r.enter_menu));
    assert.equal(r.alt_arrow_changed, true, w);
    assert.ok(r.overflow <= 1, w);
  }
});


// The 38x38
// SVG logo is decorative: the brand link must have exactly one accessible name.
test("Brand logo is decorative and the link has one accessible name", async () => {
  const page = await open("plain");
  const r = await page.evaluate(() => { const link = document.querySelector("a.brand"), logos = [...link.querySelectorAll("img.brand-logo")];
    const shown = logos.filter((img) => img.getClientRects().length), box = shown[0]?.getBoundingClientRect();
    return { logo_alts: logos.map((img) => img.getAttribute("alt")), shown: shown.length, size: box && [Math.round(box.width), Math.round(box.height)],
      wordmark: link.querySelector("span")?.textContent, wordmark_font: getComputedStyle(link.querySelector("span")).fontFamily, dot: Boolean(link.querySelector(".brand-dot")) }; });
  const snapshot = await page.locator("a.brand").first().ariaSnapshot();
  await page.close();
  results.brand_name = { ...r, aria_snapshot: snapshot };
  assert.deepEqual(r.logo_alts, ["", ""]); assert.equal(r.shown, 1); assert.deepEqual(r.size, [38, 38]);
  assert.equal(r.wordmark, "Pecunia"); assert.match(r.wordmark_font, /Literata/); assert.equal(r.dot, false);
  assert.equal(snapshot.match(/Pecunia/g)?.length, 1, snapshot); assert.ok(!snapshot.includes("img"), snapshot);
});

const LUM = `const lum=c=>{const [r,g,b]=c.map(v=>{v/=255;return v<=0.03928?v/12.92:((v+0.055)/1.055)**2.4});return 0.2126*r+0.7152*g+0.0722*b;};
  const ratio=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);};`;
async function inkOf(page, clip) {
  const png = await page.screenshot({ clip }), decoder = await context.newPage();
  const r = await decoder.evaluate(async ([b64, lumSrc]) => { const lum = new Function(lumSrc + "return ratio;")();
    const bmp = await createImageBitmap(new Blob([Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))], { type: "image/png" }));
    const c = new OffscreenCanvas(bmp.width, bmp.height), x = c.getContext("2d"); x.drawImage(bmp, 0, 0);
    const d = x.getImageData(0, 0, bmp.width, bmp.height).data, count = new Map();
    for (let i = 0; i < d.length; i += 4) { const k = d[i] + "," + d[i + 1] + "," + d[i + 2]; count.set(k, (count.get(k) || 0) + 1); }
    const bg = [...count.entries()].sort((a, b) => b[1] - a[1])[0][0].split(",").map(Number);
    let best = 1, ink = bg; for (let i = 0; i < d.length; i += 4) { const v = [d[i], d[i + 1], d[i + 2]], q = lum(v, bg); if (q > best) { best = q; ink = v; } }
    return { bg: bg.join(","), ink: ink.join(","), ratio: +best.toFixed(2) }; }, [png.toString("base64"), LUM]);
  await decoder.close();
  return r;
}

test("Select chevron and date icon follow a manually chosen theme (no data:, no CSP errors)", async () => {
  const res = {};
  for (const [os, theme] of [["light", "light"], ["dark", "dark"], ["light", "dark"], ["dark", "light"], ["dark", "system"], ["light", "system"]]) {
    const page = await open("plain", { os, theme });
    await view(page, "transactions");
    const s = await page.locator("#filter-account").boundingBox(), d = await page.locator("#filter-from").boundingBox();
    const r = { data_theme: await page.evaluate(() => document.documentElement.dataset.theme),
      chevron: await inkOf(page, { x: s.x + s.width - 26, y: s.y + s.height / 2 - 8, width: 16, height: 16 }),
      calendar: await inkOf(page, { x: d.x + d.width - 32, y: d.y + d.height / 2 - 9, width: 20, height: 18 }),
      data_uri_rules: await page.evaluate(() => [...document.styleSheets].flatMap((sh) => { try { return [...sh.cssRules]; } catch { return []; } }).filter((r) => r.cssText.includes("data:image")).length) };
    r.definitive_select=await page.locator('#filter-account').evaluate(e=>({appearance:getComputedStyle(e).appearance,background:getComputedStyle(e).backgroundImage}));
    await shot(page, `theme-indicators-${os}-app-${theme}`, { clip: { x: 280, y: 300, width: 1120, height: 120 } });
    r.errors = page.errors;
    res[`os-${os}-app-${theme}`] = r;
    await page.close();
  }
  results.theme_indicators = res;
  for (const [k, r] of Object.entries(res)) {
    const expectDark = k.includes("app-dark") || k === "os-dark-app-system";
    assert.equal(r.data_theme, expectDark ? "dark" : "light", k);
    assert.ok(r.chevron.ratio >= 3 && r.calendar.ratio >= 3, k + JSON.stringify(r));
    assert.equal(r.chevron.ink, expectDark ? "177,189,180" : "100,114,98", k);
    assert.equal(r.data_uri_rules, 0, k);
    assert.equal(r.definitive_select.appearance,'none',k);assert.match(r.definitive_select.background,/\/assets\/arrow-down-s-line\.svg/,k);
    assert.deepEqual(r.errors, [], k);
  }
});

test("English automatic-backup strings on screen, light and dark, 390/768/1440", async () => {
  const res = {};
  const keys = ["backups.automatic.title", "backups.automatic.description", "backups.automatic.default_folder", "backups.automatic.other_device",
    "backups.automatic.frequency", "backups.automatic.copies", "backups.automatic.folder", "backups.automatic.frequencies.weekly", "backups.automatic.no_success", "backups.automatic.disabled"];
  for (const [os, width, height] of [["light", 1440, 900], ["dark", 1440, 900], ["dark", 390, 844], ["light", 768, 1024], ["light", 320, 640]]) {
    const page = await open("plain", { os, width, height, lang: "en-GB" });
    await view(page, "settings");
    const status = await page.locator("#definitive-profile").innerText();
    await page.getByRole("button", { name: "Automatic backups", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Automatic backups" });
    await dialog.getByRole("checkbox").check();
    const text = await dialog.innerText();
    const r = { lang: await page.evaluate(() => document.documentElement.lang), status_disabled_before_enable: status.includes(EN["backups.automatic.disabled"]),
      missing: keys.filter((k) => k !== "backups.automatic.disabled" && !text.replace(/\s+/g, " ").includes(EN[k].replace(/\{[^}]+\}/g, "").trim().split("\n")[0].slice(0, 40))),
      italian_left: /Backup automatici|cartella|dispositivo|settimanale/i.test(text),
      clipped: await dialog.evaluate((d) => [...d.querySelectorAll("p,label,span,button,option")].filter((e) => { const cs = getComputedStyle(e); const r = e.getBoundingClientRect();
        return r.width && e.textContent.trim() && (cs.overflow.includes("hidden") || cs.textOverflow === "ellipsis") && (e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1); }).map((e) => e.textContent.trim().slice(0, 30))),
      dialog_inside: await dialog.evaluate((d) => { const r = d.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth + 0.5; }),
      overflow: await dialog.evaluate((d) => { const s = d.querySelector(".dialog-scroll") || d; return s.scrollWidth - s.clientWidth; }),
      errors: page.errors };
    await shot(page, `en-auto-backup-${os}-${width}`);
    res[`${os}-${width}`] = r;
    await page.close();
  }
  results.backup_language = res;
  for (const [k, r] of Object.entries(res)) {
    assert.equal(r.lang, "en-GB", k); assert.equal(r.status_disabled_before_enable, true, k);
    assert.deepEqual(r.missing, [], k); assert.equal(r.italian_left, false, k);
    assert.deepEqual(r.clipped, [], k); assert.ok(r.dialog_inside && r.overflow <= 1, k); assert.deepEqual(r.errors, [], k);
  }
});

test("Password note does not repeat the rules; password rules remain unchanged", async () => {
  const res = {};
  for (const [lang, protectLabel] of [["it-IT", null], ["en-GB", null]]) {
    const page = await open("empty", { lang });
    const form = page.locator(".definitive-access form").first();
    await form.locator('input[name="name"]').fill("Lab"); await form.locator('input[name="protect"]').check();
    const texts = await form.locator("p").allInnerTexts();
    const dict = lang === "it-IT" ? IT : EN;
    await form.locator('input[name="password"]').focus(); await page.keyboard.insertText("abcd efgh");
    await form.locator('input[name="confirmation"]').focus(); await page.keyboard.insertText("abcd efgh");
    await form.locator("button.primary").click();
    await form.locator(".password-feedback").waitFor();   // the password feedback stays hidden until the submission is refused
    res[lang] = { rules_count: texts.filter((t) => t === dict["profiles.password.requirements"]).length,
      // Creation shows the single protection summary, which already includes the keep-safe advice.
      tip_present: texts.filter((t) => t === dict["profiles.protect.summary"]).length === 1 && !texts.includes(dict["profiles.password.keep_safe"]),
      repeats_rules: texts.some((t) => /lettere, numeri e simboli|letters, numbers and symbols/i.test(t)),
      invalid: await form.locator('input[name="password"]').getAttribute("aria-invalid"),
      alert: (await page.locator('.definitive-access [role="alert"]:not([hidden])').first().textContent()).trim(), errors: page.errors };
    await shot(page, `password-note-${lang}`);
    await page.close();
  }
  results.password_note = res;
  for (const [lang, r] of Object.entries(res)) {
    assert.equal(r.rules_count, 1, lang); assert.equal(r.tip_present, true, lang); assert.equal(r.repeats_rules, false, lang);
    assert.equal(r.invalid, "true", lang); assert.equal(r.alert, (lang === "it-IT" ? IT : EN)["profiles.password.no_spaces"], lang); assert.deepEqual(r.errors, [], lang);
  }
});

test("No JavaScript or CSP errors across control accessibility workflows", () => {
  results.errors = allErrors.flat();
  assert.deepEqual(allErrors.flat(), []);
});

test('WCAG-04: rule menu reorders drafts and saved rules once, with click and touch', async () => {
  for(const [language,theme,width,touch]of [['it-IT','light',1440,false],['en-GB','dark',320,true]]){
    const page=await suite.open('plain',{lang:language,theme,width,height:1000,hasTouch:touch});
    let releaseResponse=()=>{};
    const press=locator=>touch?locator.tap():locator.click();
    const order=()=>page.locator('.rule-row .rule-contains').evaluateAll(es=>es.map(e=>e.value));
    const writes=()=>page.observed.calls.filter(c=>c.path==='/api/settings/save').length;
    const oracle=()=>page.runtime.control('ORACLE','oracle');
    const relations=async()=>{
      const handles=await page.locator('[data-rule-handle]').evaluateAll(es=>es.map(e=>({expanded:e.getAttribute('aria-expanded'),target:e.getAttribute('aria-controls'),exists:!!document.getElementById(e.getAttribute('aria-controls'))})));
      assert(handles.every(h=>h.expanded==='true'?h.target==='rule-move-menu'&&h.exists:h.target===null),'Closed handles have no stale controls relation');
    };
    const openMenu=async row=>{await press(row.locator('[data-rule-handle]'));await expect(page.locator('.rule-move-menu')).toBeVisible();await relations();};
    const move=async(row,delta)=>{await openMenu(row);await press(page.locator('[data-rule-move="'+delta+'"]'));};
    try{
      await view(page,'settings');const original=await oracle();
      const rows=[];
      for(const name of ['Synthetic A','Synthetic B','Synthetic C']){
        await page.locator('#add-rule').click();const last=page.locator('.rule-row').last();
        await last.locator('.rule-contains').fill(name);await last.locator('.rule-category').selectOption({index:1});
        rows.push(page.locator('.rule-row[data-rule-key="'+await last.getAttribute('data-rule-key')+'"]'));
        if(rows.length===1){
          await openMenu(rows[0]);await expect(page.locator('.rule-move-menu button:disabled')).toHaveCount(2);
          await page.keyboard.press('Escape');await expect(rows[0].locator('[data-rule-handle]')).toBeFocused();await relations();
        }
      }
      await openMenu(rows[0]);await expect(page.locator('[data-rule-move="-1"]')).toBeDisabled();
      const labels=await page.locator('.rule-move-menu button').allTextContents();
      assert.deepEqual(labels,language==='it-IT'?['Sposta in alto','Sposta in basso']:['Move up','Move down']);
      await press(page.locator('[data-rule-move="1"]'));assert.deepEqual(await order(),['Synthetic B','Synthetic A','Synthetic C']);
      await press(page.locator('[data-rule-move="1"]'));assert.deepEqual(await order(),['Synthetic B','Synthetic C','Synthetic A']);
      await expect(page.locator('[data-rule-move="1"]')).toBeDisabled();
      await page.keyboard.press('Escape');await expect(rows[0].locator('[data-rule-handle]')).toBeFocused();
      await page.keyboard.press('Alt+ArrowUp');assert.deepEqual(await order(),['Synthetic B','Synthetic A','Synthetic C']);
      assert.equal(writes(),0,'Draft reordering never persists early');assert.deepEqual(await oracle(),original);
      if(!touch){
        await rows[1].locator('[data-rule-handle]').dragTo(rows[2].locator('[data-rule-handle]'));
        assert.deepEqual(await order(),['Synthetic A','Synthetic B','Synthetic C']);
        await rows[1].locator('[data-rule-handle]').evaluate(e=>e.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1})));
        await expect(page.locator('.rule-move-menu')).toHaveCount(0,'No compatibility-click menu after drag');
      }
      for(const row of rows){await row.locator('[data-save-rule]').click();await expect(row.locator('[data-save-rule]')).not.toBeVisible();}
      assert.equal(writes(),3,'One save per explicit rule');
      let saved=await oracle();
      const prior=await order(),moving=rows[0],at=prior.indexOf('Synthetic A'),delta=at===0?1:-1;
      const expected=[...prior];expected.splice(at,1);expected.splice(at+delta,0,'Synthetic A');
      const beforeWrites=writes();let heldResponse=null;
      const gate=new Promise(resolve=>{releaseResponse=resolve;});
      await page.route('**/api/settings/save',async route=>{
        heldResponse=await route.fetch();await gate;await route.fulfill({response:heldResponse});
      });
      await move(moving,delta);
      await expect.poll(()=>heldResponse!==null).toBe(true);
      await moving.locator('[data-rule-handle]').evaluate(e=>e.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1})));
      assert.equal(writes(),beforeWrites+1,'No duplicate while the save response is in flight');
      await expect(page.locator('.rule-move-menu')).toHaveCount(0);await relations();
      releaseResponse();await expect(page.locator('.rule-move-menu')).toBeVisible();
      await page.unroute('**/api/settings/save');
      await expect.poll(async()=> (await oracle()).rules.sort((a,b)=>a.position-b.position).map(r=>r.pattern)).toEqual(expected);
      assert.equal(writes(),beforeWrites+1,'One request for one menu action');
      await page.keyboard.press('Escape');await expect(moving.locator('[data-rule-handle]')).toBeFocused();
      await moving.locator('[data-rule-handle]').press('Enter');await expect(page.locator('.rule-move-menu')).toBeVisible();
      await page.keyboard.press('Escape');await moving.locator('[data-rule-handle]').press('Space');await expect(page.locator('.rule-move-menu')).toBeVisible();
      const dimensions=await page.locator('.rule-move-menu button').evaluateAll(es=>es.map(e=>({width:e.getBoundingClientRect().width,height:e.getBoundingClientRect().height})));
      assert(dimensions.every(r=>r.width>=24&&r.height>=24));await overflow(page);await page.keyboard.press('Escape');
      const priorFailure=await oracle(),priorOrder=await order(),attempts=writes();
      page.observed.expectedHttpFailures.add('/api/settings/save:409');
      await page.route('**/api/settings/save',route=>route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:{code:'data.conflict'}})}));
      await move(moving,delta===1?-1:1);
      await expect(moving.locator('.rule-error')).toBeVisible();await expect(moving.locator('[data-rule-handle]')).toBeFocused();
      assert.equal(writes(),attempts+1);assert.deepEqual(await oracle(),priorFailure);assert.deepEqual(await order(),priorOrder);await relations();
      await page.unroute('**/api/settings/save');await page.reload();await view(page,'settings');
      assert.deepEqual(await order(),expected,'Saved priority persists across reload');
      saved=await oracle();for(const key of ['transactions','products','groups','categories','models','planned','matches','batches'])assert.deepEqual(saved[key],original[key],key+' unchanged');
      results['rule-menu-'+language]={clickOrTap:touch?'touch emulated':'mouse',savedOrder:expected,draftsNotPersisted:true,oneWritePerAction:true,failurePreservesOrder:true};
    }finally{releaseResponse();await page.close();}
  }
});

test('Product menu relations survive close paths, held refusal and profile loss',async()=>{
 const page=await open('products');
 try{
  await view(page,'settings');
  const before=await page.runtime.control('ORACLE','oracle');
  for(const type of ['product','group']){
   const target=page.locator('[data-product-handle="'+type+'"]').first();
   for(const close of ['Escape','Tab','outside','other','redraw','drag']){
    await target.click();assert.ok(await menuState(page));
    if(close==='Escape')await page.keyboard.press(close);
    if(close==='Tab'){await page.locator('.product-move-menu button:enabled').last().focus();await page.keyboard.press('Tab');assert.ok(await menuState(page),'Tab preserves the live menu relation');await target.focus();await page.keyboard.press('Escape');}
    if(close==='outside')await page.locator('#accounts-heading').click();
    if(close==='other'){await page.locator('[data-product-handle="'+type+'"]').last().click();assert.ok(await menuState(page));await page.keyboard.press('Escape');}
    if(close==='redraw')await page.evaluate(async()=>(await import('/settings.js')).renderSettings());
    if(close==='drag'){await target.dispatchEvent('dragstart',{dataTransfer:await page.evaluateHandle(()=>new DataTransfer())});await target.dispatchEvent('dragend');if(await menuState(page)){await target.focus();await page.keyboard.press('Escape');}}
    assert.equal(await menuState(page),null,close);
    if(close==='Escape')await expect(target).toBeFocused();
   }
  }
  let release,admitted;const held=new Promise(resolve=>release=resolve),request=new Promise(resolve=>admitted=resolve);
  page.observed.expectHttpFailure('/api/settings/save',409);
  await page.route('**/api/settings/save',async route=>{admitted();await held;await route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:{code:'data.conflict'}})});});
  await handle(page,'product','Conto corrente').click();
  const click=page.locator('.product-move-menu button',{hasText:IT['products.move.later']}).click();await request;
  await menuState(page);release();await click;await settle(page);await menuState(page);
  assert.deepEqual(await page.runtime.control('ORACLE','oracle'),before,'Refused move never writes');
  await page.unroute('**/api/settings/save');await page.keyboard.press('Escape');
  await page.getByRole('button',{name:IT['profiles.switch'],exact:true}).click();
  await expect(page.locator('.definitive-access')).toBeVisible();assert.equal(await menuState(page),null);
  assert.equal(await page.locator('[aria-controls="product-move-menu"]').count(),0);
 }finally{await page.close();}
});


test('Manual refinements: native forced-color arrows, monochrome brand and primary boundaries',async()=>{
 const states=[];
 for(const scheme of ['light','dark']){
  const page=await open('plain',{theme:scheme});
  try{
   const inspect=()=>page.evaluate(()=>{
    const rgb=s=>s.match(/[\d.]+/g).slice(0,3).map(Number),lum=c=>c.map(x=>{x/=255;return x<=.04045?x/12.92:((x+.055)/1.055)**2.4}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0),ratio=(a,b)=>{a=lum(rgb(a));b=lum(rgb(b));return(Math.max(a,b)+.05)/(Math.min(a,b)+.05);};
    const sample=document.createElement('span');sample.style.color='Canvas';document.body.append(sample);const canvas=getComputedStyle(sample).color;sample.remove();
    const select=document.querySelector('#dashboard-year'),annual=document.querySelector('#annual-account'),brand=document.querySelector('.brand'),logo=getComputedStyle(brand,'::before');
    const s=getComputedStyle(select),a=getComputedStyle(annual),b=getComputedStyle(document.querySelector('#new-movement'));
    return {select:{appearance:s.appearance,image:s.backgroundImage},annual:{appearance:a.appearance},nativeColorRatio:ratio(s.color,s.backgroundColor),logo:{mask:logo.maskImage,width:logo.width,height:logo.height,color:logo.backgroundColor,ratio:ratio(logo.backgroundColor,canvas)},primary:{outline:b.outlineStyle,width:b.outlineWidth,color:b.outlineColor,ratio:ratio(b.outlineColor,canvas)},name:brand.textContent.trim()};
   });
   await view(page,'transactions');
   const normal=await page.locator('#new-movement').evaluate(e=>{const b=e.getBoundingClientRect(),s=getComputedStyle(e);return {width:b.width,height:b.height,color:s.color,bg:s.backgroundColor};});
   await page.emulateMedia({forcedColors:'active',colorScheme:scheme});
   const state={scheme,...await inspect()};
   await page.locator('#new-movement').hover();state.hover=await page.locator('#new-movement').evaluate(e=>getComputedStyle(e).backgroundColor);
   await page.mouse.down();state.pressed=await page.locator('#new-movement').evaluate(e=>getComputedStyle(e).backgroundColor);await page.mouse.up();
   if(await page.locator('dialog[open]').count())await page.keyboard.press('Escape');
   await page.locator('#new-movement').evaluate(e=>e.disabled=true);
   state.disabled=await page.locator('#new-movement').evaluate(e=>({color:getComputedStyle(e).color,opacity:getComputedStyle(e).opacity}));
   await page.locator('#new-movement').evaluate(e=>e.disabled=false);
   await page.mouse.move(0,0);
   await page.locator('#new-movement').focus();state.focus=await page.locator('#new-movement').evaluate(e=>getComputedStyle(e).outlineStyle);
   await page.locator('#new-movement').press('Enter');
   state.modal=await page.locator('#edit-form [type=submit]').evaluate(e=>{const s=getComputedStyle(e);const chevron=document.querySelector('dialog[open] .picker-chevron');const trigger=chevron?.closest('button');const color=chevron&&getComputedStyle(chevron).color,bg=trigger&&getComputedStyle(trigger).backgroundColor;return {style:s.outlineStyle,width:parseFloat(s.outlineWidth),customArrow:chevron?{visible:chevron.getBoundingClientRect().width>0,color,bg}:null};});
   await page.keyboard.press('Escape');
   await view(page,'import');
   state.customArrows=await page.locator('.picker-chevron:visible').evaluateAll(nodes=>nodes.map(e=>{
    const s=getComputedStyle(e),b=getComputedStyle(e.closest('button'));
    const lum=c=>c.match(/[\d.]+/g).slice(0,3).map(Number).map(x=>{x/=255;return x<=.04045?x/12.92:((x+.055)/1.055)**2.4;}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
    const a=lum(s.color),background=lum(b.backgroundColor);return {width:e.getBoundingClientRect().width,ratio:(Math.max(a,background)+.05)/(Math.min(a,background)+.05)};
   }));
   assert.ok(state.customArrows.length>0);for(const arrow of state.customArrows)assert.ok(arrow.width>0&&arrow.ratio>=3);
   await view(page,'transactions');await page.emulateMedia({forcedColors:'none',colorScheme:scheme});
   await expect.poll(()=>page.locator('#new-movement').evaluate(e=>{const b=e.getBoundingClientRect(),s=getComputedStyle(e);return {width:b.width,height:b.height,color:s.color,bg:s.backgroundColor};}),{message:'Ordinary theme and geometry restored after native transition'}).toEqual(normal);
   states.push(state);
  }finally{await page.close();}
 }
 results.manual_refinements=states;
 for(const state of states){assert.equal(state.select.appearance,'auto');assert.equal(state.select.image,'none');assert.ok(state.nativeColorRatio>=3);assert.equal(state.annual.appearance,'auto');assert.match(state.logo.mask,/logo-light.svg/);assert.equal(state.logo.width,'38px');assert.equal(state.logo.height,'38px');assert.ok(state.logo.ratio>=3);assert.equal(state.name,'Pecunia');assert.equal(state.primary.outline,'solid');assert.ok(parseFloat(state.primary.width)>=1);assert.ok(state.primary.ratio>=3);assert.equal(state.focus,'solid');assert.equal(state.modal.style,'solid');assert.ok(state.modal.width>=1);}
});

test('Manual refinements: password controls retain native fields and real unlock',async()=>{
 for(const locale of ['it-IT','en-GB']){
  const page=await open('protected',{lang:locale,theme:locale==='it-IT'?'light':'dark'});
  try{
   const field=page.locator('input[name=unlock]');
   const show=locale==='it-IT'?'Mostra password':'Show password',hide=locale==='it-IT'?'Nascondi password':'Hide password';
   const toggle=page.locator('.password-control').filter({has:field}).getByRole('button');
   await expect(toggle).toHaveCount(1);
   assert.ok(await page.locator('.password-control button').count()>1,'Other password-control buttons coexist');
   await expect(field).toHaveAttribute('type','password');await expect(toggle).toHaveAccessibleName(show);
   await field.fill(require('./gui_preview/runtime.cjs').PASSWORD);
   await page.setViewportSize({width:390,height:844});
   await page.emulateMedia({forcedColors:'active'});
   const target=await toggle.boundingBox();assert.ok(target.width>=24&&target.height>=24);await overflow(page);
   await page.emulateMedia({forcedColors:'none'});
   const calls=page.observed.calls.length;
   await toggle.focus();await toggle.press('Space');await expect(toggle).toBeFocused();
   await expect(field).toHaveAttribute('type','text');await expect(toggle).toHaveAccessibleName(hide);
   assert.equal(await field.evaluate(e=>e.autocomplete==='current-password'&&e.name==='unlock'),true);
   assert.equal(await field.evaluate((e,secret)=>e.value===secret,require('./gui_preview/runtime.cjs').PASSWORD),true,'Value unchanged');
   assert.equal(page.observed.calls.length,calls,'Toggle sends no request');
   await toggle.press('Enter');await expect(field).toHaveAttribute('type','password');
   await toggle.click();await page.locator('.definitive-access [type=submit]').click();
   await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
   // Shared field renderer covers current/confirmation/delete/restore without a backend credential operation.
   const shared=await page.evaluate(async()=>{
    const ui=await import('/ui.js');const form=document.createElement('form');let submitted=false;form.onsubmit=e=>{e.preventDefault();submitted=true;};
    document.body.append(form);const input=ui.input('password','restore_password');input.autocomplete='current-password';form.append(ui.field('backups.restore.password',input));
    await Promise.resolve();input.value='Synthetic-only';const button=form.querySelector('button');input.focus();const identity=input;button.click();
    const kept=input===identity&&input.type==='text'&&input.value==='Synthetic-only'&&!submitted;
    form.reset();const reset=input.type==='password';button.click();ui.concealPassword(input,true);const cleared=input.type==='password'&&input.value==='';
    input.disabled=true;button.click();const disabled=input.type==='password';
    form.remove();return {kept,cleared,disabled,reset};
   });assert.deepEqual(shared,{kept:true,cleared:true,disabled:true,reset:true});
   await view(page,'settings');await page.getByRole('button',{name:(locale==='it-IT'?IT:EN)['profiles.password.change_title'],exact:true}).click();
   assert.equal(await page.locator('dialog[open] .password-control').count(),3);
   const old=page.locator('dialog[open] input[name=old]');
   const oldToggle=page.locator('dialog[open] .password-control').filter({has:page.locator('input[name=old]')}).getByRole('button');
   await expect(oldToggle).toHaveCount(1);await oldToggle.click();
   await expect(old).toHaveAttribute('type','text');
   await page.keyboard.press('Escape');
   await page.getByRole('button',{name:(locale==='it-IT'?IT:EN)['profiles.password.change_title'],exact:true}).click();
   assert.equal(await page.locator('dialog[open] .password-control > input[type=password]').count(),3);await page.keyboard.press('Escape');
   await page.getByRole('button',{name:(locale==='it-IT'?IT:EN)['profiles.switch'],exact:true}).click();
   await expect(page.locator('input[name=unlock]')).toHaveAttribute('type','password');
   assert.equal(await page.locator('input[name=unlock]').evaluate(e=>e.value===''),true);
   await page.getByRole('button',{name:(locale==='it-IT'?IT:EN)['profiles.create.title'],exact:true}).click();
   const creation=page.locator('form').filter({has:page.locator('input[name=confirmation]')});
   await creation.locator('input[name=protect]').check();
   const first=creation.locator('.password-control').filter({has:page.locator('input[name=password]')}).getByRole('button');
   await expect(first).toHaveCount(1);await first.click();
   await expect(creation.locator('input[name=password]')).toHaveAttribute('type','text');
   await expect(creation.locator('input[name=confirmation]')).toHaveAttribute('type','password');
  }finally{await page.close();}
 }
 results.password_refinements={locales:['it-IT','en-GB'],real_unlock:true,shared_reset:true};
});

test('Manual refinements: password action fallback uses existing language renderer',async()=>{
 const page=await open('plain');try{
  const state=await page.evaluate(async()=>{
   const {createI18n}=await import('/i18n.js');
   const languages=await(await fetch('/locales/languages.json')).json();
   const catalogs=Object.fromEntries(await Promise.all(languages.languages.map(async({code})=>[code,await(await fetch('/locales/'+code+'.json')).json()])));
   return ['it-IT','en-GB'].map(language=>{
    const messages=structuredClone(catalogs);delete messages[language]['profiles.password.show'];delete messages[language]['profiles.password.hide'];
    const engine=createI18n({catalogs:messages,languages,preference:language,document,navigator,savePreference:()=>{}});
    const button=document.createElement('button');document.body.append(button);
    const result=['profiles.password.show','profiles.password.hide'].map(key=>{engine.applyAttribute(button,'aria-label',key);return {name:button.getAttribute('aria-label'),lang:button.lang};});
    button.remove();
    return {language,result};
   });
  });
  for(const entry of state){for(const result of entry.result)assert.equal(result.lang,entry.language==='it-IT'?'en-GB':'it-IT');}
  results.password_fallback=state;
 }finally{await page.close();}
});
