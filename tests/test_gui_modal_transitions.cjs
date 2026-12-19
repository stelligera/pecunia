'use strict';
const {settleMotion}=require('./gui_preview/motion.cjs');
const assert=require('node:assert/strict');
const {test}=require('node:test');
const {expect}=require('playwright/test');
const suite=require('./gui_preview/contract.cjs').createSuite('modal-transitions');
const {open,view,results}=suite;
const {PASSWORD,ready,INSTANT}=require('./gui_preview/runtime.cjs');
async function settled(page){
  await settleMotion(page);
}

test('Component motion waits for its finite transition while ignoring perpetual, paused and scroll-driven effects',async()=>{
 const page=await suite.blankPage();
 try{
  await page.setContent('<div id="component">Synthetic</div><div id="scroller" style="height:40px;overflow:auto"><div style="height:200px">Scroll</div></div>');
  await page.evaluate(()=>{
   const element=document.getElementById('component');
   globalThis.finiteEffect=element.animate([{opacity:.2},{opacity:1}],{duration:180,fill:'forwards'});
   globalThis.perpetualEffect=element.animate([{color:'red'},{color:'blue'}],{duration:1000,iterations:Infinity});
   globalThis.pausedEffect=element.animate([{marginLeft:'0px'},{marginLeft:'1px'}],{duration:1000});pausedEffect.pause();
   globalThis.scrollEffect=element.animate([{paddingLeft:'0px'},{paddingLeft:'1px'}],{timeline:new ScrollTimeline({source:document.getElementById('scroller')}),fill:'both'});
  });
  await settleMotion(page,'#component');
  assert.deepEqual(await page.evaluate(()=>({finite:finiteEffect.playState,perpetual:perpetualEffect.playState,paused:pausedEffect.playState,scroll:scrollEffect.timeline instanceof ScrollTimeline})),
   {finite:'finished',perpetual:'running',paused:'paused',scroll:true});
 }finally{await page.close();}
});

test('Closing the owned page actually rejects a nonresponding evaluation',async()=>{
 const page=await suite.blankPage();
 const pending=page.evaluate(()=>{globalThis.evaluationStarted=true;return new Promise(()=>{});}).then(()=>null,error=>error);
 await page.waitForFunction(()=>globalThis.evaluationStarted,undefined,{timeout:5000});
 await page.close();
 assert.match((await pending).message,/closed/i);
});
async function create(page,id){
  return page.evaluate(async id=>{
    const ui=await import('/ui.js');
    if(!window.modalFrameViolations){
      window.modalFrameViolations=[];
      const sample=()=>{
        const active=document.querySelectorAll('dialog:modal,dialog[data-modal-exiting]').length;
        const owners=document.querySelectorAll('dialog.modal-backdrop').length;
        if(active&&owners!==1)window.modalFrameViolations.push({active,owners});
        // A paused parent or a step left by Back is hidden at once, never rendered under the active step.
        const hiddenRendered=[...document.querySelectorAll('dialog[hidden]')].filter(d=>getComputedStyle(d).display!=='none').map(d=>d.id);
        if(hiddenRendered.length)window.modalFrameViolations.push({hiddenRendered});
        requestAnimationFrame(sample);
      };
      requestAnimationFrame(sample);
    }
    const dialog=ui.modal('common.confirm_title',null,(parent,dialog)=>{
      dialog.id=id;
      const field=ui.input('text','synthetic');field.value='Synthetic draft';parent.append(field);
      const button=ui.action('common.actions.close','close-line',()=>dialog.close());button.id=id+'-close';parent.append(button);
    });
    return dialog.getAnimations().map(a=>({property:a.transitionProperty,duration:a.effect.getTiming().duration,
      frames:a.effect.getKeyframes().filter(f=>f.transform).map(f=>({x:new DOMMatrix(f.transform).m41,scale:new DOMMatrix(f.transform).a}))}));
  },id);
}
const backdrop=page=>page.evaluate(()=>[...document.querySelectorAll('dialog')].filter(d=>getComputedStyle(d,'::backdrop').backdropFilter!=='none').map(d=>d.id));

test('Modal return: successful category rename focuses its replacement trigger after native exit',async()=>{
  const page=await open('plain');try{
    await view(page,'settings');
    const before=await page.runtime.control('ORACLE','oracle');
    await page.locator('[data-rename-badge="categories"]').first().click();
    await page.locator('#badge-name').fill('Synthetic renamed category');
    await page.locator('#save-badge').click();
    await expect(page.locator('#badge-dialog')).not.toHaveAttribute('open','');
    await settled(page);
    const after=await page.runtime.control('ORACLE','oracle');
    assert.equal(after.revision,before.revision+1);
    for(const key of ['transactions','planned','matches','batches','products'])assert.deepEqual(after[key],before[key]);
    assert.equal(after.integrity,'ok');assert.deepEqual(after.foreign_keys,[]);
    await expect(page.locator('[data-rename-badge="categories"]').filter({hasText:'Synthetic renamed category'})).toBeFocused();
  }finally{await page.close();}
});

test('Native exit retains backdrop, blocks the page and restores focus',async()=>{
  const page=await open('plain');try{
    await view(page,'transactions');
    await page.locator('#new-movement').focus();const entry=await create(page,'single');await settled(page);
    assert.ok(entry.some(a=>a.property==='transform'&&a.duration===180&&a.frames[0].scale<1));
    assert.deepEqual(await backdrop(page),['single']);
    await page.keyboard.press('Tab');assert.equal(await page.evaluate(()=>document.activeElement.closest('dialog')?.id),'single');
    await page.keyboard.press('Shift+Tab');assert.equal(await page.evaluate(()=>document.activeElement.closest('dialog')?.id),'single');
    const closing=await page.evaluate(()=>{const d=document.getElementById('single');d.close();return {open:d.open,inert:document.body.inert,exiting:d.hasAttribute('data-modal-exiting'),direction:getComputedStyle(d).flexDirection,display:getComputedStyle(d).display};});
    assert.deepEqual(closing,{open:false,inert:true,exiting:true,direction:'column',display:'flex'});
    await settled(page);await expect(page.locator('#single')).toHaveCount(0);
    assert.equal(await page.evaluate(()=>document.body.inert),false);
    await expect(page.locator('#new-movement')).toBeFocused();
    results.native_exit='PASS';
  }finally{await page.close();}
});

test('Modal return: a newer modal invalidates an older exit callback',async()=>{
  const page=await open('plain');try{
    await view(page,'transactions');await page.locator('#new-movement').focus();
    await create(page,'superseded-exit');await settled(page);
    await page.evaluate(async()=>{
      const ui=await import('/ui.js'),old=document.getElementById('superseded-exit');
      window.obsoleteFocusReturns=0;
      ui.setDialogFocusReturn(old,()=>{window.obsoleteFocusReturns++;document.getElementById('new-movement').focus();});
      old.close();
      const next=ui.modal('common.confirm_title',null,(parent,dialog)=>{
        dialog.id='newer-modal';parent.append(ui.input('text','newer'));
      });
      next.close();
    });
    await settled(page);
    assert.equal(await page.evaluate(()=>window.obsoleteFocusReturns),0,'Superseded exit never restores its old destination');
    assert.equal(await page.evaluate(()=>document.body.inert),false);
    await expect(page.locator('dialog[open],dialog[data-modal-exiting]')).toHaveCount(0);
  }finally{await page.close();}
});
test('Three native modal levels have one backdrop and preserve drafts on return',async()=>{
  const page=await open('plain');try{
    await create(page,'first');await settled(page);await page.locator('#first input').fill('Kept draft');
    await create(page,'second');const forward=await create(page,'third');
    assert.ok(forward.some(a=>a.property==='transform'&&a.frames[0].x>0));
    await expect(page.locator('dialog[open]:not([hidden])')).toHaveCount(1);
    assert.deepEqual(await backdrop(page),['third']);
    assert.equal(await page.locator('#third').getAttribute('data-modal-direction'),'forward');
    const backX=await page.evaluate(()=>{document.getElementById('third').close();return new DOMMatrix(getComputedStyle(document.getElementById('second')).transform).m41;});
    assert.ok(backX<0);await expect(page.locator('#second')).toBeVisible();
    assert.deepEqual(await backdrop(page),['second']);
    assert.equal(await page.locator('#second').getAttribute('data-modal-direction'),'back');
    await page.keyboard.press('Escape');await expect(page.locator('#first')).toBeVisible();
    await expect(page.locator('#first input')).toHaveValue('Kept draft');
    await page.keyboard.press('Escape');await settled(page);
    assert.deepEqual(await backdrop(page),[]);
    assert.deepEqual(await page.evaluate(()=>window.modalFrameViolations),[],'One backdrop owner and no rendered hidden step on every painted transition frame');
    results.modal_levels='PASS';
  }finally{await page.close();}
});
test('Reduced motion and a preference change during exit leave no pending state',async()=>{
  const page=await open('plain');try{
    await page.emulateMedia({reducedMotion:'reduce'});await create(page,'reduced');
    assert.equal(await page.locator('#reduced').evaluate(d=>d.getAnimations().length),0);
    await page.keyboard.press('Escape');await expect(page.locator('#reduced')).toHaveCount(0);
    await page.emulateMedia({reducedMotion:'no-preference'});await create(page,'changing');await settled(page);
    await page.evaluate(()=>document.getElementById('changing').close());
    await page.emulateMedia({reducedMotion:'reduce'});
    await expect(page.locator('#changing')).toHaveCount(0);
    assert.equal(await page.evaluate(()=>document.body.inert),false);results.reduced_motion='PASS';
  }finally{await page.close();}
});
test('Completion of a hidden editor preserves the active child and ancestor return',async()=>{
  const page=await open('plain');try{
    await create(page,'ancestor');await create(page,'completed-editor');await create(page,'later-step');
    await page.evaluate(()=>document.getElementById('completed-editor').close());
    await expect(page.locator('#ancestor')).toBeHidden();await expect(page.locator('#later-step')).toBeVisible();
    assert.deepEqual(await backdrop(page),['later-step']);
    await page.keyboard.press('Escape');await expect(page.locator('#ancestor')).toBeVisible();
    assert.deepEqual(await backdrop(page),['ancestor']);
    await page.keyboard.press('Escape');await settled(page);await expect(page.locator('dialog[open]')).toHaveCount(0);
  }finally{await page.close();}
});
test('Removing a closing dialog cannot leave the page inert',async()=>{
  const page=await open('plain');try{
    await create(page,'removed-exit');await settled(page);
    await page.evaluate(()=>{const d=document.getElementById('removed-exit');d.close();d.remove();});
    await expect.poll(()=>page.evaluate(()=>document.body.inert)).toBe(false);
    await expect(page.locator('dialog[open],dialog[data-modal-exiting]')).toHaveCount(0);
  }finally{await page.close();}
});
test('Actual session loss interrupts entry and exit without restoring protected parents',async()=>{
  for(const phase of ['entry','exit']){
    const page=await open('plain');try{
      await create(page,'protected-parent');await create(page,'protected-child');
      if(phase==='exit'){
        const exiting=await page.evaluate(()=>{document.getElementById('protected-parent').close();document.getElementById('protected-child').close();return document.querySelectorAll('dialog[data-modal-exiting]').length;});
        assert.equal(exiting,1);
      }
      await page.evaluate(async()=>{await(await import('/profiles.js')).sessionLost();});
      await expect(page.locator('body')).toHaveClass(/definitive-locked/);
      await expect(page.locator('dialog[open]')).toHaveCount(0);await settled(page);
      assert.equal(await page.evaluate(()=>document.body.inert),false);
      assert.deepEqual(await backdrop(page),[]);
      assert.equal(await page.evaluate(()=>document.activeElement.closest('dialog')!==null),false);
    }finally{await page.close();}
  }
  results.session_loss='PASS; automatic deadline/manual lock tested separately';
});
test('Native deadline interrupts an active transition at the unchanged timeout',async()=>{
  const page=await open('protected',{beforeVisit:p=>p.clock.install({time:new Date(INSTANT)})});try{
    await page.locator('[name=unlock]').fill(PASSWORD);
    await page.locator('.definitive-access [type=submit]').click();await ready(page,'Bruno');
    await page.runtime.control('ADVANCE 900','advanced');
    await create(page,'deadline-transition');
    assert.ok(await page.locator('#deadline-transition').evaluate(d=>d.getAnimations().some(a=>a.playState==='running')));
    await page.clock.fastForward(900000);
    await expect(page.locator('body')).toHaveClass(/definitive-locked/);
    await expect(page.locator('dialog[open]')).toHaveCount(0);await settled(page);
    assert.equal(await page.evaluate(()=>document.body.inert),false);
    assert.deepEqual(await backdrop(page),[]);results.native_deadline='PASS; native 15-minute timeout, synthetic clocks, active entry transition';
  }finally{await page.close();}
});
test('Real opening-balance back, confirmed write and rejected preview',async()=>{
  const page=await open('plain');try{
    await view(page,'settings');
    await page.locator('[data-open-opening]').first().click();
    const input=page.locator('.opening-amount');await input.fill('17,23');
    await page.locator('#opening-form [type=submit]').click();
    await expect(page.locator('#opening-dialog')).toBeHidden();
    await expect(page.locator('dialog[open]:not([hidden]) table')).toHaveCount(2);
    await page.keyboard.press('Escape');await expect(page.locator('#opening-dialog')).toBeVisible();
    await expect(input).toHaveValue('17,23');
    const before=await page.runtime.control('ORACLE','oracle');
    await page.locator('#opening-form [type=submit]').click();
    await page.locator('dialog[open]:not([hidden]) [name=consent]').check();
    await page.locator('dialog[open]:not([hidden]) button.primary').click();
    await expect(page.locator('#opening-dialog')).not.toHaveAttribute('open','');await settled(page);
    const after=await page.runtime.control('ORACLE','oracle');assert.equal(after.revision,before.revision+1);
    await page.locator('[data-open-opening]').first().click();await input.fill('18,23');
    page.observed.expectHttpFailure('/api/settings/preview',409);
    await page.route('**/api/settings/preview',route=>route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:{code:'data.conflict'}})}));
    await page.locator('#opening-form [type=submit]').click();await expect(page.locator('#opening-error')).toBeVisible();
    await expect(input).toHaveValue('18,23');assert.equal((await page.runtime.control('ORACLE','oracle')).revision,after.revision);
    results.opening_balance_steps='PASS; preview conflict injected, write native';
  }finally{await page.close();}
});
test('Real editors, security warning, themes, forced colors and narrow viewport',async()=>{
  const page=await open('plain');try{
    await view(page,'transactions');
    for(const theme of ['light','dark']){
      await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
      await page.setViewportSize({width:390,height:844});
      await page.locator('#new-movement').click();await settled(page);
      const bounds=await page.locator('#edit-dialog').boundingBox();assert.ok(bounds.x>=-1&&bounds.x+bounds.width<=391);
      await page.keyboard.press('Escape');await settled(page);
    }
    await page.emulateMedia({forcedColors:'active'});await create(page,'contrast');await settled(page);
    await page.locator('#contrast-close').focus();assert.notEqual(await page.locator('#contrast-close').evaluate(e=>getComputedStyle(e).outlineStyle),'none');
    await page.evaluate(async()=>{const d=(await import('/ui.js')).modal('common.confirm_title',null,(_,d)=>{d.id='security-warning';d.setAttribute('role','alertdialog');},{dismissible:false});});
    assert.deepEqual(await backdrop(page),['security-warning']);
    assert.equal(await page.evaluate(async()=>(await import('/ui.js')).confirmDeletion('Synthetic deferred confirmation')),false);
    await page.evaluate(()=>document.getElementById('security-warning').close());
    assert.deepEqual(await backdrop(page),['contrast']);results.editor_contexts='PASS; representative native editor and security alert';
  }finally{await page.close();}
});
