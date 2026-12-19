/* Browser-contract support over real, private synthetic runtimes and final ES assets. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {before, after} = require('node:test');
const {chromium, expect} = require('playwright/test');
const {visit, assertClean, artifactDirectory} = require('./runtime.cjs');
const {cleanupWithin, describeFailure} = require('./cleanup.cjs');

function createSuite(name) {
  const directory = artifactDirectory(name), results = {}, views = new Set();
  let browser, browserLaunch;
  before(() => {
    browserLaunch = chromium.launch().then(value => { browser = value; });
    return browserLaunch;
  });
  after(async () => {
    const errors = [];
    // With no matching tests Node can enter after before the asynchronous before hook has completed.
    try { await cleanupWithin(()=>browserLaunch,'browser acquisition'); } catch (error) { errors.push(error); }
    for (const view of [...views].reverse()) {
      try { await cleanupWithin(()=>view.close(),'visit'); views.delete(view); } catch (error) { errors.push(error); }
    }
    try { await cleanupWithin(()=>browser?.close(),'browser'); } catch (error) { errors.push(error); }
    // Keep partial observations even when a handled cleanup failure prevents normal completion.
    try {
      fs.writeFileSync(path.join(directory, 'results.json'), JSON.stringify(results, null, 2), {flag:'wx'});
    } catch (error) { errors.push(error); }
    try {
      fs.writeFileSync(path.join(directory, 'cleanup.json'), JSON.stringify({
        status: errors.length ? 'failed' : 'completed', failures: errors.length, remaining_views: views.size,
        unresolved_resources:[...views].map(view=>view.cleanupState||{visit:'unconfirmed'}),
        errors: errors.map(error=>describeFailure(error))
      }, null, 2), {flag:'wx'});
    } catch (error) { errors.push(error); }
    if (errors.length) throw new AggregateError(errors, 'Synthetic suite cleanup failed');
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
      const errors = [];
      try { await cleanupWithin(()=>assertClean(page, view.observed),'page diagnostics'); } catch (error) { errors.push(error); }
      try { await cleanupWithin(()=>close(),'visit'); views.delete(view); } catch (error) { errors.push(error); }
      if (errors.length) throw new AggregateError(errors, 'Synthetic page close failed');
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
