/* Real loopback runtime over newly allocated synthetic profiles. Never served as an asset. */
'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {mkdirSync, existsSync, lstatSync} = require('node:fs');
const {resolve, join, sep, dirname} = require('node:path');
const {randomUUID} = require('node:crypto');
const {expect} = require('playwright/test');
const {cleanupWithin} = require('./cleanup.cjs');

const root = resolve(__dirname, '../..');
const local = join(root, '.local');
const PASSWORD = 'Synthetic-Contract-Password!42';
const INSTANT = '2026-11-28T12:00:00Z';
const syntheticDirectories = new Set();

function artifactDirectory(label) {
  assert.match(label, /^[a-z0-9-]+$/);
  const base = resolve(process.env.PECUNIA_GUI_EVIDENCE || join(local, 'tools', 'test-runs', 'contracts'));
  assert.ok(base.startsWith(local + sep), 'Synthetic GUI evidence must stay inside .local');
  for (let current = base; current !== root; current = dirname(current)) {
    if (existsSync(current)) assert.equal(lstatSync(current).isSymbolicLink(), false, 'No evidence symlink');
  }
  const directory = join(base, label + '-' + randomUUID());
  mkdirSync(directory, {recursive: true});
  return directory;
}

async function start({scenario = 'plain', language = 'it-IT', theme = 'system', updates = null, directory = join(artifactDirectory('runtime'), 'private')} = {}) {
  // Restart only a synthetic directory this test process already launched; never admit an arbitrary existing path.
  if (scenario === null) assert.ok(syntheticDirectories.has(resolve(directory)), 'Restart requires an owned synthetic runtime');
  const child = spawn(join(root, '.venv/Scripts/python.exe'), [
    '-B', '-E', '-s', '-m', 'tests.gui_runtime_worker', directory,
    ...(scenario===null?[]:['--gui-scenario', scenario, '--gui-language', language, '--gui-theme', theme]),
    // A synthetic, in-process update channel (tests/gui_runtime_worker.py); never a real service.
    ...(updates ? ['--gui-updates', updates] : [])
  ], {cwd: root, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe']});
  let credentialFailureExpected=false;
  let stderr = '', buffered = '', launchResolve, launchReject;
  const pending = new Map();
  const exited = new Promise(resolve => child.once('exit', resolve));
  const launch = new Promise((resolve, reject) => { launchResolve = resolve; launchReject = reject; });
  child.stderr.on('data', chunk => { stderr += chunk; });
  child.once('error', launchReject);
  child.once('exit', code => {
    launchReject(Error('Synthetic runtime exited before launch: ' + code + ' ' + stderr));
    for (const waiter of pending.values()) { clearTimeout(waiter.timer); waiter.reject(Error('Synthetic runtime exited')); }
    pending.clear();
  });
  child.stdout.on('data', chunk => {
    buffered += chunk;
    while (buffered.includes('\n')) {
      const end = buffered.indexOf('\n'), line = buffered.slice(0, end);
      buffered = buffered.slice(end + 1);
      let value;
      try { value = JSON.parse(line); } catch { launchReject(Error('Unexpected synthetic control output')); continue; }
      if (value.url) launchResolve(value.url);
      if (value.control && pending.has(value.control)) {
        const waiter = pending.get(value.control); pending.delete(value.control);
        clearTimeout(waiter.timer); waiter.resolve(value.value);
      }
    }
  });
  const timeout = setTimeout(() => launchReject(Error('Synthetic runtime did not publish its launch URL')), 15000);
  let url;
  try { url = await launch; }
  catch (error) {
    child.stdin.end('STOP\n');
    try { await cleanupWithin(()=>exited,'engine launch'); }
    catch (cleanup) { throw new AggregateError([error,cleanup],'Synthetic launch failed',{cause:error}); }
    throw error;
  }
  finally { clearTimeout(timeout); }
  syntheticDirectories.add(resolve(directory));
  return {
    url, directory, child,
    expectCredentialFailure() { credentialFailureExpected=true; },
    address: () => ({address: '127.0.0.1', port: Number(new URL(url).port)}),
    control(command, name) {
      assert.equal(pending.has(name), false, 'One pending control per response');
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => { pending.delete(name); reject(Error('Synthetic control did not reply: ' + name)); }, 15000);
        pending.set(name, {resolve, reject, timer}); child.stdin.write(command + '\n');
      });
    },
    async stop() {
      if (child.exitCode === null) child.stdin.end('STOP\n');
      assert.equal(await cleanupWithin(()=>exited,'engine'), 0, 'Synthetic runtime must stop normally');
      if(credentialFailureExpected){
        // One deliberately wrong password emits this native SQLCipher triplet on Windows.
        const lines=stderr.replaceAll('\0','').trim().split(/\r?\n/);
        assert.equal(lines.length,3,'Only the expected wrong-password diagnostics');
        const messages=['sqlcipher_page_cipher: hmac check failed for pgno=1','sqlite3Codec: error decrypting page 1 data: 1','sqlcipher_codec_ctx_set_error: 1 lock=0'];
        lines.forEach((line,i)=>assert.match(line,new RegExp('^\\d{4}-\\d{2}-\\d{2} [\\d:.]+: ERROR CORE '+messages[i]+'$')));
      }else assert.equal(stderr, '', 'No native stderr diagnostics');
    }
  };
}

function watch(page) {
  const errors = [], consoleErrors = [], calls = [], credentials = {}, expectedHttpFailures = new Set();
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') consoleErrors.push({text: message.text(), url: message.location().url}); });
  page.on('request', request => {
    const url = new URL(request.url());
    assert.equal(['127.0.0.1', ''].includes(url.hostname) || ['blob:', 'data:'].includes(url.protocol), true, 'No remote request');
    if (!url.pathname.startsWith('/api/')) return;
    calls.push({path: url.pathname, method: request.method()});
    const headers = request.headers();
    if (headers['x-pecunia-token']) credentials.instance = headers['x-pecunia-token'];
    if (headers['x-pecunia-session']) credentials.session = headers['x-pecunia-session'];
    // The page's own identifier of the single operational interface, so an oracle call made from the page is admitted.
    if (headers['x-pecunia-interface']) credentials.interface = headers['x-pecunia-interface'];
  });
  page.addInitScript(() => {
    globalThis.__cspViolations = [];
    addEventListener('securitypolicyviolation', event => __cspViolations.push(event.violatedDirective + ':' + event.blockedURI));
  });
  return {errors, consoleErrors, calls, credentials, expectedHttpFailures,
    expectHttpFailure(path, status) { expectedHttpFailures.add(path + ':' + status); }};
}

async function api(page, credentials, path, body, {publicCall = false} = {}) {
  return page.evaluate(async ({credentials, path, body, publicCall}) => {
    const headers = {'X-Pecunia-Token': credentials.instance};
    if (!publicCall && credentials.session) headers['X-Pecunia-Session'] = credentials.session;
    if (credentials.interface) headers['X-Pecunia-Interface'] = credentials.interface;
    const options = {headers};
    if (body !== undefined) { options.method = 'POST'; headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(body); }
    const response = await fetch(path, options);
    return {status: response.status, body: await response.json()};
  }, {credentials, path, body, publicCall});
}

async function ready(page, name = 'Alba') {
  await expect(page.locator('body')).not.toHaveClass(/definitive-locked/);
  await expect(page.locator('#definitive-profile .definitive-profile-name')).toHaveText(name);
}

async function visit(browser, options = {}) {
  const runtime = await start(options);
  let context, page, observed, contextClosed = false, runtimeStopped = false;
  const cleanupState={context:'not-acquired',engine:'acquired'};
  let closing;
  function close() { return closing ||= release(); }
  async function release() {
    const errors = [];
    if (context && !contextClosed) {
      cleanupState.context='attempted';
      try { await cleanupWithin(()=>context.close(),'context'); contextClosed = true; cleanupState.context='released'; }
      catch (error) { cleanupState.context=error.code==='test.cleanup_unconfirmed'?'unconfirmed':'failed';errors.push(error); }
    }
    if (!runtimeStopped) {
      cleanupState.engine='attempted';
      try { await cleanupWithin(()=>runtime.stop(),'engine'); runtimeStopped = true; cleanupState.engine='released'; }
      catch (error) { cleanupState.engine=error.code==='test.cleanup_unconfirmed'?'unconfirmed':'failed';errors.push(error); }
    }
    if (errors.length) throw new AggregateError(errors, 'Synthetic visit cleanup failed');
  }
  try {
    context = await browser.newContext({viewport: {width: options.width || 1440, height: options.height || 1000}, hasTouch: options.hasTouch || false, deviceScaleFactor: options.dpr || 1, locale: options.language || 'it-IT', colorScheme: options.scheme || 'light', timezoneId: options.timezone || 'UTC', acceptDownloads: true});
    cleanupState.context='acquired';
    page = await context.newPage(); observed = watch(page);
    await page.clock.setFixedTime(new Date(options.instant || INSTANT));
    if (options.beforeVisit) await options.beforeVisit(page);
    await page.goto(runtime.url);
    if (!['empty', 'protected', 'journal-protected', 'multiple', 'profile-problems'].includes(options.scenario)) await ready(page);
    else await expect(page.locator('.definitive-access')).toBeVisible();
  } catch (error) {
    try { await close(); } catch (cleanup) {
      throw new AggregateError([error, cleanup], 'Synthetic visit failed', {cause: error});
    }
    throw error;
  }
  return {runtime, context, page, observed, close, cleanupState};
}

async function assertClean(page, observed) {
  assert.deepEqual(observed.errors, [], 'No console or JavaScript error');
  const unexpected = observed.consoleErrors.filter(error => {
    const status = /server responded with a status of (\d+)/.exec(error.text)?.[1];
    return !status || !observed.expectedHttpFailures.has(new URL(error.url).pathname + ':' + status);
  });
  assert.deepEqual(unexpected, [], 'No unexpected browser console error');
  assert.deepEqual(await page.evaluate(() => globalThis.__cspViolations), [], 'No CSP violation');
  assert.deepEqual(await page.evaluate(async () => (await import('/i18n.js')).I18n.diagnostics()), [], 'No i18n diagnostics');
}

async function overflow(page) {
  const sizes = await page.evaluate(() => ({document: document.documentElement.scrollWidth, viewport: innerWidth}));
  assert.ok(sizes.document <= sizes.viewport + 1, 'No horizontal document overflow: ' + JSON.stringify(sizes));
  // Sequential steps remain open but hidden; geometry belongs to the visible modal only.
  for (const dialog of await page.locator('dialog[open]:not([hidden])').all()) {
    const bounds = await dialog.boundingBox();
    assert.ok(bounds.x >= -1 && bounds.x + bounds.width <= sizes.viewport + 1, 'Dialog fits viewport');
  }
}

module.exports = {start, visit, watch, api, ready, assertClean, overflow, artifactDirectory, PASSWORD, INSTANT};
