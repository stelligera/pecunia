/* Definitive ES contracts. Synthetic DTOs and DOM primitives only; no classic-script VM bootstrap. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');

// Localisation contract. Keys are semantic and
// language-neutral; both catalogues are peers; every key is reachable from the
// code; engine codes are identities whose messages live at errors.<code>.
const keyAreas = ['about','app','backups','categories','common','currencies','dashboard','errors','exports','imports','models','plans','products','profiles','rules','settings','transactions','updates','validation'];
const keyPattern = /^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$/;
// Keys built at run time from a known domain: prefix in the code -> complete domain.
const keyFamilies = {
  'backups.automatic.frequencies.': ['daily','weekly','monthly'],
  'imports.mapping.required.': ['date','description'],
  'imports.classification.': ['new','possible','existing'],
  'imports.suggestion.': ['transfer','plan'],
  'models.columns.': ['date','amount','income','expense','category','note'],  // pecunia/settings.py MODEL_COLUMNS
  'models.options.': ['description_headers','currency_headers','sheet_names','header_row','delimiter','amount_mode','decimal','date_format','product_type'],
  'models.values.': ['signed','split','auto','comma','dot','dmy','mdy','ymd'],
  'plans.status.': ['pending','expired','matched'],
  'plans.summary.count.': ['pending','expired','matched'],
  'profiles.password.strength.': ['weak','fair','good','strong'],
  'currencies.': ['eur','usd','gbp','chf'],
  'settings.appearance.': ['system','light','dark'],
  'products.types.': ['checking','prepaid_card','cash','wallet'],
  'categories.delete_all.effect.': ['categories','movements','plans','rules'],
  "section+'.delete_all.": ['models','rules'].flatMap(section => ['title','description','preserved','consent','blocked_by_draft','done'].map(part => section + '.delete_all.' + part))
};
// Codes intentionally shown with the generic errors.engine.failed message. Only `internal`: it hides an
// unexpected engine failure on purpose. Every other engine or local code needs errors.<code> or a justified
// sharedErrorKeys entry.
const genericErrorCodes = ['internal'];
function checkLocalizationContract(catalogs, html) {
  // Every catalogue is a peer: compare each one with the sorted union, whatever the number or order of catalogues.
  const languages = Object.keys(catalogs);
  const keys = [...new Set(languages.flatMap(language => Object.keys(catalogs[language])))].sort();
  for (const language of languages) assert.deepEqual(Object.keys(catalogs[language]), keys, language + ' has every key, sorted');
  const textNames = text => [...text.matchAll(/\{([a-zA-Z]\w*)\}/g)].map(match => match[1]);
  const placeholderNames = value => new Set((typeof value === 'string' ? [value] : Object.values(value)).flatMap(textNames));
  for (const key of keys) {
    assert.match(key, keyPattern, key + ' is lowercase dot/snake_case');
    assert.ok(keyAreas.includes(key.split('.')[0]), key + ' belongs to a known area');
    assert.doesNotMatch(key, /_[0-9a-f]{6}(?:$|\.)|\.p\d$/, key + ' carries no hash or positional name');
    assert.ok(!keys.some(other => other.startsWith(key + '.')), key + ' is not also a key prefix');
    const values = languages.map(language => catalogs[language][key]);
    assert.equal(new Set(values.map(value => typeof value)).size, 1, key + ' is plural in every catalogue or in none');
    // Checked per text and per plural form: a union of forms could hide a lost value. Only plural forms may omit {count}.
    const union = new Set(values.flatMap(value => [...placeholderNames(value)]));
    for (const [index, value] of values.entries()) {
      for (const text of typeof value === 'string' ? [value] : Object.values(value)) {
        const present = new Set(textNames(text));
        const missing = [...union].filter(name => !present.has(name) && !(typeof value !== 'string' && name === 'count'));
        assert.deepEqual(missing, [], languages[index] + ' ' + key + ' shows every placeholder');
      }
    }
    for (const name of union) assert.doesNotMatch(name, /^p\d+$/, key + ' uses semantic placeholder names');
  }
  const scripts = fs.readdirSync('web').filter(name => name.endsWith('.js')).map(name => fs.readFileSync('web/' + name, 'utf8')).join('\n');
  // The engine reads the export texts from the same catalogues (pecunia/exports.py: one static concept -> key map).
  const engine = fs.readFileSync('pecunia/exports.py', 'utf8');
  assert.doesNotMatch(scripts, /I18n\.message|sourceKeys|\.catalog\(\)/, 'No reverse translation from displayed text');
  const literals = new Set([...scripts.matchAll(/['"`]([a-z][a-z0-9_.]*)['"`]/g)].map(match => match[1]));
  // Engine keys: the double-quoted export keys of its map (exports.*) and the GUI keys it reuses (products.types.*).
  const engineKeys = [...engine.matchAll(/"((?:exports|products)\.[a-z0-9_.]+)"/g)].map(match => match[1]);
  assert.ok(engineKeys.length >= 18, 'The engine export keys are found');
  for (const key of engineKeys) { assert.ok(keys.includes(key), 'Engine uses a defined key: ' + key); literals.add(key); }
  const htmlKeys = [...html.matchAll(/data-(?:i18n(?:-[a-z-]+)?|money-label)="([^"]+)"/g)].map(match => match[1]);
  for (const key of htmlKeys) assert.ok(keys.includes(key), 'index.html uses a defined key: ' + key);
  for (const literal of literals) {
    if (keyPattern.test(literal) && keyAreas.includes(literal.split('.')[0]) && !literal.startsWith('errors.')) assert.ok(keys.includes(literal), 'Code uses a defined key: ' + literal);
  }
  const reachable = new Set([...literals, ...htmlKeys]);
  for (const [prefix, domain] of Object.entries(keyFamilies)) {
    assert.ok(scripts.includes(prefix.startsWith('section') ? prefix : "'" + prefix + "'+"), 'Family is built in the code: ' + prefix);
    for (const value of domain) {
      const key = prefix.startsWith('section') ? value : prefix + value;
      assert.ok(keys.includes(key), 'Family member is defined: ' + key);
      reachable.add(key);
    }
  }
  // Error codes: the engine sets in pecunia/api.py plus codes raised by the frontend.
  const api = fs.readFileSync('pecunia/api.py', 'utf8');
  const engineCodes = ['_DOMAIN_CODES', '_ACCOUNTING_CODES', '_FILE_CODES', '_UPDATE_CODES'].flatMap(name => {
    const set = api.match(new RegExp('^' + name + ' = frozenset\\(\\(([^)]*)\\)\\)', 'm'));
    assert.ok(set, name + ' found in pecunia/api.py');
    return [...set[1].matchAll(/"([^"]+)"/g)].map(match => match[1]);
  });
  const shared = Object.fromEntries([...fs.readFileSync('web/api.js', 'utf8').match(/const sharedErrorKeys=\{([^}]*)\}/)[1].matchAll(/'([^']+)':'([^']+)'/g)].map(match => [match[1], match[2]]));
  for (const target of Object.values(shared)) assert.ok(keys.includes(target), 'Shared error message is defined: ' + target);
  // A code is an identity, never a catalogue key: `fail`, `failure`, `fileError`, `localError` and literal
  // `{code:'...'}` objects must not receive a key (no `errors.` prefix, no complete key).
  // Every literal inside fail(...), failure(...) and fileError(...) is a code, ternary branches included.
  const codeArguments = [...scripts.matchAll(/\b(?:fail|failure|fileError)\(([^()]*)\)/g)].flatMap(match => [...match[1].matchAll(/'([^']+)'/g)].map(literal => literal[1]));
  const codeLiterals = [...scripts.matchAll(/(?:\b(?:fail|failure|fileError|localError)\(\s*|\bcode\s*:\s*)'([^']+)'/g)].map(match => match[1]);
  // Test fixtures answer with engine-shaped errors: their codes follow the same rule.
  const fixtureCodes = fs.readdirSync('tests').filter(name => name.endsWith('.cjs')).flatMap(name => [...fs.readFileSync('tests/' + name, 'utf8').matchAll(/\bcode\s*:\s*['"]([^'"]+)['"]/g)].map(match => match[1]));
  for (const code of [...codeArguments, ...codeLiterals, ...fixtureCodes]) {
    assert.ok(!code.startsWith('errors.') && !keys.includes(code), 'A catalogue key is used as an error code: ' + code);
  }
  assert.ok(!/errors\.errors\./.test(scripts + JSON.stringify(catalogs)), 'No doubled errors. prefix');
  // localError() carries its own message key; its code only classifies the error and needs no errors.<code>.
  const ownMessageCodes = [...scripts.matchAll(/\blocalError\(\s*'([^']+)'/g)].map(match => match[1]);
  const localCodes = codeLiterals.filter(code => !['view.superseded','action.cancelled', ...ownMessageCodes].includes(code));
  for (const code of new Set([...engineCodes, ...localCodes])) {
    const dedicated = keys.includes('errors.' + code) || Object.hasOwn(shared, code);
    assert.ok(dedicated !== genericErrorCodes.includes(code), code + (dedicated ? ' has a message: remove it from genericErrorCodes' : ' needs errors.' + code + ' or an explicit generic entry'));
    if (keys.includes('errors.' + code)) reachable.add('errors.' + code);
  }
  for (const key of keys.filter(key => key.startsWith('errors.'))) if (literals.has(key.slice(7))) reachable.add(key);
  assert.deepEqual(keys.filter(key => !reachable.has(key)), [], 'Every catalogue key is used by the code');
}
// Exact amounts and civil dates in synthetic locales. A synthetic registry adds
// es-ES, de-DE, fr-FR, fi-FI and de-CH with copies of the EN texts: only number and date conventions are tested
// here, not translations. Every expected value is an explicit integer of minor units, never derived from the code
// under test. Separators that differ between Intl data versions (de-CH: ' or U+2019) are checked against an
// explicit set and then used.
function checkAmountsInLocales(localization, ui, initializeUI, catalogs) {
  const tags = ['it-IT', 'en-GB', 'es-ES', 'de-DE', 'fr-FR', 'fi-FI', 'de-CH'];
  const names = {'it-IT': 'Italiano', 'en-GB': 'English', 'es-ES': 'Español', 'de-DE': 'Deutsch', 'fr-FR': 'Français', 'fi-FI': 'Suomi', 'de-CH': 'Deutsch (Schweiz)'};
  const synthetic = {default: 'it-IT', fallback: ['en-GB', 'it-IT'], languages: tags.map(code => ({code, name: names[code], xlsx_date_format: 'dd/mm/yyyy'}))};
  const texts = Object.fromEntries(tags.map(code => [code, catalogs[code] ?? catalogs['en-GB']]));
  const max = 10_000_000_000_000, NBSP = '\u00a0', NNBSP = '\u202f', MINUS = '\u2212';
  // Oracle of the conventions (Node ICU 78.3 / CLDR 48 and Chromium agree on these; de-CH group: see above).
  const decimalOf = {'it-IT': ',', 'en-GB': '.', 'es-ES': ',', 'de-DE': ',', 'fr-FR': ',', 'fi-FI': ',', 'de-CH': '.'};
  initializeUI('de-CH', synthetic, texts);
  const swissGroup = localization.I18n.conventions.money.CHF.group;
  assert.ok(["'", '\u2019'].includes(swissGroup), 'de-CH groups with an apostrophe');
  const same = value => Object.fromEntries(tags.map(code => [code, value]));
  const only = (value, ...accepting) => Object.fromEntries(tags.map(code => [code, accepting.includes(code) ? value : null]));
  const dotGroups = ['it-IT', 'es-ES', 'de-DE'];  // dot groups, comma decimals
  const spaceGroups = ['fr-FR', 'fi-FI'];  // space-like groups (fr NNBSP, fi NBSP), comma decimals
  const commaDecimals = [...dotGroups, ...spaceGroups], dotDecimals = ['en-GB', 'de-CH'];
  // [input, expected minor units per locale]; null means refused with the localised format error and no value.
  const table = [
    ['1.234,56', only(123456, ...dotGroups)], ['1,234.56', only(123456, 'en-GB')], ['1' + swissGroup + '234.56', only(123456, 'de-CH')],
    ['1 234,56', only(123456, ...spaceGroups)], ['1' + NNBSP + '234,56', only(123456, ...spaceGroups)], ['1' + NBSP + '234,56', only(123456, ...spaceGroups)],
    ['1234,56', only(123456, ...commaDecimals)], ['1234.56', only(123456, ...dotDecimals)],
    ['12,34', only(1234, ...commaDecimals)], ['12.34', only(1234, ...dotDecimals)],
    ['1.234', only(123400, ...dotGroups)], ['1,234', only(123400, 'en-GB')], ['1' + swissGroup + '234', only(123400, 'de-CH')],
    ['12.345', only(1234500, ...dotGroups)], ['12,345', only(1234500, 'en-GB')],
    ['1.234.567,89', only(123456789, ...dotGroups)], ['1,234,567.89', only(123456789, 'en-GB')],
    ['1 234 567,89', only(123456789, ...spaceGroups)],
    ['-0,01', only(-1, ...commaDecimals)], ['-0.01', only(-1, ...dotDecimals)], ['0,01', only(1, ...commaDecimals)],
    [MINUS + '12,34', only(-1234, 'fi-FI')], [MINUS + '1 234,56', only(-123456, 'fi-FI')],
    ['0', same(0)], ['-0', same(0)], ['+12', same(1200)], ['12', same(1200)],
    ['100000000000', same(max)], ['-100000000000', same(-max)],
    ['100.000.000.000,00', only(max, ...dotGroups)], ['100,000,000,000.00', only(max, 'en-GB')],
    ['€ 12,34', only(1234, ...commaDecimals)], ['12,34' + NBSP + '€', only(1234, ...commaDecimals)],
    ['-€12.34', only(-1234, ...dotDecimals)], ['€-12.34', only(-1234, ...dotDecimals)], ['EUR 12', same(1200)], ['12EUR', same(1200)],
    ['  12  ', same(1200)], ['1,001', only(100100, 'en-GB')], ['1.001', only(100100, ...dotGroups)],
    ['1.001,5', only(100150, ...dotGroups)],
    // Refused everywhere: malformed groups, signs, exponents, other digits, missing digits, extra decimals.
    ...['1.2.3,4', '1,2,3', '1.23.456,78', '1,23,456.78', '12 34', '1 2', '1e3', '1E3', '--1', '+-1', '-+1', '- 12', '1-',
      '', '   ', ',5', '.5', '12,', '12.', '0,001', '0.001', 'Infinity', 'NaN', '0x10', '12abc', MINUS + '-1',
      '١٢', '１２', '€12€', 'EUR12EUR', '12 £', '$12', '1' + NNBSP + '234.56', "1'2'3.4"].map(input => [input, same(null)])
  ];
  // Oracle cross-check: one string never means two different amounts in two locales.
  for (const [input, expected] of table) {
    assert.ok(new Set(Object.values(expected).filter(value => value !== null)).size <= 1, 'fixture ' + JSON.stringify(input));
  }
  for (const code of tags) {
    initializeUI(code, synthetic, texts);
    const decimal = decimalOf[code];
    assert.equal(localization.I18n.locale, code);
    assert.equal(localization.I18n.conventions.money.EUR.decimal, decimal, code + ' decimal separator');
    ui.setMonetaryContext({currency_code: 'EUR', minor_digits: 2, scale: 100, max_amount_minor: max});
    // The format message names the separator and shows an example in the same convention (12,34 or 12.34).
    const formatMessage = localization.t('validation.amount_format', {decimal, example: '12' + decimal + '34'});
    assert.ok(formatMessage.includes('12' + decimal + '34'), code + ' format message example');
    for (const [input, expected] of table) {
      const want = expected[code], label = code + ' ' + JSON.stringify(input);
      if (want === null) assert.throws(() => ui.parseAmount(input), error => error.message === formatMessage, label);
      else assert.ok(Object.is(ui.parseAmount(input), want), label + ' = ' + want);
    }
    assert.throws(() => ui.parseAmount('100000000000' + decimal + '01'), error => error.message === localization.t('validation.amount_too_large'), code + ' max + 1');
    assert.throws(() => ui.parseAmount('-100000000000' + decimal + '01'), error => error.message === localization.t('validation.amount_too_large'), code + ' -max - 1');
    assert.equal(ui.positiveAmount('12' + decimal + '34'), 1234);
    for (const refused of ['-12' + decimal + '34', MINUS + '12' + decimal + '34', '0', '-0' + decimal + '00']) assert.throws(() => ui.positiveAmount(refused), code + ' positive ' + refused);
    // Round trips for every currency: the editor value and the displayed (pasted) value read back exactly.
    for (const currency of ['EUR', 'USD', 'GBP', 'CHF']) {
      ui.setMonetaryContext({currency_code: currency, minor_digits: 2, scale: 100, max_amount_minor: max});
      for (const value of [0, 1, -1, 99, -100, 123456, -123456789, 9_007_199_254_740, max, -max]) {
        assert.equal(ui.parseAmount(ui.formatAmountInput(value)), value, code + ' ' + currency + ' input ' + value);
        assert.equal(ui.parseAmount(ui.money(value)), value, code + ' ' + currency + ' display ' + value);
      }
      for (const [other, sample] of [['EUR', '12,34 €'], ['GBP', '£12.34'], ['USD', 'US$12.34'], ['CHF', 'CHF 12.34']]) {
        if (other !== currency) assert.throws(() => ui.parseAmount(sample), code + ' ' + currency + ' refuses ' + sample);
      }
    }
    assert.equal(ui.formatAmountInput(-123456), '-1234' + decimal + '56');
    const dotted = ['de-DE', 'fi-FI', 'de-CH'].includes(code);
    assert.equal(ui.fmtDate('2026-11-26'), dotted ? '26.11.2026' : '26/11/2026');
    assert.equal(ui.fmtDate('1900-01-01'), dotted ? '01.01.1900' : '01/01/1900');
    assert.equal(ui.fmtDate('2024-02-29'), dotted ? '29.02.2024' : '29/02/2024', 'leap day');
    // Not a real civil day: shown as received, never rolled over to another date.
    for (const invalid of ['2026-13-01', '2026-00-10', '2026-02-30', '2025-02-29', '2026-04-31', '2026-01-00', '2026-1-01', '26/11/2026']) {
      assert.equal(ui.fmtDate(invalid), invalid, code + ' ' + invalid);
    }
    assert.equal(ui.fmtDate(''), '');
  }
  // Money separators come from the CURRENCY format, which may differ from plain numbers and even per currency.
  // Oracle (CLDR, explicit): fr-CH numbers 1 234,5 but money 1 234.50; de-AT numbers 1 234,5 (no-break space)
  // but money 1.234,50; en-CH money groups with "," for EUR and with an apostrophe for CHF, USD and GBP. The
  // fr-CH group differs between Intl data versions (Node ICU 78.3: apostrophe; Chromium: U+202F): explicit set.
  const swiss = {default: 'fr-CH', fallback: ['fr-CH'], languages: ['fr-CH', 'de-AT', 'en-CH'].map(code => ({code, name: 'Synthetic ' + code, xlsx_date_format: 'dd/mm/yyyy'}))};
  const swissTexts = {'fr-CH': catalogs['en-GB'], 'de-AT': catalogs['en-GB'], 'en-CH': catalogs['en-GB']};
  const moneyOracle = [
    // [locale, currency, money decimal, accepted money groups, plain-number decimal, plain-number group, refused number-style inputs]
    ['fr-CH', 'CHF', '.', ["'", NNBSP], ',', ["'", NNBSP], ['12,34', '1234,56']],
    ['fr-CH', 'EUR', '.', ["'", NNBSP], ',', ["'", NNBSP], ['12,34']],
    ['de-AT', 'EUR', ',', ['.'], ',', [NBSP], ['1' + NBSP + '234,56', '1 234,56', '12.34']],
    ['de-AT', 'CHF', ',', ['.'], ',', [NBSP], ['1' + NBSP + '234,56']],
    ['en-CH', 'EUR', '.', [','], '.', ["'"], ["1'234.56"]],
    ['en-CH', 'CHF', '.', ["'"], '.', ["'"], ['1,234.56']],
    ['en-CH', 'USD', '.', ["'"], '.', ["'"], ['1,234.56']],
    ['en-CH', 'GBP', '.', ["'"], '.', ["'"], ['1,234.56']]
  ];
  for (const [code, currency, decimal, groups, numberDecimal, numberGroups, refused] of moneyOracle) {
    initializeUI(code, swiss, swissTexts);
    ui.setMonetaryContext({currency_code: currency, minor_digits: 2, scale: 100, max_amount_minor: max});
    const label = code + ' ' + currency, money = localization.I18n.conventions.money[currency];
    const plain = Object.fromEntries(new Intl.NumberFormat(code).formatToParts(1234.5).filter(part => part.type !== 'integer').map(part => [part.type, part.value]));
    assert.equal(plain.decimal, numberDecimal, label + ' plain-number decimal (the difference under test)');
    assert.ok(numberGroups.includes(plain.group), label + ' plain-number group');
    assert.equal(money.decimal, decimal, label + ' money decimal');
    assert.ok(groups.includes(money.group), label + ' money group');
    // Display, editor value, parser and format message use the same money separators.
    const shown = ui.money(-123456);
    assert.ok(shown.includes('1' + money.group + '234' + decimal + '56'), label + ' display ' + shown);
    assert.equal(ui.parseAmount(shown), -123456, label + ' display read back');
    assert.equal(ui.formatAmountInput(-123456), '-1234' + decimal + '56', label + ' editor value');
    assert.equal(ui.parseAmount('1' + money.group + '234' + decimal + '56'), 123456, label + ' grouped input');
    assert.equal(ui.parseAmount('12' + decimal + '34'), 1234, label + ' decimal input');
    const formatMessage = localization.t('validation.amount_format', {decimal, example: '12' + decimal + '34'});
    for (const input of refused) assert.throws(() => ui.parseAmount(input), error => error.message === formatMessage, label + ' refuses ' + input);
    for (const value of [0, 1, -1, 99, -100, 123456, -123456789, 9_007_199_254_740, max, -max]) {
      assert.equal(ui.parseAmount(ui.formatAmountInput(value)), value, label + ' input ' + value);
      assert.equal(ui.parseAmount(ui.money(value)), value, label + ' display ' + value);
    }
  }
  // A profile currency outside the engine domain has no qualified money separators: refused, nothing set.
  assert.throws(() => ui.setMonetaryContext({currency_code: 'JPY', minor_digits: 2, scale: 100, max_amount_minor: max}), /currency/);
  // Two variants of one language are two entries with distinct names; each keeps its own conventions.
  const english = {default: 'en-GB', fallback: ['en-GB'], languages: [
    {code: 'en-GB', name: 'English (UK)', xlsx_date_format: 'dd/mm/yyyy'}, {code: 'en-US', name: 'English (US)', xlsx_date_format: 'mm/dd/yyyy'}]};
  initializeUI('en-US', english, {'en-GB': catalogs['en-GB'], 'en-US': catalogs['en-GB']});
  ui.setMonetaryContext({currency_code: 'USD', minor_digits: 2, scale: 100, max_amount_minor: max});
  assert.equal(ui.fmtDate('2026-11-26'), '11/26/2026');
  assert.equal(ui.parseAmount('1,234.56'), 123456);
  // A locale Intl does not really support (zz-ZZ falls back silently to another one), or whose conventions this
  // parser is not qualified for (grouping, digits, calendar), stops the registry before any editor uses it.
  for (const [code, reason] of [['zz-ZZ', /not supported/], ['en-IN', /number conventions/], ['hi-IN', /number conventions/],
    ['ar-EG', /number conventions/], ['fa-IR', /number conventions/], ['th-TH', /date conventions/]]) {
    const registry = {default: code, fallback: [code], languages: [{code, name: 'Synthetic', xlsx_date_format: 'dd/mm/yyyy'}]};
    assert.throws(() => localization.languageRegistry(registry), error => error instanceof TypeError && reason.test(error.message), code);
    assert.throws(() => initializeUI(code, registry, {[code]: catalogs['en-GB']}), reason, code + ' never initializes');
  }
}
(async () => {
  const modules =['app','api','state','profiles','dashboard','transactions','plans','tables','settings','imports','exports','backups','about','ui','layout','theme','i18n'];
  assert.deepEqual(fs.readdirSync('web').filter(name => name.endsWith('.js')).sort(), modules.map(name => name + '.js').sort());
  const graph = new Map();
  for (const name of modules) {
    const source = fs.readFileSync('web/' + name + '.js', 'utf8');
    assert.doesNotMatch(source, /globalThis\.Pecunia|\b(?:guiPreview|engineUI)\b/, name + ' has no runtime/preview selector');
    const imports = [...source.matchAll(/\bfrom\s+['"]\.\/([^'"]+)\.js['"]/g)].map(match => match[1]);
    assert.ok(imports.every(dependency => modules.includes(dependency)), name + ' imports only definitive local modules');
    graph.set(name, imports);
  }
  function acyclic(name, ancestors = []) {
    assert.ok(!ancestors.includes(name), 'Circular ES dependency: ' + ancestors.concat(name).join(' / '));
    for (const dependency of graph.get(name)) acyclic(dependency, ancestors.concat(name));
  }
  for (const name of modules) acyclic(name);
  // The language registry is the only list of languages; the checks below iterate over whatever it registers, so
  // adding a compatible language needs no change here.
  const registry = JSON.parse(fs.readFileSync('web/locales/languages.json', 'utf8'));
  const catalogs = Object.fromEntries(registry.languages.map(({code}) => [code, JSON.parse(fs.readFileSync('web/locales/' + code + '.json', 'utf8'))]));
  const document = {querySelectorAll: () => []};
  globalThis.document = document;
  let fetches = 0;
  globalThis.fetch = () => { fetches++; throw Error('Importing a feature must not perform HTTP'); };
  const localization = await import('../web/i18n.js');
  const ui = await import('../web/ui.js');
  const state = await import('../web/state.js');
  const transactions = await import('../web/transactions.js');
  for (const name of modules.filter(name => name !== 'app')) await import('../web/' + name + '.js');
  assert.equal(fetches, 0, 'Only the entrypoint starts the application');
  const initializeUI = (language, languages = registry, catalogues = catalogs) => {
    localization.initializeI18n({catalogs: catalogues, languages, preference: language, document, savePreference: async value => value});
    ui.initializeUI({navigate: () => {}, uncertain: async () => false, sessionUnavailable: async () => {}});
  };
  // Every registered language is really supported by this runtime's Intl with qualified conventions (an
  // unsupported locale fails scripts/dev.ps1 check here) and reads back its own amounts exactly.
  const checked = localization.languageRegistry(registry);
  for (const {code} of checked.languages) {
    initializeUI(code);
    assert.equal(localization.I18n.locale, code);
    for (const currency of ['EUR','USD','GBP','CHF']) {
      ui.setMonetaryContext({currency_code: currency, minor_digits: 2, scale: 100, max_amount_minor: 10_000_000_000_000});
      for (const value of [-123456789, -1, 0, 1, 123456, 10_000_000_000_000]) {
        assert.equal(ui.parseAmount(ui.formatAmountInput(value)), value, code + ' ' + currency + ' editor round trip');
        assert.equal(ui.parseAmount(ui.money(value)), value, code + ' ' + currency + ' display round trip');
      }
    }
  }
  // The approved product languages (independent oracle).
  for (const language of ['it-IT','en-GB']) {
    initializeUI(language);
    for (const code of ['EUR','USD','GBP','CHF']) {
      ui.setMonetaryContext({currency_code: code, minor_digits: 2, scale: 100, max_amount_minor: 10_000_000_000_000});
      const locale = language;
      assert.equal(localization.I18n.locale, locale);
      for (const amount of [-1234, -1, 0, 1, 100000, 123456789]) assert.equal(ui.money(amount), new Intl.NumberFormat(locale, {style: 'currency', currency: code, useGrouping: true, minimumFractionDigits: 2, maximumFractionDigits: 2}).format(amount / 100));
      assert.equal(ui.parseAmount(language === 'it-IT' ? '12,34' : '12.34'), 1234);
      assert.equal(ui.parseAmount(language === 'it-IT' ? '-0,01' : '-0.01'), -1);
      assert.equal(ui.parseAmount(language === 'it-IT' ? '100000000000,00' : '100000000000.00'), 10_000_000_000_000);
      assert.throws(() => ui.parseAmount(language === 'it-IT' ? '100000000000,01' : '100000000000.01'));
      const separator = language === 'it-IT' ? ',' : '.';
      for (const sign of ['', '-']) {
        assert.equal(ui.parseAmount(sign + '90071992547409' + separator + '91', Number.MAX_SAFE_INTEGER),
                     sign ? -Number.MAX_SAFE_INTEGER : Number.MAX_SAFE_INTEGER);
        assert.throws(() => ui.parseAmount(sign + '90071992547409' + separator + '92', Number.MAX_SAFE_INTEGER));
      }
      assert.throws(() => ui.parseAmount(language === 'it-IT' ? '1,001' : '1.001'));
      assert.equal(ui.formatAmountInput(-1234), language === 'it-IT' ? '-12,34' : '-12.34');
      assert.equal(ui.positiveAmount(language === 'it-IT' ? '12,34' : '12.34'), 1234);
      for (const value of ['-12.34','-0.00','0','100000000000.01']) assert.throws(() => ui.positiveAmount(value));
      if (code !== 'EUR') assert.throws(() => ui.parseAmount('12,34 \u20ac'));
    }
    assert.throws(() => ui.setMonetaryContext(null));
  }
  checkAmountsInLocales(localization, ui, initializeUI, catalogs);
  initializeUI('it-IT');
  ui.setMonetaryContext({currency_code: 'EUR', minor_digits: 2, scale: 100, max_amount_minor: 10_000_000_000_000});
  assert.equal(ui.money(123456789).replace(/\s/g, ' '), '1.234.567,89 \u20ac');
  assert.equal(ui.money(100000).replace(/\s/g, ' '), '1.000,00 \u20ac');
  assert.equal(ui.money(-123456).replace(/\s/g, ' '), '-1.234,56 \u20ac');
  assert.equal(ui.parseAmount('-1.234,56'), -123456);
  assert.equal(ui.movementLabel({kind: 'expense', amount_minor: 1234}), 'Rimborso di una spesa');
  assert.equal(transactions.sourceLocation('Lista Operazione:21'), 'Foglio: Lista Operazione \u00b7 Riga: 21');
  assert.equal(transactions.sourceLocation('2'), '2');
  assert.equal(ui.esc('<img src=x onerror=alert(1)>'), '&lt;img src=x onerror=alert(1)&gt;');
  assert.throws(() => ui.safeMinor(Number.MAX_SAFE_INTEGER + 1));
  const nativeDate = {picked: 0, focused: 0, showPicker() { this.picked++; }, focus() { this.focused++; }};
  ui.openNativeDate(nativeDate); assert.equal(nativeDate.picked, 1); assert.equal(nativeDate.focused, 0);
  delete nativeDate.showPicker; ui.openNativeDate(nativeDate); assert.equal(nativeDate.focused, 1);
  nativeDate.showPicker = () => { throw Error('Picker unavailable'); }; ui.openNativeDate(nativeDate); assert.equal(nativeDate.focused, 2);
  // Sentinel backend values differ from the empty row list. Mapping must retain
  // the authoritative report rather than reproduce the accounting in JavaScript.
  const flow = {income_minor: 200001, expense_minor: 10000, ordinary_net_minor: 190001, transfer_in_minor: 3, transfer_out_minor: 4, total_in_minor: 200004, total_out_minor: 10004, total_net_minor: 190000, deduction_minor: 5000};
  const raw = {
    global_deduction_minor: 0, revision: 7, currency_code: 'EUR', profile: {id: 'a'.repeat(32), name: 'Synthetic Profile', protected: false, currency_code: 'EUR'},
    year: 2026, month: 11, as_of_date: '2026-11-28', include_planned: false,
    settings: {product_layout: {groups: [], ungrouped_position: 0, ungrouped_products: [{id: 'b'.repeat(32), name: 'Synthetic Checking', type: 'checking', opening_date: null, opening_balance_minor: null, savings_mode: 'none', savings_bps: 0, savings_fixed_minor: 0}]}, categories: [], rules: [], import_models: []},
    movements: [], plans: [], savings_reports: [], last_imports: [],
    annual_report: {year_actual: flow, year_scenario: flow, months: Array.from({length: 12}, (_, index) => ({month: index + 1, actual: flow, scenario: flow}))},
    category_report: {actual: {categories: []}, scenario: {categories: []}},
    balances: {product_balances: [], as_of_date: '2026-11-28'}, projected_balances: {product_balances: [], horizon_date: '2026-12-31'}
  };
  const mapped = state.mapState(raw, [raw.profile], localization.t);
  assert.equal(mapped.data_revision, 7); assert.equal(mapped.profile_id, raw.profile.id);
  assert.equal(mapped.report.total.income, 200001); assert.equal(mapped.report.total.expenses, 10000); assert.equal(mapped.report.total.net, 190001);
  assert.deepEqual(mapped.rows, []); assert.equal(mapped.config.products[0].savings_enabled, false);
  assert.throws(() => state.mapState({...raw, currency_code: undefined}, [], localization.t));
  assert.throws(() => state.mapState({...raw, currency_code: 'XYZ'}, [], localization.t));
  const rate = state.period({flows: flow, activity_count: 3, status: 'on_track', target_minor: 60000, spending_budget_minor: 140001, remaining_budget_minor: 130001, savings_rate: '95.000024999875000625'});
  assert.equal(rate.savings_rate, '95.000024999875000625'); assert.equal(rate.savings_target, 60000); assert.equal(rate.remaining_budget, 130001);
  const transport = await import('../web/api.js');
  globalThis.fetch = async (url, options) => {
    assert.equal(options.method, undefined, 'This fixture permits reads only');
    return {ok: true, status: 200, async json() { return url === '/api/public/bootstrap' ? {profiles: [raw.profile], preferences: {theme: 'system', language: 'it-IT'}} : {state: raw}; }};
  };
  await transport.bootstrap();
  let rendered = 0;
  state.initializeState({onRefresh: () => { rendered++; }, onLoaded: () => {}, onLost: () => { throw Error('Unexpected session loss'); }, onNotice: () => { throw Error('Unexpected read failure'); }, queryState: () => 'year=2026'});
  await state.refresh(); assert.equal(rendered, 1); assert.equal(state.state.data_revision, 7);
  // An unparseable reply keeps the code/key separation: a read fails with the code engine.failed, a write has an
  // uncertain outcome (engine.uncertain) and is sent exactly once, never retried.
  let replies = 0;
  globalThis.fetch = async () => { replies++; return {ok: true, status: 200, async json() { throw new SyntaxError('synthetic unparseable reply'); }}; };
  await assert.rejects(transport.rpc('/api/state'), error => error.code === 'engine.failed' && error.message === localization.t('errors.engine.failed'));
  assert.equal(replies, 1);
  await assert.rejects(transport.rpc('/api/profile/rename', {name: 'Synthetic'}), error => error.code === 'engine.uncertain' && error.message === localization.t('errors.engine.uncertain'));
  assert.equal(replies, 2, 'An uncertain write is never retried');
  const mappingError = ui.localError('import.mapping_invalid', 'imports.mapping.required.date');
  assert.equal(mappingError.code, 'import.mapping_invalid');
  assert.equal(transport.message(mappingError), localization.t('imports.mapping.required.date'));
  const rows = Array.from({length: 1001}, () => ({kind: 'income', amount_minor: 10_000_000_000_000, account: 'Synthetic Checking'}));
  rows.push({kind: 'expense', amount_minor: -100, account: 'Synthetic Checking', fiscal_deduction_enabled: true, fiscal_deduction_minor: 50}, {kind: 'transfer', amount_minor: -300}, {kind: 'transfer', amount_minor: 300});
  assert.deepEqual(transactions.filteredTotals(rows), {income: 10_010_000_000_000_300n, expenses: 400n, fiscal_deduction_minor: 50n});
  assert.equal(ui.formatMinor(10_010_000_000_000_300n).replace(/\s/g, ' '), '100.100.000.000.003,00 \u20ac');
  assert.throws(() => transactions.filteredTotals([{kind: 'income', amount_minor: Number.MAX_SAFE_INTEGER + 1}]));
  assert.throws(() => transactions.filteredTotals([{kind: 'expense', amount_minor: -100, account: 'Synthetic Checking', fiscal_deduction_enabled: true, fiscal_deduction_minor: Number.MAX_SAFE_INTEGER + 1}]));
  // The style sheets are the ones index.html links, read in link order (the cascade order).
  const html = fs.readFileSync('web/index.html', 'utf8');
  const css = [...html.matchAll(/<link rel="stylesheet" href="\/([^"]+\.css)">/g)].map(match => fs.readFileSync('web/' + match[1], 'utf8')).join('').replace(/\s/g, '');
  assert.match(html, /href="#dashboard"/); assert.doesNotMatch(html, /href="#(?:riepilogo|movimenti|importa|impostazioni)"/);
  assert.ok(css.includes('@media(width>=1600px){.annual-table{table-layout:fixed;width:100%;min-width:0}'));
  assert.match(css, /}\.dashboard-grid\{[^}]*align-items:start[;}]/);
  assert.ok(css.includes('.dashboard-grid>.categories-panel,.dashboard-grid>.trend-panel{height:320px;min-height:320px}'));
  assert.ok(css.includes('.categories-panel.expanded{height:auto}'));
  assert.doesNotMatch(html, /__TOKEN__|__PROFILE__|id="split-dialog"|id="profile-select"/);
  assert.doesNotMatch(html, /app-footer|IL TUO SPAZIO PERSONALE/);
  assert.match(html, /<title>Pecunia<\/title>/);
  checkLocalizationContract(catalogs, html);
  console.log('Localization: semantic keys, peer catalogues, dynamic families, error codes and no reverse translation PASS.');
  console.log('ES modules: acyclic imports, explicit initialization, currencies, exact amounts/BigInt, native report mapping and UI primitives PASS.');
})().catch(error => { console.error(error); process.exitCode = 1; });
