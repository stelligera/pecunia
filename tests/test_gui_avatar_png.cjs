"use strict";
// Avatar pixel oracles are independent of the real profile writer;
// assertions also forbid unrelated financial writes.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),zlib=require('node:zlib');
const {test}=require('node:test');
const {expect}=require('playwright/test');
const suite=require('./gui_preview/contract.cjs').createSuite('avatar-png');
const {results,out}=suite,allErrors=[];
fs.mkdirSync(out('avatar-png-output'),{recursive:true});
const IT=JSON.parse(fs.readFileSync('web/locales/it-IT.json','utf8')),EN=JSON.parse(fs.readFileSync('web/locales/en-GB.json','utf8'));
async function open(scenario,options={}){
  const page=await suite.open(scenario,{...options,beforeVisit:async page=>page.addInitScript(()=>{
    window.__blobs=[];const original=URL.createObjectURL;
    URL.createObjectURL=blob=>{const url=original(blob);__blobs.push({url,blob});return url;};
    // Count image decodes: settled is incremented before the awaiting code resumes (see decodesSettled).
    window.__decodes={started:0,settled:0};const decode=window.createImageBitmap;
    window.createImageBitmap=(...args)=>{__decodes.started++;return decode.call(window,...args).finally(()=>{__decodes.settled++;});};
  })});
  page.financialWrites=[];page.on('request',request=>{const path=new URL(request.url()).pathname;
    if(request.method()==='POST'&&/^\/api\/(transactions|transfers|plans|settings|imports\/confirm)/.test(path))page.financialWrites.push(path);
  });
  allErrors.push(page.errors);return page;
}
const shot=(page,name)=>suite.shot(page,name);
// Synthetic fixtures
function chunk(type, data) {
  const head = Buffer.alloc(8); head.writeUInt32BE(data.length, 0); head.write(type, 4, "latin1");
  const crc = Buffer.alloc(4); crc.writeUInt32BE(zlib.crc32(Buffer.concat([Buffer.from(type, "latin1"), data])) >>> 0, 0);
  return Buffer.concat([head, data, crc]);
}
function makePng(w, h, pixel, extra = []) {   // RGBA, 8 bit; pixel(x, y) -> [r, g, b, a]
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 6;
  const raw = Buffer.alloc((w * 4 + 1) * h);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) raw.set(pixel(x, y), y * (w * 4 + 1) + 1 + x * 4);
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", ihdr), ...extra, chunk("IDAT", zlib.deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}
function pngInfo(bytes) {   // structure of a PNG for the checks of this test only (not a product validator)
  const b = Buffer.from(bytes), chunks = [];
  const signature = b.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]));
  for (let at = 8; at + 8 <= b.length;) { const len = b.readUInt32BE(at); chunks.push(b.toString("latin1", at + 4, at + 8)); at += 12 + len; }
  return { signature, width: b.readUInt32BE(16), height: b.readUInt32BE(20), bit_depth: b[24], color_type: b[25], chunks, size: b.length };
}
function withExif(jpeg, orientation) {   // APP1 "Exif" segment with one Orientation tag, inserted after SOI (synthetic)
  const tiff = Buffer.from([0x4d, 0x4d, 0, 42, 0, 0, 0, 8, 0, 1, 0x01, 0x12, 0, 3, 0, 0, 0, 1, 0, orientation, 0, 0, 0, 0, 0, 0]);
  const body = Buffer.concat([Buffer.from("Exif\0\0", "latin1"), tiff]);
  const head = Buffer.from([0xff, 0xe1, 0, 0]); head.writeUInt16BE(body.length + 2, 2);
  return Buffer.concat([jpeg.subarray(0, 2), head, body, jpeg.subarray(2)]);
}
const halves = (w) => (x) => x < w / 2 ? [220, 30, 30, 255] : [30, 30, 220, 255];   // red left, blue right
const file = (name, mimeType, buffer) => ({ name, mimeType, buffer });

async function jpeg(page, w, h) {   // the browser encodes a synthetic two-colour JPEG
  const bytes = await page.evaluate(async ([w, h]) => { const c = new OffscreenCanvas(w, h), x = c.getContext("2d");
    x.fillStyle = "rgb(220,30,30)"; x.fillRect(0, 0, w / 2, h); x.fillStyle = "rgb(30,30,220)"; x.fillRect(w / 2, 0, w / 2, h);
    return [...new Uint8Array(await (await c.convertToBlob({ type: "image/jpeg", quality: 0.95 })).arrayBuffer())]; }, [w, h]);
  return Buffer.from(bytes);
}
async function applyCrop(page){
  const editor=page.locator('dialog[open]').filter({has:page.locator('.avatar-crop')});
  await require('playwright/test').expect(editor).toBeVisible();
  await editor.locator('button.primary').click();
}
// The conversion has produced a new PNG and an avatar shows it.
const showsNewPng = (page, before) => page.waitForFunction(n=>window.__blobs.length>n&&[...document.querySelectorAll('.definitive-avatar img')].some(img=>img.getAttribute('src')===window.__blobs.at(-1).url),before);
// Every image decode started by the page has ended; the code awaiting it ran in the same microtask checkpoint,
// before this polling task, so a late result of an earlier choice would already be visible.
const decodesSettled = (page) => page.waitForFunction(() => window.__decodes.settled === window.__decodes.started);
// A cancelled chooser (no file) is handled synchronously by the change listener, if the input fires one. A listener
// added now on the same input runs after the application's listener: the flag it sets means the event was handled.
// waitForFunction bounds the wait with the page timeout and fails with a diagnostic if neither event arrives.
async function cancelChooser(page, chooser) {
  await chooser.element().evaluate((input) => { window.__chooserSettled = null;
    for (const type of ["change", "cancel"]) input.addEventListener(type, () => { window.__chooserSettled = type; }, { once: true }); });
  await chooser.setFiles([]);
  await page.waitForFunction(() => window.__chooserSettled !== null);
}
async function choose(page, button, files, { refusedAt = null } = {}) {
  const before = await page.evaluate(() => window.__blobs.length);
  const [chooser] = await Promise.all([page.waitForEvent("filechooser"), button.click()]);
  if (refusedAt) {
    // A refused file produces no PNG: its handling ends by writing the error alert, even with the same text as
    // before (setting textContent always replaces the child nodes). The observer is registered before the file and
    // disconnects itself at the first write; waitForFunction bounds the wait with the page timeout.
    await refusedAt.evaluate((alert) => { window.__alertWritten = false;
      const observer = new MutationObserver(() => { observer.disconnect(); window.__alertWritten = true; });
      observer.observe(alert, { childList: true }); });
    await chooser.setFiles(files);
    await page.waitForFunction(() => window.__alertWritten === true);
    return before;
  }
  await chooser.setFiles(files);
  await applyCrop(page);
  await showsNewPng(page, before);
  return before;
}
// Bytes and a few pixels of the image the avatar button currently shows (the object URL it uses).
async function shown(page, button) {
  return button.evaluate(async (b) => {
    const img = b.querySelector("img"); if (!img) return null;
    const entry = window.__blobs.find((e) => e.url === img.getAttribute("src")); if (!entry) return { src_known: false };
    const bitmap = await createImageBitmap(entry.blob), c = new OffscreenCanvas(bitmap.width, bitmap.height), x = c.getContext("2d");
    x.drawImage(bitmap, 0, 0); const at = (px, py) => [...x.getImageData(Math.min(bitmap.width - 1, px), Math.min(bitmap.height - 1, py), 1, 1).data];
    return { src_known: true, type: entry.blob.type, bytes: [...new Uint8Array(await entry.blob.arrayBuffer())], decoded: [bitmap.width, bitmap.height],
      top_left: at(1, 1), bottom_right: at(bitmap.width - 2, bitmap.height - 2), top_right: at(bitmap.width - 2, 1), bottom_left: at(1, bitmap.height - 2) };
  });
}
const summary = (s) => s && s.bytes ? { type: s.type, ...pngInfo(s.bytes), decoded: s.decoded, top_left: s.top_left, bottom_right: s.bottom_right,
  top_right: s.top_right, bottom_left: s.bottom_left } : s;
const save = (name, s) => { if (s?.bytes) fs.writeFileSync(out(path.join("avatar-png-output", name + ".png")), Buffer.from(s.bytes)); };
const META = ["eXIf", "tEXt", "iTXt", "zTXt"];
async function openProfilePanel(page) { await suite.view(page, "settings"); return page.locator(".profile-settings-avatar"); }


test("Profile creation: a JPEG becomes a real PNG of at most 512 px, shown as the avatar; keyboard opens the chooser", async () => {
  const page = await open("multiple");
  const r = {};
  await page.getByRole("button", { name: IT["profiles.create.title"] }).first().click();
  const dialog = page.locator("dialog[open]").last(), button = dialog.locator(".definitive-avatar");
  r.input = { accept: await dialog.locator('input[type="file"]').getAttribute("accept"), hidden: await dialog.locator('input[type="file"]').isHidden(),
    label: await button.getAttribute("aria-label") };
  const source = await jpeg(page, 1024, 512);
  await button.focus(); r.focused = await page.evaluate(() => document.activeElement?.getAttribute("aria-label"));
  const [chooser] = await Promise.all([page.waitForEvent("filechooser"), button.press("Enter")]);   // keyboard path
  await chooser.setFiles(file("synthetic-1024x512.jpg", "image/jpeg", source)); await applyCrop(page); await page.waitForFunction(() => window.__blobs.length > 0);
  const s = await shown(page, button); save("create-jpeg-1024x512", s);
  r.out = summary(s);
  r.blob_types = await page.evaluate(() => [...new Set(window.__blobs.map((e) => e.blob.type))]);
  await shot(page, "avatar-create-avatar-it");
  r.errors = page.errors; r.financial_writes = page.financialWrites;
  await page.close();
  results.create = r;
  assert.deepEqual(r.input, { accept: "image/png,image/jpeg", hidden: true, label: IT["profiles.avatar.choose"] });
  assert.equal(r.focused, IT["profiles.avatar.choose"], "the avatar button takes the keyboard focus");
  assert.equal(r.out.src_known ?? true, true);
  assert.deepEqual([r.out.type, r.out.signature, r.out.width, r.out.height, r.out.bit_depth], ["image/png", true, 512, 512, 8]);
  assert.deepEqual(r.out.decoded, [512, 512]); assert.ok(r.out.size <= 2 * 1024 * 1024);
  assert.ok(!r.out.chunks.some((c) => META.includes(c)), r.out.chunks.join(","));
  assert.deepEqual(r.blob_types, ["image/png"], "the original JPEG is never turned into the avatar URL");
  assert.deepEqual(r.errors, []); assert.deepEqual(r.financial_writes, []);
});

test("Sizes: square crop without upscaling, 512 px maximum, transparency kept", async () => {
  const page = await open("plain");
  const button = await openProfilePanel(page);
  const r = {};
  const cases = [["small-40x20", 40, 20, halves(40)], ["edge-512x300", 512, 300, halves(512)], ["wide-2048x10", 2048, 10, halves(2048)],
    ["tall-600x2048", 600, 2048, halves(600)], ["alpha-64x64", 64, 64, (x) => x < 32 ? [0, 0, 0, 0] : [30, 200, 30, 255]]];
  for (const [name, w, h, pixel] of cases) {
    await choose(page, button, file(name + ".png", "image/png", makePng(w, h, (x, y) => pixel(x, y))));
    const s = await shown(page, button); save("size-" + name, s); r[name] = summary(s);
  }
  r.trigger = await page.locator("#definitive-profile-trigger img").getAttribute("src") === await button.locator("img").getAttribute("src");
  r.status = await page.locator(".definitive-profile-identity [role=alert]").innerText();
  await shot(page, "avatar-profile-panel-it");
  r.errors = page.errors; r.financial_writes = page.financialWrites;
  await page.close();
  results.sizes = r;
  const dims = Object.fromEntries(Object.entries(r).filter(([, v]) => v?.width).map(([k, v]) => [k, [v.width, v.height]]));
  assert.deepEqual(dims, { "small-40x20": [20, 20], "edge-512x300": [300, 300], "wide-2048x10": [10, 10], "tall-600x2048": [512, 512], "alpha-64x64": [64, 64] });
  for (const [k, v] of Object.entries(r)) if (v?.width) { assert.equal(v.signature, true, k); assert.equal(v.bit_depth, 8, k); assert.equal(v.type, "image/png", k); }
  assert.equal(r["alpha-64x64"].top_left[3], 0, "transparent half stays transparent"); assert.equal(r["alpha-64x64"].top_right[3], 255);
  assert.ok(r["small-40x20"].top_left[0] > 150 && r["small-40x20"].top_right[2] > 150, "content kept, no crop");
  assert.equal(r.trigger, true, "the header avatar uses the same PNG"); assert.equal(r.status.trim(), "");
  assert.deepEqual(r.errors, []); assert.deepEqual(r.financial_writes, []);
});

test("EXIF orientation applied by the browser; metadata chunks of the original not carried over", async () => {
  const page = await open("plain");
  const button = await openProfilePanel(page);
  const r = {};
  const base = await jpeg(page, 40, 20);   // stored: red left, blue right
  for (const [name, orientation] of [["orientation-1", 1], ["orientation-6", 6]]) {
    await choose(page, button, file(name + ".jpg", "image/jpeg", withExif(base, orientation)));
    const s = await shown(page, button); save(name, s); r[name] = summary(s);
  }
  const meta = [chunk("tEXt", Buffer.from("Comment\0SINTETICO-AVATAR", "latin1")), chunk("iTXt", Buffer.from("Title\0\0\0\0\0SINTETICO", "latin1")),
    chunk("zTXt", Buffer.concat([Buffer.from("Note\0\0", "latin1"), zlib.deflateSync(Buffer.from("SINTETICO"))])),
    chunk("eXIf", withExif(Buffer.from([0xff, 0xd8, 0xff, 0xd9]), 1).subarray(10, 36))];
  const source = makePng(32, 32, halves(32), meta);
  r.source_chunks = pngInfo(source).chunks;
  await choose(page, button, file("metadata.png", "image/png", source));
  const s = await shown(page, button); save("metadata", s); r.metadata = summary(s);
  r.errors = page.errors; r.financial_writes = page.financialWrites;
  await page.close();
  results.orientation_metadata = r;
  const o1 = r["orientation-1"], o6 = r["orientation-6"];
  assert.deepEqual([o1.width, o1.height], [20, 20]); assert.ok(o1.top_left[0] > 150 && o1.top_right[2] > 150, "orientation 1: red left, blue right");
  assert.deepEqual([o6.width, o6.height], [20, 20], "orientation 6: rotated");
  assert.ok(o6.top_left[0] > 150 && o6.bottom_left[2] > 150, "orientation 6: red on top, blue at the bottom (90° clockwise)");
  for (const v of [o1, o6]) assert.ok(!v.chunks.some((c) => META.includes(c)), v.chunks.join(","));
  assert.ok(META.every((c) => r.source_chunks.includes(c)), "fixture carries the four metadata chunks");
  assert.ok(!r.metadata.chunks.some((c) => META.includes(c)), r.metadata.chunks.join(","));
  assert.deepEqual([r.metadata.width, r.metadata.height, r.metadata.signature], [32, 32, true]);
  assert.deepEqual(r.errors, []); assert.deepEqual(r.financial_writes, []);
});

test("Errors: empty, corrupt, wrong type, over 2 MiB or 2048 px; the current avatar stays and a new choice still works", async () => {
  const page = await open("plain");
  const button = await openProfilePanel(page);
  const r = {};
  await choose(page, button, file("valid.png", "image/png", makePng(100, 50, halves(100))));
  const valid = await button.locator("img").getAttribute("src");
  const status = page.locator(".definitive-profile-identity [role=alert]");
  const big = Buffer.concat([makePng(1, 1, () => [0, 0, 0, 255]), Buffer.alloc(2 * 1024 * 1024)]);
  for (const [name, f] of [["empty", file("empty.png", "image/png", Buffer.alloc(0))],
    ["corrupt", file("corrupt.png", "image/png", Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), Buffer.from("not an image")]))],
    ["gif", file("image.gif", "image/gif", Buffer.from("GIF89a", "latin1"))],
    ["over-2MiB", file("big.png", "image/png", big)],
    ["over-2048", file("wide.png", "image/png", makePng(2049, 4, () => [10, 10, 10, 255]))]]) {
    await choose(page, button, f, { refusedAt: status });
    r[name] = { message: (await status.innerText()).trim(), kept: (await button.locator("img").getAttribute("src")) === valid,
      header_kept: (await page.locator("#definitive-profile-trigger img").getAttribute("src")) === valid };
  }
  await shot(page, "avatar-error-it");
  await choose(page, button, file("again.png", "image/png", makePng(30, 30, halves(30))));
  const s = await shown(page, button); r.after = summary(s); r.after_message = (await status.innerText()).trim();
  r.errors = page.errors; r.financial_writes = page.financialWrites;
  await page.close();
  results.errors = r;
  for (const k of ["empty", "corrupt", "gif", "over-2MiB", "over-2048"]) assert.deepEqual(r[k], { message: IT["errors.profile.avatar_invalid"], kept: true, header_kept: true }, k);
  assert.deepEqual([r.after.width, r.after.height, r.after.type], [30, 30, "image/png"]); assert.equal(r.after_message, "");
  assert.deepEqual(r.errors, []); assert.deepEqual(r.financial_writes, []);
});

test("State: quick successive choices, cancelled chooser, form closed while converting: no stale result replaces the avatar", async () => {
  const r = {};
  const page = await open("plain");
  const button = await openProfilePanel(page);
  // a slow large image followed at once by a small one: the small one must win
  const large = makePng(2048, 2048, (x, y) => [x & 255, y & 255, 128, 255]);
  const blobsBefore = await page.evaluate(() => window.__blobs.length);
  const [chooser1] = await Promise.all([page.waitForEvent("filechooser"), button.click()]); await chooser1.setFiles(file("large.png", "image/png", large));
  await page.locator("input[name=avatar]").setInputFiles(file("small.png", "image/png", makePng(20, 10, halves(20)))); await applyCrop(page);
  await showsNewPng(page, blobsBefore);   // the small image is shown...
  await decodesSettled(page);             // ...and the decode of the large one has ended too
  r.race = summary(await shown(page, button));
  const chosen = await button.locator("img").getAttribute("src");
  const [chooser3] = await Promise.all([page.waitForEvent("filechooser"), button.click()]); await cancelChooser(page, chooser3);
  r.cancel_kept = (await button.locator("img").getAttribute("src")) === chosen;
  r.errors = page.errors; r.financial_writes = page.financialWrites;
  await page.close();
  // creation dialog closed while the conversion runs: nothing is applied afterwards, no error
  const create = await open("multiple");
  await create.getByRole("button", { name: IT["profiles.create.title"] }).first().click();
  const dialog = create.locator("dialog[open]").last(), creation = await dialog.elementHandle();
  const blobs = await create.evaluate(() => window.__blobs.length);
  const [chooser4] = await Promise.all([create.waitForEvent("filechooser"), dialog.locator(".definitive-avatar").click()]);
  await chooser4.setFiles(file("large.png", "image/png", large)); await create.keyboard.press("Escape"); await create.keyboard.press("Escape");
  // modal() detaches the dialog in its first close listener; the listener of the form that drops the draft runs in the same dispatch.
  await create.waitForFunction((element) => !element.isConnected, creation);
  await decodesSettled(create);   // the decode of the large image has ended, and with it any late result
  r.closed = { dialogs: await create.locator("dialog[open]").count(), new_urls: (await create.evaluate(() => window.__blobs.length)) - blobs,
    access_avatar_img: await create.locator(".definitive-access .definitive-avatar img").count() };
  r.create_errors = create.errors; r.create_financial_writes = create.financialWrites;
  await create.close();
  results.state = r;
  assert.deepEqual([r.race.width, r.race.height], [10, 10], "the latest choice wins");
  assert.equal(r.cancel_kept, true);
  assert.deepEqual(r.closed, { dialogs: 0, new_urls: 0, access_avatar_img: 0 });
  assert.deepEqual(r.errors, []); assert.deepEqual(r.financial_writes, []); assert.deepEqual(r.create_errors, []); assert.deepEqual(r.create_financial_writes, []);
});

test("English, dark theme, 390 and 320 px: avatar and its error in the creation dialog", async () => {
  const r = {};
  for (const width of [390, 320]) {
    const page = await open("multiple", { lang: "en-GB", scheme: "dark", width, height: 844 });
    await page.getByRole("button", { name: EN["profiles.create.title"] }).first().click();
    const dialog = page.locator("dialog[open]").last(), button = dialog.locator(".definitive-avatar");
    await choose(page, button, file("valid.png", "image/png", makePng(700, 350, halves(700))));
    const s = summary(await shown(page, button));
    await choose(page, button, file("image.gif", "image/gif", Buffer.from("GIF89a", "latin1")), { refusedAt: dialog.locator("form [role=alert]").first() });   // the error alert of the creation form
    r[width] = { out: [s.width, s.height, s.type], alert: (await dialog.locator('[role="alert"]:not([hidden])').innerText()).trim(),
      box: await dialog.boundingBox(), overflow: await dialog.evaluate((d) => { const c = d.querySelector(".dialog-scroll"); return c.scrollWidth - c.clientWidth; }),
      theme: await page.evaluate(() => document.documentElement.dataset.theme), diagnostics: await page.evaluate(async()=> (await import('/i18n.js')).I18n.diagnostics()), errors: page.errors, financial_writes: page.financialWrites };
    await shot(page, `avatar-create-en-dark-${width}`);
    await page.close();
  }
  results.EN_dark = r;
  for (const [width, s] of Object.entries(r)) {
    assert.deepEqual(s.out, [350, 350, "image/png"]); assert.equal(s.alert, EN["errors.profile.avatar_invalid"]); assert.equal(s.theme, "dark");
    assert.ok(s.box.x >= 0 && s.box.x + s.box.width <= Number(width) + 0.5, width + " " + JSON.stringify(s.box)); assert.ok(s.overflow <= 1);
    assert.deepEqual(s.diagnostics, []); assert.deepEqual(s.errors, []); assert.deepEqual(s.financial_writes, []);
  }
});



test("No JavaScript or CSP errors across avatar PNG workflows", () => {
  results.errors = allErrors.flat();
  assert.deepEqual(allErrors.flat(), []);
});
