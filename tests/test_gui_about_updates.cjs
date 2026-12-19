"use strict";
const {settleMotion}=require('./gui_preview/motion.cjs');
// The profile menu's About and Check for updates dialogs over real synthetic runtimes. Update answers come from a
// synthetic in-process channel of the test worker (tests/gui_runtime_worker.py); the page never contacts a remote
// host (tests/gui_preview/runtime.cjs fails any request that is not loopback, blob: or data:).
const assert=require('node:assert/strict'),fs=require('node:fs');
const {test}=require('node:test'),{expect}=require('playwright/test');
const suite=require('./gui_preview/contract.cjs').createSuite('about-updates');
const {results}=suite;
const IT=JSON.parse(fs.readFileSync('web/locales/it-IT.json','utf8')),EN=JSON.parse(fs.readFileSync('web/locales/en-GB.json','utf8'));
const fill=(text,values)=>text.replace(/\{(\w+)\}/g,(_,name)=>values[name]);
const sha256=bytes=>require('node:crypto').createHash('sha256').update(bytes).digest('hex');
// Vertical distance between consecutive boxes, in CSS pixels.
const gaps=locator=>locator.evaluateAll(nodes=>nodes.slice(1).map((node,index)=>
  Math.round((node.getBoundingClientRect().top-nodes[index].getBoundingClientRect().bottom)*100)/100));
async function noHorizontalOverflow(dialog){
  const sizes=await dialog.evaluate(node=>[...node.querySelectorAll('*')].concat(node)
    .filter(element=>!element.closest('.sr-only')&&element.scrollWidth>element.clientWidth+1&&getComputedStyle(element).overflowX!=='auto')
    .map(element=>element.className||element.tagName));
  assert.deepEqual(sizes,[],'no content is cut horizontally');
}

async function menu(page){
  await page.locator('#definitive-profile-trigger').click();
  const panel=page.locator('#definitive-profile-menu');
  await expect(panel).toBeVisible();
  return panel;
}
async function choose(page,label,kind){
  const panel=await menu(page);
  await panel.getByRole('button',{name:label,exact:true}).click();
  // A class locator stays on this dialog while a child dialog is open above it.
  const dialog=page.locator('dialog.'+kind+'-dialog');
  await expect(dialog).toBeVisible();
  return dialog;
}
async function closesTo(page,dialog,trigger,how){
  if(how==='escape')await page.keyboard.press('Escape');
  else await dialog.locator('.dialog-footer').getByRole('button').click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator(trigger)).toBeFocused();
}

test('Menu: both entries sit before Exit after a separator, in Italian and English',async()=>{
  for(const [language,C] of [['it-IT',IT],['en-GB',EN]]){
    const page=await suite.open('plain',{language});
    const panel=await menu(page);
    const items=await panel.locator(':scope > *').evaluateAll(nodes=>nodes.map(node=>node.tagName==='HR'?'—':node.textContent.trim()));
    assert.deepEqual(items,[C['profiles.switch'],C['common.actions.edit'],'—',C['updates.menu'],C['about.menu'],C['app.exit.title']]);
    results['menu-'+language]=items;
    await page.keyboard.press('Escape');
    await page.close();
  }
});

test('About: version from the engine, licence and support sections, offline licences, the configured donation link',async()=>{
  for(const [language,C,scheme] of [['it-IT',IT,'light'],['en-GB',EN,'dark']]){
    const page=await suite.open('plain',{language,os:scheme});
    const before=page.observed.calls.length;
    const dialog=await choose(page,C['about.menu'],'about');
    await expect(dialog.getByRole('heading',{level:2})).toHaveText(C['about.title']);
    await expect(dialog.locator('.about-version')).toHaveText(fill(C['about.version'],{version:'1.0.0'}));
    // Identity block, top to bottom: name, version, copyright, then the flag with Made in EU.
    assert.deepEqual((await dialog.locator('.about-names > p').allInnerTexts()).map(value=>value.replaceAll('\u00a0',' ')),
      ['Pecunia',fill(C['about.version'],{version:'1.0.0'}),'© 2026 Flactarus · stelligera.eu',C['about.made_in_eu']]);
    await expect(dialog.locator('.about-origin > :first-child')).toHaveClass('about-flag');
    await expect(dialog.locator('.about-flag')).toHaveAttribute('alt','');
    const lefts=await dialog.locator('.about-names > p').evaluateAll(nodes=>nodes.map(node=>Math.round(node.getBoundingClientRect().left)));
    assert.equal(new Set(lefts).size,1,'the four lines share the left edge of the text block');
    assert.ok(await dialog.locator('.about-flag').evaluate(img=>img.complete&&img.naturalWidth>0));
    const visibleLogo=scheme==='dark'?'.brand-logo-dark':'.brand-logo-light';
    await expect(dialog.locator(visibleLogo)).toBeVisible();
    await expect(dialog.locator(scheme==='dark'?'.brand-logo-light':'.brand-logo-dark')).toBeHidden();
    assert.ok(await dialog.locator(visibleLogo).evaluate(img=>img.complete&&img.naturalWidth>0));
    // The owner's logo files are served unchanged.
    for(const theme of ['light','dark']){
      const served=await page.evaluate(async theme=>[...new Uint8Array(await (await fetch('/assets/logo-'+theme+'.svg')).arrayBuffer())],theme);
      assert.equal(sha256(Buffer.from(served)),sha256(fs.readFileSync('web/assets/logo-'+theme+'.svg')));
    }
    const sections=await dialog.locator('.about-section h3').allTextContents();
    assert.deepEqual(sections,[C['about.licence.title']+'GNU GPLv3+',C['about.support.title']]);
    await expect(dialog.getByText(C['about.licence.terms'])).toBeVisible();
    await expect(dialog.getByText(C['about.licence.warranty'])).toBeVisible();
    await expect(dialog.getByText(C['about.support.text'])).toBeVisible();
    await expect(dialog.getByText(C['about.support.optional'])).toBeVisible();
    // Both configured links open a new browsing context only when chosen.
    const donate=dialog.getByRole('link',{name:C['about.support.donate']});
    await expect(dialog.locator('a')).toHaveCount(2);
    await expect(dialog).toHaveAccessibleName(C['about.title']);
    const website=dialog.getByRole('link',{name:'stelligera.eu',exact:true});
    await expect(website).toHaveAttribute('href','https://stelligera.eu/');
    await expect(website).toHaveAttribute('target','_blank');
    await expect(website).toHaveAttribute('rel','noopener noreferrer');
    await expect(dialog.locator(visibleLogo)).toHaveCSS('width','64px');
    await expect(dialog.locator(visibleLogo)).toHaveCSS('height','64px');
    await expect(dialog.locator('.about-identity')).toHaveCSS('gap','5px');
    await expect(dialog.locator('.dialog-scroll')).toHaveCSS('text-align','center');
    for(const group of await dialog.locator('.about-section h3,.about-actions').all())await expect(group).toHaveCSS('justify-content','center');
    const footerAlignment=await dialog.locator('.dialog-footer').evaluate(node=>Math.abs(node.getBoundingClientRect().right-node.querySelector('button').getBoundingClientRect().right));
    assert.ok(footerAlignment<1,'Close remains aligned with the right edge of the footer');
    await expect(donate).toHaveAttribute('href','https://paypal.me/flavioragnotti');
    await expect(donate).toHaveAttribute('target','_blank');
    await expect(donate).toHaveAttribute('rel','noopener noreferrer');
    assert.equal(await dialog.locator('hr').count(),2);
    // Opening About calls no route (the facts come from the start-up data); session activity is the ordinary
    // heartbeat of any user interaction.
    const routes=()=>page.observed.calls.slice(before).map(call=>call.path).filter(path=>path!=='/api/session/activity');
    assert.deepEqual(routes(),[]);
    await suite.shot(page,'about-'+language+'-'+scheme);
    // Licence: the original English text, from the local engine, in a child dialog that returns to About.
    const licence=dialog.getByRole('button',{name:C['about.licence.open'],exact:true});
    await licence.click();
    const child=page.locator('dialog.licence-dialog');
    await expect(child.locator('pre.licence-text')).toContainText('GNU GENERAL PUBLIC LICENSE');
    await expect(child.locator('pre.licence-text')).toHaveAttribute('lang','en');
    // The engine serves the text with LF line ends whatever the checkout uses; otherwise it is the whole file.
    assert.equal(await child.locator('pre.licence-text').textContent(),fs.readFileSync('LICENSE','utf8').replace(/\r\n/g,'\n'),'the full original text');
    await expect(child).toHaveClass(/modal-medium/);
    await expect(child).toBeVisible();
    await settleMotion(page,'dialog.licence-dialog');
    assert.ok((await child.boundingBox()).width<=640);
    await suite.shot(page,'licence-'+language+'-'+scheme);
    await expect(dialog).toBeHidden();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeVisible();
    await expect(licence).toBeFocused();
    await dialog.getByRole('button',{name:C['about.licence.third_party'],exact:true}).click();
    const third=page.locator('dialog.licence-dialog');
    await expect(third).toHaveClass(/modal-medium/);
    await expect(third).toBeVisible();
    await settleMotion(page,'dialog.licence-dialog');
    assert.ok((await third.boundingBox()).width<=640);
    const titles=await third.locator('summary').allTextContents();
    for(const name of ['Python','SQLCipher','OpenSSL','openpyxl','defusedxml','XlsxWriter'])assert.ok(titles.includes(name),name);
    assert.ok(!titles.some(title=>title.startsWith('Pecunia')),'Pecunia’s own licence is not a third-party notice');
    for(const name of ['et_xmlfile - Python licence','Inter - SIL Open Font License 1.1','Remix Icon - Apache License 2.0'])
      assert.ok(titles.includes(name),name);
    assert.ok(!titles.some(title=>/[\u2013\u2014]/.test(title)),'plain hyphens in the list titles');
    // A decorative chevron replaces the native marker; native details keep the state and the keyboard.
    const summaries=third.locator('details.licence-entry > summary');
    assert.equal(await summaries.locator('svg.ui-icon[aria-hidden=true] use[href="/assets/arrow-right-s-line.svg"]').count(),titles.length);
    assert.equal(await summaries.first().evaluate(node=>getComputedStyle(node).display),'flex');
    const entries=third.locator('details.licence-entry');
    assert.ok((await gaps(entries)).every(gap=>gap===10),'10 px between closed entries');
    const rotation=()=>summaries.first().locator('svg').evaluate(node=>getComputedStyle(node).transform);
    assert.equal(await rotation(),'none');
    await summaries.first().focus();
    await page.keyboard.press('Enter');
    await expect(entries.first()).toHaveJSProperty('open',true);
    assert.notEqual(await rotation(),'none','the chevron points down when open');
    await expect(third.locator('details[open] pre')).toBeVisible();
    assert.ok((await gaps(entries)).every(gap=>gap===10),'10 px between entries with one open');
    await suite.shot(page,'third-party-'+language+'-'+scheme);
    await page.keyboard.press('Space');
    await expect(entries.first()).toHaveJSProperty('open',false);
    await page.keyboard.press('Tab');
    await expect(summaries.nth(1)).toBeFocused();
    await page.keyboard.press('Shift+Tab');
    await expect(summaries.first()).toBeFocused();
    await third.locator('.dialog-footer').getByRole('button').click();
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('button',{name:C['about.licence.third_party'],exact:true})).toBeFocused();
    await dialog.getByRole('button',{name:C['about.licence.third_party'],exact:true}).click();
    await page.locator('dialog.licence-dialog .dialog-header').getByRole('button',{name:C['common.actions.close']}).click();
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('button',{name:C['about.licence.third_party'],exact:true})).toBeFocused();
    assert.deepEqual(routes(),['/api/public/licences'],'licences are read once');
    await closesTo(page,dialog,'#definitive-profile-trigger',language==='it-IT'?'escape':'button');
    await page.close();
  }
});

test('Updates not configured: a clear failure, no retry, the preference is off and persists without a check',async()=>{
  const page=await suite.open('plain',{language:'en-GB',os:'dark'});
  const dialog=await choose(page,EN['updates.menu'],'updates');
  // The same original logo precedes the name and engine-owned version values.
  assert.deepEqual(await dialog.locator('.about-names > p').allInnerTexts(),['Pecunia']);
  assert.deepEqual(await dialog.locator('.updates-versions > dt').allTextContents(),[EN['updates.version.current'],EN['updates.version.latest']]);
  await expect(dialog.locator('.about-wordmark')).toHaveCSS('font-family',/^Literata,/);
  await expect(dialog.locator('.about-wordmark')).toHaveCSS('font-size','24px');
  await expect(dialog.locator('.brand-logo-dark')).toBeVisible();
  await expect(dialog.locator('.brand-logo-dark')).toHaveCSS('width','64px');
  await expect(dialog.locator('.brand-logo-dark')).toHaveCSS('height','64px');
  await expect(dialog.locator('.brand-logo-light')).toBeHidden();
  await expect(dialog.locator('.updates-version')).toHaveText('1.0.0');
  await expect(dialog.locator('.updates-latest-version')).toHaveText(EN['updates.version.unavailable']);
  // The explanation is an ordinary information box under the checkbox, not an alert and not behind a rule.
  const hint=dialog.locator('#updates-automatic-hint');
  await expect(hint).toHaveClass('notice info');
  await expect(hint).not.toHaveAttribute('role',/.+/);
  await expect(dialog.locator('.updates-preference')).toHaveCSS('border-top-style','none');
  assert.deepEqual(await dialog.locator('.updates-preference > *').evaluateAll(nodes=>nodes.map(node=>node.tagName+'.'+node.className)),
    ['LABEL.check-label definitive-choice','P.notice info']);
    await expect(dialog.locator('hr:visible')).toHaveCount(0);
  await expect(dialog.locator('.dialog-footer')).toBeVisible();
  await suite.shot(page,'updates-not-configured-en-dark');
  await expect(dialog.locator('.updates-headline')).toHaveText(EN['updates.status.failed']);
  await expect(dialog.getByText(EN['errors.update.not_configured'])).toBeVisible();
  await expect(dialog.getByRole('button',{name:EN['updates.retry']})).toHaveCount(0);
  await expect(dialog.getByText(EN['updates.status.current'])).toHaveCount(0);
  const box=dialog.getByRole('checkbox',{name:EN['updates.automatic.label']});
  await expect(box).not.toBeChecked();
  await expect(box).toHaveAccessibleDescription(EN['updates.automatic.description']);
  await box.check();
  await expect(box).toBeEnabled();
  await expect(box).toBeChecked();
  await closesTo(page,dialog,'#definitive-profile-trigger','escape');
  await page.reload();
  await expect(page.locator('#definitive-profile .definitive-profile-name')).toHaveText('Alba');
  const again=await choose(page,EN['updates.menu'],'updates');
  await expect(again.getByRole('checkbox',{name:EN['updates.automatic.label']})).toBeChecked();
  await again.getByRole('checkbox').uncheck();
  await expect(again.getByRole('checkbox')).toBeEnabled();
  await expect(again.getByRole('checkbox')).not.toBeChecked();
  results.unconfigured=await page.observed.calls.filter(call=>call.path.startsWith('/api/public/updates')).map(call=>call.path);
  await page.close();
});

test('New version, portable: plain-text notes, official changelog link, verified ZIP through the browser download',async()=>{
  const page=await suite.open('plain',{language:'it-IT',updates:'available-portable'});
  const dialog=await choose(page,IT['updates.menu'],'updates');
  await expect(dialog.locator('.updates-headline')).toHaveText(IT['updates.status.available']);
  await expect(dialog.locator('.updates-version')).toHaveText('1.0.0');
  await expect(dialog.locator('.updates-latest-version')).toHaveText('1.2.0 (25/11/2026)');
  await expect(dialog.locator('.updates-latest-version > span:first-child')).toHaveText('1.2.0');
  await expect(dialog.locator('.updates-latest-version > span:first-child')).toHaveCSS('font-weight','600');
  await expect(dialog.locator('.updates-publication-date')).toHaveCSS('font-weight','400');
  await settleMotion(page,'dialog.updates-dialog');
  const identityGap=await dialog.evaluate(node=>{
    // The entry animation scales bounding boxes; measure the settled layout without changing its duration.
    return node.querySelector('.updates-changelog h3').getBoundingClientRect().top-node.querySelector('.updates-latest-version').getBoundingClientRect().bottom;
  });
  assert.equal(identityGap,25,'25px between the latest version row and the changelog heading');
  await expect(dialog.locator('.updates-status')).toHaveAttribute('role','status');
  await expect(dialog.locator('.updates-headline')).toHaveClass(/sr-only/);
  await expect(dialog.locator('hr')).toHaveCount(0);
  await expect(dialog.locator('.dialog-footer')).toHaveCSS('border-top-style','solid');
  await expect(dialog.locator('.updates-details')).toHaveCSS('gap','15px');
  await expect(dialog.locator('.updates-changelog')).toHaveCSS('gap','10px');
  const notes=dialog.locator('pre.release-notes');
  await expect(notes).toHaveText('ADD: synthetic feature\nFIX: synthetic defect\n<script>alert(1)</script>');
  await expect(notes).toHaveAttribute('lang','en');
  assert.equal(await page.evaluate(()=>document.querySelectorAll('dialog script').length),0);
  const link=dialog.getByRole('link',{name:IT['updates.changelog.full']});
  await expect(link).toHaveAttribute('href','https://github.com/synthetic-owner/pecunia-test/releases/tag/v1.2.0');
  await expect(link).toHaveAttribute('target','_blank');
  await expect(link).toHaveAttribute('rel','noopener noreferrer');
  await expect(dialog.getByText(IT['updates.portable.instructions'])).toBeVisible();
  await suite.shot(page,'updates-available-portable-it');
  const [download]=await Promise.all([page.waitForEvent('download'),dialog.getByRole('button',{name:IT['updates.portable.download']}).click()]);
  assert.equal(download.suggestedFilename(),'Pecunia-1.2.0-windows-x64-portable.zip');
  const bytes=fs.readFileSync(await download.path());
  assert.ok(bytes.subarray(0,22).equals(Buffer.from('PK synthetic portable ')));
  await expect(dialog.getByText(IT['updates.download.verified'])).toBeVisible();
  await expect(dialog.getByRole('button',{name:IT['updates.installed.confirm']})).toHaveCount(0);
  await closesTo(page,dialog,'#definitive-profile-trigger','button');
  await page.close();
});

test('New version, installed: explicit consent closes Pecunia through the ordinary stop',async()=>{
  const page=await suite.open('plain',{language:'en-GB',updates:'available-installed'});
  const dialog=await choose(page,EN['updates.menu'],'updates');
  await expect(dialog.locator('.updates-version')).toHaveText('1.0.0');
  await dialog.getByRole('button',{name:EN['updates.installed.update']}).click();
  await expect(dialog.getByText(EN['updates.installed.consent'])).toBeVisible();
  await suite.shot(page,'updates-installed-consent-en');
  assert.equal(page.observed.calls.filter(call=>call.path==='/api/public/updates/install').length,0,'no hand-over before consent');
  await dialog.getByRole('button',{name:EN['updates.installed.confirm']}).click();
  await expect(page.getByRole('heading',{name:EN['app.exit.goodbye_title']})).toBeVisible();
  assert.equal(page.observed.calls.filter(call=>call.path==='/api/public/updates/install').length,1);
  await page.close();
});

test('New version, installed for all users: manual-update guidance, no download and no hand-over',async()=>{
  for(const [language,catalogue,theme] of [['it-IT',IT,'light'],['en-GB',EN,'dark']]){
    const page=await suite.open('plain',{language,theme,updates:'available-shared'});
    const dialog=await choose(page,catalogue['updates.menu'],'updates');
    const notice=dialog.locator('.notice.info',{hasText:catalogue['updates.installed.shared']});
    await expect(notice).toBeVisible();
    await expect(dialog.getByRole('link',{name:catalogue['updates.changelog.full']})).toBeVisible();
    await expect(dialog.getByRole('button',{name:catalogue['updates.installed.update']})).toHaveCount(0);
    await expect(dialog.getByRole('button',{name:catalogue['updates.portable.download']})).toHaveCount(0);
    await suite.shot(page,`updates-installed-shared-${language.slice(0,2)}-${theme}`);
    const touched=page.observed.calls.filter(call=>/\/api\/public\/updates\/(download|install|deliver)/.test(call.path));
    assert.deepEqual(touched,[],'no download, delivery or hand-over request');
    await closesTo(page,dialog,'#definitive-profile-trigger','button');
    await page.close();
  }
});

test('Unreachable service: no claim of being offline, Retry repeats the manual check',async()=>{
  const page=await suite.open('plain',{language:'it-IT',updates:'unreachable'});
  const dialog=await choose(page,IT['updates.menu'],'updates');
  await expect(dialog.locator('.updates-headline')).toHaveText(IT['updates.status.failed']);
  await expect(dialog.getByText(IT['errors.update.network'])).toBeVisible();
  await expect(dialog.locator('.updates-latest-version')).toHaveText(IT['updates.version.unverifiable']);
  await expect(dialog.locator('.updates-latest-version > span:first-child')).toHaveText(IT['updates.version.unverifiable']);
  await expect(dialog.locator('.updates-latest-version > span:first-child')).toHaveCSS('font-weight','600');
  await expect(dialog.locator('.updates-publication-date')).toBeEmpty();
  await expect(dialog.locator('.updates-status .notice.danger')).toHaveAttribute('role','alert');
  await expect(dialog.locator('hr')).toHaveCount(0);
  await suite.shot(page,'updates-unreachable-retry-it');
  const checks=()=>page.observed.calls.filter(call=>call.path==='/api/public/updates/check').length;
  assert.equal(checks(),1);
  await dialog.getByRole('button',{name:IT['updates.retry']}).click();
  await expect(dialog.locator('.updates-headline')).toHaveText(IT['updates.status.failed']);
  assert.equal(checks(),2);
  await page.close();
});

test('Publication dates: localised UTC day, normal-weight date and invalid or missing metadata omitted',async()=>{
  for(const [language,C,theme,timezone] of [['it-IT',IT,'light','Pacific/Auckland'],['en-GB',EN,'dark','America/Los_Angeles']]){
    const page=await suite.open('plain',{language,theme,timezone,updates:'available-installed',width:320,height:800});
    let published;
    await page.route('**/api/public/updates/check',async route=>{
      const response=await route.fetch(),body=await response.json();
      body.updates.check.published_at=published;
      await route.fulfill({response,json:body});
    });
    for(const value of ['2026-11-25T23:30:00Z',null,undefined,'2026-02-30T00:00:00Z','<script>alert(1)</script>']){
      published=value;
      const dialog=await choose(page,C['updates.menu'],'updates');
      await expect(dialog.locator('.updates-headline')).toHaveText(C['updates.status.available']);
      await expect(dialog.locator('.updates-latest-version > span:first-child')).toHaveText('1.2.0');
      const valid=value==='2026-11-25T23:30:00Z';
      const expected=valid?' ('+new Intl.DateTimeFormat(language,{day:'2-digit',month:'2-digit',year:'numeric',timeZone:'UTC'}).format(new Date(value))+')':'';
      await expect(dialog.locator('.updates-publication-date')).toHaveText(expected);
      await expect(dialog.locator('.updates-publication-date')).toHaveCSS('font-weight','400');
      await expect(dialog.locator('.updates-latest-version > span:first-child')).toHaveCSS('font-weight','600');
      const colours=await dialog.evaluate(node=>{
        const root=getComputedStyle(document.documentElement),probe=document.createElement('span');node.append(probe);
        const resolved=name=>{probe.style.color=root.getPropertyValue(name);return getComputedStyle(probe).color;};
        const result={labels:[...node.querySelectorAll('.updates-versions > dt')].map(e=>getComputedStyle(e).color),
          values:[...node.querySelectorAll('.updates-versions > dd')].map(e=>getComputedStyle(e).color),
          date:getComputedStyle(node.querySelector('.updates-publication-date')).color,muted:resolved('--muted'),ink:resolved('--ink')};
        probe.remove();return result;
      });
      assert.deepEqual(colours.labels,[colours.muted,colours.muted],'Version labels use the muted colour');
      assert.deepEqual(colours.values,[colours.ink,colours.ink],'Version values use ink');
      assert.equal(colours.date,colours.muted,'The normal-weight date uses the muted colour');
      await noHorizontalOverflow(dialog);
      await expect(dialog.locator('.notice.info')).toContainText(C['updates.automatic.description']);
      await expect(dialog.locator('script')).toHaveCount(0);
      await closesTo(page,dialog,'#definitive-profile-trigger','escape');
    }
    assert.equal(page.observed.calls.filter(call=>call.path==='/api/public/updates/install').length,0);
    await page.close();
  }
});

test('No update and automatic checks: off by default, once a day when enabled, one discreet notice',async()=>{
  const current=await suite.open('plain',{language:'en-GB',updates:'current'});
  assert.equal(current.observed.calls.filter(call=>call.path==='/api/public/updates/check').length,0,'off by default');
  const dialog=await choose(current,EN['updates.menu'],'updates');
  await expect(dialog.locator('.updates-headline')).toHaveText(EN['updates.status.current']);
  await expect(dialog.locator('.updates-latest-version')).toHaveText(EN['updates.status.current']);
  await suite.shot(current,'updates-current-en');
  await current.close();
  const page=await suite.open('plain',{language:'en-GB',updates:'available-portable'});
  const box=(await choose(page,EN['updates.menu'],'updates')).getByRole('checkbox');
  await box.check();await expect(box).toBeEnabled();
  await page.keyboard.press('Escape');
  await page.reload();
  const notice=fill(EN['updates.notification'],{version:'1.2.0'});
  await expect(page.locator('#toast-message')).toHaveText(notice);
  await page.reload();
  await expect(page.locator('#definitive-profile .definitive-profile-name')).toHaveText('Alba');
  const automatic=()=>page.observed.calls.filter(call=>call.path==='/api/public/updates/check').length;
  await expect.poll(automatic).toBe(3);  // manual (dialog), automatic (first reload), refused (second reload)
  await expect(page.locator('#toast-message')).not.toHaveText(notice);
  await page.close();
});

test('Narrow window: licence dialogs reflow without cutting the original text and keep their controls',async()=>{
  for(const [language,C,scheme] of [['it-IT',IT,'dark'],['en-GB',EN,'light']]){
    const page=await suite.open('plain',{language,os:scheme,width:320,height:700});
    const about=await choose(page,C['about.menu'],'about');
    await noHorizontalOverflow(about);
    for(const [label,own] of [[C['about.licence.open'],true],[C['about.licence.third_party'],false]]){
      await about.getByRole('button',{name:label,exact:true}).click();
      const child=page.locator('dialog.licence-dialog');
      if(!own){
        await child.locator('details.licence-entry > summary').first().click();
        await expect(child.locator('details[open] pre')).toBeVisible();
      }
      await noHorizontalOverflow(child);
      const box=await child.boundingBox();
      assert.ok(box.width<=320,'the dialog fits the window');
      await expect(child.locator('.dialog-header').getByRole('button',{name:C['common.actions.close']})).toBeInViewport();
      await child.locator('.dialog-footer').getByRole('button').scrollIntoViewIfNeeded();
      await expect(child.locator('.dialog-footer').getByRole('button')).toBeInViewport();
      await suite.shot(page,(own?'licence':'third-party')+'-narrow-'+language+'-'+scheme);
      await page.keyboard.press('Escape');
      await expect(about).toBeVisible();
      await expect(about.getByRole('button',{name:label,exact:true})).toBeFocused();
    }
    await closesTo(page,about,'#definitive-profile-trigger','escape');
    const updates=await choose(page,C['updates.menu'],'updates');
    await expect(updates.locator('.updates-headline')).toHaveText(C['updates.status.failed']);
    await noHorizontalOverflow(updates);
    await expect(updates.locator('.brand-logo-'+scheme)).toBeVisible();
    await updates.locator('.dialog-footer button').scrollIntoViewIfNeeded();
    await expect(updates.locator('.dialog-footer button')).toBeInViewport();
    await closesTo(page,updates,'#definitive-profile-trigger','escape');
    await page.close();
  }
});
