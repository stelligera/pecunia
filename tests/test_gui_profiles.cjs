/* Password and profile contracts use ES modules and the real synthetic runtime. */
'use strict';
const assert = require('node:assert/strict');
const {test, before, after} = require('node:test');
const {readFileSync, readdirSync} = require('node:fs');
const {createHash} = require('node:crypto');
const {join, dirname} = require('node:path');
const {chromium, expect} = require('playwright/test');
const {visit, start, watch, api, ready, assertClean, overflow} = require('./gui_preview/runtime.cjs');

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });
const cases = JSON.parse(readFileSync('tests/password_rule_cases.json', 'utf8'));
const units = value => Array.from({length: value.length}, (_, index) => value.charCodeAt(index));

const E = "é";
const CORPUS = [["len7", "abcdefg", 0], ["len8", "abcdefgh", 1], ["len64", "a".repeat(64), 1], ["len65", "a".repeat(65), 0],
  ["e_combining_x8", E.repeat(8), 1], ["angstrom", "Å".repeat(8), 1], ["hangul_jamo", "각".repeat(8), 1],
  ["emoji_x8", "\u{1F600}".repeat(8), 0], ["emoji_x64", "\u{1F600}".repeat(64), 0], ["emoji_x65", "\u{1F600}".repeat(65), 0],
  ["zwj_family_abc", "\u{1F468}‍\u{1F469}‍\u{1F467}abc", 0], ["flags_x4", "\u{1F1EE}\u{1F1F9}".repeat(4), 0],
  ["quotes_backslash", "it's\"\\x'z", 1], ["non_ascii", "pässwörd", 1], ["decomposed_66_to_33", E.repeat(33), 1],
  ["tab", "abcd\tefgh", 0], ["newline", "abcd\nefgh", 0], ["space", "abcd efgh", 0], ["nbsp", "abcd efgh", 0],
  ["em_space", "abcd efgh", 0], ["ideographic_space", "abcd　efgh", 0], ["line_separator", "abcd efgh", 0],
  ["nul", "abcd\x00efgh", 0], ["bel", "abcd\x07efgh", 0], ["del", "abcd\x7fefgh", 0], ["nel", "abcd\x85efgh", 0], ["fs_1c", "abcd\x1cefgh", 0],
  ["zwsp_cf", "abcd​efgh", 0], ["bom_cf", "abcd﻿efgh", 0], ["mongolian_vs_cf", "abcd᠎efgh", 0], ["rlo_cf", "abcd‮efgh", 0],
  ["zwnj_allowed", "abcd‌efgh", 1], ["zwj_allowed", "abcd‍efgh", 1], ["private_use", "abcdefgh", 1],
  ["copyright_dual_use", "abcdefg©", 0], ["heart_text_default", "abcdefg❤", 0], ["keycap_without_vs16", "abcdefg1⃣", 0],
  ["lone_surrogate_js_value", "abcd\ud800efgh", 0]];


function frozenRanges(file, start, end) {
  const source = readFileSync(file, 'utf8'), offset = source.indexOf(start);
  assert.notEqual(offset, -1, file + ' frozen policy');
  const body = source.slice(offset + start.length, source.indexOf(end, offset + start.length));
  const numbers = [...body.matchAll(/0x[0-9a-f]+/gi)].map(match => Number(match[0]));
  assert.equal(numbers.length % 2, 0);
  return Array.from({length: numbers.length / 2}, (_, index) => numbers.slice(index * 2, index * 2 + 2));
}

function emojiRanges() {
  const ascii = new Set([0x23,0x2a,0x30,0x31,0x32,0x33,0x34,0x35,0x36,0x37,0x38,0x39]);
  const ranges = []; let first = -1;
  for (let point = 0; point <= 0x110000; point++) {
    const emoji = point <= 0x10ffff && !(point >= 0xd800 && point <= 0xdfff) && !ascii.has(point) && /^\p{Emoji}$/u.test(String.fromCodePoint(point));
    if (emoji && first < 0) first = point;
    if (!emoji && first >= 0) { ranges.push([first, point - 1]); first = -1; }
  }
  return ranges;
}

function refusedCharacters() {
  const refused = [];
  for (let point = 0; point < 0x110000; point++) {
    if (point >= 0xd800 && point <= 0xdfff) continue;
    const character = String.fromCodePoint(point);
    if (/\p{White_Space}/u.test(character) || /\p{Cc}/u.test(character) || (/\p{Cf}/u.test(character) && point !== 0x200c && point !== 0x200d)) refused.push(point);
  }
  return refused;
}

test('ES password policy, frozen Unicode lists and all shared engine cases agree in Chromium', async () => {
  assert.equal(process.versions.unicode, '17.0', 'Review a Unicode/toolchain change before accepting new policy data');
  const expected = emojiRanges();
  assert.deepEqual(frozenRanges('web/profiles.js', 'const PASSWORD_EMOJI_RANGES=[', '];'), expected);
  assert.deepEqual(frozenRanges('pecunia/storage.py', 'PASSWORD_EMOJI_RANGES = (', '\n)'), expected);
  assert.match(readFileSync('web/profiles.js', 'utf8'), /const PASSWORD_EMOJI_COMPONENTS=\[0xFE0F,0x20E3\];/);
  assert.match(readFileSync('pecunia/storage.py', 'utf8'), /PASSWORD_EMOJI_COMPONENTS = \(0xFE0F, 0x20E3\)/);
  const view = await visit(browser, {scenario: 'empty'});
  try {
    const results = await view.page.evaluate(async table => {
      const {passwordProblem} = await import('/profiles.js');
      const text = value => String.fromCharCode(...value);
      const reasons = {'profiles.password.length':['length'], 'profiles.password.no_spaces':['space'], 'profiles.password.invalid_characters':['surrogate','control','format'], 'profiles.password.no_emoji':['emoji']};
      return table.filter(item => {
        const key = passwordProblem(text(item.value));
        return item.accept ? key !== null || text(item.value).normalize('NFC') !== text(item.nfc) : !reasons[key]?.includes(item.reason);
      }).map(item => item.id);
    }, cases.map(item => ({...item, value: units(item.value), nfc: item.accept ? units(item.nfc) : null})));
    assert.deepEqual(results, []);
    assert.equal(await view.page.evaluate(async () => (await import('/profiles.js')).passwordProblem('abcdefg' + String.fromCodePoint(0xa9))), 'profiles.password.no_emoji');
    assert.deepEqual(await view.page.evaluate(refusedCharacters), refusedCharacters(), 'Node/Chromium White_Space, Cc and Cf parity');
    await assertClean(view.page, view.observed);
  } finally { await view.close(); }
});

test('Password validation retains focus, error associations, informative strength and no unconfirmed write', async () => {
  const view = await visit(browser, {scenario: 'empty'}), {page, observed} = view;
  // Only the final create response is injected. The actual UI, transport and
  // admission run normally. A refusal prevents this corpus from creating profiles.
  let submissions = 0;
  await page.route('**/api/public/profiles/create', async route => {
    submissions++;
    await route.fulfill({status: 400, contentType: 'application/json', body: JSON.stringify({error: {code: 'data.invalid', params: {}}})});
  });
  observed.expectHttpFailure('/api/public/profiles/create', 400);
  try {
    const form = page.locator('.definitive-access form'), password = form.locator('input[name=password]'), confirmation = form.locator('input[name=confirmation]');
    await form.locator('input[name=name]').fill('Synthetic policy validation');
    await form.locator('input[name=protect]').check();
    let accepted = 0;
    for (const [id, value, accept] of CORPUS) {
      const item = {id, value, accept: Boolean(accept)};
      // The pure password-policy test keeps every UTF-16 code unit. These DOM checks use
      // the browser insertion path for the same password corpus.
      for (const input of [password, confirmation]) {
        await input.fill('');
        await input.focus();
        if (!item.value.isWellFormed()) await input.evaluate((node, value) => { node.value = String.fromCharCode(...value); node.dispatchEvent(new Event('input', {bubbles: true})); }, units(item.value));
        else await page.keyboard.insertText(item.value);
      }
      const strength = Number(await form.locator('.password-strength').getAttribute('aria-valuenow'));
      const draft=await password.inputValue();
      await form.locator('button.primary').click();
      if (item.accept) {
        accepted++;
        await expect.poll(() => submissions, {message: item.id + ' accepted by the frontend policy'}).toBe(accepted);
        await expect(form.locator('button.primary')).toBeEnabled();
        assert.ok(strength > 0, item.id + ' informative strength');
      } else {
        await expect(password).toHaveAttribute('aria-invalid', 'true');
        await expect(password).toBeFocused();
        const association = await password.evaluate(input => {
          const ids = (input.getAttribute('aria-describedby') || '').split(/\s+/);
          return ids.some(id => { const alert = document.getElementById(id); return alert?.getAttribute('role') === 'alert' && !alert.hidden && alert.textContent.trim(); });
        });
        assert.equal(association, true, item.id + ' visible associated error');
        assert.equal(submissions, accepted, item.id + ' no create request');
      }
      if (item.accept) { await expect(password).toHaveValue(''); await expect(confirmation).toHaveValue(''); }
      else assert.equal(await password.evaluate((input,expected)=>input.value===expected,draft),true,item.id+' invalid draft retained');
    }
    await password.fill('Synthetic-Strong-Password!42'); await confirmation.fill('Different-Password!42');
    await expect(form.locator('.password-strength')).toHaveAttribute('aria-valuenow','4');
    await form.locator('button.primary').click(); await expect(confirmation).toHaveAttribute('aria-invalid', 'true'); await expect(confirmation).toBeFocused();
    assert.equal(submissions, accepted, 'Mismatch never reaches the writer');
    const bootstrap = await api(page, observed.credentials, '/api/public/bootstrap', undefined, {publicCall: true});
    assert.equal(bootstrap.status, 200); assert.deepEqual(bootstrap.body.profiles, [], 'No corpus profile persisted');
    await assertClean(page, observed);
  } finally { await view.close(); }
});

test('Approved password hints remain localised and usable at 320 px and CSS zoom 200%', async () => {
  for (const language of ['it-IT','en-GB']) {
    const view = await visit(browser, {scenario: 'empty', language, theme: 'dark', width: 320, height: 800});
    try {
      await view.page.locator('input[name=protect]').check();
      await expect(view.page.locator('html')).toHaveAttribute('lang', language);
      await expect(view.page.locator('html')).toHaveAttribute('data-theme', 'dark');
      await view.page.locator('input[name=password]').fill('Synthetic-Strong-Password!42');
      const strength = view.page.locator('.password-strength');
      await expect(strength).toHaveAttribute('aria-valuenow','4'); await overflow(view.page);
      await view.page.setViewportSize({width: 1280, height: 1000});
      await view.page.evaluate(() => { document.documentElement.style.zoom = '2'; });
      await overflow(view.page); await assertClean(view.page, view.observed);
    } finally { await view.close(); }
  }
});

test('Trusted wheel admits activity; synthetic wheel and scroll do not', async () => {
  const {PASSWORD, INSTANT} = require('./gui_preview/runtime.cjs');
  const view = await visit(browser, {scenario:'protected'}), {page, observed, runtime} = view;
  try {
    await page.locator('input[name=unlock]').fill(PASSWORD);
    await page.locator('.definitive-access button.primary').click();
    await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
    await runtime.control('ADVANCE 61', 'advanced');
    await page.clock.setFixedTime(new Date(Date.parse(INSTANT) + 61_000));
    const activity = () => observed.calls.filter(call => call.path === '/api/session/activity').length;
    const before = activity();
    assert.equal(await page.evaluate(() => {
      const event = new WheelEvent('wheel', {bubbles:true,deltaY:300});
      document.body.dispatchEvent(event); scrollTo(0,200); return event.isTrusted;
    }), false);
    assert.equal(activity(), before, 'Synthetic events never admit activity');
    const admitted = page.waitForResponse(response => response.url().endsWith('/api/session/activity'));
    await page.mouse.move(700,400); await page.mouse.wheel(0,300);
    await expect.poll(activity, {message:'A trusted wheel gesture admits engine activity'}).toBe(before + 1);
    assert.equal((await admitted).status(), 200);
    await page.mouse.wheel(0,-200);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(activity(), before + 1, 'Trusted wheel shares the existing throttling');
    await runtime.control('ADVANCE 901', 'advanced');
    await page.clock.setFixedTime(new Date(Date.parse(INSTANT) + 962_000));
    await page.mouse.wheel(0,300);
    await expect(page.locator('body')).toHaveClass(/definitive-locked/);
    assert.equal(activity(), before + 1, 'Wheel after expiry does not renew or unlock the session');
    await page.mouse.wheel(0,-200);
    await expect(page.locator('.definitive-access input[name=unlock]')).toBeVisible();
    assert.equal(activity(), before + 1);
    await assertClean(page, observed);
  } finally { await view.close(); }
});

test('A prepared native import survives independent dialogs; context loss requires one cancellable consent', async () => {
  const view = await visit(browser, {scenario:'plain'}), {page, runtime, observed} = view;
  try {
    const before = await runtime.control('ORACLE', 'oracle');
    await page.locator('[data-view=import]').click();
    await page.locator('#import-file').setInputFiles({name:'synthetic.csv',mimeType:'text/csv',
      buffer:Buffer.from('Date;Description;Amount;Currency\n2026-11-20;Unsaved synthetic;12.34;EUR\n')});
    await expect(page.locator('#custom-mapping-panel')).toBeVisible();
    await page.selectOption('#custom-date-format','ymd'); await page.selectOption('#custom-decimal','dot');
    for (const [key,value] of Object.entries({date:'1',description:'2',amount:'3',currency:'4'})) await page.selectOption('#custom-map-'+key,value);
    await page.locator('#custom-preview').click();
    await expect(page.locator('#preview-panel')).toBeVisible();
    assert.equal(await page.evaluate(async()=>(await import('/imports.js')).hasPendingImport()),true);
    await page.locator('[data-view=settings]').click();
    await page.getByRole('button',{name:'Backup automatici',exact:true}).click();
    await expect(page.getByRole('dialog',{name:'Backup automatici'})).toBeVisible();
    await page.keyboard.press('Escape');
    await page.locator('[data-view=import]').click();
    await expect(page.locator('#preview-panel')).toContainText('Unsaved synthetic');
    await page.locator('[data-view=settings]').click();
    await page.getByRole('button',{name:'Cambia profilo',exact:true}).click();
    await expect(page.locator('#delete-confirm-dialog')).toBeVisible();
    await expect(page.locator('dialog[open]')).toHaveCount(1);
    await page.keyboard.press('Escape');
    await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
    assert.equal(await page.evaluate(async()=>(await import('/imports.js')).hasPendingImport()),true);
    assert.deepEqual(await runtime.control('ORACLE','oracle'),before,'No unconfirmed import is persisted');
    await page.getByRole('button',{name:'Cambia profilo',exact:true}).click();
    await page.locator('#accept-delete-confirm').click();
    await expect(page.locator('.definitive-access')).toBeVisible();
    assert.equal(await page.evaluate(async()=>(await import('/imports.js')).hasPendingImport()),false);
    assert.equal(observed.calls.some(call=>call.path==='/api/imports/confirm'),false);
    await assertClean(page,observed);
  } finally { await view.close(); }
});

test('Recovery sheets keep the new secret opt-in and ephemeral in create, protect and password-change flows',async()=>{
  const {PASSWORD}=require('./gui_preview/runtime.cjs');
  const catalogs=Object.fromEntries(['it-IT','en-GB'].map(code=>[code,JSON.parse(readFileSync('web/locales/'+code+'.json','utf8'))]));
  for(const mode of ['empty','plain','protected'])for(const language of ['it-IT','en-GB']){
    const view=await visit(browser,{scenario:mode,language,width:language==='en-GB'?390:1440,theme:language==='en-GB'?'dark':'light',beforeVisit:async page=>page.addInitScript(()=>{
      window.__printed=[];
      window.print=()=>{
        const sheet=document.querySelector('.recovery-sheet'),dialog=sheet.closest('dialog');
        const visible=element=>element.checkVisibility()&&getComputedStyle(element).visibility==='visible'&&element.getBoundingClientRect().width>0&&element.getBoundingClientRect().height>0;
        __printed.push({text:sheet.textContent,printing:document.documentElement.classList.contains('printing-recovery'),
          sheetVisible:visible(sheet),headingVisible:visible(sheet.querySelector('h3')),secretVisible:visible(sheet.querySelector('.recovery-password-value')),
          foreignVisible:[...document.body.children].some(element=>element!==dialog&&visible(element)),
          controlsVisible:[...dialog.querySelector('.dialog-scroll').children].some(element=>element!==sheet&&visible(element)),
          headerVisible:visible(dialog.querySelector('.dialog-header'))});
      };
    })});
    const {page,observed}=view,catalog=catalogs[language],secret=PASSWORD+'V2';
    try{
      if(mode==='protected'){
        await page.locator('input[name=unlock]').fill(PASSWORD);await page.locator('.definitive-access button.primary').click();
        await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
      }
      if(mode==='empty'){
        await page.locator('input[name=name]').fill('Synthetic recovery');await page.locator('input[name=protect]').check();
      }else{
        await page.locator('[data-view=settings]').click();
        await page.getByRole('button',{name:catalog[mode==='plain'?'profiles.protect.title':'profiles.password.change_title'],exact:true}).click();
      }
      const owner=mode==='empty'?page.locator('.definitive-access form'):page.locator('dialog[open] form');
      await expect(owner.locator('input[name=old]')).toHaveCount(mode==='protected'?1:0);
      if(mode==='protected')await expect(owner.locator('input[name=old]')).toHaveAttribute('autocomplete','current-password');
      await owner.locator('input[name=password]').fill(secret);await owner.locator('input[name=confirmation]').fill(secret);
      await page.getByRole('button',{name:catalog['profiles.recovery.create'],exact:true}).click();
      const sheet=page.locator('dialog[open]').last(),include=sheet.locator('input[name=include_password]');
      await expect(include).not.toBeChecked();assert.equal(await sheet.locator('.recovery-password-value').evaluate(element=>element.textContent===''),true);
      await page.emulateMedia({media:'print'});
      await sheet.getByRole('button',{name:catalog['profiles.recovery.print'],exact:true}).click();
      const printed=await page.evaluate(()=>({visible:__printed[0].sheetVisible,heading:__printed[0].headingVisible,foreign:__printed[0].foreignVisible,controls:__printed[0].controlsVisible,header:__printed[0].headerVisible}));
      assert.equal(printed.visible,true,'Recovery sheet must actually be visible in print media');
      assert.deepEqual(printed,{visible:true,heading:true,foreign:false,controls:false,header:false});
      assert.equal(await page.evaluate(secret=>__printed[0].text.includes(secret),secret),false);
      assert.equal(await page.evaluate(({title,name})=>__printed[0].text.includes(title)&&__printed[0].text.includes(name),{title:catalog['profiles.recovery.sheet_title'],name:mode==='empty'?'Synthetic recovery':mode==='protected'?'Bruno':'Alba'}),true);
      await include.check();assert.equal(await sheet.locator('.recovery-password-value').evaluate((element,secret)=>element.textContent===secret,secret),true);
      await sheet.getByRole('button',{name:catalog['profiles.recovery.print'],exact:true}).click();
      assert.equal(await page.evaluate(secret=>__printed[1].text.includes(secret),secret),true);
      assert.equal(await page.evaluate(()=>__printed[1].sheetVisible&&__printed[1].secretVisible&&!__printed[1].controlsVisible),true);
      assert.equal(await page.evaluate(()=>__printed.every(print=>print.printing)&&!document.documentElement.classList.contains('printing-recovery')),true);
      await include.uncheck();assert.equal(await sheet.locator('.recovery-password-value').evaluate(element=>element.textContent===''),true);
      await sheet.getByRole('button',{name:catalog['profiles.recovery.print'],exact:true}).click();
      assert.equal(await page.evaluate(secret=>__printed[2].text.includes(secret),secret),false);
      await page.emulateMedia({media:'screen'});
      await overflow(page);await page.keyboard.press('Escape');
      await expect(page.locator('.recovery-password-value')).toHaveCount(0);
      assert.equal(await page.evaluate(secret=>document.body.textContent.includes(secret),secret),false);
      assert.equal(await page.evaluate(secret=>JSON.stringify([localStorage,sessionStorage]).includes(secret),secret),false);
      assert.equal(observed.calls.some(call=>['/api/profile/protect','/api/profile/password','/api/public/profiles/create'].includes(call.path)),false);
      await page.getByRole('button',{name:catalog['profiles.recovery.create'],exact:true}).click();
      await expect(page.locator('dialog[open]').last().locator('input[name=include_password]')).not.toBeChecked();
      assert.equal(await page.locator('.recovery-password-value').evaluate(element=>element.textContent===''),true);
      await include.check();
      const cleaned=await sheet.evaluate(dialog=>{
        const value=dialog.querySelector('.recovery-password-value');
        dialog.close();return value.textContent==='';
      });
      assert.equal(cleaned,true,'Normal recovery close removes content synchronously in every consumer');
      await assertClean(page,observed);
    }finally{await view.close();}
  }
});

test('Audit: restore names use native Unicode limits and keep rejected drafts and original profiles intact', async () => {
  const view = await visit(browser,{scenario:'plain'}), {page,runtime,observed} = view;
  try {
    const initial = await runtime.control('ORACLE','oracle');
    const activeId = await page.evaluate(async ()=>(await import('/state.js')).native.profile.id);
    const profilesDirectory = join(runtime.directory,'profiles');
    const digest = path=>createHash('sha256').update(readFileSync(path)).digest('hex');
    const profileFiles = ()=>Object.fromEntries(readdirSync(profilesDirectory,{withFileTypes:true})
      .filter(entry=>entry.isFile()).map(entry=>[entry.name,digest(join(profilesDirectory,entry.name))]));
    const originals = profileFiles();
    await page.locator('[data-view=settings]').click();
    await page.getByRole('button',{name:'Crea backup',exact:true}).click();
    const downloading = page.waitForEvent('download');
    await page.locator('dialog[open] .primary').click();
    const archive = join(dirname(runtime.directory),'synthetic-restore.pecunia');
    await (await downloading).saveAs(archive);
    const archiveHash = digest(archive);
    const publicProfiles = async ()=>(await api(page,observed.credentials,'/api/public/bootstrap',undefined,{publicCall:true})).body.profiles;
    const putName = async (control,value)=>{
      await control.fill('');
      // Native keyboard input must exercise maxlength; never assign the DOM value.
      await control.pressSequentially(value);
      await expect(control).toHaveValue(value);
    };
    const submit = async dialog=>{
      const response = page.waitForResponse(r=>new URL(r.url()).pathname==='/api/public/backups/restore'&&r.request().method()==='POST');
      await dialog.locator('.primary').click();
      const received = await response;
      return {status:received.status(),body:await received.json()};
    };
    const names = [
      {typed:'\u{1f600}'.repeat(41)},
      {typed:'\u{1f600}'.repeat(80)},
      {typed:'\u{1f600}'.repeat(81),error:'data.invalid',corrected:'  Cafe\u0301  \u540d  ',expected:'Caf\u00e9  \u540d'},
      {typed:'Alba',error:'profile.name_conflict',corrected:'Synthetic corrected restore'}
    ];
    const createdIds = [];
    const opens = observed.calls.filter(call=>call.path==='/api/public/open').length;
    for (const sample of names) {
      await expect(page.locator('body')).toHaveJSProperty('inert',false);
      await page.locator('#definitive-profile').getByRole('button',{name:JSON.parse(readFileSync('web/locales/it-IT.json','utf8'))['backups.restore.action'],exact:true}).click();
      const dialog = page.locator('dialog[open]');
      await dialog.locator('input[name=backup_file]').setInputFiles(archive);
      const name = dialog.locator('input[name=restore_name]');
      await expect(name).toBeVisible();
      assert.ok((await name.inputValue()).length>0,'Native suggested name remains available');
      await putName(name,sample.typed);
      await dialog.locator('input[name=restore_consent]').check();
      const filesBefore = profileFiles(), profilesBefore = await publicProfiles();
      if (sample.error) {
        observed.expectHttpFailure('/api/public/backups/restore',409);
        const refused = await submit(dialog);
        assert.equal(refused.status,409);
        assert.equal(refused.body.outcome,'rejected');
        assert.equal(refused.body.error_code,sample.error);
        await expect(dialog.locator('[role=alert]')).toBeVisible();
        await expect(name).toHaveValue(sample.typed);
        assert.deepEqual(profileFiles(),filesBefore);
        assert.deepEqual(await publicProfiles(),profilesBefore);
        assert.deepEqual(await runtime.control('ORACLE','oracle'),initial);
        await putName(name,sample.corrected);
      }
      const saved = await submit(dialog);
      assert.equal(saved.status,200);
      assert.equal(saved.body.outcome,'completed');
      await expect(dialog).toHaveCount(0);
      const expected = sample.expected||sample.corrected||sample.typed;
      assert.equal(saved.body.profile.name,expected);
      assert.notEqual(saved.body.profile.id,activeId);
      assert.equal(createdIds.includes(saved.body.profile.id),false);
      createdIds.push(saved.body.profile.id);
      const entries = await publicProfiles();
      assert.equal(entries.length,profilesBefore.length+1);
      assert.ok(entries.some(entry=>entry.id===saved.body.profile.id&&entry.name===expected));
      assert.equal(await page.evaluate(async ()=>(await import('/state.js')).native.profile.id),activeId);
      assert.deepEqual(await runtime.control('ORACLE','oracle'),initial);
      assert.equal(observed.calls.filter(call=>call.path==='/api/public/open').length,opens);
      const filesAfter = profileFiles();
      for (const [file,hash] of Object.entries(filesBefore)) assert.equal(filesAfter[file],hash);
      assert.equal(digest(archive),archiveHash);
    }
    const finalFiles = profileFiles();
    for (const [file,hash] of Object.entries(originals)) assert.equal(finalFiles[file],hash);
    // Explicitly open only the final restored profile and inspect its actual SQL data.
    await page.getByRole('button',{name:'Cambia profilo',exact:true}).click();
    await expect(page.locator('.definitive-access')).toBeVisible();
    await page.selectOption('.definitive-access select[name=profile]',createdIds.at(-1));
    await page.locator('.definitive-access button.primary').click();
    await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
    const restored = await runtime.control('ORACLE','oracle');
    for (const key of ['revision','transactions','products','groups','categories','rules','planned','matches','batches','integrity','foreign_keys']) assert.deepEqual(restored[key],initial[key],key);
    await assertClean(page,observed);
  } finally { await view.close(); }
});

test('A missing synthetic profile reference is unavailable and cannot open a private session',async()=>{
  const view=await visit(browser,{scenario:'profile-problems'}),{page,observed}=view;
  try{
    const chooser=page.locator('.definitive-access select');
    await expect(chooser).toContainText('Carla');
    await chooser.selectOption({label:'Carla'});
    await expect(page.locator('.definitive-access button.primary')).toBeDisabled();
    await expect(page.locator('.definitive-access .notice.warning').first()).toHaveText(JSON.parse(readFileSync('web/locales/it-IT.json','utf8'))['errors.profile.unavailable']);
    assert.equal(observed.calls.some(call=>call.path==='/api/public/open'),false);
    await expect(page.locator('#metrics')).toHaveText('');
    await assertClean(page,observed);
  }finally{await view.close();}
});

test('Exit stays last, cancellation keeps drafts, confirmed exit stops the real instance once',async()=>{
  const view=await visit(browser,{scenario:'plain'}),{page,observed}=view;
  try{
    await page.locator('[data-view=settings]').click();
    await page.locator('#add-rule').click();await page.locator('.rule-row').last().locator('.rule-contains').fill('Unsaved exit draft');
    const exit=async()=>{
      await page.locator('#definitive-profile-trigger').click();
      const buttons=page.locator('#definitive-profile-menu button');
      await expect(buttons.last()).toContainText('Esci');await buttons.last().click();
    };
    await exit();await expect(page.locator('dialog[open]')).toHaveCount(1);
    await expect(page.locator('dialog[open]')).toContainText('modifiche non confermate');
    await page.keyboard.press('Escape');
    await expect(page.locator('.rule-contains').last()).toHaveValue('Unsaved exit draft');
    assert.equal(observed.calls.some(call=>call.path==='/api/app/exit'),false);
    await exit();await page.locator('dialog[open] button.primary').click();
    await expect(page.locator('body')).toHaveClass(/definitive-locked/);
    assert.equal(observed.calls.filter(call=>call.path==='/api/app/exit').length,1);
    await expect(page.locator('.rule-row')).toHaveCount(0);
    assert.equal(observed.calls.some(call=>call.path==='/api/settings/save'),false);
    assert.deepEqual(observed.errors,[]);
  }finally{await view.close();}
});


test('Empty and multiple rule drafts keep independent modals usable; saved edits remain local until explicit confirmation',async()=>{
  for(const language of ['it-IT','en-GB']){
    const v=await visit(browser,{scenario:'plain',language,theme:language==='it-IT'?'light':'dark',width:language==='it-IT'?1440:390}),{page,runtime,observed}=v;
    try{
      const initial=await runtime.control('ORACLE','oracle');await page.locator('[data-view=settings]').click();await page.locator('#add-rule').click();
      assert.equal(await page.evaluate(async()=>(await import('/settings.js')).hasPendingSettings()),false,'Untouched empty draft is disposable');
      const panel=page.locator('#definitive-profile'),backup=panel.getByRole('button',{name:language==='it-IT'?'Backup automatici':'Automatic backups',exact:true});
      await backup.click();await expect(page.locator('dialog[open]')).toBeVisible();await page.keyboard.press('Escape');
      await expect(page.locator('body')).toHaveJSProperty('inert',false);
      const first=page.locator('.rule-row').first();
      await first.locator('.rule-contains').fill('Synthetic first draft');
      await first.locator('.rule-category').selectOption({label:'Synthetic Category'});
      await page.locator('#add-rule').click();const second=page.locator('.rule-row').last();await second.locator('.rule-contains').fill('Synthetic second draft');await second.locator('.rule-category').selectOption({label:'Synthetic Salary'});
      await expect(first.locator('.rule-contains')).toHaveValue('Synthetic first draft');await expect(second.locator('.rule-contains')).toHaveValue('Synthetic second draft');
      for(const control of [backup,panel.getByRole('button',{name:language==='it-IT'?'Ripristina backup':'Restore backup',exact:true})]){
        await control.click();await expect(page.locator('dialog[open]')).toHaveCount(1);await page.keyboard.press('Escape');
        await expect(first.locator('.rule-contains')).toHaveValue('Synthetic first draft');await expect(second.locator('.rule-contains')).toHaveValue('Synthetic second draft');
        assert.deepEqual(await runtime.control('ORACLE','oracle'),initial);
      }
      await first.locator('[data-save-rule]').click();await expect(first.locator('[data-save-rule]')).not.toBeVisible();
      const saved=await runtime.control('ORACLE','oracle');assert.equal(saved.rules.length,1);assert.equal(saved.rules[0].pattern,'Synthetic first draft');
      await first.locator('.rule-contains').fill('Synthetic unsaved edit');await backup.click();await page.keyboard.press('Escape');
      await expect(first.locator('.rule-contains')).toHaveValue('Synthetic unsaved edit');
      assert.deepEqual(await runtime.control('ORACLE','oracle'),saved);
      await panel.getByRole('button',{name:language==='it-IT'?'Cambia profilo':'Switch profile',exact:true}).click();await expect(page.locator('#delete-confirm-dialog')).toBeVisible();await page.keyboard.press('Escape');
      await expect(first.locator('.rule-contains')).toHaveValue('Synthetic unsaved edit');await overflow(page);await assertClean(page,observed);
    }finally{await v.close();}
  }
});


test('Launch fragments are removed before authentication; malformed or unauthorized codes never reveal a profile',async()=>{
  for(const code of ['', '<invalid-synthetic>', 'a'.repeat(64)]){
    const runtime=await start({scenario:'plain'}),context=await browser.newContext(),page=await context.newPage(),observed=watch(page);
    try{
      if(code.length===64)observed.expectHttpFailure('/api/public/handshake',403);
      const launch=new URL(runtime.url);launch.hash='c='+code;await page.goto(launch.href);
      await expect(page.locator('.definitive-access')).toBeVisible();assert.equal(new URL(page.url()).hash,'');
      await expect(page.locator('#metrics')).toHaveText('');await expect(page.locator('#transactions-body')).toHaveText('');
      assert.equal(observed.calls.length,code.length===64?1:0);assert.ok(observed.calls.every(call=>call.path==='/api/public/handshake'));
      assert.deepEqual(await page.evaluate(()=>Object.keys(sessionStorage)),[]);
      if(code)assert.equal(await page.evaluate(code=>document.body.textContent.includes(code)||JSON.stringify(localStorage).includes(code),code),false);
      await assertClean(page,observed);
    }finally{await context.close();await runtime.stop();}
  }
});

test('Legacy security contracts: protection is irreversible; initial protection never asks for a historical password',async()=>{
  const v=await visit(browser,{scenario:'plain'}),{page,observed}=v;
  try{
    await page.locator('[data-view=settings]').click();
    for(const language of ['it-IT','en-GB']){const catalog=JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'));for(const key of ['security.unprotect','security.unprotect_warning','security.unprotect_consent'])assert.equal(key in catalog,false);}
    await expect(page.getByRole('button',{name:/rimuovi protezione|remove protection|re-protect|riprotect/i})).toHaveCount(0);
    await page.getByRole('button',{name:'Proteggi profilo',exact:true}).click();const dialog=page.locator('dialog[open]');
    await expect(dialog.locator('[name=old]')).toHaveCount(0);await expect(dialog.locator('[name=password]')).toHaveAttribute('autocomplete','new-password');
    await expect(dialog.locator('[name=confirmation]')).toBeVisible();await page.keyboard.press('Escape');
    assert.equal(observed.calls.some(call=>call.method==='POST'&&/protect|recover/.test(call.path)),false);await assertClean(page,observed);
  }finally{await v.close();}
});


test('Application version: real bootstrap footer, locales, themes and refresh without financial writes',async()=>{
 const view=await visit(browser,{scenario:'plain',theme:'light',language:'it-IT',width:1440,height:1000});
 const {page,runtime,observed}=view;
 try{
  const metadata=await api(page,observed.credentials,'/api/public/bootstrap',undefined,{publicCall:true});
  assert.equal(metadata.status,200);assert.equal(metadata.body.app_version,'1.0.0');
  const version=metadata.body.app_version,footer=page.locator('.sidebar-bottom');
  const original=await runtime.control('ORACLE','oracle');
  const assertFooter=async language=>{
   const catalog=JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'));
   await expect(page.locator('#app-version')).toHaveCount(1);await expect(page.locator('#app-version')).toHaveText(' · '+version);
   await expect(footer.locator(':scope > strong')).toHaveText('Pecunia · '+version);
   await expect(footer.locator('.project-copyright')).toHaveText('© 2026 Flactarus');
   await expect(footer.locator('[data-i18n="app.footer.license"]')).toHaveText(catalog['app.footer.license']);
   const link=footer.locator('a');await expect(link).toHaveAttribute('href','https://github.com/stelligera/pecunia');await expect(link).toHaveAttribute('rel','noopener noreferrer');await expect(link).toHaveAttribute('target','_blank');
   await expect(link).toHaveText(catalog['app.footer.license_name']);
   assert.equal(await page.locator('#app-version').evaluate(node=>getComputedStyle(node).fontWeight),'400');
   assert.equal(await link.evaluate(node=>getComputedStyle(node).textDecorationStyle),'dotted');
   await overflow(page);
  };
  await assertFooter('it-IT');
  await footer.screenshot({path:join(process.env.PECUNIA_GUI_EVIDENCE,'footer-desktop-light.png')});
  const bootstraps=()=>observed.calls.filter(call=>call.path==='/api/public/bootstrap').length,reads=bootstraps();
  await page.locator('[data-view=settings]').click();
  // Language selection already reloads the document; it uses the ordinary bootstrap.
  await Promise.all([page.waitForEvent('load'),page.selectOption('#settings-language','en-GB')]);
  await expect(page.locator('#definitive-profile')).toHaveCount(1);await expect(page.locator('html')).toHaveAttribute('lang','en-GB');
  assert.ok(bootstraps()>reads,'Existing language reload obtains the current bootstrap');
  const afterLanguage=bootstraps();await page.selectOption('#settings-theme','dark');await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
  await page.setViewportSize({width:390,height:844});await assertFooter('en-GB');assert.equal(bootstraps(),afterLanguage,'Theme changes make no version request');
  await footer.screenshot({path:join(process.env.PECUNIA_GUI_EVIDENCE,'footer-narrow-dark.png')});
  await page.reload();await expect(page.locator('#definitive-profile')).toHaveCount(1);await assertFooter('en-GB');
  assert.deepEqual(await runtime.control('ORACLE','oracle'),original,'Showing the version never changes profile data or revision');
  // Missing metadata must not invent a version, including in an API test double.
  await page.route('**/api/public/bootstrap',async route=>{const response=await route.fetch(),body=await response.json();delete body.app_version;await route.fulfill({response,json:body});});
  await page.reload();await expect(page.locator('#definitive-profile')).toHaveCount(1);await expect(page.locator('#app-version')).toBeEmpty();
  await page.unroute('**/api/public/bootstrap');await page.reload();await expect(page.locator('#definitive-profile')).toHaveCount(1);await assertFooter('en-GB');
  assert.deepEqual(await runtime.control('ORACLE','oracle'),original);await assertClean(page,observed);
 }finally{await view.close();}
});

test('WCAG-03: shared dialog and heading fallback text exposes its actual language', async () => {
  const {PASSWORD,ready}=require('./gui_preview/runtime.cjs');
  const catalogs=Object.fromEntries(['it-IT','en-GB'].map(code=>[code,JSON.parse(readFileSync('web/locales/'+code+'.json','utf8'))]));
  let missing=true;
  const view=await visit(browser,{scenario:'protected',language:'it-IT',beforeVisit:async page=>{
    await page.route('**/locales/it-IT.json',async route=>{
      const response=await route.fetch(),catalog=await response.json();
      if(missing)for(const key of ['profiles.lock.description','profiles.rename.description','transactions.delete.to_delete_count'])delete catalog[key];
      await route.fulfill({response,json:catalog});
    });
  }});
  const {page,runtime,observed}=view;
  try{
    await page.locator('input[name=unlock]').fill(PASSWORD);
    await page.locator('.definitive-access button[type=submit]').click();await ready(page,'Bruno');
    const original=await runtime.control('ORACLE','oracle');
    await page.locator('[data-view=settings]').click();await page.locator('#profile-lock-settings').click();
    const description=page.locator('dialog[open] .definitive-onboarding-copy');
    await expect(description).toHaveText(catalogs['en-GB']['profiles.lock.description']);
    await expect(description).toHaveAttribute('lang','en-GB');
    await expect(page.locator('html')).toHaveAttribute('lang','it-IT');
    const described=await page.locator('dialog[open]').evaluate(d=>{
      const node=document.getElementById(d.getAttribute('aria-describedby'));
      return {text:node.textContent,language:node.closest('[lang]').lang,heading:document.getElementById(d.getAttribute('aria-labelledby')).textContent};
    });
    assert.equal(described.language,'en-GB');assert.equal(described.heading,catalogs['it-IT']['profiles.lock.title']);
    await page.keyboard.press('Escape');
    await page.getByRole('button',{name:catalogs['it-IT']['profiles.rename.title'],exact:true}).click();
    await expect(description).toHaveText(catalogs['en-GB']['profiles.rename.description']);
    await expect(description).toHaveAttribute('lang','en-GB');await page.keyboard.press('Escape');
    await page.locator('[data-view=transactions]').click();await page.locator('#transactions-body [data-delete]').first().click();
    const effectHeading=page.locator('dialog[open] h3[lang=en-GB]');
    await expect(effectHeading).toContainText('To be deleted:');
    assert.match(await effectHeading.textContent(),/\d+/,'Named count preserved');await page.keyboard.press('Escape');
    await page.locator('[data-view=settings]').click();await page.selectOption('#settings-language','en-GB');await ready(page,'Bruno');
    await page.locator('[data-view=settings]').click();await page.locator('#profile-lock-settings').click();
    await expect(description).toHaveText(catalogs['en-GB']['profiles.lock.description']);
    assert.equal(await description.getAttribute('lang'),null,'No fallback lang on page-language text');await page.keyboard.press('Escape');
    missing=false;await page.selectOption('#settings-language','it-IT');await ready(page,'Bruno');
    await page.locator('[data-view=settings]').click();await page.locator('#profile-lock-settings').click();
    await expect(description).toHaveText(catalogs['it-IT']['profiles.lock.description']);
    assert.equal(await description.getAttribute('lang'),null,'No stale fallback language after return');await page.keyboard.press('Escape');
    assert.deepEqual(await runtime.control('ORACLE','oracle'),original,'Rendering and preferences never alter financial data');
    assert.deepEqual(observed.errors,[]);
    assert.deepEqual(await page.evaluate(()=>globalThis.__cspViolations),[]);
  }finally{await view.close();}
});

async function protectedWarningView(options={}){
  const {PASSWORD,ready}=require('./gui_preview/runtime.cjs');
  const result=await visit(browser,{scenario:'protected',...options});
  await result.page.locator('input[name=unlock]').fill(PASSWORD);
  await result.page.locator('.definitive-access button[type=submit]').click();await ready(result.page,'Bruno');
  return result;
}
async function warningTime(result,seconds){
  const {INSTANT}=require('./gui_preview/runtime.cjs');
  await result.runtime.control('SESSION_ELAPSED '+seconds,'elapsed');
  await result.page.clock.setFixedTime(new Date(Date.parse(INSTANT)+seconds*1000));
  // Simulated resumption invokes the existing reconciliation listener, not activity.
  await result.page.evaluate(()=>dispatchEvent(new Event('focus')));
}

test('WCAG-02: timing warning permits ten explicit native renewals without saving the draft',async()=>{
  const result=await protectedWarningView({language:'it-IT',theme:'light'}),{page,runtime,observed}=result;
  const activities=()=>observed.calls.filter(c=>c.path==='/api/session/activity').length;
  const status=()=>runtime.control('SESSION_STATUS','session_status');
  try{
    await page.locator('[data-view=settings]').click();await page.locator('#profile-lock-settings').click();
    const options=await page.locator('dialog[open] [name=lock_minutes]').evaluate(e=>({value:e.value,type:e.type,min:e.min,max:e.max,step:e.step}));
    assert.deepEqual(options,{value:'15',type:'number',min:'5',max:'240',step:'1'});await page.keyboard.press('Escape');
    await page.locator('[data-view=transactions]').click();await page.locator('#new-movement').click();
    await page.locator('#edit-amount').fill('12,34');await page.locator('#edit-description').fill('Synthetic unsaved warning draft');
    const original=await runtime.control('ORACLE','oracle');
    const before=activities(),credentials={...observed.credentials};let now=0;
    for(let cycle=0;cycle<10;cycle++){
      await warningTime(result,now+839);await expect(page.locator('#session-lock-warning')).toHaveCount(0);
      assert.equal((await status()).elapsed,839,'No premature native renewal');
      await warningTime(result,now+840);const warning=page.locator('#session-lock-warning');
      await expect(warning).toBeVisible();await expect(warning).toHaveAttribute('role','alertdialog');
      await expect(page.locator('#session-continue')).toBeFocused();
      await expect(page.locator('#edit-description')).toHaveValue('Synthetic unsaved warning draft');
      await expect(page.locator('dialog[open]')).toHaveCount(2,'Native modal stack preserves the draft');
      const remaining=Number((await warning.locator('[role=timer]').innerText()).match(/\d+/)[0]);
      assert(remaining>=20&&remaining<=60,'Effective response window, no extra time');
      assert.equal((await status()).elapsed,840);
      if(cycle===0){
        await expect(warning.locator('[role=timer]')).toHaveAttribute('aria-live','off');
        await expect(warning.locator('.dialog-header button')).toBeHidden();
        await page.keyboard.press('Shift+Tab');await expect(page.locator('#session-lock-now')).toBeFocused();
        await page.keyboard.press('Tab');await expect(page.locator('#session-continue')).toBeFocused();
        await page.keyboard.press('Escape');await expect(warning).toBeVisible();
        await page.locator('#session-continue').evaluate(e=>e.click());
        await page.mouse.wheel(0,20);
        assert.equal(activities(),before,'Tab, focus, Escape, wheel, render and synthetic click never renew');
        await warningTime(result,now+845);
        await expect(warning.locator('[role=timer]')).toContainText('55');
        assert.equal((await status()).elapsed,845,'Countdown has not extended native activity');
        const cdp=await page.context().newCDPSession(page),tree=await cdp.send('Accessibility.getFullAXTree');await cdp.detach();
        const accessible=tree.nodes.find(n=>!n.ignored&&n.role?.value==='alertdialog');
        assert(accessible?.name?.value&&accessible?.description?.value,'Accessible name and stable description');
      }
      now+=cycle===0?845:840;
      if(cycle===0)await page.locator('#session-continue').press('Enter');
      else if(cycle===1)await page.locator('#session-continue').press('Space');
      else await page.locator('#session-continue').click();
      await expect(warning).toHaveCount(0);
      await expect(page.locator('#edit-description')).toBeFocused();
      await expect(page.locator('#edit-description')).toHaveValue('Synthetic unsaved warning draft');
      await expect(page.locator('#edit-amount')).toHaveValue('12,34');
      assert.equal(activities(),before+cycle+1,'One request per explicit extension');
      const native=await status();assert.equal(native.elapsed,0);assert.equal(native.lock_minutes,15);
      assert.deepEqual(await runtime.control('ORACLE','oracle'),original,'No revision or financial write on renewal');
    }
    await warningTime(result,now+900);
    await expect(page.locator('body')).toHaveClass(/definitive-locked/);await expect(page.locator('dialog[open]')).toHaveCount(0);
    observed.expectHttpFailure('/api/state',409);
    const refused=await api(page,credentials,'/api/state?year=2026');assert.equal(refused.status,409);assert.equal(refused.body.error.code,'session.expired');
    assert.equal((await status()).active,false);assert.equal(activities(),before+10);
    await assertClean(page,observed);
  }finally{await result.close();}
});

test('WCAG-02: native warning timer, narrow themes and Lock now preserve the deadline',async()=>{
  const {INSTANT}=require('./gui_preview/runtime.cjs');
  for(const [language,theme]of [['it-IT','dark'],['en-GB','light'],['en-GB','dark']]){
    const result=await protectedWarningView({language,theme,width:320,height:640,beforeVisit:async page=>{
      await page.clock.install({time:new Date(INSTANT)});await page.clock.setSystemTime(new Date(INSTANT));
    }}),{page,runtime,observed}=result;
    try{
      await page.locator('[data-view=settings]').click();
      const search=page.locator('#category-search');
      await search.fill('Private synthetic search before lock');
      const activities=observed.calls.filter(c=>c.path==='/api/session/activity').length;
      await runtime.control('SESSION_ELAPSED 838','elapsed');await page.clock.fastForward(838000);
      await expect(page.locator('#session-lock-warning')).toHaveCount(0);
      await runtime.control('SESSION_ELAPSED 840','elapsed');await page.clock.fastForward(2000);
      const warning=page.locator('#session-lock-warning');await expect(warning).toBeVisible();
      const seconds=Number((await warning.locator('[role=timer]').innerText()).match(/\d+/)[0]);assert(seconds>=20&&seconds<=60);
      const catalog=JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'));
      await expect(warning).toHaveAccessibleName(catalog['profiles.lock.warning_title']);
      await expect(warning.locator('.dialog-context')).toHaveText(catalog['profiles.profile']);
      await expect(warning).toHaveAccessibleDescription(catalog['profiles.lock.warning_description']);
      await expect(warning.locator('[role=timer]')).toHaveAttribute('aria-live','off');
      const buttons=await warning.locator('button:visible').evaluateAll(es=>es.map(e=>({label:e.textContent,width:e.getBoundingClientRect().width,height:e.getBoundingClientRect().height})));
      assert.equal(buttons.length,2);assert(buttons.every(r=>r.width>=24&&r.height>=24));await overflow(page);
      await page.keyboard.press('Escape');await expect(warning).toBeVisible();
      await page.locator('#session-lock-now').focus();await page.keyboard.press('Space');
      await expect(page.locator('body')).toHaveClass(/definitive-locked/);await expect(warning).toHaveCount(0);
      await expect.poll(async()=>(await runtime.control('SESSION_STATUS','session_status')).active).toBe(false);
      assert.equal(observed.calls.filter(c=>c.path==='/api/session/activity').length,activities,'Timer, focus and lock never renew');
      assert.equal(observed.calls.filter(c=>c.path==='/api/session/close').length,1);
      await expect(search).toHaveValue('');
      await expect(page.locator('#category-search-status')).toBeEmpty();
      await assertClean(page,observed);
    }finally{await result.close();}
  }
});

test('WCAG-02: delayed timers and civil clock rollback never grant time after expiry',async()=>{
  const {INSTANT}=require('./gui_preview/runtime.cjs');
  const result=await protectedWarningView({beforeVisit:async page=>{
    await page.clock.install({time:new Date(INSTANT)});await page.clock.setSystemTime(new Date(INSTANT));
  }}),{page,runtime,observed}=result;
  try{
    const original={...observed.credentials};
    await page.evaluate(()=>{
      globalThis.__warningAppeared=false;
      new MutationObserver(records=>{if(records.some(r=>[...r.addedNodes].some(n=>n.id==='session-lock-warning')))globalThis.__warningAppeared=true;}).observe(document.body,{childList:true});
    });
    await page.clock.setSystemTime(new Date(Date.parse(INSTANT)-86400000));
    await runtime.control('SESSION_ELAPSED 901','elapsed');await page.clock.fastForward(901000);
    await expect(page.locator('body')).toHaveClass(/definitive-locked/);
    assert.equal(await page.evaluate(()=>globalThis.__warningAppeared),false,'No late warning/grace after a delayed timer');
    observed.expectHttpFailure('/api/state',409);
    const denied=await api(page,original,'/api/state?year=2026');assert.equal(denied.status,409);
    assert.equal(denied.body.error.code,'session.expired');
    assert.equal(observed.calls.filter(c=>c.path==='/api/session/activity').length,0);
    await assertClean(page,observed);
  }finally{await result.close();}
});

test('WCAG-02: pending renewal cannot revive expired, revoked or replaced authority',async()=>{
  const {ready}=require('./gui_preview/runtime.cjs');
  for(const mode of ['expired-before-admission','expired-client-before-reply','revoked-before-reply','new-session-before-reply','transport-failure']){
    const result=await protectedWarningView(),{page,runtime,observed}=result;
    let release=()=>{},held=false,finished=false;
    try{
      await warningTime(result,840);await expect(page.locator('#session-lock-warning')).toBeVisible();
      const original={...observed.credentials},before=observed.calls.filter(c=>c.path==='/api/session/activity').length;
      const gate=new Promise(resolve=>{release=resolve;});
      await page.route('**/api/session/activity',async route=>{
        try{
          if(mode==='transport-failure'){held=true;await gate;await route.abort('failed');return;}
          if(mode==='expired-before-admission'){
            held=true;await gate;const response=await route.fetch();await route.fulfill({response});
          }else{
            const response=await route.fetch();assert.equal(response.status(),200);held=true;await gate;await route.fulfill({response});
          }
        }finally{finished=true;}
      });
      const response=mode==='transport-failure'?null:page.waitForResponse(r=>new URL(r.url()).pathname==='/api/session/activity');
      await page.locator('#session-continue').click();await expect.poll(()=>held).toBe(true);
      await expect(page.locator('#session-continue')).toBeDisabled();
      await page.locator('#session-continue').evaluate(e=>e.dispatchEvent(new MouseEvent('click',{bubbles:true})));
      assert.equal(observed.calls.filter(c=>c.path==='/api/session/activity').length,before+1,'Duplicate action is ignored');
      if(mode==='expired-before-admission'||mode==='expired-client-before-reply'){
        observed.expectHttpFailure('/api/session/activity',409);
        await warningTime(result,901);await expect(page.locator('body')).toHaveClass(/definitive-locked/);
      }else if(mode==='revoked-before-reply'){
        observed.expectHttpFailure('/api/state',409);
        const closed=await api(page,original,'/api/session/close',{});assert.equal(closed.status,200);
      }else if(mode==='new-session-before-reply'){
        const created=await api(page,original,'/api/public/profiles/create',{name:'Synthetic replacement',password:null,currency_code:'EUR'},{publicCall:true});
        assert.equal(created.status,200);
        // Real backend replacement, followed by the existing cross-tab invalidation.
        await page.evaluate(previous=>{const c=new BroadcastChannel('pecunia.runtime');c.postMessage({kind:'invalidate',sender:'synthetic-wcag',previous});c.close();},original.session);
        await expect(page.locator('.definitive-access')).toBeVisible();
        await page.locator('.definitive-access select').selectOption({label:'Synthetic replacement'});
        await page.locator('.definitive-access button[type=submit]').click();await ready(page,'Synthetic replacement');
      }
      const replacementReference=mode==='new-session-before-reply'?await page.evaluate(()=>sessionStorage.getItem('pecunia.session')):null;
      release();if(response){const completed=await response;assert.equal(completed.status(),mode==='expired-before-admission'?409:200);await completed.finished();}
      await expect.poll(()=>finished).toBe(true);
      // A rendering boundary after network completion drains the old async path.
      await page.waitForFunction(()=>{globalThis.__renewDrain=false;requestAnimationFrame(()=>requestAnimationFrame(()=>globalThis.__renewDrain=true));return true;});
      await page.waitForFunction(()=>globalThis.__renewDrain);
      if(mode==='new-session-before-reply'){
        await ready(page,'Synthetic replacement');assert.equal(await page.evaluate(()=>sessionStorage.getItem('pecunia.session'))===replacementReference,true,'Old reply cannot update new authority');
      }else{
        await expect(page.locator('body')).toHaveClass(/definitive-locked/);
        assert.equal(await page.evaluate(()=>sessionStorage.getItem('pecunia.session')),null);
      }
      assert.equal(observed.calls.filter(c=>c.path==='/api/session/activity').length,before+1,'No automatic retry');
      if(mode==='expired-before-admission'||mode==='revoked-before-reply')assert.equal((await runtime.control('SESSION_STATUS','session_status')).active,false);
      if(mode==='transport-failure'){
        assert.deepEqual(observed.errors,[]);
        assert.equal(observed.consoleErrors.filter(e=>!/net::ERR_FAILED/.test(e.text)||new URL(e.url).pathname!=='/api/session/activity').length,0,'Only the injected transport failure');
        assert.deepEqual(await page.evaluate(()=>globalThis.__cspViolations),[]);
        assert.deepEqual(await page.evaluate(async()=>(await import('/i18n.js')).I18n.diagnostics()),[]);
      }else await assertClean(page,observed);
    }finally{release();await result.close();}
  }
});


test('Hiding the visual countdown never changes authority, focus or expiry',async()=>{
  for(const [language,theme,hidden]of [['it-IT','light',true],['en-GB','dark',true],['it-IT','dark',false],['en-GB','light',false]]){
    const result=await protectedWarningView({language,theme,width:320,height:640}),{page,runtime,observed}=result;
    try{
      await warningTime(result,840);
      const warning=page.locator('#session-lock-warning'),toggle=page.locator('#session-show-countdown'),timer=warning.locator('[role=timer]');
      const original=await runtime.control('ORACLE','oracle');
      const count=()=>observed.calls.filter(c=>c.path==='/api/session/activity').length,before=count();
      await expect(toggle).toHaveAccessibleName(language==='it-IT'?'Mostra conto alla rovescia':'Show countdown');
      await expect(toggle).toBeChecked();await expect(timer).toBeVisible();
      await page.keyboard.press('Shift+Tab');await expect(page.locator('#session-lock-now')).toBeFocused();
      await page.keyboard.press('Shift+Tab');await expect(toggle).toBeFocused();
      await page.keyboard.press('Space');await expect(timer).toBeHidden();await expect(toggle).toBeFocused();
      await warningTime(result,850);await expect(warning).toBeVisible();await expect(timer).toBeHidden();
      await page.keyboard.press('Space');await expect(timer).toBeVisible();await expect(timer).toContainText('50');
      if(hidden)await toggle.uncheck();
      await page.keyboard.press('Escape');await expect(warning).toBeVisible();
      assert.equal(count(),before,'Display choice is never a renewal');
      assert.equal((await runtime.control('SESSION_STATUS','session_status')).elapsed,850);
      assert.deepEqual(await runtime.control('ORACLE','oracle'),original);
      await warningTime(result,899);await expect(warning).toBeVisible();
      await expect(timer).toHaveAttribute('aria-live','off');
      await warningTime(result,900);await expect(page.locator('body')).toHaveClass(/definitive-locked/);
      await expect(warning).toHaveCount(0);assert.equal(count(),before);
      await assertClean(page,observed);
    }finally{await result.close();}
  }
});

test('Actual fallback consumers and presentation primitives preserve language in both directions',{timeout:120000},async()=>{
 const {PASSWORD,ready}=require('./gui_preview/runtime.cjs');
 const catalogs=Object.fromEntries(['it-IT','en-GB'].map(code=>[code,JSON.parse(readFileSync('web/locales/'+code+'.json','utf8'))]));
 const registry=JSON.parse(readFileSync('web/locales/languages.json','utf8'));
 for(const [primary,other]of [['it-IT','en-GB'],['en-GB','it-IT']]){
  let missing=true;
  const keys=['dashboard.greeting_with_name','common.period.open_calendar_from','profiles.password.requirements','common.actions.edit','products.goal.label','products.types.checking','rules.keep_category'];
  const v=await visit(browser,{scenario:'protected',language:primary,beforeVisit:async page=>{
   await page.route('**/locales/'+primary+'.json',async route=>{const response=await route.fetch(),catalog=await response.json();if(missing)for(const key of keys)delete catalog[key];await route.fulfill({response,json:catalog});});
  }}),{page,runtime,observed}=v;
  try{
   await page.locator('input[name=unlock]').fill(PASSWORD);await page.locator('.definitive-access button[type=submit]').click();await ready(page,'Bruno');
   const before=await runtime.control('ORACLE','oracle');
   await expect(page.locator('#dashboard-greeting')).toHaveText(catalogs[other]['dashboard.greeting_with_name'].replace('{name}','Bruno'));
   await expect(page.locator('#dashboard-greeting')).toHaveAttribute('lang',other);
   await page.locator('[data-view=transactions]').click();
   const calendar=page.locator('[data-i18n-aria-label="common.period.open_calendar_from"]');
   await expect(calendar).toHaveAccessibleName(catalogs[other]['common.period.open_calendar_from']);
   const name=await calendar.evaluate(e=>{const label=document.getElementById(e.getAttribute('aria-labelledby'));return {name:label?.textContent,language:label?.closest('[lang]').lang,title:e.title,titleLanguage:e.lang};});
   assert.deepEqual(name,{name:catalogs[other]['common.period.open_calendar_from'],language:other,title:catalogs[primary]['common.open_calendar'],titleLanguage:primary});
   await page.locator('[data-view=settings]').click();
   await expect(page.locator('.product-card [data-rename-badge]').first()).toHaveAccessibleName(catalogs[other]['common.actions.edit']);
   await page.getByRole('button',{name:catalogs[primary]['profiles.password.change_title'],exact:true}).click();
   await expect(page.locator('dialog[open] .password-rules-tooltip')).toHaveText(catalogs[other]['profiles.password.requirements']);
   await expect(page.locator('dialog[open] .password-rules-tooltip')).toHaveAttribute('lang',other);await page.keyboard.press('Escape');
   await page.selectOption('#settings-language',other);await ready(page,'Bruno');
   await expect(page.locator('html')).toHaveAttribute('lang',other);
   missing=false;await page.locator('[data-view=settings]').click();await page.selectOption('#settings-language',primary);await ready(page,'Bruno');
   // Returning to a complete catalogue must replace all previously cached metadata.
   await expect(page.locator('#dashboard-greeting')).toHaveText(catalogs[primary]['dashboard.greeting_with_name'].replace('{name}','Bruno'));
   await page.locator('[data-view=transactions]').click();
   await expect(calendar).toHaveAccessibleName(catalogs[primary]['common.period.open_calendar_from']);
   assert.equal(await calendar.getAttribute('aria-labelledby'),null);
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
   const proof=await page.evaluate(async({primary,other,catalogs,registry})=>{
    const {createI18n}=await import('/i18n.js'),damaged=structuredClone(catalogs),key='common.delete_named_question',user='<img src=x onerror=alert(1)> & " {name}';
    delete damaged[primary][key];
    const make=messages=>createI18n({catalogs:messages,languages:registry,preference:primary,document,navigator,savePreference:async()=>{}});
    const i=make(damaged),complete=make(catalogs),host=document.createElement('div');document.body.append(host);
    try{
     i.applyHTML(host,'<button '+i.htmlAttribute('aria-label',key,{name:user})+'>'+i.html(key,{name:user})+'</button>');
     const button=host.firstElementChild,plain=i.t(key,{name:user});
     const template={text:button.textContent===plain,lang:button.lang,escaped:!host.querySelector('img'),name:button.getAttribute('aria-label')===plain};
     i.applyAttributes(button,{title:'common.actions.close','aria-label':i.join([i.present('common.actions.close'),i.present(key,{name:user})],' · ')});
     const id=button.getAttribute('aria-labelledby'),label=document.getElementById(id);
     const mixed={text:label.textContent===button.getAttribute('aria-label'),languages:[...new Set([...label.querySelectorAll('[lang]')].map(e=>e.lang))].sort()};
     complete.applyAttributes(button,{title:'common.actions.close','aria-label':[key,{name:user}]});
     const restored={noReference:!button.hasAttribute('aria-labelledby'),noOrphan:!document.getElementById(id),language:button.lang};
     const input=document.createElement('input');host.append(input);i.applyAttributes(input,{placeholder:[key,{name:user}],'aria-label':'common.actions.close'});input.value='Synthetic';input.dispatchEvent(new Event('input'));
     const option=i.option(key,'same',{name:user});
     return {template,mixed,restored,valueUnchanged:input.value==='Synthetic',option:{value:option.value,language:option.lang,text:option.textContent===plain},stringContract:typeof i.t(key,{name:user})==='string'};
    }finally{host.remove();}
   },{primary,other,catalogs,registry});
   assert.deepEqual(proof.template,{text:true,lang:other,escaped:true,name:true});
   assert.deepEqual(proof.mixed,{text:true,languages:[primary,other].sort()});
   assert.deepEqual(proof.restored,{noReference:true,noOrphan:true,language:primary});
   assert.deepEqual(proof.option,{value:'same',language:other,text:true});assert.equal(proof.valueUnchanged,true);assert.equal(proof.stringContract,true);
   assert.deepEqual(observed.errors,[]);assert.deepEqual(await page.evaluate(()=>globalThis.__cspViolations),[]);
  }finally{await v.close();}
 }
});

test('Keyboard focus clears the measured sticky footer in ordinary and invalid editors',{timeout:120000},async()=>{
 for(const [language,theme,width,height,spacing]of [['it-IT','light',320,640,false],['en-GB','dark',320,640,false],['it-IT','dark',320,256,true],['en-GB','light',1440,1000,false]]){
  const v=await visit(browser,{scenario:'plain',language,theme,width,height}),{page,runtime,observed}=v;
  try{
   const before=await runtime.control('ORACLE','oracle');
   if(spacing)await page.evaluate(()=>{const sheet=new CSSStyleSheet();sheet.replaceSync('*{line-height:1.5!important;letter-spacing:.12em!important;word-spacing:.16em!important}p{margin-bottom:2em!important}');document.adoptedStyleSheets=[...document.adoptedStyleSheets,sheet];});
   await page.locator('[data-view=transactions]').click();
   for(const invalid of [false,true]){
    await page.locator('#new-movement').press('Enter');
    if(invalid){await page.locator('#edit-amount').fill(language==='it-IT'?'1,00':'1.00');await page.locator('#edit-description').fill('   ');await page.locator('#edit-form [type=submit]').click();await expect(page.locator('#edit-error')).toBeVisible();}
    let description=false;
    for(let i=0;i<34;i++){
     await page.keyboard.press(i<24?'Tab':'Shift+Tab');
     const focus=await page.evaluate(()=>{const e=document.activeElement;if(e===document.body)return null;const b=e.getBoundingClientRect();let visible=0;for(let x=1;x<10;x++)for(let y=1;y<10;y++){const hit=document.elementFromPoint(b.x+b.width*x/10,b.y+b.height*y/10);if(hit&&(hit===e||e.contains(hit)))visible++;}return {id:e.id,visible,modal:!!e.closest('dialog:modal')};});
     if(focus){assert.equal(focus.modal,true);assert.ok(focus.visible>0,JSON.stringify({language,theme,width,height,invalid,focus}));if(focus.id==='edit-description')description=true;}
    }
    assert.equal(description,true,'Tab actually reaches Description');await page.keyboard.press('Escape');await expect(page.locator('#new-movement')).toBeFocused();
   }
   await page.locator('[data-view=dashboard]').click();await page.locator('[data-plan-match]').first().click();
   await expect(page.locator('#planned-match-dialog')).toBeVisible();
   for(let i=0;i<32;i++){
    await page.keyboard.press(i<24?'Tab':'Shift+Tab');
    const focus=await page.evaluate(()=>{const e=document.activeElement;if(e===document.body)return null;const b=e.getBoundingClientRect();let visible=0;for(let x=1;x<10;x++)for(let y=1;y<10;y++){const hit=document.elementFromPoint(b.x+b.width*x/10,b.y+b.height*y/10);if(hit&&(hit===e||e.contains(hit)))visible++;}return {id:e.id,visible,modal:!!e.closest('#planned-match-dialog:modal')};});
    if(focus){assert.equal(focus.modal,true);assert.ok(focus.visible>0,JSON.stringify({language,theme,width,height,matchFocus:focus}));}
   }
   await page.keyboard.press('Escape');await expect(page.locator('[data-plan-match]').first()).toBeFocused();
   assert.deepEqual(await runtime.control('ORACLE','oracle'),before);await assertClean(page,observed);
  }finally{await v.close();}
 }
});


// Lock duration uses native number parsing; fake clocks advance inactivity, never user activity.
async function saveNumericLock(page, minutes){
  await page.locator('[data-view=settings]').click();await page.locator('#profile-lock-settings').click();
  await page.locator('dialog[open] [name=lock_minutes]').fill(String(minutes));
  await page.locator('dialog[open] button[type=submit]').press('Enter');
  await expect(page.locator('dialog[open] [name=lock_minutes]')).toHaveCount(0);
}
async function fixedInactivityView(){
  const {INSTANT}=require('./gui_preview/runtime.cjs');
  const v=await protectedWarningView({beforeVisit:async page=>{
    await page.clock.install({time:new Date(INSTANT)});await page.clock.setSystemTime(new Date(INSTANT));
  }});
  // Admission uses an existing 350 ms discovery timer: freeze only after ready.
  await v.page.clock.pauseAt(new Date(await v.page.evaluate(()=>Date.now())+1000));
  const base=await v.page.evaluate(()=>Date.now());
  v.at=async seconds=>{
    await v.runtime.control('SESSION_ELAPSED '+seconds,'elapsed');
    const delta=base+seconds*1000-await v.page.evaluate(()=>Date.now());
    assert.ok(delta>=0,'Inactivity probe never rolls the clock backwards');
    if(delta)await v.page.clock.fastForward(delta);
  };
  return v;
}

test('Native numeric adjustment before work, invalid input and 150-minute deadline',{timeout:120000},async()=>{
 const v=await fixedInactivityView(),{page,runtime,observed}=v;
 try{
  const before=await runtime.control('ORACLE','oracle');
  const writes=()=>observed.calls.filter(c=>c.path==='/api/profile/lock-minutes').length;
  await page.locator('[data-view=settings]').press('Enter');await page.locator('#profile-lock-settings').press('Enter');
  const dialog=page.locator('dialog[open]'),field=dialog.locator('[name=lock_minutes]');
  await expect(field).toHaveAccessibleName(JSON.parse(readFileSync('web/locales/it-IT.json','utf8'))['profiles.lock.after']);
  assert.deepEqual(await field.evaluate(e=>({type:e.type,min:e.min,max:e.max,step:e.step,required:e.required,value:e.value})),
   {type:'number',min:'5',max:'240',step:'1',required:true,value:'15'});
  for(const value of ['', '4','241','0','-1','5.5','1e309']){
   await field.fill(value);await dialog.locator('[type=submit]').click();
   await expect(field).toHaveAttribute('aria-invalid','true');await expect(field).toBeFocused();assert.equal(writes(),0);
  }
  await field.fill('5.5');await field.evaluate(e=>{e.form.noValidate=true;});
  await dialog.locator('[type=submit]').click();await expect(dialog.locator('form>[role=alert]')).toBeVisible();assert.equal(writes(),0,'Application guard also refuses a native-validation bypass');
  await field.fill('150');await page.keyboard.press('Escape');await expect(page.locator('#profile-lock-settings')).toBeFocused();
  assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
  await page.locator('#profile-lock-settings').press('Enter');await expect(page.locator('dialog[open] [name=lock_minutes]')).toHaveValue('15');
  // Equivalent native syntax is accepted only when its numeric value is an integer.
  await page.locator('dialog[open] [name=lock_minutes]').fill('1.5e2');
  await page.locator('dialog[open] [type=submit]').press('Enter');
  await expect(page.locator('dialog[open] [name=lock_minutes]')).toHaveCount(0);assert.equal(writes(),1);
  const saved=await runtime.control('ORACLE','oracle');assert.equal(saved.meta[0].lock_minutes,150);assert.equal(saved.revision,before.revision+1);
  for(const key of Object.keys(before).filter(k=>!['meta','revision'].includes(k)))assert.deepEqual(saved[key],before[key],key);
  await page.locator('#profile-lock-settings').click();await expect(page.locator('dialog[open] [name=lock_minutes]')).toHaveValue('150');await page.keyboard.press('Escape');
  const activities=()=>observed.calls.filter(c=>c.path==='/api/session/activity').length,beforeActivities=activities(),credentials={...observed.credentials};
  await v.at(901);await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);await expect(page.locator('#session-lock-warning')).toHaveCount(0);
  assert.equal((await api(page,credentials,'/api/state?year=2026')).status,200,'Work remains admitted beyond the former 900 s limit');
  await v.at(8940);const warning=page.locator('#session-lock-warning');await expect(warning).toBeVisible();await expect(warning.locator('[role=timer]')).toContainText('60');
  assert.equal((await runtime.control('SESSION_STATUS','session_status')).elapsed,8940);
  await page.locator('#session-show-countdown').uncheck();await page.locator('#session-show-countdown').check();assert.equal(activities(),beforeActivities);
  await page.locator('#session-continue').press('Enter');await expect(warning).toHaveCount(0);assert.equal(activities(),beforeActivities+1);
  assert.equal((await runtime.control('SESSION_STATUS','session_status')).elapsed,0);
  await v.at(17940);await expect(page.locator('body')).toHaveClass(/definitive-locked/);observed.expectHttpFailure('/api/state',409);
  assert.equal((await api(page,credentials,'/api/state?year=2026')).body.error.code,'session.expired');
  assert.equal(activities(),beforeActivities+1,'No rendering, timer or visibility renewal');
  await page.locator('input[name=unlock]').fill(require('./gui_preview/runtime.cjs').PASSWORD);await page.locator('.definitive-access button[type=submit]').click();
  await require('./gui_preview/runtime.cjs').ready(page,'Bruno');
  await page.locator('[data-view=settings]').click();await page.locator('#profile-lock-settings').click();await expect(page.locator('dialog[open] [name=lock_minutes]')).toHaveValue('150');await page.keyboard.press('Escape');
  const after=await runtime.control('ORACLE','oracle');assert.deepEqual(after,saved);await assertClean(page,observed);
 }finally{await v.close();}
});

test('Maximum timer and reducing to five minutes use the confirmed new deadline',{timeout:120000},async()=>{
 const v=await fixedInactivityView(),{page,runtime,observed}=v;
 try{
  await saveNumericLock(page,240);const before=await runtime.control('ORACLE','oracle'),credentials={...observed.credentials};
  await v.at(14400);await expect(page.locator('body')).toHaveClass(/definitive-locked/);observed.expectHttpFailure('/api/state',409);
  const nativeDeadline=await runtime.control('SESSION_STATUS','session_status');
  const expired=await api(page,credentials,'/api/state?year=2026');
  require('node:fs').writeFileSync(require('node:path').join(runtime.directory,'..','maximum-timer-response.json'),JSON.stringify({nativeDeadline,status:expired.status,errorCode:expired.body.error?.code||null,bodyKeys:Object.keys(expired.body),hasState:!!expired.body.state},null,2)+'\n',{flag:'wx'});
  assert.equal(expired.status,409,'Native maximum deadline must reject the old session: '+JSON.stringify(nativeDeadline));
  assert.equal(expired.body.error.code,'session.expired');
  await page.locator('input[name=unlock]').fill(require('./gui_preview/runtime.cjs').PASSWORD);
  await page.locator('.definitive-access button[type=submit]').click();
  await require('./gui_preview/runtime.cjs').ready(page,'Bruno');
  await saveNumericLock(page,5);const reduced=await runtime.control('ORACLE','oracle'),reducedCredentials={...observed.credentials};assert.equal(reduced.meta[0].lock_minutes,5);assert.equal(reduced.revision,before.revision+1);
  await v.at(14699);await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  await v.at(14700);await expect(page.locator('body')).toHaveClass(/definitive-locked/);
  assert.equal((await api(page,reducedCredentials,'/api/state?year=2026')).body.error.code,'session.expired');
  assert.equal((await runtime.control('SESSION_STATUS','session_status')).active,false);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Numeric dialog languages, narrow spacing and fallback source labels',{timeout:120000},async()=>{
 for(const [language,theme,width,fallback]of [['it-IT','light',1440,false],['en-GB','dark',320,false],['it-IT','dark',320,true],['en-GB','light',320,true]]){
  const other=language==='it-IT'?'en-GB':'it-IT';
  const v=await protectedWarningView({language,theme,width,beforeVisit:async page=>{if(fallback)await page.route('**/locales/'+language+'.json',async route=>{const response=await route.fetch(),catalog=await response.json();delete catalog['profiles.lock.after'];delete catalog['profiles.lock.description'];await route.fulfill({response,json:catalog});});}}),{page,runtime,observed}=v;
  try{
   await page.evaluate(()=>{const sheet=new CSSStyleSheet();sheet.replaceSync('*{line-height:1.5!important;letter-spacing:.12em!important;word-spacing:.16em!important}p{margin-bottom:2em!important}');document.adoptedStyleSheets=[...document.adoptedStyleSheets,sheet];});
   await page.locator('[data-view=settings]').click();await page.locator('#profile-lock-settings').click();
   const field=page.locator('dialog[open] [name=lock_minutes]'),catalog=JSON.parse(readFileSync('web/locales/'+(fallback?other:language)+'.json','utf8'));
   await expect(field).toHaveAccessibleName(catalog['profiles.lock.after']);
   await expect(field).toHaveAccessibleDescription(catalog['profiles.lock.description']);
   if(fallback){const textLanguage=await field.evaluate(e=>({label:e.labels[0].querySelector('span').closest('[lang]').lang,description:document.getElementById(e.getAttribute('aria-describedby')).closest('[lang]').lang}));assert.deepEqual(textLanguage,{label:other,description:other});}
   for(const value of ['6','37','239','240']){await field.fill(value);assert.equal(await field.evaluate(e=>e.validity.valid),true);}
   await field.focus();await page.keyboard.press('ArrowDown');await expect(field).toHaveValue('239');
   const before=await runtime.control('ORACLE','oracle');await page.keyboard.press('Escape');assert.deepEqual(await runtime.control('ORACLE','oracle'),before);
   const size=await page.evaluate(()=>({width:innerWidth,scroll:document.documentElement.scrollWidth}));assert.ok(size.scroll<=size.width+1);
   assert.deepEqual(observed.errors,[]);assert.deepEqual(await page.evaluate(()=>globalThis.__cspViolations),[]);
  }finally{await v.close();}
 }
});

test('Ambiguous profile creation: a refused copy rereads the profile list, never adopts it or invites a duplicate', {timeout: 120000}, async () => {
  // Controlled equivalent of a browser resend after a lost reply: the page's ONE create request reaches the real
  // server twice and the page receives the genuine reply to the second copy. The repetition is this test's, not
  // Chromium's; the server creates once (and opens it), then refuses the copy with 400 profile.name_conflict.
  for (const [language, reread] of [['en-GB', true], ['it-IT', true], ['en-GB', false], ['it-IT', false]]) {
    const catalog = JSON.parse(readFileSync('web/locales/' + language + '.json', 'utf8'));
    const view = await visit(browser, {scenario: 'empty', language}), {page, runtime, observed} = view;
    observed.expectHttpFailure('/api/public/profiles/create', 400);
    try {
      let copies = null, loseBootstrap = false;
      await page.route('**/api/public/bootstrap', route => { if (!loseBootstrap) return route.continue(); loseBootstrap = false; return route.abort('failed'); });
      await page.route('**/api/public/profiles/create', async route => {
        const first = await route.fetch(), second = await route.fetch();
        copies = [first.status(), (await first.json()).access?.opened, second.status(), (await second.json()).error?.code];
        loseBootstrap = !reread;
        await route.fulfill({response: second});
      }, {times: 1});
      const form = page.locator('.definitive-access form');
      await form.locator('input[name=name]').fill('Synthetic Ambiguous');
      await form.locator('button.primary').click();
      const notice = page.locator('.definitive-access .notice.warning');
      await expect(notice).toHaveText(catalog[reread ? 'errors.profile.name_conflict_create' : 'errors.profile.name_conflict_create_unverified']);
      // the notice is an alert, inserted with its text, and the only visible one.
      await expect(notice).toHaveAttribute('role', 'alert');
      await expect(page.locator('.definitive-access [role=alert]:not([hidden]), .definitive-access [role=status]:not([hidden])')).toHaveCount(1);
      await expect(page.locator('html')).toHaveAttribute('lang', language);
      assert.deepEqual(copies, [200, true, 400, 'profile.name_conflict']);
      assert.equal(loseBootstrap, false, 'The list reread was attempted');
      if (reread) {
        // The reread list is shown (the chooser, no creation form); nothing is selected or opened by the matching name.
        await expect(page.locator('.definitive-access select[name=profile] option')).toHaveText(['Synthetic Ambiguous']);
        await expect(page.locator('.definitive-access input[name=name]')).toHaveCount(0);
        await assertClean(page, observed);
      } else {
        // No list could be read: the page says so and invites a check, without a local profile card from the draft.
        await expect(page.locator('.definitive-access h1')).toHaveText(catalog['app.stopped']);
        await expect(page.locator('.definitive-access')).not.toContainText('Synthetic Ambiguous');
        assert.deepEqual(observed.errors, []);
      }
      const profiles = (await api(page, observed.credentials, '/api/public/bootstrap', undefined, {publicCall: true})).body.profiles;
      assert.deepEqual(profiles.map(profile => profile.name), ['Synthetic Ambiguous'], 'Exactly one profile was created');
      assert.equal(observed.calls.filter(call => call.path === '/api/public/profiles/create').length, 1, 'No second creation from the page');
      assert.equal(observed.calls.some(call => call.path === '/api/public/open'), false, 'Nothing is opened by name');
      assert.equal(observed.credentials.session, undefined, 'No session was adopted by the page');
      assert.equal((await runtime.control('SESSION_STATUS', 'session_status')).active, false);
    } finally { await view.close(); }
  }
});

test('Ordinary profile name clash: creation rereads the list without touching the existing profile; rename keeps its own message', {timeout: 60000}, async () => {
  const catalog = JSON.parse(readFileSync('web/locales/it-IT.json', 'utf8'));
  const view = await visit(browser, {scenario: 'multiple'}), {page, runtime, observed} = view;
  observed.expectHttpFailure('/api/profile/rename', 400);
  observed.expectHttpFailure('/api/public/profiles/create', 400);
  try {
    await page.locator('.definitive-access select[name=profile]').selectOption({label: 'Alba'});
    await page.locator('.definitive-access form button.primary').click();
    await ready(page, 'Alba');
    const before = (await api(page, observed.credentials, '/api/public/bootstrap', undefined, {publicCall: true})).body.profiles;
    assert.deepEqual(before.map(profile => profile.name).sort(), ['Alba', 'Bruno']);
    await page.locator('[data-view=settings]').click();
    const profileButton = key => page.locator('#definitive-profile').getByRole('button', {name: catalog[key], exact: true});
    // Rename is unchanged: its clash keeps the ordinary message in its own dialog.
    await profileButton('profiles.rename.title').click();
    await page.locator('dialog[open] input[name=name]').fill('Bruno');
    await page.locator('dialog[open] .dialog-footer .primary').click();
    await expect(page.locator('dialog[open] [role=alert]')).toHaveText(catalog['errors.profile.name_conflict']);
    await page.keyboard.press('Escape');await expect(page.locator('dialog[open]')).toHaveCount(0);
    // Creation with the name of a pre-existing protected profile. The backend retires the current session before
    // it checks the name (existing behaviour), so the reread list is the coherent next screen.
    const opens = observed.calls.filter(call => call.path === '/api/public/open').length;
    await profileButton('profiles.create.title').click();
    const dialog = page.locator('dialog[open]');
    await dialog.locator('input[name=name]').fill('Bruno');
    await dialog.getByRole('button', {name: catalog['profiles.create.submit'], exact: true}).click();
    await expect(page.locator('.definitive-access .notice.warning')).toHaveText(catalog['errors.profile.name_conflict_create']);
    await expect(page.locator('.definitive-access select[name=profile] option')).toHaveText(['Alba', 'Bruno']);
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    const after = (await api(page, observed.credentials, '/api/public/bootstrap', undefined, {publicCall: true})).body.profiles;
    assert.deepEqual(after, before, 'The existing profile, its protection and the list are untouched');
    assert.equal(observed.calls.filter(call => call.path === '/api/public/profiles/create').length, 1);
    assert.equal(observed.calls.filter(call => call.path === '/api/public/open').length, opens, 'Nothing is opened or adopted');
    assert.equal((await runtime.control('SESSION_STATUS', 'session_status')).active, false);
    await assertClean(page, observed);
  } finally { await view.close(); }
});
