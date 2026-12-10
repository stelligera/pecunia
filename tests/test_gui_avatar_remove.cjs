"use strict";
// Real native avatar persistence; only unrelated financial writes are forbidden.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),zlib=require('node:zlib');
const {test}=require('node:test'),{expect}=require('playwright/test');
const suite=require('./gui_preview/contract.cjs').createSuite('avatar-remove');
const {results,out}=suite,allErrors=[];
const IT=JSON.parse(fs.readFileSync('web/locales/it-IT.json','utf8')),EN=JSON.parse(fs.readFileSync('web/locales/en-GB.json','utf8'));
async function open(scenario,options={}){
 const page=await suite.open(scenario,{...options,beforeVisit:async page=>page.addInitScript(()=>{
  window.__blobs=[];window.__revoked=[];const original=URL.createObjectURL,revoke=URL.revokeObjectURL;
  URL.createObjectURL=blob=>{const url=original(blob);__blobs.push({url,blob});return url;};
  URL.revokeObjectURL=url=>{__revoked.push(url);return revoke(url);};
 })});page.financialWrites=[];page.on('request',request=>{const path=new URL(request.url()).pathname;
 if(request.method()==='POST'&&/^\/api\/(transactions|transfers|plans|settings|imports\/confirm)/.test(path))page.financialWrites.push(path);});
 allErrors.push(page.errors);return page;
}
const shot=(page,name)=>suite.shot(page,name);
function chunk(type, data) {
  const head = Buffer.alloc(8); head.writeUInt32BE(data.length, 0); head.write(type, 4, "latin1");
  const crc = Buffer.alloc(4); crc.writeUInt32BE(zlib.crc32(Buffer.concat([Buffer.from(type, "latin1"), data])) >>> 0, 0);
  return Buffer.concat([head, data, crc]);
}
function makePng(w, h, pixel) {   // synthetic RGBA 8-bit PNG
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 6;
  const raw = Buffer.alloc((w * 4 + 1) * h);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) raw.set(pixel(x, y), y * (w * 4 + 1) + 1 + x * 4);
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", ihdr), chunk("IDAT", zlib.deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}
const png = (name, w, h) => ({ name, mimeType: "image/png", buffer: makePng(w, h, (x) => x < w / 2 ? [220, 30, 30, 255] : [30, 30, 220, 255]) });
const LARGE = { name: "large.png", mimeType: "image/png", buffer: makePng(2048, 2048, (x, y) => [x & 255, y & 255, 128, 255]) };

const blobCount = (page) => page.evaluate(() => window.__blobs.length);
async function applyCrop(page){
  const editor=page.locator('dialog[open]').filter({has:page.locator('.avatar-crop')});
  await require('playwright/test').expect(editor).toBeVisible();
  await editor.locator('button.primary').click();
}
async function choose(page, button, file) {   // Wait for the PNG produced by avatar re-encoding.
  const before = await blobCount(page);
  const [chooser] = await Promise.all([page.waitForEvent("filechooser"), button.click()]);
  await chooser.setFiles(file);
  await applyCrop(page);
  await page.waitForFunction(n=>window.__blobs.length>n&&[...document.querySelectorAll('.definitive-avatar img')].some(img=>img.getAttribute('src')===window.__blobs.at(-1).url),before);
}
// What an avatar button shows: initials or the PNG it points to (type and size read from the Blob actually used).
const look = (button) => button.evaluate(async (b) => {
  const img = b.querySelector("img");
  if (!img) return { initials: b.textContent };
  const entry = window.__blobs.find((e) => e.url === img.getAttribute("src"));
  const bitmap = entry ? await createImageBitmap(entry.blob) : null;
  return { src: img.getAttribute("src"), type: entry?.blob.type, size: bitmap ? [bitmap.width, bitmap.height] : null };
});
const released = (page, address) => page.evaluate((u) => window.__revoked.includes(u), address);   // URL.revokeObjectURL was called
// The avatar editor dialog is detached by the first 'close' listener of modal(); the rejection of avatarPng and the
// change handler that awaited it run in the same dispatch. Once no editor is attached, that earlier work has ended.
const editorWorkEnded = (page) => expect(page.locator(".avatar-crop")).toHaveCount(0);
// A cancelled chooser (no file) is handled synchronously by the change listener, if the input fires one. A listener
// added now on the same input runs after the application's listener: the flag it sets means the event was handled.
// waitForFunction bounds the wait with the page timeout and fails with a diagnostic if neither event arrives.
async function cancelChooser(page, chooser) {
  await chooser.element().evaluate((input) => { window.__chooserSettled = null;
    for (const type of ["change", "cancel"]) input.addEventListener(type, () => { window.__chooserSettled = type; }, { once: true }); });
  await chooser.setFiles([]);
  await page.waitForFunction(() => window.__chooserSettled !== null);
}

// Creation
test("Creation: no command without a custom avatar; remove restores the initials at once, keeps the other fields; a new choice works", async () => {
  const page = await open("multiple");
  const r = {};
  await page.getByRole("button", { name: IT["profiles.create.title"] }).first().click();
  const dialog = page.locator("dialog[open]").last(), avatar = dialog.locator(".definitive-avatar");
  const remove = dialog.getByRole("button", { name: IT["profiles.avatar.remove"] });
  await dialog.locator('input[name="name"]').fill("Sintetico Prova");
  await dialog.locator("select").first().selectOption("CHF");
  r.default = { visible: await remove.isVisible(), look: await look(avatar) };
  await choose(page, avatar, png("first.png", 1024, 512));
  r.chosen = { visible: await remove.isVisible(), look: await look(avatar) };
  await shot(page, "avatar-create-with-remove-it");
  await remove.focus(); await page.keyboard.press("Enter");   // keyboard, no confirmation
  r.removed = { visible: await remove.isVisible(), look: await look(avatar), dialogs: await page.locator("dialog[open]").count(),
    focus: await page.evaluate(() => document.activeElement?.getAttribute("aria-label")),
    name: await dialog.locator('input[name="name"]').inputValue(), currency: await dialog.locator("select").first().inputValue(),
    released: await released(page, r.chosen.look.src) };
  await shot(page, "avatar-create-removed-it");
  await choose(page, avatar, png("second.png", 300, 600));
  r.again = { visible: await remove.isVisible(), look: await look(avatar) };
  await dialog.getByRole("button", { name: IT["profiles.avatar.remove"] }).click();
  await dialog.locator("button.primary").click();   // create the synthetic profile without avatar
  await expect(page.locator("body")).not.toHaveClass(/definitive-locked/);   // the profile is open...
  await expect(page.locator("#view-dashboard")).toBeVisible();               // ...and its first view shown
  r.created = await look(page.locator("#definitive-profile-trigger"));
  r.errors = page.errors; r.financial_writes = page.financialWrites;
  await page.close();
  results.creation = r;
  assert.deepEqual(r.default, { visible: false, look: { initials: "SP" } });
  assert.equal(r.chosen.visible, true); assert.equal(r.chosen.look.type, "image/png"); assert.deepEqual(r.chosen.look.size, [512, 512]);
  assert.deepEqual([r.removed.visible, r.removed.look, r.removed.dialogs], [false, { initials: "SP" }, 1]);
  assert.equal(r.removed.focus, IT["profiles.avatar.choose"]);
  assert.deepEqual([r.removed.name, r.removed.currency], ["Sintetico Prova", "CHF"]);
  assert.equal(r.removed.released, true, "the removed avatar URL is released");
  assert.equal(r.again.visible, true); assert.equal(r.again.look.type, "image/png"); assert.deepEqual(r.again.look.size, [300, 300], "Avatar re-encoding is used");
  assert.deepEqual(r.created, { initials: "SP" });
  assert.deepEqual(r.errors, []); assert.deepEqual(r.financial_writes, []);
});

// Profile panel
test("Profile panel: remove applies to the preview session like a choice, header included; name and data untouched", async () => {
  const page = await open("plain");
  await suite.view(page, "settings");
  const r = {};
  const avatar = page.locator(".profile-settings-avatar"), header = page.locator("#definitive-profile-trigger");
  const remove = page.locator("#definitive-profile").getByRole("button", { name: IT["profiles.avatar.remove"] });
  const data = () => page.evaluate(async()=>{const {state}=await import('/state.js');return JSON.stringify([state.rows,state.planned,state.openings,state.config]);});
  const before = await data();
  r.default = { visible: await remove.isVisible(), look: await look(avatar) };
  await choose(page, avatar, png("panel.png", 700, 350));
  r.chosen = { visible: await remove.isVisible(), panel: await look(avatar), header: await look(header) };
  await shot(page, "avatar-panel-with-remove-it");
  // a cancelled chooser does not remove anything
  const [chooser] = await Promise.all([page.waitForEvent("filechooser"), avatar.click()]); await cancelChooser(page, chooser);
  r.cancelled = { visible: await remove.isVisible(), src: (await look(avatar)).src };
  await remove.click();await page.locator('#accept-delete-confirm').click();
  await expect(avatar.locator('img')).toHaveCount(0);
  await expect(page.locator('body')).toHaveJSProperty('inert',false);
  await expect(avatar).toBeFocused();
  r.removed = { visible: await remove.isVisible(), panel: await look(avatar), header: await look(header),
    status: (await page.locator(".definitive-profile-identity [role=alert]").innerText()).trim(), focus: await page.evaluate(() => document.activeElement?.className),
    name: (await page.locator(".definitive-profile-name").innerText()).trim(), released: await released(page, r.chosen.panel.src) };
  await shot(page, "avatar-panel-removed-it");
  await expect(page.locator('#definitive-profile [data-profile-avatar-remove]')).toHaveCount(0);
  r.second_click = await look(header);
  await choose(page, avatar, png("again.png", 64, 64));
  r.again = { panel: await look(avatar), header: await look(header), visible: await remove.isVisible() };
  r.data_unchanged = before === await data();
  r.errors = page.errors; r.financial_writes = page.financialWrites;
  await page.close();
  results.panel = r;
  assert.deepEqual(r.default, { visible: false, look: { initials: "A" } });
  assert.equal(r.chosen.visible, true); assert.deepEqual(r.chosen.panel.size, [350, 350]); assert.equal(r.chosen.header.src, r.chosen.panel.src);
  assert.deepEqual(r.cancelled, { visible: true, src: r.chosen.panel.src });
  assert.deepEqual([r.removed.visible, r.removed.panel, r.removed.header], [false, { initials: "A" }, { initials: "A" }]);
  assert.equal(r.removed.status, ""); assert.ok(r.removed.focus.includes("profile-settings-avatar"));
  assert.equal(r.removed.name, "Alba"); assert.equal(r.removed.released, true);
  assert.deepEqual(r.second_click, { initials: "A" });
  assert.equal(r.again.visible, true); assert.deepEqual(r.again.panel.size, [64, 64]); assert.equal(r.again.header.src, r.again.panel.src);
  assert.equal(r.data_unchanged, true); assert.deepEqual(r.errors, []); assert.deepEqual(r.financial_writes, []);
});

// Closing, races
test("Closing the creation form discards its draft; a conversion still running when the avatar is removed never brings it back", async () => {
  const r = {};
  const page = await open("multiple");
  const profilesBefore = await page.locator(".definitive-access select option").count();
  await page.getByRole("button", { name: IT["profiles.create.title"] }).first().click();
  let dialog = page.locator("dialog[open]").last();
  await choose(page, dialog.locator(".definitive-avatar"), png("draft.png", 100, 100));
  const creation = await dialog.elementHandle();
  await page.keyboard.press("Escape");
  // modal() detaches the dialog in its first close listener; the listener of the form that drops the draft runs in the same dispatch.
  await page.waitForFunction((element) => !element.isConnected, creation);
  await page.getByRole("button", { name: IT["profiles.create.title"] }).first().click();
  dialog = page.locator("dialog[open]").last();
  r.reopened = { look: await look(dialog.locator(".definitive-avatar")), visible: await dialog.getByRole("button", { name: IT["profiles.avatar.remove"] }).isVisible(),
    profiles: await page.locator(".definitive-access select option").count() };
  // remove while a slow conversion runs: the late PNG is discarded
  const avatar = dialog.locator(".definitive-avatar"), remove = dialog.getByRole("button", { name: IT["profiles.avatar.remove"] });
  await choose(page, avatar, png("current.png", 120, 60));
  const [chooser] = await Promise.all([page.waitForEvent("filechooser"), avatar.click()]); await chooser.setFiles(LARGE);
  await require("playwright/test").expect(page.locator(".avatar-crop")).toBeVisible();
  await page.keyboard.press("Escape");
  await remove.click();
  const blobsAfterRemove = await blobCount(page);
  await editorWorkEnded(page);   // the cancelled editor of the large image has settled: a late PNG would exist now
  r.race = { look: await look(avatar), visible: await remove.isVisible(), late_urls: (await blobCount(page)) - blobsAfterRemove,
    alert: await dialog.locator('[role="alert"]:not([hidden])').count() };
  // select -> remove -> select in quick succession: the last choice wins
  const [c1] = await Promise.all([page.waitForEvent("filechooser"), avatar.click()]); await c1.setFiles(LARGE);
  await require("playwright/test").expect(page.locator(".avatar-crop")).toBeVisible();
  await page.keyboard.press("Escape"); await choose(page, avatar, png("quick.png", 40, 20));
  await remove.click();
  await choose(page, avatar, png("last.png", 30, 30));   // waits until the avatar shows the PNG of this last choice
  await editorWorkEnded(page);
  r.sequence = await look(avatar);
  r.errors = page.errors; r.financial_writes = page.financialWrites;
  await page.close();
  results.races = { ...r, profilesBefore };
  assert.deepEqual(r.reopened, { look: { initials: "?" }, visible: false, profiles: profilesBefore }, "closing without creating keeps nothing");
  assert.deepEqual([r.race.look, r.race.visible, r.race.late_urls, r.race.alert], [{ initials: "?" }, false, 0, 0]);
  assert.equal(r.sequence.type, "image/png"); assert.deepEqual(r.sequence.size, [30, 30]);
  assert.deepEqual(r.errors, []); assert.deepEqual(r.financial_writes, []);
});

// Cross-cutting
test("English, dark theme, 390 and 320 px: the command fits in both flows", async () => {
  const r = {};
  for (const width of [390, 320]) {
    const page = await open("plain", { lang: "en-GB", scheme: "dark", width, height: 844 });
    await suite.view(page, "settings");
    const avatar = page.locator(".profile-settings-avatar"), remove = page.locator("#definitive-profile").getByRole("button", { name: EN["profiles.avatar.remove"] });
    await choose(page, avatar, png("en.png", 600, 300));
    await remove.scrollIntoViewIfNeeded();
    const s = { box: await remove.boundingBox(), overflow: await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth) };
    await shot(page, `avatar-panel-en-dark-${width}`);
    await remove.click();await page.locator('#accept-delete-confirm').click(); await expect(avatar.locator('img')).toHaveCount(0); s.after = await look(avatar);
    await page.locator("[data-view=dashboard]").first().click();
    await page.locator("#definitive-profile-trigger").click(); await page.locator("#definitive-profile-menu button").nth(1).click();
    await expect(page.locator("#view-settings")).toBeVisible();   // the menu edit command has shown the settings
    s.theme = await page.evaluate(() => document.documentElement.dataset.theme);
    s.diagnostics = await page.evaluate(async()=> (await import('/i18n.js')).I18n.diagnostics()); s.errors = page.errors; s.financial_writes = page.financialWrites;
    await page.close();
    r[width] = s;
  }
  results.EN_dark = r;
  for (const [width, s] of Object.entries(r)) {
    assert.ok(s.box.x >= 0 && s.box.x + s.box.width <= Number(width) + 0.5, width + " " + JSON.stringify(s.box)); assert.ok(s.overflow <= 1);
    assert.deepEqual(s.after, { initials: "A" }); assert.equal(s.theme, "dark");
    assert.deepEqual(s.diagnostics, []); assert.deepEqual(s.errors, []); assert.deepEqual(s.financial_writes, []);
  }
});



test("No JavaScript or CSP errors across avatar removal workflows", () => {
  results.errors = allErrors.flat();
  assert.deepEqual(allErrors.flat(), []);
});


for(const scenario of ['protected','multiple'])test('Cold profile access: avatar is usable without reload and retains live busy guards '+scenario,async()=>{
  const page=await open(scenario);
  try{
    if(scenario==='protected')await page.locator('.definitive-access input[name=unlock]').fill(require('./gui_preview/runtime.cjs').PASSWORD);
    await page.locator('.definitive-access button.primary').click();
    await page.waitForFunction(async()=>!(await import('/ui.js')).operation.busy&&!document.body.classList.contains('definitive-locked'));
    await page.locator('[data-view=settings]').click();await expect(page.locator('#definitive-profile')).toBeVisible();
    const avatar=page.locator('.profile-settings-avatar'),file=page.locator('#definitive-profile input[type=file]');
    assert.equal(await avatar.isEnabled(),true,'First manual admission must not retain its transient busy flag on the avatar');
    assert.equal(await file.isEnabled(),true,'First admission must also enable the real file input without F5');
    const before=await page.runtime.control('ORACLE','oracle');
    const identity=await page.evaluate(async()=>{const {native}=await import('/state.js');return {id:native.profile.id,protected:native.profile.protected};});
    assert.equal(identity.protected,scenario==='protected');
    await avatar.focus();const [cancelled]=await Promise.all([page.waitForEvent('filechooser'),avatar.press('Enter')]);await cancelled.setFiles([]);
    // Inject only another operation's live busy flag. No server reply or session
    // authority is bypassed; neither entry point may start a crop or write.
    await page.evaluate(async()=>{(await import('/ui.js')).operation.busy=true;const input=document.querySelector('#definitive-profile input[type=file]');input.__originalClick=input.click;input.__clickCount=0;input.click=function(){this.__clickCount++;};});
    try{
      await avatar.click();assert.equal(await file.evaluate(node=>node.__clickCount),0,'A pending operation blocks the chooser using its current state');
      await file.setInputFiles(png('busy-synthetic.png',64,64));
      assert.equal(await file.inputValue(),'','A late selection during a pending operation is discarded');
      await expect(page.locator('.avatar-crop')).toHaveCount(0);
    }finally{await page.evaluate(async()=>{(await import('/ui.js')).operation.busy=false;const input=document.querySelector('#definitive-profile input[type=file]');input.click=input.__originalClick;delete input.__originalClick;delete input.__clickCount;});}
    await choose(page,avatar,png('cold-access-synthetic.png',64,64));await page.waitForFunction(async()=>!(await import('/ui.js')).operation.busy);
    await expect(avatar).toBeEnabled();await expect(file).toBeEnabled();const remove=page.locator('#definitive-profile [data-profile-avatar-remove]');await expect(remove).toBeEnabled();
    assert.deepEqual(await page.runtime.control('ORACLE','oracle'),before,'Avatar save leaves financial data, settings and revision unchanged');
    await remove.click();
    await page.locator('#accept-delete-confirm').click();
    await expect(remove).toHaveCount(0);
    await page.waitForFunction(async()=>!(await import('/ui.js')).operation.busy);
    await expect(avatar).toBeEnabled();
    await expect(file).toBeEnabled();
    assert.deepEqual(await page.runtime.control('ORACLE','oracle'),before);
    assert.deepEqual(await page.evaluate(async()=>{const {native}=await import('/state.js');return {id:native.profile.id,protected:native.profile.protected};}),identity);
    assert.equal(page.observed.calls.filter(call=>call.method==='POST'&&call.path==='/api/profile/avatar').length,2,'Only the explicit save and removal write the avatar');
    assert.deepEqual(page.financialWrites,[]);
  }finally{await page.close();}
});


test('Access avatar failure keeps initials and preserves transport and authentication errors',async()=>{
 for(const outcome of ['transport','credentials','stopping','obsolete']){
  let release,arrive;const pending=new Promise(resolve=>release=resolve),arrived=new Promise(resolve=>arrive=resolve);
  const page=await suite.open('protected',{beforeVisit:async page=>{
   await page.route('**/api/public/bootstrap',async route=>{const response=await route.fetch(),body=await response.json();body.profiles.forEach(profile=>profile.has_avatar=true);await route.fulfill({response,json:body});});
   await page.route('**/api/public/avatar?*',async route=>{
    arrive();await pending;
    if(outcome==='transport'||outcome==='obsolete')await route.abort('connectionclosed');
    else await route.fulfill({status:outcome==='stopping'?503:401,json:{error:{code:outcome==='stopping'?'instance.stopping':'profile.credentials'}}});
   });
  }});
  try{
   await arrived;
   if(outcome==='obsolete')await page.evaluate(async()=>{(await import('/profiles.js')).runtimeStopped();});
   const finished=outcome==='transport'||outcome==='obsolete'?page.waitForEvent('requestfailed',request=>request.url().includes('/api/public/avatar')):page.waitForResponse(response=>response.url().includes('/api/public/avatar'));
   if(outcome==='credentials'||outcome==='stopping')page.observed.expectHttpFailure('/api/public/avatar',outcome==='stopping'?503:401);
   release();await finished;
   if(outcome==='transport'||outcome==='credentials'){
    await expect(page.locator('#profile-open-error')).toHaveText(IT[outcome==='transport'?'errors.engine.uncertain':'errors.profile.credentials']);
    await expect(page.locator('.definitive-access .definitive-avatar img')).toHaveCount(0);
    await expect(page.locator('.definitive-access .definitive-avatar')).toHaveText('B');
    await expect(page.locator('input[name=unlock]')).toHaveAttribute('autocomplete','current-password');
   }else{
    await expect(page.locator('.definitive-access h1')).toHaveText(IT['app.stopped']);
    await expect(page.getByText(IT['errors.profile.avatar_invalid'],{exact:true})).toHaveCount(0);
   }
  }finally{
   release();
   // Only the deliberately aborted avatar request may emit this network diagnostic.
   if(outcome==='transport'||outcome==='obsolete')for(let i=page.observed.consoleErrors.length-1;i>=0;i--){
    const entry=page.observed.consoleErrors[i];
    if(entry.text==='Failed to load resource: net::ERR_CONNECTION_CLOSED'&&new URL(entry.url).pathname==='/api/public/avatar')page.observed.consoleErrors.splice(i,1);
   }
   await page.close();
  }
 }
});


test('Stored avatar removal requires explicit confirmation in IT and EN',async()=>{
 for(const [scenario,lang] of [['plain','it-IT'],['protected','en-GB']]){
  const page=await open(scenario,{lang}),catalog=lang==='it-IT'?IT:EN;
  try{
   if(scenario==='protected'){await page.locator('input[name=unlock]').fill(require('./gui_preview/runtime.cjs').PASSWORD);await page.locator('.definitive-access button.primary').click();}
   await page.waitForFunction(async()=>!(await import('/ui.js')).operation.busy&&!document.body.classList.contains('definitive-locked'));
   await page.locator('[data-view=settings]').click();const avatar=page.locator('.profile-settings-avatar'),remove=page.locator('[data-profile-avatar-remove]');
   await choose(page,avatar,png('confirmation.png',64,64));await expect(remove).toBeEnabled();
   const before=await page.runtime.control('ORACLE','oracle'),src=await avatar.locator('img').getAttribute('src');
   const writes=()=>page.observed.calls.filter(call=>call.method==='POST'&&call.path==='/api/profile/avatar').length,count=writes();
   for(const cancel of ['button','escape','close']){
    await remove.click();await expect(page.locator('#delete-confirm-dialog')).toBeVisible();
    await expect(page.locator('#delete-confirm-title')).toHaveText(catalog['profiles.avatar.remove']);
    await expect(page.locator('#accept-delete-confirm')).toHaveText(catalog['profiles.avatar.remove']);await expect(page.locator('#accept-delete-confirm')).toHaveClass(/danger-action/);
    if(cancel==='button')await page.locator('#cancel-delete-confirm').click();
    else if(cancel==='escape')await page.keyboard.press('Escape');
    else await page.locator('#delete-confirm-dialog .icon-button').click();
    await expect(page.locator('#delete-confirm-dialog')).toBeHidden();await expect(remove).toBeEnabled();await expect(remove).toBeFocused();
    await expect(avatar.locator('img')).toHaveAttribute('src',src);assert.equal(writes(),count);
    assert.deepEqual(await page.runtime.control('ORACLE','oracle'),before);
   }
   await remove.click();await page.locator('#accept-delete-confirm').click();
   await expect(avatar.locator('img')).toHaveCount(0);await expect(remove).toHaveCount(0);assert.equal(writes(),count+1);
  }finally{await page.close();}
 }
});
