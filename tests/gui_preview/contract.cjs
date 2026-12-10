/* Browser-contract support over real, private synthetic runtimes and final ES assets. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {before, after} = require('node:test');
const {chromium, expect} = require('playwright/test');
const {visit, assertClean, artifactDirectory} = require('./runtime.cjs');

function createSuite(name) {
  const directory = artifactDirectory(name), results = {}, views = new Set();
  let browser;
  before(async () => { browser = await chromium.launch(); });
  after(async () => {
    for (const view of views) await view.close();
    await browser?.close();
    fs.writeFileSync(path.join(directory, 'results.json'), JSON.stringify(results, null, 2), {flag:'wx'});
  });
  function out(relative) {
    const result = path.resolve(directory, relative);
    assert.ok(result.startsWith(directory + path.sep));
    return result;
  }
  async function open(scenario = 'plain', options = {}) {
    const view = await visit(browser, {...options, scenario,
      scheme: options.os || options.scheme || 'light',
      language: options.lang || options.language || 'it-IT', theme: options.theme || 'system'});
    views.add(view);
    const page = view.page, close = view.close.bind(view);
    page.errors = view.observed.errors;
    page.observed = view.observed;
    page.runtime = view.runtime;
    page.close = async () => {
      try { await assertClean(page, view.observed); }
      finally { views.delete(view); await close(); }
    };
    return page;
  }
  const view = async (page, route) => {
    await page.locator('[data-view=' + route + ']').first().click();
    await expect(page.locator('#view-' + route)).toBeVisible();
  };
  return {open, view, results, out, blankPage: () => browser.newPage(),
    shot: (page, name, options = {}) => page.screenshot({path:out(name + '.png'), ...options})};
}
module.exports = {createSuite};
