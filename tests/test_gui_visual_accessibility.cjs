"use strict";
// Visual checks use real synthetic profiles; password rules are tested in test_gui_profiles.cjs.
const assert=require('node:assert/strict');
const {test}=require('node:test');
const fs=require('node:fs'),path=require('node:path');
const suite=require('./gui_preview/contract.cjs').createSuite('visual-accessibility');
const {open,view,shot,results,out}=suite;
const context={newPage:()=>suite.blankPage()};
const LUM = `const lum=c=>{const [r,g,b]=c.map(v=>{v/=255;return v<=0.03928?v/12.92:((v+0.055)/1.055)**2.4});return 0.2126*r+0.7152*g+0.0722*b;};
  const ratio=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);};
  const parse=s=>{const m=String(s).match(/rgba?\\(([^)]+)\\)/);if(!m)return null;const p=m[1].split(/[\\s,/]+/).filter(Boolean).map(Number);return {rgb:p.slice(0,3),a:p.length>3?p[3]:1};};
  const bgOf=el=>{for(let e=el;e;e=e.parentElement){const c=parse(getComputedStyle(e).backgroundColor);if(c&&c.a>=0.99)return c.rgb;}return [255,255,255];};`;
async function textContrast(page, selector) {
  return page.evaluate(`(()=>{${LUM}return [...document.querySelectorAll(${JSON.stringify(selector)})].filter(e=>e.getBoundingClientRect().width).map(e=>({id:e.id||e.className,
    ratio:+ratio(parse(getComputedStyle(e).color).rgb,bgOf(e)).toFixed(2)}));})()`);
}
// Pixel contrast of a small screenshot region (decoded in a separate about:blank page; no CSP involved).
async function pixelContrast(page, clip) {
  const png = await page.screenshot({ clip });
  const decoder = await context.newPage();
  const r = await decoder.evaluate(async ([b64, lumSrc]) => { eval(lumSrc);
    const blob = new Blob([Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))], { type: "image/png" });
    const bmp = await createImageBitmap(blob), c = new OffscreenCanvas(bmp.width, bmp.height), x = c.getContext("2d"); x.drawImage(bmp, 0, 0);
    const d = x.getImageData(0, 0, bmp.width, bmp.height).data, count = new Map();
    for (let i = 0; i < d.length; i += 4) { const k = d[i] + "," + d[i + 1] + "," + d[i + 2]; count.set(k, (count.get(k) || 0) + 1); }
    const bg = [...count.entries()].sort((a, b) => b[1] - a[1])[0][0].split(",").map(Number);
    let best = 1; for (let i = 0; i < d.length; i += 4) best = Math.max(best, ratio([d[i], d[i + 1], d[i + 2]], bg));
    return +best.toFixed(2); }, [png.toString("base64"), LUM.replace(/^const /, "var ").replace(/;\s*const /g, ";var ")]);
  await decoder.close();
  return r;
}

test("No CSP/console errors; select chevron and date icon visible in both themes", async () => {
  const errs = {}, chevron = {};
  for (const scheme of ["light", "dark"]) {
    for (const scenario of ["multiple", "empty", "protected", "plain"]) {
      const page = await open(scenario, { scheme });
      if (scenario === "plain") {
        await view(page, "transactions");
        const sel = page.locator("#filter-account"), box = await sel.boundingBox();
        // Check the SVG fill colour and the independently rendered pixels (WCAG 1.4.11).
        const svg = fs.readFileSync(path.join(__dirname, "..", "web", "assets", "arrow-down-s-line.svg"), "utf8");
        const fill = scheme === "dark" ? svg.match(/prefers-color-scheme: dark\)\s*\{\s*path\s*\{\s*fill:\s*(#[0-9a-f]{6})/i)[1] : svg.match(/fill:\s*(#[0-9a-f]{6})/i)[1];
        chevron[scheme] = { background: await sel.evaluate((e) => getComputedStyle(e).backgroundImage), fill,
          fill_ratio: await page.evaluate(`(()=>{${LUM}const h=${JSON.stringify(fill)};const c=[1,3,5].map(i=>parseInt(h.slice(i,i+2),16));
            return +ratio(c,bgOf(document.getElementById("filter-account"))).toFixed(2);})()`),
          rendered_pixel_max_ratio: await pixelContrast(page, { x: box.x + box.width - 26, y: box.y + box.height / 2 - 7, width: 16, height: 14 }) };
        await page.locator("#new-movement").click(); await page.locator("#edit-dialog").waitFor();   // the movement editor is open
        await shot(page, `editor-date-${scheme}`);
        await page.keyboard.press("Escape");
      }
      errs[`${scenario}-${scheme}`] = page.errors;
      await page.close();
    }
  }
  results.theme_icons = { console_errors: errs, chevron };
  for (const [k, v] of Object.entries(errs)) assert.deepEqual(v, [], k);
  for (const s of ["light", "dark"]) { assert.match(chevron[s].background, /\/assets\/arrow-down-s-line\.svg/); assert.ok(chevron[s].fill_ratio >= 3 && chevron[s].rendered_pixel_max_ratio > 1.5, JSON.stringify(chevron)); }
});

test("Import steps and navigation counter contrast >= 4.5:1, current step exposed", async () => {
  const res = {};
  for (const scheme of ["light", "dark"]) {
    const page = await open("plain", { scheme });
    await view(page, "import");
    res[scheme] = { steps: await textContrast(page, ".steps .step"), count: await textContrast(page, ".nav-count"),
      current: await page.evaluate(() => [...document.querySelectorAll(".step")].map((s) => s.getAttribute("aria-current"))) };
    await page.locator("#import-file").setInputFiles({ name: "lab.csv", mimeType: "text/csv", buffer: Buffer.from("Data;Description;Amount;Valuta\n2026-11-20;Synthetic;12.34;EUR\n") });
    await page.locator("#custom-mapping-panel").waitFor();
    await page.selectOption('#custom-date-format','ymd');await page.selectOption('#custom-decimal','dot');
    for(const [key,value] of Object.entries({date:'1',description:'2',amount:'3',currency:'4'}))await page.selectOption('#custom-map-'+key,value);
    // Registered before the click: the preview request of this click, then the review it renders.
    const previewed = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/import/preview" && response.request().method() === "POST");
    await page.locator("#custom-preview").click(); await previewed; await page.locator("#preview-panel").waitFor();
    res[scheme].current_after_preview = await page.evaluate(() => [...document.querySelectorAll(".step")].map((s) => s.getAttribute("aria-current")));
    res[scheme].steps_after_preview = await textContrast(page, ".steps .step");
    await shot(page, `import-steps-${scheme}`);
    await page.close();
  }
  results.import_steps = res;
  for (const s of ["light", "dark"]) {
    for (const c of [...res[s].steps, ...res[s].count, ...res[s].steps_after_preview]) assert.ok(c.ratio >= 4.5, JSON.stringify(c));
    assert.deepEqual(res[s].current, ["step", null, null]);
    assert.deepEqual(res[s].current_after_preview, [null, "step", null]);
  }
});

test("Annual total column fully visible at 1440, region named and focusable", async () => {
  const res = {};
  for (const [scheme, width] of [["light", 1440], ["dark", 1440], ["light", 390]]) {
    const page = await open("plain", { scheme, width, height: width === 390 ? 844 : 900 });
    res[`${scheme}-${width}`] = await page.evaluate(() => {
      const t = document.getElementById("annual-table"), c = t.parentElement, cr = c.getBoundingClientRect();
      const totals = [...t.querySelectorAll(".annual-total")];
      return { scroll: c.scrollWidth, client: c.clientWidth, role: c.getAttribute("role"), tabindex: c.tabIndex,
        name: document.getElementById(c.getAttribute("aria-labelledby"))?.textContent.trim() || null,
        totals_inside: totals.every((td) => td.getBoundingClientRect().right <= cr.right + 1 && td.scrollWidth <= td.clientWidth + 1),
        total_values: totals.map((td) => td.textContent.trim()).filter((v) => /\d/.test(v)) };
    });
    if (width === 1440) await page.locator("#annual-table").scrollIntoViewIfNeeded();
    await shot(page, `annual-table-${scheme}-${width}`);
    await page.close();
  }
  results.annual_table = res;
  for (const k of ["light-1440", "dark-1440"]) { assert.ok(res[k].scroll <= res[k].client + 1, JSON.stringify(res[k])); assert.ok(res[k].totals_inside); }
  for (const r of Object.values(res)) { assert.equal(r.role, "region"); assert.equal(r.tabindex, 0); assert.ok(r.name); }
});

test("Filter date placeholders and selects not truncated (1440/768/390/zoom 200%)", async () => {
  const res = {};
  for (const [label, width, height, scheme] of [["1440", 1440, 900, "light"], ["1440", 1440, 900, "dark"], ["768", 768, 1024, "dark"], ["390", 390, 844, "light"], ["zoom200", 720, 450, "light"]]) {
    const page = await open("plain", { scheme, width, height });
    await view(page, "transactions");
    res[`${label}-${scheme}`] = { fields: await page.evaluate(() => {
      const m = (el, s) => { const c = document.createElement("canvas").getContext("2d"); c.font = getComputedStyle(el).font; return c.measureText(s).width; };
      return ["filter-search", "filter-account", "filter-category", "filter-kind", "filter-from", "filter-to"].map((id) => {
        const el = document.getElementById(id), cs = getComputedStyle(el);
        const textW = m(el, el.tagName === "SELECT" ? el.options[el.selectedIndex].text : el.type === "date" ? "dd/mm/yyyy" : el.placeholder);
        const need = textW + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + (el.type === "date" ? 20 : 0);
        // Width inside the borders, padding included, from the layout box. clientWidth is not used: from Chromium 159
        // it excludes the inline padding of text and search inputs (not of selects or date inputs), so it would
        // subtract the padding twice for some fields and not for others.
        const width = el.getBoundingClientRect().width - parseFloat(cs.borderLeftWidth) - parseFloat(cs.borderRightWidth);
        return { id, width, need: Math.ceil(need), ok: width >= need };
      });
    }) };
    res[`${label}-${scheme}`].overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    await shot(page, `filter-fields-${label}-${scheme}`);
    await page.close();
  }
  results.filter_fields = res;
  for (const [k, v] of Object.entries(res)) { for (const f of v.fields) assert.ok(f.ok, k + " " + JSON.stringify(f)); assert.ok(v.overflow <= 1, k); }
});

test("Automatic backups OFF by default, weekly/3 copies, default folder and device warning", async () => {
  const page = await open("plain");
  await view(page, "settings");
  const status = await page.locator("#definitive-profile").innerText();
  await page.getByRole("button", { name: "Backup automatici", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Backup automatici" });
  const res = { status_off: status.includes("Backup automatici disattivati"), checked: await dialog.getByRole("checkbox").isChecked(),
    warning_while_off: await dialog.getByText("altro dispositivo", { exact: false }).isVisible() };
  await dialog.getByRole("checkbox").check();
  // The interface shows the device advice with the options it qualifies, once automatic backups are enabled.
  res.warning = await dialog.getByText("altro dispositivo", { exact: false }).isVisible();
  res.frequency = await dialog.locator("select").inputValue(); res.copies = await dialog.locator('[name="copies"]').inputValue();
  res.range = await dialog.locator('[name="copies"]').evaluate((e) => [e.min, e.max]);
  res.default_folder_text = await dialog.getByText("cartella predefinita del profilo", { exact: false }).isVisible();
  res.folder_value_empty = (await dialog.locator('[name="folder"]').inputValue()) === "";
  await shot(page, "auto-backup-enabled-light");
  await page.close();
  results.backup_defaults = res;
  assert.deepEqual(res, { status_off: true, checked: false, warning_while_off: false, warning: true, frequency: "weekly", copies: "3", range: ["1", "30"],
    default_folder_text: true, folder_value_empty: true });
});

test("WCAG 2.2 reconnaissance of preview surfaces (recorded, not a conformance claim)", async () => {
  const AUDIT = `(()=>{${LUM}
    const vis=e=>{const r=e.getBoundingClientRect();const cs=getComputedStyle(e);return r.width>0&&r.height>0&&cs.visibility!=="hidden"&&!e.closest("[hidden]");};
    const text=[...document.querySelectorAll("body *")].filter(e=>vis(e)&&[...e.childNodes].some(n=>n.nodeType===3&&n.textContent.trim()));
    const low=[];for(const e of text){const cs=getComputedStyle(e),fg=parse(cs.color);if(!fg||fg.a<0.99)continue;const r=ratio(fg.rgb,bgOf(e));
      const large=parseFloat(cs.fontSize)>=24||parseFloat(cs.fontSize)>=18.66&&+cs.fontWeight>=700;if(r<(large?3:4.5))low.push({el:e.tagName+"."+String(e.className).slice(0,30)+"#"+e.id,t:e.textContent.trim().slice(0,30),r:+r.toFixed(2)});}
    const ctrls=[...document.querySelectorAll("button,a[href],input:not([type=hidden]),select,textarea,[tabindex]:not([tabindex='-1'])")].filter(vis);
    const name=e=>(e.getAttribute("aria-label")||(e.getAttribute("aria-labelledby")&&e.getAttribute("aria-labelledby").split(" ").map(i=>document.getElementById(i)?.textContent||"").join(" "))||(e.labels&&[...e.labels].map(l=>l.textContent).join(" "))||e.title||e.textContent||e.placeholder||e.alt||"").trim();
    const small=ctrls.filter(e=>{const r=e.getBoundingClientRect();return (r.width<24||r.height<24)&&!(e.tagName==="A"&&e.closest("p,li"))&&!["checkbox","radio"].includes(e.type);}).map(e=>e.tagName+"#"+e.id+"."+String(e.className).slice(0,25)+" "+Math.round(e.getBoundingClientRect().width)+"x"+Math.round(e.getBoundingClientRect().height));
    const dialogs=[...document.querySelectorAll("dialog[open]")].map(d=>({id:d.id,named:Boolean(d.getAttribute("aria-label")||(d.getAttribute("aria-labelledby")&&document.getElementById(d.getAttribute("aria-labelledby"))?.textContent.trim()))}));
    return {lang:document.documentElement.lang,h1:[...document.querySelectorAll("h1")].filter(vis).length,low_contrast:low.slice(0,8),low_count:low.length,
      unnamed:ctrls.filter(e=>!name(e)).map(e=>e.tagName+"#"+e.id+"."+String(e.className).slice(0,25)).slice(0,8),small_targets:small.slice(0,10),small_count:small.length,dialogs,
      overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth};})()`;
  const SPACING = "*{line-height:1.5!important;letter-spacing:.12em!important;word-spacing:.16em!important}p{margin-bottom:2em!important}";
  const clipped = `(()=>[...document.querySelectorAll("body *")].filter(e=>{const cs=getComputedStyle(e);const r=e.getBoundingClientRect();return r.width>0&&!e.closest("[hidden]")&&
    (cs.overflow==="hidden"||cs.overflowX==="hidden"||cs.textOverflow==="ellipsis")&&e.textContent.trim()&&(e.scrollWidth>e.clientWidth+1||e.scrollHeight>e.clientHeight+1)&&!e.closest(".table-scroll,.chart,svg,.sr-only,.annual-width-reference")})
    .slice(0,8).map(e=>e.tagName+"."+String(e.className).slice(0,30)+"#"+e.id))()`;
  const surfaces = [["access-multiple", "multiple", null], ["access-create", "empty", null], ["access-protected", "protected", null],
    ["dashboard", "plain", "dashboard"], ["movements", "plain", "transactions"], ["import", "plain", "import"], ["settings", "plain", "settings"]];
  const res = {};
  for (const scheme of ["light", "dark"]) {
    for (const [name, scenario, route] of surfaces) {
      const page = await open(scenario, { scheme });
      if (route) await view(page, route);
      const entry = await page.evaluate(AUDIT);
      // keyboard: first 15 tab stops must show a focus indicator and not be hidden behind sticky content
      await page.locator("body").click({ position: { x: 2, y: 2 } });
      const focus = [];
      for (let i = 0; i < 15; i++) { await page.keyboard.press("Tab"); focus.push(await page.evaluate(() => { const a = document.activeElement, cs = getComputedStyle(a), r = a.getBoundingClientRect();
        const top = document.elementFromPoint(Math.min(innerWidth - 1, Math.max(0, r.left + r.width / 2)), Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2)));
        if (a === document.body) return { outside: true };
        return { indicator: cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) > 0 || cs.boxShadow !== "none", obscured: Boolean(top && !a.contains(top) && !top.contains(a) && r.height > 0 && r.top >= 0 && r.bottom <= innerHeight) }; })); }
      entry.focus_without_indicator = focus.filter((f) => !f.outside && !f.indicator).length; entry.focus_obscured = focus.filter((f) => f.obscured).length;
      if (scheme === "light") {
        await page.setViewportSize({ width: 320, height: 640 }); await page.waitForFunction(() => innerWidth === 320);   // the page has the new viewport
        entry.reflow_320_overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
        await page.setViewportSize({ width: 1440, height: 900 });
        // WCAG 1.4.12 via a constructable stylesheet (CSSOM): the page CSP stays untouched and blocks <style> injection.
        await page.evaluate((css) => { const sheet = new CSSStyleSheet(); sheet.replaceSync(css); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet]; }, SPACING);
        // The adopted sheet applies synchronously; lay out once, then wait (bounded) until no font load started by that layout is pending.
        await page.evaluate(() => { document.body.getBoundingClientRect(); });
        await page.waitForFunction(() => document.fonts.status === "loaded");
        entry.text_spacing_clipped = await page.evaluate(clipped);
      }
      res[`${name}-${scheme}`] = entry;
      await page.close();
    }
  }
  // dialogs (light): name, Escape and focus return
  const page = await open("plain");
  const dialogs = {};
  for (const [name, routeOrNull, opener] of [["edit-movement", "transactions", "#new-movement"], ["export", "transactions", "#export"],
    ["auto-backup", "settings", "role=button[name=\"Backup automatici\"]"], ["protect", "settings", "role=button[name=\"Proteggi profilo\"]"]]) {
    await view(page, routeOrNull);
    const trigger = opener.startsWith("role=") ? page.getByRole("button", { name: opener.match(/"(.+)"/)[1], exact: true }) : page.locator(opener);
    await trigger.click(); await page.locator("dialog[open]").last().waitFor();   // the dialog is open
    const d = await page.evaluate(AUDIT);
    // Registered before Escape on the open dialog: this listener runs after those of the application, so focus
    // return and cleanup in their close listeners have run when it fires. A dialog Escape does not close now fails,
    // with the bounded waitForFunction timeout.
    await page.locator("dialog[open]").last().evaluate((dialog) => { window.__dialogClosed = false; dialog.addEventListener("close", () => { window.__dialogClosed = true; }, { once: true }); });
    await page.keyboard.press("Escape"); await page.waitForFunction(() => window.__dialogClosed === true);
    dialogs[name] = { named: d.dialogs.every((x) => x.named) && d.dialogs.length > 0, low_contrast: d.low_count, small_targets: d.small_count,
      closed_by_escape: await page.evaluate(() => !document.querySelector("dialog[open]")),
      focus_returned: await trigger.evaluate((e) => e === document.activeElement) };
  }
  await page.close();
  results.WCAG = { surfaces: res, dialogs };
  assert.ok(true);
});
