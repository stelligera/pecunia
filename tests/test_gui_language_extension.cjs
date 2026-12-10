'use strict';
// A compatible language is added to an ISOLATED COPY of the distribution with two JSON
// files only (web/locales/languages.json and the new catalogue) and used end to end through the normal runtime:
// static delivery, selector, saved preference, reload with the same session, texts, exact amounts, dates, XLSX
// export and language-independent import. The copy's other files are proved byte-identical to the candidate. The
// texts are synthetic markers ("FI ..."), not translations. Negative fixtures use separate copies.
const assert = require('node:assert/strict');
const {test, before, after} = require('node:test');
const {spawn, spawnSync} = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const {join, relative} = require('node:path');
const {chromium, expect} = require('playwright/test');
const {root, artifactDirectory} = require('./gui_test_support.cjs');

const python = join(root, '.venv/Scripts/python.exe');
const registry = JSON.parse(fs.readFileSync(join(root, 'web/locales/languages.json'), 'utf8'));
const english = JSON.parse(fs.readFileSync(join(root, 'web/locales/en-GB.json'), 'utf8'));
const italian = JSON.parse(fs.readFileSync(join(root, 'web/locales/it-IT.json'), 'utf8'));
// System is a preference, not another registered catalogue.
const defaultCatalog = JSON.parse(fs.readFileSync(join(root, 'web/locales', registry.default + '.json'), 'utf8'));
const systemOption = ['system', defaultCatalog['settings.interface.language_system'], registry.default];
const SPACES = new RegExp('[' + String.fromCharCode(0xa0, 0x202f) + ']', 'g');  // no-break and narrow no-break space
const plain = text => text.replace(SPACES, ' ');
// A synthetic catalogue: every EN text marked with the region ("FI Date"); the file name prefix is a plain word.
function synthetic(code) {
  const marker = code.split('-')[1] + ' ';
  const mark = value => typeof value === 'string' ? marker + value : Object.fromEntries(Object.entries(value).map(([form, text]) => [form, marker + text]));
  const catalog = Object.fromEntries(Object.entries(english).map(([key, value]) => [key, mark(value)]));
  catalog['exports.xlsx.file_name_prefix'] = code.split('-')[1] + '_movements';
  return catalog;
}
const sha = path => crypto.createHash('sha256').update(fs.readFileSync(path)).digest('hex');
function files(folder) {
  return fs.readdirSync(folder, {recursive: true, withFileTypes: true}).filter(entry => entry.isFile())
    .map(entry => relative(folder, join(entry.parentPath, entry.name)).replaceAll('\\', '/')).filter(path => !path.includes('__pycache__')).sort();
}

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

// A copy of the runtime sources (pecunia/, web/, the test worker). `languages` replaces the registry entries,
// `catalogues` adds files; nothing else is written.
function copy(name, {languages = registry.languages, catalogues = {}} = {}) {
  const base = artifactDirectory(name), dist = join(base, 'dist');
  fs.cpSync(join(root, 'pecunia'), join(dist, 'pecunia'), {recursive: true, filter: source => !source.includes('__pycache__')});
  fs.cpSync(join(root, 'web'), join(dist, 'web'), {recursive: true});
  fs.mkdirSync(join(dist, 'tests'));
  fs.copyFileSync(join(root, 'tests/gui_runtime_worker.py'), join(dist, 'tests/gui_runtime_worker.py'));
  fs.writeFileSync(join(dist, 'web/locales/languages.json'), JSON.stringify({...registry, languages}, null, 2) + '\n');
  for (const [file, content] of Object.entries(catalogues)) fs.writeFileSync(join(dist, 'web/locales', file), JSON.stringify(content, null, 2) + '\n');
  return {base, dist};
}
// Proof that only the two JSON files differ: every other file of the copy has the candidate's SHA-256.
function proveDataOnly(base, dist, added) {
  const candidate = {pecunia: files(join(root, 'pecunia')), web: files(join(root, 'web'))}, differences = [];
  let identical = 0;
  for (const folder of ['pecunia', 'web']) {
    const copied = files(join(dist, folder));
    for (const path of new Set([...candidate[folder], ...copied])) {
      const source = join(root, folder, path), target = join(dist, folder, path);
      if (!fs.existsSync(source) || !fs.existsSync(target) || sha(source) !== sha(target)) differences.push(folder + '/' + path);
      else identical++;
    }
  }
  assert.equal(sha(join(root, 'tests/gui_runtime_worker.py')), sha(join(dist, 'tests/gui_runtime_worker.py')));
  assert.deepEqual(differences.sort(), ['web/locales/languages.json', 'web/locales/' + added].sort(), 'only the two JSON files differ');
  const proof = {identical_files: identical + 1, differences: differences.sort(),
    registry_before: registry, registry_after: JSON.parse(fs.readFileSync(join(dist, 'web/locales/languages.json'), 'utf8')),
    catalogue: {file: 'web/locales/' + added, sha256: sha(join(dist, 'web/locales', added)), keys: Object.keys(JSON.parse(fs.readFileSync(join(dist, 'web/locales', added), 'utf8'))).length}};
  fs.writeFileSync(join(base, 'data-only-proof.json'), JSON.stringify(proof, null, 2) + '\n', {flag: 'wx'});
}

async function runtime(cwd, directory) {
  const child = spawn(python, ['-B', '-E', '-s', '-m', 'tests.gui_runtime_worker', directory, '--accounting'], {cwd, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe']});
  let stderr = '', buffered = '';
  const waiters = new Map(), exited = new Promise(done => child.once('exit', done));
  child.stderr.on('data', chunk => { stderr += chunk; });
  const url = await new Promise((resolve, reject) => {
    // A failed start must not leave the runtime alive.
    const fail = error => { child.kill(); reject(error); };
    const timer = setTimeout(() => fail(Error('Runtime did not publish its launch URL')), 15000);
    child.once('exit', code => { clearTimeout(timer); reject(Error('Runtime exited: ' + code + ' ' + stderr)); });
    child.stdout.on('data', chunk => {
      buffered += chunk;
      for (let end = buffered.indexOf('\n'); end >= 0; end = buffered.indexOf('\n')) {
        let value = {}; // the runtime also prints plain status lines: only JSON lines are control replies
        try { value = JSON.parse(buffered.slice(0, end)); } catch {}
        buffered = buffered.slice(end + 1);
        if (value.url) { clearTimeout(timer); resolve(value.url); }
        if (value.control && waiters.has(value.control)) { waiters.get(value.control)(value.value); waiters.delete(value.control); }
      }
    });
  });
  return {
    url, directory,
    oracle: () => new Promise(resolve => { waiters.set('oracle', resolve); child.stdin.write('ORACLE\n'); }),
    async stop() { child.stdin.end('STOP\n'); assert.equal(await exited, 0); assert.equal(stderr, '', 'No native stderr diagnostics'); }
  };
}
async function visit(page, url) { await page.clock.setFixedTime(new Date('2026-11-28T12:00:00Z')); await page.goto(url); }
async function ready(page) {
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  await expect(page.locator('#definitive-profile .definitive-profile-name')).toHaveText('Synthetic USD');
}
const options = page => page.locator('#settings-language option').evaluateAll(nodes => nodes.map(node => [node.value, node.textContent, node.lang]));
const statusOf = (page, path) => page.evaluate(async path => (await fetch(path, {cache: 'no-store'})).status, path);
const preference = instance => JSON.parse(fs.readFileSync(join(instance.directory, 'preferences.json'), 'utf8'));
async function choose(page, code) {
  await page.locator('[data-view=settings]').click(); await page.selectOption('#settings-language', code);
  await expect(page.locator('html')).toHaveAttribute('lang', code); await ready(page);
}
// Independent workbook oracle: openpyxl reads values, number formats and the sheet name of the saved file.
function workbook(path) {
  const code = 'import json,sys,openpyxl\nb=openpyxl.load_workbook(sys.argv[1])\ns=b.worksheets[0]\n' +
    'print(json.dumps({"sheets":b.sheetnames,"rows":[[c.value for c in r] for r in s.iter_rows()],' +
    '"formats":[[c.number_format for c in r] for r in s.iter_rows()]},default=str))';
  const result = spawnSync(python, ['-B', '-E', '-s', '-c', code, path], {encoding: 'utf8', windowsHide: true});
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
}
async function exportAll(page, base) {
  await page.locator('[data-view=transactions]').click();
  await page.locator('#filter-search').fill(''); await page.locator('#filter-search').press('Tab');
  await page.locator('#export').click();
  const download = page.waitForEvent('download'); await page.locator('dialog[open] .primary').click();
  const file = await download, path = join(base, crypto.randomUUID() + '.xlsx');
  await file.saveAs(path);
  return {name: file.suggestedFilename(), book: workbook(path)};
}
// Native preview of the same synthetic CSV and model through the page's own session (no language field exists).
const CSV = 'Date;Description;Amount;Currency\n24/11/2026;L10N import one;-1.234,56;USD\n25/11/2026;L10N import two;7,00;USD\n';
const MODEL = {name: 'Synthetic L10N model', columns: {date: 'Date', amount: 'Amount'}, description_headers: ['Description'], currency_headers: ['Currency'],
  sheet_names: [], header_row: null, amount_mode: 'signed', delimiter: ';', decimal: 'comma', date_format: 'dmy'};
function nativePreview(page, productId) {
  return page.evaluate(async ({csv, model, productId}) => {
    const {rpc} = await import('/api.js');
    const file = await rpc('/api/files', undefined, {file: new File([csv], 'l10n.csv', {type: 'text/csv'}), filename: 'l10n.csv'});
    return rpc('/api/import/preview', {file_id: file.id ?? file.file_id, model, product_id: productId});
  }, {csv: CSV, model: MODEL, productId});
}
// The whole native candidate of each row (date, kind, amount, description...) plus its classification.
const canonical = preview => preview.rows.map(row => ({source_row: row.source_row, classification: row.classification, candidate: row.candidate}));
const signedAmounts = preview => preview.rows.map(({candidate}) => candidate.kind === 'expense' ? -candidate.amount_minor : candidate.amount_minor);
function failures(page, expected = new Set()) {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('response', response => { const path = new URL(response.url()).pathname; if (response.status() >= 400 && !expected.has(path)) errors.push(response.status() + ' ' + path); });
  return errors;
}
// The keypad decimal key with NumLock on, as Windows reports it (VK_DECIMAL, code NumpadDecimal, key "."). Playwright's
// own "NumpadDecimal" models NumLock off (no character), so the event is sent through the Chromium protocol. A
// synthetic event, not a physical keyboard: the physical check remains a separate manual procedure.
async function keypadDecimal(page) {
  const cdp = await page.context().newCDPSession(page), key = {key: '.', code: 'NumpadDecimal', windowsVirtualKeyCode: 110, nativeVirtualKeyCode: 110, location: 3};
  await cdp.send('Input.dispatchKeyEvent', {type: 'keyDown', text: '.', unmodifiedText: '.', ...key});
  await cdp.send('Input.dispatchKeyEvent', {type: 'keyUp', ...key});
  await cdp.detach();
}
async function newExpense(page, amount, description) {
  await page.locator('#new-movement').click(); await page.locator('#edit-kind').selectOption('expense');
  await page.locator('#edit-date').fill('2026-11-26'); await page.locator('#edit-account').selectOption({label: 'Synthetic Account'});
  await page.locator('#edit-amount').fill(amount); await page.locator('#edit-description').fill(description);
  await page.locator('#edit-category').selectOption({index: 1}); await page.locator('#edit-form [type=submit]').click();
}

test('L10N fi-FI added with two JSON files only, end to end on an isolated copy (selector, preference, texts, amounts, dates, export, import)', {timeout: 240000}, async () => {
  const finnish = synthetic('fi-FI');
  const {base, dist} = copy('language-extension-fi', {languages: [...registry.languages, {code: 'fi-FI', name: 'Suomi', xlsx_date_format: 'dd.mm.yyyy'}], catalogues: {'fi-FI.json': finnish}});
  proveDataOnly(base, dist, 'fi-FI.json');
  const instance = await runtime(dist, join(base, 'data'));
  // An Italian browser: without a saved choice the preference is System, which would otherwise already show Finnish.
  const context = await browser.newContext({locale: registry.default}), page = await context.newPage();
  const errors = failures(page, new Set(['/locales/fi.json', '/locales/FI-fi.json']));  // deliberate 404 probes
  try {
    await visit(page, instance.url); await ready(page);
    await expect(page.locator('html')).toHaveAttribute('lang', registry.default, 'no saved preference: System, Italian browser');
    // Static delivery: the registry and the registered catalogues; the old short names do not exist.
    assert.deepEqual(await page.evaluate(async () => (await (await fetch('/locales/languages.json')).json()).languages.map(language => language.code)), [...registry.languages.map(language => language.code), 'fi-FI']);
    for (const [path, status] of [['/locales/fi-FI.json', 200], ['/locales/fi.json', 404], ['/locales/FI-fi.json', 404]]) assert.equal(await statusOf(page, path), status, path);
    await page.locator('[data-view=settings]').click();
    assert.deepEqual(await options(page), [systemOption, ...registry.languages.map(language => [language.code, language.name, language.code]), ['fi-FI', 'Suomi', 'fi-FI']]);
    await page.selectOption('#settings-theme', 'dark'); await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
    const account = (await instance.oracle()).products.find(product => product.name === 'Synthetic Account');
    // Choosing Finnish saves the tag and reloads into the same profile session; the theme is kept.
    await choose(page, 'fi-FI');
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
    assert.deepEqual(preference(instance), {format: 'pecunia-preferences', format_version: 1, theme: 'dark', language: 'fi-FI'});
    await page.locator('[data-view=settings]').click();
    await expect(page.locator('#settings-language')).toHaveValue('fi-FI');
    await expect(page.locator('#settings-language-heading span')).toHaveText(finnish['settings.interface.language']);
    await expect(page.locator('#localization-warning')).toBeHidden();
    // Exact amounts and dates in fi-FI: display, input, refusal of another convention, editor value read back.
    await page.locator('[data-view=transactions]').click();
    await page.locator('#filter-search').fill('Synthetic Income'); await page.locator('#filter-search').press('Tab');
    await expect(page.locator('#transactions-body')).toContainText('01.11.2026');
    const shown = await page.evaluate(() => new Intl.NumberFormat('fi-FI', {style: 'currency', currency: 'USD'}).format(1000.01));
    assert.ok(plain(await page.locator('#transactions-body').textContent()).includes(plain(shown)), 'fi-FI display of 100001 minor units');
    let db = await instance.oracle(); const revision = db.revision;
    await newExpense(page, '1,234.56', 'L10N fi movement');
    const formatMessage = finnish['validation.amount_format'].replace('{decimal}', ',').replace('{example}', '12,34');
    await expect(page.locator('#edit-error')).toHaveText(formatMessage);
    assert.equal((await instance.oracle()).revision, revision, 'A refused amount writes nothing');
    await page.locator('#edit-amount').fill('1 234,56'); await page.locator('#edit-form [type=submit]').click();
    await expect(page.locator('#edit-dialog')).not.toBeVisible();
    db = await instance.oracle();
    const movement = db.transactions.find(row => row.description === 'L10N fi movement');
    assert.equal(movement.amount_minor, -123456); assert.equal(db.revision, revision + 1);
    await page.locator('#filter-search').fill('L10N fi movement'); await page.locator('#filter-search').press('Tab');
    await page.locator('#transactions-body [data-edit="' + movement.id + '"]').click();
    await expect(page.locator('#edit-amount')).toHaveValue('1234,56');
    await page.keyboard.press('Escape');
    // XLSX: every label, the sheet name and the file name prefix from the catalogue, the date format from the
    // registry; the same numbers and currency as the Italian export.
    const fi = await exportAll(page, base);
    assert.match(fi.name, /^FI_movements_\d{8}_\d{6}\.xlsx$/);
    assert.deepEqual(fi.book.sheets, [finnish['exports.xlsx.sheet_name']]);
    assert.deepEqual(fi.book.rows[0], ['date', 'group', 'product_type', 'product', 'kind', 'category', 'description', 'amount', 'deduction', 'notes'].map(column => finnish['exports.xlsx.headers.' + column]));
    const row = fi.book.rows.findIndex(cells => cells[6] === 'L10N fi movement');
    assert.equal(fi.book.rows[row][7], -1234.56); assert.equal(fi.book.rows[row][4], finnish['exports.xlsx.kinds.expense']); assert.equal(fi.book.rows[row][2], finnish['products.types.checking']);
    assert.equal(fi.book.formats[row][0], 'dd.mm.yyyy'); assert.equal(fi.book.formats[row][7], '#,##0.00 "USD"');
    assert.equal(fi.book.rows.length - 1, db.transactions.length, 'every movement exported');
    assert.equal((await instance.oracle()).revision, db.revision, 'Export writes nothing');
    const finnishPreview = await nativePreview(page, account.id);
    await choose(page, 'it-IT');
    assert.equal(preference(instance).language, 'it-IT');
    const it = await exportAll(page, base);
    assert.match(it.name, /^movimenti_\d{8}_\d{6}\.xlsx$/);
    assert.deepEqual(it.book.sheets, [italian['exports.xlsx.sheet_name']]);
    const values = book => book.rows.slice(1).map(cells => [cells[0], cells[3], cells[6], cells[7], cells[8], cells[9]]);
    assert.deepEqual(values(fi.book), values(it.book), 'same dates, products, texts, amounts and deductions in both languages');
    assert.deepEqual(fi.book.formats.slice(1).map(cells => cells[7]), it.book.formats.slice(1).map(cells => cells[7]), 'same currency format');
    // Import is independent of the UI language: the same file and model give the same native preview.
    const italianPreview = await nativePreview(page, account.id);
    assert.deepEqual(canonical(italianPreview), canonical(finnishPreview));
    assert.deepEqual(signedAmounts(italianPreview), [-123456, 700]);
    assert.deepEqual(errors, []);
  } finally { await context.close(); await instance.stop(); }
});

test('L10N es-ES and fr-CH data only (fr-CH money separators), an unregistered catalogue and an unsupported registered locale (separate negative copies)', {timeout: 180000}, async () => {
  // es-ES and fr-CH: data only; a de-DE.json beside them is NOT registered and must never be served or offered.
  const spanish = synthetic('es-ES'), swissFrench = synthetic('fr-CH');
  const {base, dist} = copy('language-extension-es', {languages: [...registry.languages, {code: 'es-ES', name: 'Español', xlsx_date_format: 'dd/mm/yyyy'}, {code: 'fr-CH', name: 'Français (Suisse)', xlsx_date_format: 'dd.mm.yyyy'}],
    catalogues: {'es-ES.json': spanish, 'fr-CH.json': swissFrench, 'de-DE.json': synthetic('de-DE')}});
  let instance = await runtime(dist, join(base, 'data'));
  // An Italian browser, so that choosing Spanish is an explicit change from the System preference.
  let context = await browser.newContext({locale: registry.default}), page = await context.newPage();
  let errors = failures(page, new Set(['/locales/de-DE.json']));
  try {
    await visit(page, instance.url); await ready(page);
    assert.equal(await statusOf(page, '/locales/de-DE.json'), 404);
    await page.locator('[data-view=settings]').click();
    assert.deepEqual((await options(page)).map(([code]) => code), ['system', ...registry.languages.map(language => language.code), 'es-ES', 'fr-CH']);
    await choose(page, 'es-ES');
    await page.locator('[data-view=transactions]').click();
    await page.locator('#filter-search').fill('Synthetic Income'); await page.locator('#filter-search').press('Tab');
    assert.ok(plain(await page.locator('#transactions-body').textContent()).includes('1.000,01 US$'), 'es-ES display of 100001 minor units');
    const db = await instance.oracle();
    await newExpense(page, '1.234,56', 'L10N es movement');
    await expect(page.locator('#edit-dialog')).not.toBeVisible();
    assert.equal((await instance.oracle()).transactions.find(row => row.description === 'L10N es movement').amount_minor, -123456);
    assert.equal((await instance.oracle()).revision, db.revision + 1);
    // fr-CH: plain numbers use "," as decimal separator but money uses "." (1 000.01 $US). Display, editor value,
    // parser and message follow the money format of Chromium's own Intl; the number convention is refused.
    await choose(page, 'fr-CH');
    await page.locator('[data-view=transactions]').click();
    await page.locator('#filter-search').fill('Synthetic Income'); await page.locator('#filter-search').press('Tab');
    const swiss = await page.evaluate(() => ({number: new Intl.NumberFormat('fr-CH').format(1000.01), money: new Intl.NumberFormat('fr-CH', {style: 'currency', currency: 'USD'}).format(1000.01)}));
    assert.ok(swiss.number.endsWith(',01') && swiss.money.includes('.01'), 'the difference under test: ' + JSON.stringify(swiss));
    assert.ok(plain(await page.locator('#transactions-body').textContent()).includes(plain(swiss.money)), 'fr-CH money display');
    const before = (await instance.oracle()).revision;
    await newExpense(page, '12,34', 'L10N fr-CH movement');
    await expect(page.locator('#edit-error')).toHaveText(swissFrench['validation.amount_format'].replace('{decimal}', '.').replace('{example}', '12.34'));
    assert.equal((await instance.oracle()).revision, before, 'A refused amount writes nothing');
    await page.locator('#edit-amount').fill('1234.56'); await page.locator('#edit-form [type=submit]').click();
    await expect(page.locator('#edit-dialog')).not.toBeVisible();
    const swissMovement = (await instance.oracle()).transactions.find(row => row.description === 'L10N fr-CH movement');
    assert.equal(swissMovement.amount_minor, -123456);
    await page.locator('#filter-search').fill('L10N fr-CH movement'); await page.locator('#filter-search').press('Tab');
    await page.locator('#transactions-body [data-edit="' + swissMovement.id + '"]').click();
    await expect(page.locator('#edit-amount')).toHaveValue('1234.56');
    await page.keyboard.press('Escape');
    assert.deepEqual(errors, []);
  } finally { await context.close(); await instance.stop(); }
  // A registered tag the browser cannot really support (zz-ZZ falls back silently in Intl): the start stops with
  // the emergency notice; no editor, preference or amount is ever reached.
  const broken = copy('language-extension-zz', {languages: [...registry.languages, {code: 'zz-ZZ', name: 'Synthetic', xlsx_date_format: 'dd/mm/yyyy'}], catalogues: {'zz-ZZ.json': synthetic('zz-ZZ')}});
  instance = await runtime(broken.dist, join(broken.base, 'data'));
  context = await browser.newContext({locale: 'it-IT'}); page = await context.newPage();
  try {
    await visit(page, instance.url);
    await expect(page.locator('body > p.notice.danger[role=alert]')).toHaveText('Open Pecunia from the application’s launch link to continue.');
    await expect(page.locator('body > p.notice.danger[role=alert]')).toHaveAttribute('lang', 'en');
    await expect(page.locator('body')).toHaveClass(/definitive-locked/);
    await expect(page.locator('#edit-amount')).not.toBeVisible();
    assert.equal(fs.existsSync(join(instance.directory, 'preferences.json')), false);
  } finally { await context.close(); await instance.stop(); }
});

test('L10N the distributed product serves exactly its registry; numeric keypad and amount messages in it-IT and en-GB', {timeout: 120000}, async () => {
  const instance = await runtime(root, join(artifactDirectory('language-product'), 'data'));
  const context = await browser.newContext({locale: 'es-ES'}), page = await context.newPage();
  try {
    await visit(page, instance.url); await ready(page);
    await expect(page.locator('html')).toHaveAttribute('lang', registry.default, 'the registry default, not the browser language');
    await page.locator('[data-view=settings]').click();
    assert.deepEqual(await options(page), [systemOption, ...registry.languages.map(language => [language.code, language.name, language.code])]);
    const registered = new Set(registry.languages.map(language => language.code));
    assert.equal(await statusOf(page, '/locales/languages.json'), 200);
    for (const code of registered) assert.equal(await statusOf(page, '/locales/' + code + '.json'), 200, code);
    for (const code of ['it', 'en', 'es-ES', 'de-DE', 'fr-FR', 'fi-FI', 'en-US'].filter(code => !registered.has(code))) {
      assert.equal(await statusOf(page, '/locales/' + code + '.json'), 404, code);
      const refused = await page.evaluate(async language => {
        const {rpc} = await import('/api.js');
        try { await rpc('/api/public/preferences', {theme: 'system', language}, {publicCall: true}); return null; } catch (error) { return error.code; }
      }, code);
      assert.equal(refused, 'data.invalid', code);
    }
    assert.equal(fs.existsSync(join(instance.directory, 'preferences.json')), false, 'A refused language writes nothing');
    // Numeric keypad (it-IT): its decimal key types the locale separator at the caret, with native undo; the
    // "." of the main keyboard and a pasted "12.34" are not converted and stay refused with the explained format.
    await page.locator('[data-view=transactions]').click();
    const revision = (await instance.oracle()).revision;
    await page.locator('#new-movement').click();
    const amount = page.locator('#edit-amount');
    await amount.fill(''); await amount.pressSequentially('12'); await keypadDecimal(page); await amount.pressSequentially('34');
    await expect(amount).toHaveValue('12,34');
    await amount.fill('1299'); await amount.evaluate(field => field.setSelectionRange(2, 4));
    await keypadDecimal(page); await expect(amount).toHaveValue('12,', 'the selection is replaced once');
    await page.keyboard.press('Control+z'); await expect(amount).toHaveValue('1299', 'native undo of the keypad insertion');
    await amount.fill(''); await amount.pressSequentially('12.34'); await expect(amount).toHaveValue('12.34', 'the main keyboard dot is never converted');
    await page.locator('#edit-kind').selectOption('expense'); await page.locator('#edit-date').fill('2026-11-26');
    await page.locator('#edit-account').selectOption({label: 'Synthetic Account'}); await page.locator('#edit-description').fill('L10N keypad');
    await page.locator('#edit-category').selectOption({index: 1}); await page.locator('#edit-form [type=submit]').click();
    const message = italian['validation.amount_format'].replace('{decimal}', ',').replace('{example}', '12,34');
    await expect(page.locator('#edit-error')).toHaveText(message);
    await expect(amount).toHaveValue('12.34', 'the typed value is kept');
    assert.equal((await instance.oracle()).revision, revision, 'nothing written');
    await amount.fill('1.234'); await page.locator('#edit-form [type=submit]').click();
    await expect(page.locator('#edit-dialog')).not.toBeVisible();
    const saved = (await instance.oracle()).transactions.find(row => row.description === 'L10N keypad');
    assert.equal(saved.amount_minor, -123400, '1.234 in it-IT is 1234,00');
    // en-GB: the keypad already types the locale separator; nothing is changed, and the message shows "12.34".
    await choose(page, 'en-GB');
    await page.locator('[data-view=transactions]').click();
    const englishRevision = (await instance.oracle()).revision;
    await newExpense(page, '12,34', 'L10N keypad en');
    await expect(page.locator('#edit-error')).toHaveText(english['validation.amount_format'].replace('{decimal}', '.').replace('{example}', '12.34'));
    assert.equal((await instance.oracle()).revision, englishRevision, 'nothing written');
    await amount.fill(''); await amount.pressSequentially('12'); await keypadDecimal(page); await amount.pressSequentially('34');
    await expect(amount).toHaveValue('12.34');
    await page.keyboard.press('Escape');
  } finally { await context.close(); await instance.stop(); }
});
