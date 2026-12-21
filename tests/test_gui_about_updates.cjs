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
    await expect(dialog.locator('.about-version')).toHaveText(fill(C['about.version'],{version:'1.1.0'}));
    // Identity block, top to bottom: name, version, copyright, then the flag with Made in EU.
    assert.deepEqual((await dialog.locator('.about-names > p').allInnerTexts()).map(value=>value.replaceAll('\u00a0',' ')),
      ['Pecunia',fill(C['about.version'],{version:'1.1.0'}),'© 2026 Flactarus · stelligera.eu',C['about.made_in_eu']]);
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
  await expect(dialog.locator('.updates-version')).toHaveText('1.1.0');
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

// Hold the genuine accepted reply until the owned synthetic engine has exited. No asset or reply is fabricated.
test('Installed update clears Import and Transactions without rendering resources after the engine exits',async()=>{
 const page=await suite.open('plain',{language:'en-GB',updates:'available-installed'}),late=[];
 // Keep actual prepared Import state and a bulk selection alive until the terminal handler clears them.
 await page.locator('[data-view=import]').click();
 await page.locator('#import-file').setInputFiles({name:'synthetic-stop.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.23;Synthetic shutdown draft;EUR\n')});
 await expect(page.locator('#custom-mapping-panel')).toBeVisible();
 await page.selectOption('#custom-date-format','ymd');await page.selectOption('#custom-decimal','dot');
 for(const [field,column] of Object.entries({date:'1',amount:'2',description:'3',currency:'4'}))await page.selectOption('#custom-map-'+field,column);
 await page.locator('#custom-preview').click();await expect(page.locator('#preview-body tr')).toHaveCount(1);
 assert.equal(await page.evaluate(async()=>{const imports=await import('/imports.js');return Boolean(imports.customUpload&&imports.preview&&imports.hasPendingImport());}),true);
 await page.locator('[data-view=transactions]').click();await page.locator('#toggle-bulk').click();
 await page.locator('#transactions-body [data-bulk-id]').first().check();await expect(page.locator('#bulk-preview')).toBeEnabled();
 let exited=false;
 await page.route('**/api/public/updates/install',async route=>{
  const response=await route.fetch();assert.equal(response.status(),202);
  const child=page.runtime.child;if(child.exitCode===null)await require('node:events').once(child,'exit');
  assert.equal(child.exitCode,0);exited=true;await route.fulfill({response});
 });
 page.on('request',request=>{if(exited&&new URL(request.url()).pathname.startsWith('/assets/'))late.push(new URL(request.url()).pathname);});
 const dialog=await choose(page,EN['updates.menu'],'updates');
 await dialog.getByRole('button',{name:EN['updates.installed.update']}).click();
 assert.equal(page.observed.calls.filter(call=>call.path==='/api/public/updates/install').length,0);
 await dialog.getByRole('button',{name:EN['updates.installed.confirm']}).click();
 await expect(page.locator('#delete-confirm-dialog')).toBeVisible();
 await page.locator('#accept-delete-confirm').click();
 await expect(page.getByRole('heading',{name:EN['app.exit.goodbye_title']})).toBeVisible();
 // A rendering frame drains resource creation from the stop handler, without a wall-clock delay.
 await page.evaluate(()=>new Promise(requestAnimationFrame));
 assert.equal(exited,true);assert.deepEqual(late,[],'terminal clearing must not request new icons');
 const cleared=await page.evaluate(async()=>{
  const imports=await import('/imports.js'),transactions=await import('/transactions.js'),state=await import('/state.js'),api=await import('/api.js');
  return {upload:imports.customUpload,preview:imports.preview,pendingImport:imports.hasPendingImport(),models:imports.settingsModels,baseline:imports.settingsModelsBaseline,rows:document.querySelector('#preview-body').childElementCount,transactions:transactions.getFiltered().length,transactionRows:transactions.currentTransactionView().rows.length,transactionProducts:transactions.currentTransactionView().products.length,native:state.native,activeProfile:state.activeProfile,session:api.sessionId,stopped:api.stopped,pickers:[...document.querySelectorAll('#import-product-options,#import-model-options')].map(node=>node.childElementCount),dialogs:document.querySelectorAll('dialog[open]').length,search:document.querySelector('#filter-search').value};
 });
 assert.deepEqual(cleared,{upload:null,preview:null,pendingImport:false,models:[],baseline:'[]',rows:0,transactions:0,transactionRows:0,transactionProducts:0,native:null,activeProfile:'',session:'',stopped:true,pickers:[0,0],dialogs:0,search:''});
 assert.equal(page.observed.calls.filter(call=>call.path==='/api/public/updates/install').length,1);
 await page.close();
});

async function terminalSnapshot(page){
 return page.evaluate(async()=>{
  const api=await import('/api.js'),state=await import('/state.js'),imports=await import('/imports.js');
  return {stopped:api.stopped,sessionCleared:api.sessionId==='',referenceCleared:api.readSessionReference()===null,nativeCleared:state.native===null,profileCleared:state.activeProfile==='',rows:state.state.rows.length,profiles:state.state.profiles.length,pendingImport:imports.hasPendingImport(),uploadCleared:imports.customUpload===null,previewCleared:imports.preview===null,pickers:[...document.querySelectorAll('#import-product-options,#import-model-options')].map(node=>node.childElementCount),dialogs:document.querySelectorAll('dialog[open]').length,search:document.querySelector('#filter-search').value,headers:document.querySelectorAll('#definitive-profile').length};
 });
}
const emptyTerminal={stopped:true,sessionCleared:true,referenceCleared:true,nativeCleared:true,profileCleared:true,rows:0,profiles:0,pendingImport:false,uploadCleared:true,previewCleared:true,pickers:[0,0],dialogs:0,search:'',headers:0};

async function terminalPresentation(page){
 const screen=page.locator('.definitive-stopped');
 await expect(screen.locator('h1')).toHaveText(EN['app.exit.goodbye_title']);
 await expect(screen.locator(':scope > p')).toHaveText([EN['app.exit.goodbye_text'],EN['app.open_from_launch_link']]);
 await expect(page).toHaveTitle('Pecunia - '+EN['app.exit.goodbye_title']);
 const presentation=await screen.evaluate(section=>{
  const notice=section.querySelector('.notice.info'),style=getComputedStyle(notice);
  const ordinary=document.querySelector('#view-import .notice.info'),ordinaryStyle=getComputedStyle(ordinary);
  const dependencies=[];
  // Inspect generated boxes only: a suppressed pseudo-element does not consume its inherited mask URL.
  for(const node of [document.documentElement,document.body,section,...section.querySelectorAll('*')]){
   for(const pseudo of [null,'::before','::after']){
    const computed=getComputedStyle(node,pseudo);
    if(pseudo&&['none','normal'].includes(computed.content))continue;
    for(const property of ['background-image','mask-image','border-image-source','list-style-image','content']){
     const value=computed.getPropertyValue(property);
     if(value.includes('url('))dependencies.push({element:node.tagName,pseudo,property,value});
    }
   }
  }
  return {
   tags:[...section.querySelectorAll('*')].map(node=>node.tagName),
   icon:getComputedStyle(notice,'::before').content,
   mask:getComputedStyle(notice,'::before').maskImage,
   padding:[style.paddingInlineStart,style.paddingInlineEnd],
   colours:[style.color,style.backgroundColor,style.borderColor],
   ordinaryColours:[ordinaryStyle.color,ordinaryStyle.backgroundColor,ordinaryStyle.borderColor],
   ordinaryIcon:getComputedStyle(ordinary,'::before').content,
   ordinaryMask:getComputedStyle(ordinary,'::before').maskImage,
   dependencies,
   fonts:[...document.fonts].map(face=>({family:face.family,status:face.status})),
   fontsAvailable:[...section.querySelectorAll('h1,p')].every(node=>{const s=getComputedStyle(node);return document.fonts.check(s.fontStyle+' '+s.fontWeight+' '+s.fontSize+' '+s.fontFamily);}),
   lang:document.querySelector('title').lang,
   focusSafe:document.activeElement===document.body||section.contains(document.activeElement),
   overflow:section.scrollWidth>section.clientWidth,
   role:notice.getAttribute('role'),live:notice.getAttribute('aria-live')
  };
 });
 assert.deepEqual(presentation.tags,['H1','P','P']);
 assert.equal(presentation.icon,'none');
 assert.equal(presentation.mask,'none');
 assert.equal(presentation.padding[0],presentation.padding[1]);
 assert.ok(parseFloat(presentation.padding[0])>0);
 assert.deepEqual(presentation.colours,presentation.ordinaryColours,'keep the ordinary informational palette');
 assert.equal(presentation.ordinaryIcon,'""','ordinary notices keep their decorative pseudo-element');
 assert.ok(presentation.ordinaryMask.includes('/assets/information-fill.svg'));
 assert.deepEqual(presentation.dependencies,[],'the terminal subtree and generated boxes need no external resource');
 assert.equal(presentation.fontsAvailable,true,'terminal text uses fonts already available; never load them here');
 assert.ok(presentation.fonts.filter(face=>/Inter|Literata/.test(face.family)).every(face=>face.status==='loaded'));
 assert.equal(presentation.lang,'en-GB');assert.equal(presentation.focusSafe,true);assert.equal(presentation.overflow,false);
 assert.equal(presentation.role,null);assert.equal(presentation.live,null,'preserve the existing notice semantics');
 return presentation;
}

// Only one page operates Pecunia (single operational interface): the page that stops Pecunia also carries the late
// work held at the browser boundary, and a second page of the same instance, refused before the stop, stays refused.
for(const mode of ['update','exit'])test('Terminal '+mode+' clears the page, refuses late work without bootstrap or icon reconstruction and leaves a refused page refused',{timeout:120000},async()=>{
 const {watch,assertClean}=require('./gui_preview/runtime.cjs');
 const page=await suite.open('plain',{language:'en-GB',updates:'available-installed'}),second=await page.context().newPage(),observed=watch(second),other=page;
 const releases=[],deliveries=[],requests=[],failures=[];let terminalReply=false;
 results['terminal_'+mode]={requests,failures};
 try{
  // A duplicated tab copies the session record, yet it is refused before it reads anything.
  const storage=await page.evaluate(()=>({instance:sessionStorage.getItem('pecunia.instance'),session:sessionStorage.getItem('pecunia.session')}));
  await second.addInitScript(({instance,session})=>{sessionStorage.setItem('pecunia.instance',instance);sessionStorage.setItem('pecunia.session',session);},storage);
  await second.goto(new URL('/#transactions',page.url()).href);
  // The refusal is the claim's 409 interface.busy answer, logged by the browser as a failed resource.
  observed.expectHttpFailure('/api/public/interface',409);
  const refusedHeading=second.getByRole('heading',{level:1,name:EN['app.single_interface.title']});
  await expect(refusedHeading).toBeVisible();
  const refusedRoutes=['/api/public/handshake','/api/public/bootstrap','/api/public/interface'];
  assert.equal(observed.calls.some(call=>!refusedRoutes.includes(call.path)),false);
  assert.equal(await page.evaluate(async()=>Boolean((await import('/state.js')).native?.movements.length)),true);
  await page.locator('[data-view=transactions]').click();await page.locator('#filter-search').fill('Synthetic terminal filter');
  await other.locator('[data-view=import]').click();
  await other.locator('#import-file').setInputFiles({name:'synthetic-other-tab.csv',mimeType:'text/csv',buffer:Buffer.from('Date;Amount;Description;Currency\n2026-11-28;1.23;Synthetic other-tab draft;EUR\n')});
  await expect(other.locator('#custom-mapping-panel')).toBeVisible();
  assert.equal(await other.evaluate(async()=>Boolean((await import('/imports.js')).customUpload)),true);
  for(const tab of [page,second]){
   tab.on('request',request=>{if(terminalReply)requests.push({tab:tab===page?'initiator':'refused',path:new URL(request.url()).pathname});});
   tab.on('requestfailed',request=>{if(terminalReply)failures.push({tab:tab===page?'initiator':'refused',path:new URL(request.url()).pathname,error:request.failure()?.errorText});});
   await tab.evaluate(()=>{
    window.terminalProbe={messages:[]};
    window.terminalProbe.channel=new BroadcastChannel('pecunia.runtime');
    window.terminalProbe.channel.onmessage=event=>window.terminalProbe.messages.push(event.data?.kind);
   });
  }
  // Hold real, already completed backend replies at the browser boundary. The server has no blocked request.
  for(const [name,pattern] of [
   ['bootstrap','**/api/public/bootstrap'],
   ['state','**/api/state?*'],
   ['activity','**/api/session/activity']
  ]){
   let ready,release;const arrived=new Promise(resolve=>ready=resolve),gate=new Promise(resolve=>release=resolve);releases.push(release);let claimed=false;
   await other.route(pattern,route=>{
    if(claimed)return route.continue();claimed=true;
    const delivery=(async()=>{const response=await route.fetch();assert.equal(response.status(),200);ready();await gate;await route.fulfill({response});})();
    deliveries.push(delivery);return delivery;
   });
   // Passing the function itself keeps this on the actual module path, without source evaluation or fake replies.
   if(name==='bootstrap')await other.evaluate(()=>{window.lateBootstrap=import('/api.js').then(api=>api.bootstrap()).then(()=> 'accepted',error=>error.code);});
   if(name==='state')await other.evaluate(()=>{window.lateState=import('/state.js').then(state=>state.refresh()).then(()=> 'accepted',error=>error.code);});
   if(name==='activity')await other.evaluate(()=>{window.lateActivity=import('/api.js').then(api=>api.rpc('/api/session/activity',{})).then(()=> 'accepted',error=>error.code);});
   await arrived;
  }
  const endpoint=mode==='update'?'/api/public/updates/install':'/api/app/exit';
  await page.route('**'+endpoint,async route=>{
   const response=await route.fetch();assert.equal(response.status(),202);
   const child=page.runtime.child;if(child.exitCode===null)await require('node:events').once(child,'exit');
   assert.equal(child.exitCode,0);terminalReply=true;await route.fulfill({response});
  });
  if(mode==='update'){
   const dialog=await choose(page,EN['updates.menu'],'updates');
   await dialog.getByRole('button',{name:EN['updates.installed.update']}).click();
   await dialog.getByRole('button',{name:EN['updates.installed.confirm']}).click();
  }else{
   await menu(page);await page.locator('#definitive-profile-menu').getByRole('button',{name:EN['app.exit.title'],exact:true}).click();
   await page.locator('dialog[open] .primary').click();
  }
  await expect(page.getByRole('heading',{name:EN['app.exit.goodbye_title']})).toBeVisible();
  await other.waitForFunction(()=>window.terminalProbe.messages.includes('stop'));
  await other.evaluate(()=>new Promise(requestAnimationFrame));
  results['terminal_'+mode].messages=await other.evaluate(()=>window.terminalProbe.messages);
  results['terminal_'+mode].noticeStyles=await Promise.all([page].map(tab=>tab.locator('.definitive-access .notice.info').evaluate(node=>({
   screenClass:node.parentElement.className,content:getComputedStyle(node,'::before').content,mask:getComputedStyle(node,'::before').maskImage,
   padding:[getComputedStyle(node).paddingInlineStart,getComputedStyle(node).paddingInlineEnd]
  }))));
  assert.deepEqual(requests.filter(request=>request.path==='/api/public/bootstrap'),[],'stop must not trigger ordinary bootstrap in either page');
  assert.deepEqual(requests.filter(request=>request.path.startsWith('/assets/')),[],'stop must not reconstruct resource-bearing controls');
  results['terminal_'+mode].presentation=[];
  results['terminal_'+mode].presentation.push(await terminalPresentation(page));
  await suite.shot(page,mode+'-initiator-terminal',{fullPage:true});
  for(const release of releases)release();await Promise.all(deliveries);
  const late=await other.evaluate(async()=>Promise.all([window.lateBootstrap,window.lateState,window.lateActivity]));
  assert.deepEqual(late,['view.superseded','view.superseded','view.superseded']);
  for(const tab of [page]){
   assert.deepEqual(await terminalSnapshot(tab),emptyTerminal);
   await tab.evaluate(async()=>{window.terminalProbe.heading=document.querySelector('.definitive-access h1');window.terminalProbe.generation=(await import('/api.js')).generation;});
  }
  await page.evaluate(()=>{
   const channel=new BroadcastChannel('pecunia.runtime');
   for(const kind of ['stop','stop','invalidate','files-replaced','request','session','activity'])channel.postMessage({kind,sender:'synthetic-terminal-check',previous:null,area:'import',profile:null,sid:'',target:'synthetic-unused',at:Date.now()});
   channel.close();
  });
  await other.waitForFunction(()=>window.terminalProbe.messages.filter(kind=>kind==='stop').length===3&&window.terminalProbe.messages.includes('activity'));
  for(const tab of [page]){
   assert.deepEqual(await terminalSnapshot(tab),emptyTerminal);
   assert.equal(await tab.evaluate(async()=>window.terminalProbe.heading===document.querySelector('.definitive-access h1')&&window.terminalProbe.generation===(await import('/api.js')).generation),true,'repeated stop must preserve the terminal screen and cleared generation');
  }
  assert.equal(await other.evaluate(async()=>{try{await(await import('/api.js')).bootstrap();return 'accepted';}catch(error){return error.code;}}),'view.superseded');
  // The stopped document must remain self-sufficient when native media and layout rules change too.
  for(const [scheme,width,forcedColors] of [['dark',320,'none'],['light',1440,'none'],['light',320,'active']]){
   await other.setViewportSize({width,height:844});await other.emulateMedia({colorScheme:scheme,forcedColors});
   await expect(other.locator('html')).toHaveAttribute('data-theme',scheme);
   results['terminal_'+mode].presentation.push(await terminalPresentation(other));
   await suite.shot(other,mode+'-terminal-'+scheme+'-'+forcedColors,{fullPage:true});
  }
  assert.deepEqual(requests,[],'late messages and continuations must not start any new request');
  await other.locator('.definitive-stopped h1').click();await other.keyboard.press('Tab');
  await other.evaluate(()=>{
   document.dispatchEvent(new Event('visibilitychange'));
   dispatchEvent(new Event('pageshow'));dispatchEvent(new Event('focus'));
   dispatchEvent(new Event('resize'));document.dispatchEvent(new Event('scroll'));
   return new Promise(requestAnimationFrame);
  });
  assert.deepEqual(await terminalSnapshot(other),emptyTerminal);
  assert.deepEqual(requests,[],'remaining global events must not revive operational work');
  // The refused page is not revived by the stop: it still shows only its explanation and never read a profile.
  await expect(refusedHeading).toBeVisible();
  assert.equal(observed.calls.some(call=>!refusedRoutes.includes(call.path)),false);
  await assertClean(second,observed);await page.close();
 }finally{
  for(const release of releases)release();
  await Promise.all(deliveries);await second.close();
 }
});
