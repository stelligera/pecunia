import {
  I18n, t
}
from './i18n.js';
import {
  activeProfile, capture, currentViewOwner, failure, native, present, product, refresh, state
}
from './state.js';
import {
  errorKey, errorText, generation, message, rememberRoute, rpc, sessionId
}
from './api.js';
const $=id=>document.getElementById(id);
let monetary=null,currencyFormatter,moneySymbols=null,currencyTokens=[],dateFormatter=null,toastTimer,deletionConfirmation=null,confirmationFocus=null;
// The ways a user may write each profile currency next to an amount (a property of the currency, not of a language).
const currencyWritings=Object.freeze({
  EUR:["EUR","€"],USD:["USD","US$","$"],GBP:["GBP","£"],CHF:["CHF"]
});
const fieldValidation=new Map();
let fieldValidationSequence=0;
let monthNames=[],kindNames={
};
// Each view's name is also its address fragment (#dashboard) and the element id suffix (#view-dashboard).
const views=Object.freeze(['dashboard','transactions','import','settings']);
let currentView='dashboard',onNavigate=()=>{
};
let productIndex={
  products:null,map:null
};
const dialogs=new Set(),downloadURLs=new Set();
let serial=0;
const operation={
  busy:false,filesBusy:false
};
let onUncertain=async()=>false;
function text(tag,value='',className=''){
  const e=document.createElement(tag);
  if(value&&typeof value==='object'&&typeof value.text==='string')I18n.applyResolvedText(e,value);
  else e.textContent=value;
  e.className=className;
  return e;
}
function translated(tag,key,className='',values){
  const element=text(tag,'',className);
  I18n.applyText(element,key,values);
  return element;
}
// Keep the same input: autofill, validation, selection and the secret stay native.
const passwordRenderers=new WeakMap();
function concealPassword(control,clear=false){
  control.type='password';
  if(clear)control.value='';
  passwordRenderers.get(control)?.();
}
function passwordControl(control,{allowReveal=true}={}){
  const wrapper=text('div','','password-control');
  wrapper.append(control);
  // Keep confirmations in the shared conceal/clear lifecycle without a toggle or its listeners.
  if(!allowReveal)return wrapper;
  const toggle=text('button','','icon-button');
  toggle.type='button';
  const render=()=>{
    I18n.applyHTML(toggle,remixIcon(control.type==='password'?'eye-line':'eye-off-line'));
    I18n.applyAttribute(toggle,'aria-label',control.type==='password'?'profiles.password.show':'profiles.password.hide');
  };
  passwordRenderers.set(control,render);
  toggle.addEventListener('click',()=>{
    if(control.disabled)return;
    control.type=control.type==='password'?'text':'password';render();
  });
  // Native form reset runs after the reset event. Conceal immediately; values remain native.
  queueMicrotask(()=>control.form?.addEventListener('reset',()=>concealPassword(control)));
  wrapper.append(toggle);render();return wrapper;
}
function field(key,control,values,{allowReveal=true}={}){
  if(control.type==='password'){
    if(!control.id)control.id='password-'+crypto.randomUUID();
    const group=text('div','','password-group'),label=text('label');label.htmlFor=control.id;
    label.append(translated('span',key,'',values));group.append(label,passwordControl(control,{allowReveal}));
    return group;
  }
  const e=text('label');
  if(control.type==='checkbox'){
    e.className='check-label definitive-choice';
    e.append(control,translated('span',key,'',values));
  }else e.append(translated('span',key,'',values),control);
  return e;
}
function input(type,name,required=true){
  return Object.assign(document.createElement('input'),{
    type,name,required
  });
}
function action(key,icon,handler,style='secondary'){
  const b=text('button','',style+' button-with-icon');
  b.type='button';
  I18n.applyHTML(b,remixIcon(icon));
  b.append(translated('span',key));
  b.addEventListener('click',handler);
  return b;
}
function alertAt(parent){
  const e=text('p','','notice danger');
  e.hidden=true;
  e.setAttribute('role','alert');
  parent.append(e);
  return message=>{
    I18n.applyResolvedText(e,displayText(message));
    e.hidden=!message;
  };
}
// Keep an ordinary editor alive but absent from rendering, Tab order and AT during its next step.
// Native modal inertness remains in force; security warnings deliberately do not pause their parent.
function pauseDialogForStep(){
  const parent=document.activeElement?.closest('dialog[open]:not([hidden])')||[...document.querySelectorAll('dialog[open]:not([hidden])')].at(-1);
  if(!parent||parent.getAttribute('role')==='alertdialog')return ()=>{};
  const trigger=document.activeElement,owner=activeProfile,epoch=generation;
  parent.hidden=true;
  const restore=()=>{
    if(parent.isConnected&&parent.open&&owner===activeProfile&&epoch===generation&&
       !document.activeElement?.closest('[role=alertdialog]')){
      parent.dataset.modalDirection='back';
      parent.hidden=false;
      if(trigger?.isConnected&&!trigger.disabled)trigger.focus();
    }
  };
  restore.parent=parent;
  return restore;
}
// Presentation state belongs to each native dialog, never a second modal stack.
const modalPresentation=new WeakMap();
let latestModalPresentation=null;
function modalAnimations(dialog){
  return dialog.getAnimations().filter(animation=>animation.effect?.target===dialog);
}
function releaseModalPage(){
  if(!document.querySelector('dialog[data-modal-exiting]'))document.body.inert=false;
}
function finishModalExit(dialog){
  dialog.removeAttribute('data-modal-exiting');
  dialog.classList.remove('modal-backdrop');
  releaseModalPage();
}
function removeClosedDialog(dialog){
  const animations=modalAnimations(dialog);
  if(!animations.length||dialog.hasAttribute('data-modal-immediate')){dialog.remove();return;}
  Promise.allSettled(animations.map(animation=>animation.finished)).then(()=>{
    if(!dialog.open)dialog.remove();
  });
}
function closeDialogsImmediately(){
  // Security teardown never waits for a visual completion or exposes an old parent.
  for(const dialog of document.querySelectorAll('dialog'))dialog.setAttribute('data-modal-immediate','');
  for(const dialog of document.querySelectorAll('dialog[open],dialog[data-modal-exiting]')){
    for(const animation of modalAnimations(dialog))animation.cancel();
    dialog.close();finishModalExit(dialog);
  }
  document.body.inert=false;
}
function finishModalClose(event){
  const dialog=event.target,state=modalPresentation.get(dialog);
  const finish=()=>{
    if(dialog.open||modalPresentation.get(dialog)!==state)return;
    finishModalExit(dialog);
    const focused=document.activeElement;
    if(state&&state===latestModalPresentation&&state.view===currentView&&
       state.profile===activeProfile&&state.epoch===generation&&
       !dialog.hasAttribute('data-modal-immediate')&&!document.querySelector('dialog:modal')&&
       (focused===document.body||focused===state.trigger||dialog.contains(focused))){
      if(state.focusReturn)state.focusReturn();
      else focusReturnTarget(()=>state.trigger);
    }
  };
  const animations=modalAnimations(dialog);
  if(!animations.length||dialog.hasAttribute('data-modal-immediate'))finish();
  else Promise.allSettled(animations.map(animation=>animation.finished)).then(finish);
}
function setDialogFocusReturn(dialog,callback){
  // Some flows replace their original trigger and already own a guarded fallback.
  modalPresentation.get(dialog).focusReturn=callback;
}
function focusReturnTarget(resolve){
  const target=resolve();
  if(target?.isConnected&&!target.disabled&&!target.closest('[hidden],[inert]')&&target.getClientRects().length)
    target.focus();
}
function restoreFocus(resolve){
  // Functional close is immediate; the page stays inert until native exit ends.
  // Resolve the live control then, since an authoritative reread can replace it.
  const exiting=[...document.querySelectorAll('dialog[data-modal-exiting]')].at(-1);
  if(exiting)setDialogFocusReturn(exiting,()=>focusReturnTarget(resolve));
  else focusReturnTarget(resolve);
}
function bindModalPresentation(){
  document.addEventListener('beforetoggle',event=>{
    const dialog=event.target;
    if(!(dialog instanceof HTMLDialogElement))return;
    if(event.newState==='open'){
      // A detached dialog's close event cannot reach document capture listeners.
      // The same callback is registered once by the native EventTarget primitive.
      dialog.addEventListener('close',finishModalClose);
      if(dialog.getAttribute('role')!=='alertdialog'&&document.querySelector('dialog[open][role=alertdialog]')){
        event.preventDefault();return;
      }
      const replacing=document.querySelector('dialog[data-modal-exiting]');
      if(replacing){
        replacing.hidden=true;finishModalExit(replacing);
      }
      dialog.removeAttribute('data-modal-immediate');
      finishModalExit(dialog);dialog.hidden=false;
      const trigger=document.activeElement,restore=dialog.getAttribute('role')==='alertdialog'?()=>{}:pauseDialogForStep();
      latestModalPresentation={trigger,restore,profile:activeProfile,epoch:generation,view:currentView};
      modalPresentation.set(dialog,latestModalPresentation);
      dialog.dataset.modalDirection=dialog.dataset.modalRequestedDirection||(restore.parent||replacing?'forward':'open');
      delete dialog.dataset.modalRequestedDirection;
      for(const other of document.querySelectorAll('dialog.modal-backdrop'))other.classList.remove('modal-backdrop');
      dialog.classList.add('modal-backdrop');
      return;
    }
    const state=modalPresentation.get(dialog),immediate=dialog.hasAttribute('data-modal-immediate')||dialog.getAttribute('role')==='alertdialog';
    const parent=state?.restore.parent;
    if(dialog.hidden&&!immediate){
      // A completed step can close its suspended editor while a later dialog is
      // already open. Hand its return path onward without flashing the ancestor.
      for(const child of document.querySelectorAll('dialog[open]')){
        const childState=modalPresentation.get(child);
        if(childState?.restore.parent===dialog)childState.restore=state.restore;
      }
      finishModalExit(dialog);return;
    }
    if(!immediate&&parent?.open&&state.profile===activeProfile&&state.epoch===generation){
      dialog.hidden=true;dialog.classList.remove('modal-backdrop');
      parent.classList.add('modal-backdrop');state.restore();
      // The parent is the active presentation again: its own close must return focus to its trigger.
      latestModalPresentation=modalPresentation.get(parent)||latestModalPresentation;
    }else if(!immediate&&!dialog.hidden){
      dialog.setAttribute('data-modal-exiting','');
      document.body.inert=true;
    }else {
      finishModalExit(dialog);
      if(dialog.getAttribute('role')==='alertdialog')state?.trigger?.closest('dialog[open]')?.classList.add('modal-backdrop');
    }
  },true);
}
function summaryTable(parent,caption,headers,rows,numeric=[]){
  const region=text('div','','table-scroll custom-sample summary-table');
  region.tabIndex=0;region.setAttribute('role','region');
  const table=text('table'),title=text('caption',caption),head=text('thead'),labels=text('tr'),body=text('tbody');
  title.id='summary-'+crypto.randomUUID();region.setAttribute('aria-labelledby',title.id);
  for(const key of headers){const cell=text('th',I18n.present(key));cell.scope='col';labels.append(cell);}
  head.append(labels);
  for(const values of rows){const row=text('tr');values.forEach((value,index)=>{
    const cell=text(index===0?'th':'td');if(index===0)cell.scope='row';
    if(value instanceof Node)cell.append(value);else cell.append(text('span',value));
    if(numeric.includes(index))cell.classList.add('number');row.append(cell);
  });body.append(row);}
  table.append(title,head,body);region.append(table);parent.append(region);return table;
}
function modal(key,description,build,{
  onboarding=false,size='standard',dismissible=true,context=null
}
={
}){
  const dialog=text('dialog','','dialog-shell modal-'+size+' definitive-dialog '+(onboarding?'definitive-onboarding-dialog profile-onboarding':'dialog-aligned'));
  const heading=translated('h2',key);
  heading.id='engine-dialog-'+crypto.randomUUID();
  dialog.setAttribute('aria-labelledby',heading.id);
  const header=text('div','','dialog-header'+(onboarding?' profile-page-header':'')),title=text('div'),body=text('div','','dialog-scroll');
  title.append(translated('p',context||(onboarding?'profiles.create.dialog_context':'settings.dialog_context'),'eyebrow dialog-context'),heading);
  header.append(title);
  const close=action('common.actions.close','close-line',()=>{
    if(dismissible&&!operation.busy&&!dialog._filePending)dialog.close();
  },'icon-button');
  I18n.applyHTML(close,remixIcon('close-line'));
  I18n.applyAttribute(close,'aria-label','common.actions.close');
  close.hidden=!dismissible;
  header.append(close);
  if(description){
    const descriptionNode=translated('p',description,'muted definitive-onboarding-copy');
    descriptionNode.id=heading.id+'-description';dialog.setAttribute('aria-describedby',descriptionNode.id);body.append(descriptionNode);
  }
  dialog.append(header,body);
  document.body.append(dialog);
  dialog.addEventListener('cancel',event=>{
    if(event.target!==dialog)return;event.preventDefault();if(dismissible&&!operation.busy&&!dialog._filePending)dialog.close();
  });
  dialog.addEventListener('close',()=>{
    for(const p of dialog.querySelectorAll('.password-control > input'))concealPassword(p,true);removeClosedDialog(dialog);
  });
  build(body,dialog);
  dialog.showModal();
  if(!dialog.open){dialog.remove();throw failure('view.superseded');}
  return dialog;
}
function form(parent,dialog,build,submit,key='profiles.password.confirm_change',icon='checkbox-circle-line',destructive=false){
  const f=text('form','','definitive-form'),error=alertAt(f);
  build(f,error);
  const footer=text('div','','dialog-footer'),cancel=action('common.actions.cancel','close-line',()=>dialog.close()),button=action(key,icon,()=>{
  },'primary'+(destructive?' danger-action':''));
  button.type='submit';
  footer.append(cancel,button);
  f.append(footer);
  parent.append(f);
  if(destructive){
    cancel.autofocus=true;
    f.addEventListener('keydown',event=>{
      if(event.key==='Enter'&&event.target!==button)event.preventDefault();
    });
  }
  f.addEventListener('submit',async event=>{
    event.preventDefault();if(operation.busy||button.disabled)return;operation.busy=true;
      const controls=[...dialog.querySelectorAll('button:not(.toast-close)')],disabled=controls.map(c=>c.disabled);controls.forEach(c=>c.disabled=true);
      try{
      await submit(f);if(dialog.isConnected)dialog.close();
    }
      catch(e){
      if(await onUncertain(e))return;if(f.isConnected)error(errorMessage(e,true));else notifyError(e);if(e.code==='data.conflict'&&sessionId)await refresh().catch(()=>{
      });
    }
      finally{
      operation.busy=false;controls.forEach((c,i)=>{
        if(c.isConnected)c.disabled=disabled[i];
      });for(const p of f.querySelectorAll('.password-control > input'))concealPassword(p,true);
    }
  });
  return {
    form:f,button,error
  };
}
function displayText(value){
  if(value&&typeof value==='object'){
    if(value.messageKey)return I18n.present(value.messageKey,value.messageParams);
    if(value.code)return I18n.present(errorKey(value.code));
    if(value.translation)return value.translation;
    if(typeof value.text==='string')return value;
    return {text:typeof value.message==='string'?value.message:errorMessage(value),language:null};
  }
  return {text:String(value??''),language:null};
}
function errorMessage(error,withLanguage=false){
  if(withLanguage){
    if(error?.messageKey||error?.code||error?.translation)return displayText(error);
    return I18n.present('errors.engine.failed');
  }
  const result=message?.(error);
  return typeof result==='string'?result:error?.message||t('errors.engine.failed');
}
function list(parent,lines){
  const node=text('ul','','profile-management-list');
  for(const line of lines)node.append(text('li',line));
  parent.append(node);
  return node;
}
function heading(parent,key,values){
  parent.append(translated('h3',key,'',values));
}
function rowLine(row){
  return [row.description||row.id,fmtDate(row.date),row.account||'',row.amount_minor===undefined?'':money(row.amount_minor)].filter(Boolean).join(' · ');
}
function accountingModal(key,context,build){
  const dialog=text('dialog','','dialog-shell modal-standard definitive-dialog dialog-aligned');
  const title=translated('h2',key);
  title.id='accounting-dialog-'+(++serial);
  dialog.setAttribute('aria-labelledby',title.id);
  const header=text('div','','dialog-header'),identity=text('div');
  identity.append(translated('p',context,'eyebrow dialog-context'),title);
  const close=action('common.actions.close','close-line',()=>{
    if(!dialog._pending)dialog.close();
  },'icon-button');
  I18n.applyAttribute(close,'aria-label','common.actions.close');
  I18n.applyHTML(close,remixIcon('close-line'));
  I18n.applyAttribute(close,"title",'common.actions.close');
  header.append(identity,close);
  const body=text('div','','dialog-scroll');
  dialog.append(header,body);
  document.body.append(dialog);
  dialogs.add(dialog);
  dialog.addEventListener('cancel',event=>{
    event.preventDefault();if(!dialog._pending)dialog.close();
  });
  dialog.addEventListener('close',()=>{
    dialogs.delete(dialog);removeClosedDialog(dialog);
  });
  build(body,dialog);
  dialog.showModal();
  if(!dialog.open){dialog.remove();throw failure('view.superseded');}
  return dialog;
}
function consentForm(parent,dialog,{
  key,consentKey,submit,destructive=false,build,onCancel=null,canSubmit=()=>true,cancelKey='common.actions.cancel'
}){
  const form=text('form','','definitive-form'),error=text('p','','notice danger');
  error.hidden=true;
  error.setAttribute('role','alert');
  build?.(form);
  const consent=input('checkbox','consent',false);
  form.append(field(consentKey,consent),error);
  const footer=text('div','','dialog-footer'),cancel=action(cancelKey,cancelKey==='common.actions.back'?'arrow-left-s-line':'close-line',()=>onCancel?onCancel():dialog.close());
  const button=action(key,destructive?'delete-bin-line':'checkbox-circle-line',()=>{
  },'primary'+(destructive?' danger-action':''));
  button.type='submit';
  button.disabled=true;
  cancel.autofocus=destructive;
  consent.addEventListener('change',()=>{
    button.disabled=!consent.checked||dialog._pending||!canSubmit();
  });
  footer.append(cancel,button);
  form.append(footer);
  parent.append(form);
  if(destructive)form.addEventListener('keydown',event=>{
    if(event.key==='Enter'&&event.target!==button)event.preventDefault();
  });
  form.addEventListener('submit',async event=>{
    event.preventDefault();if(dialog._pending||!consent.checked||!canSubmit())return;dialog._pending=true;
        const controls=[...dialog.querySelectorAll('button:not(.toast-close),input,select')],disabled=controls.map(c=>c.disabled);controls.forEach(c=>c.disabled=true);error.hidden=true;
        try{
      await submit({
        consent,button
      });if(dialog.isConnected)dialog.close();
    }
        catch(problem){
      if(problem.code!=='action.cancelled'&&problem.code!=='view.superseded'&&dialog.isConnected){
        I18n.applyResolvedText(error,errorMessage(problem,true));error.hidden=false;
      }
    }
        finally{
      dialog._pending=false;controls.forEach((control,index)=>{
        if(control.isConnected)control.disabled=disabled[index];
      });if(button.isConnected)button.disabled=!consent.checked||!canSubmit();
      if(consent.isConnected&&!canSubmit())consent.disabled=true;
    }
  });
  return {
    form,consent,button,cancel,error
  };
}
function ask(key,context,build,consentKey='common.actions.confirm_changes',{actionKey='common.actions.confirm_changes',destructive=false,openingStep=false,holdOpen=false}={}){
  return new Promise((resolve,reject)=>{
    let accepted=false,release;
    // The opening-balance editor must stay hidden until persistence and reread finish.
    // Keep consentForm's native controls disabled while the caller completes that step.
    const finished=holdOpen?new Promise(done=>{release=done;}):null;
    const dialog=accountingModal(key,context,(parent,node)=>{
      build(parent);consentForm(parent,node,{
        key:actionKey,destructive,consentKey,cancelKey:openingStep?'common.actions.back':'common.actions.cancel',submit:async()=>{
          accepted=true;
          if(!holdOpen){resolve(true);return;}
          resolve(()=>{if(dialog.open)dialog.close();release();});
          await finished;
        }
      });
    });
    dialog.addEventListener('close',()=>{
      release?.(); // Also release the wait when security invalidates the dialog.
      if(!accepted)reject(failure('action.cancelled'));
    });
  });
}
function effectRows(parent,effects,{
  tabular=false,modifiedIds=[],showType=false,
  headingKey=tabular?'imports.batches.would_delete_count':'transactions.delete.to_delete_count'
}={}){
  heading(parent,headingKey,{
    count:effects.movements_to_delete.length
  });
  if(tabular&&effects.movements_to_delete.length){
    const region=text('div','','table-scroll custom-sample deletion-effect-table');
    region.tabIndex=0;region.setAttribute('role','region');
    I18n.applyAttribute(region,'aria-label',headingKey,{count:effects.movements_to_delete.length});
    const table=text('table'),head=text('thead'),labels=text('tr'),body=text('tbody');
    const headers=['common.fields.date','common.fields.description','common.fields.product'];
    if(showType)headers.push('common.fields.type');
    headers.push('common.fields.amount');
    for(const key of headers){
      const cell=text('th',I18n.present(key));cell.scope='col';labels.append(cell);
    }
    head.append(labels);
    const edited=new Set(modifiedIds);
    for(const row of effects.movements_to_delete){
      const shown=present(row),line=text('tr');line.dataset.movementId=row.id;
      const description=text('td');description.append(text('span',row.description,'deletion-movement-description'));
      if(edited.has(row.id)){
        const marker=text('span',I18n.present('imports.batches.edited'),'deletion-edited-marker status-badge');
        marker.dataset.status='warning';
        marker.dataset.modifiedMovement=row.id;
        description.append(marker);
      }
      line.append(text('td',fmtDate(row.date)),description,text('td',shown.account));
      if(showType)line.append(text('td',movementLabel(shown,true)));
      line.append(text('td',money(row.amount_minor)));
      body.append(line);
    }
    table.append(head,body);region.append(table);parent.append(region);
  }else list(parent,effects.movements_to_delete.map(row=>rowLine(present(row))));
  if(effects.surviving_counterparts.length){
    heading(parent,'transactions.delete.kept_count',{
      count:effects.surviving_counterparts.length
    });
    if(tabular)summaryTable(parent,I18n.present('transactions.delete.kept_count',{count:effects.surviving_counterparts.length}),
      ['common.fields.date','common.fields.description','common.fields.product','common.fields.type','common.fields.category','common.fields.amount'],
      effects.surviving_counterparts.map(row=>{
        const source=native.movements.find(item=>item.id===row.id),shown=present({...source,...row});
        return [fmtDate(shown.date),shown.description,shown.account,I18n.present(row.becomes==='income'?'transactions.kinds.income':'transactions.kinds.expense'),shown.category||I18n.present('categories.uncategorised'),money(shown.amount_minor)];
      }),[5]);
    else{
    list(parent,effects.surviving_counterparts.map(row=>{
      const source=native.movements.find(item=>item.id===row.id),shown=present({
        ...source,...row
      });
        return I18n.join([rowLine(shown),' · ',I18n.present('transactions.unlink.becomes',{
        kind:I18n.present(row.becomes==='income'?'transactions.kinds.income':'transactions.kinds.expense')
      }),' · ',I18n.present('transactions.delete.category',{
        category:shown.category||I18n.present('categories.uncategorised')
      })]);
    }));
    }
  }
  if(effects.affected_plans.length){
    heading(parent,'transactions.delete.plans_unmatched',{
      count:effects.affected_plans.length
    });
    const plans=list(parent,[]);
    for(const row of effects.affected_plans){
      const source=native.plans.find(item=>item.id===row.id);
      const item=text('li',I18n.join([rowLine(present({
        ...source,...row
      })),' · ',I18n.present(row.status==='expired'?'plans.status.expired_short':'plans.status.'+row.status)]));
      if(row.status==='expired'){
        const badge=text('span',I18n.present('plans.status.needs_review'),'status-badge');badge.dataset.status='warning';
        item.append(' · ',badge);
      }
      plans.append(item);
    }
  }
  if(tabular){
    const summary=text('div','','deletion-effect-summary');
    const amountRow=(icon,label,amount)=>{
      const line=text('div','','deletion-effect-delta'),identity=text('span','','deletion-effect-label');
      const image=text('span');I18n.applyHTML(image,remixIcon(icon));
      identity.append(image,text('span',label));line.append(identity,text('span',money(amount),'deletion-effect-amount'));
      summary.append(line);
    };
    heading(summary,'transactions.delete.balance_changes');
    for(const row of effects.balance_deltas_minor){
      const target=product(row.product_id);amountRow(productIcon(target.type),target.name,row.delta_minor);
    }
    heading(summary,'transactions.delete.total_changes');
    amountRow('arrow-left-down-line',I18n.present('dashboard.metrics.income'),effects.income_total_delta_minor);
    amountRow('arrow-right-up-line',I18n.present('dashboard.metrics.expenses'),effects.expense_total_delta_minor);
    parent.append(summary);
  }else{
    heading(parent,'transactions.delete.balance_changes');
    list(parent,effects.balance_deltas_minor.map(row=>I18n.present('settings.preview.balance_change',{
      product:product(row.product_id).name,delta:money(row.delta_minor)
    })));
    heading(parent,'transactions.delete.total_changes');
    parent.append(text('p',I18n.present('transactions.delete.totals',{
      income:money(effects.income_total_delta_minor),expenses:money(effects.expense_total_delta_minor)
    })));
  }
}
function showProblem(dialog,status,problem){
  const value=message(problem);
  if(dialog.isConnected&&dialog.open){
    I18n.applyResolvedText(status,value?errorMessage(problem,true):'');
    status.hidden=!value;
  }else if(value)notifyError(problem);
}
function button(key,icon,callback,style='secondary'){
  const node=text('button','','button-with-icon '+style);
  node.type='button';
  I18n.applyHTML(node,actionMarkup(icon,I18n.present(key)));
  node.addEventListener('click',callback);
  return node;
}
function check(key,name){
  const input=Object.assign(document.createElement('input'),{
    type:'checkbox',name
  });
  const label=text('label','','check-label definitive-choice');
  label.append(input,text('span',I18n.present(key)));
  return {
    input,label
  };
}
function pending(dialog,value){
  dialog._filePending=value;
  for(const control of dialog.querySelectorAll('button:not(.toast-close),input,select'))control.disabled=value;
}
function fileDialog(title,description,build,size='standard'){
  const dialog=modal(title,description,(parent,dialog)=>{
    I18n.applyResolvedText(dialog.querySelector('.dialog-context'),I18n.present(title==='exports.title'?'transactions.dialog_context':'backups.dialog_context'));build(parent,dialog);
  },{
    size
  });
  dialogs.add(dialog);
  dialog.addEventListener('close',()=>{
    dialogs.delete(dialog);for(const input of dialog.querySelectorAll('.password-control > input'))concealPassword(input,true);
  });
  return dialog;
}
function footer(parent,dialog,key,callback,icon='checkbox-circle-line'){
  const row=text('div','','dialog-footer'),cancel=button('common.actions.cancel','close-line',()=>dialog.close()),submit=button(key,icon,callback,'primary');
  row.append(cancel,submit);
  parent.append(row);
  return submit;
}
async function download(path,body,mime){
  const owner=capture(),result=await rpc(path,body,{
    download:mime
  });
  currentViewOwner(owner);
  if(!result.blob){
    if(result.session_available===false)await onSessionUnavailable();
    throw fileError(path==='/api/backups/download'&&result.outcome==='completed'?'files.backup_not_delivered':'engine.uncertain');
  }
  return saveDownload(result);
}
// Hand a received file to the browser's ordinary download.
function saveDownload(result){
  const url=URL.createObjectURL(result.blob);
  downloadURLs.add(url);
  const link=Object.assign(document.createElement('a'),{
    href:url,download:result.name
  });
  document.body.append(link);
  link.click();
  link.remove();
      // The browser does not expose completion of a save. Keep the Blob URL alive
      // through initiation; revoke it when this authorized view is cleared.

  return result;
}
function handleDialogCancel(event,close){
  // File inputs emit a bubbling cancel event too; only the dialog may request closure.

  if(event.target!==event.currentTarget)return;
  event.preventDefault();
  close();
}
function setMonetaryContext(spec){
  if(!spec||!Object.hasOwn(I18n.conventions.money,spec.currency_code)||!Number.isInteger(spec.minor_digits)||spec.minor_digits!==2||spec.scale!==10**spec.minor_digits||!Number.isSafeInteger(spec.max_amount_minor)||spec.max_amount_minor<=0)throw fileError('currency.invalid');
  monetary=Object.freeze({
    ...spec
  });
  currencyFormatter=new Intl.NumberFormat(I18n.locale,{
    style:"currency",currency:spec.currency_code,useGrouping:true,minimumFractionDigits:spec.minor_digits,maximumFractionDigits:spec.minor_digits
  });
  // The separators of this currency's format in the UI locale (checked with the registry, localeConventions in
  // i18n.js): input, editor value, format message and keypad use the same symbols the display shows.
  moneySymbols=I18n.conventions.money[spec.currency_code];
  // Written forms of the profile currency (never of the UI language): its code, the usual symbols and the symbol
  // Intl shows in this locale, longest first so "US$" wins over "$".
  const symbol=currencyFormatter.formatToParts(1).find(part=>part.type==="currency")?.value;
  currencyTokens=[...new Set([...(currencyWritings[spec.currency_code]??[spec.currency_code]),symbol].filter(Boolean))].sort((a,b)=>b.length-a.length);
  for(const label of document.querySelectorAll("[data-money-label]"))I18n.applyResolvedText(label,currencyLabel(label.dataset.moneyLabel));
}
function currencyLabel(key){
  return I18n.present(key,{
    currency:monetary.currency_code
  });
}
function safeMinor(value){
  if(!Number.isSafeInteger(value))throw localError(undefined,"validation.amount_precision_range");
  return value;
}

function formatMinor(value){
  const n=BigInt(value),absolute=n<0n?-n:n,scale=BigInt(monetary.scale),whole=absolute/scale;
  return currencyFormatter.formatToParts(n<0n?(whole===0n?-0:-whole):whole).map(part=>part.type==="fraction"?String(absolute%scale).padStart(monetary.minor_digits,"0"):part.value).join("");
}
function money(value){
  safeMinor(value);
  return formatMinor(value);
}
function remixIcon(name){
  return `<svg class="ui-icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" focusable="false"><use href="/assets/${esc(name)}.svg"></use></svg>`;
}
function actionMarkup(icon,label){
  return remixIcon(icon)+"<span>"+I18n.markup(label)+"</span>";
}
function actionTooltip(event){
  const button=event.target.closest("button[aria-label]");
  const customTooltip=button?.getAttribute('aria-describedby')?.split(/\s+/).some(id=>$(id)?.getAttribute('role')==='tooltip');
  if(button&&!button.hasAttribute("title")&&!customTooltip)button.title=button.getAttribute("aria-label");
}
// Outcomes that stay true whatever their context does next: the operation may already have taken effect, so the
// user still has to check it after a retry, a correction or the closing of a dialog. Ordinary errors describe the
// current state of their context instead, and are replaced or removed with it.
const lastingOutcomeKeys=new Set([
  'errors.engine.uncertain','errors.engine.completed_refresh','errors.data.conflict_write',
  'errors.data.conflict_write_unread','settings.reload.concurrent_write','errors.files.backup_not_delivered',
  'errors.backup.verification','errors.backup.retention_unconfirmed','errors.profile.password_change_unverified',
  'errors.profile.protection_unverified','errors.profile.restore_unverified'
]);
function isLastingOutcome(value,type){
  if(type!=='error')return true;
  const key=value?.messageKey||(value?.code?errorKey(value.code):null);
  return lastingOutcomeKeys.has(key);
}
// Reuse the existing persistent notice regions for important nonfatal outcomes,
// too. Reset the semantic state so a later error never inherits warning styling.
// lasting marks an outcome of an independent operation, such as the automatic backup at access, whose error is not
// resolved by anything the region's context does later.
function showNotice(value,target="global-error",type='error',{lasting=false}={}){
  const classes={error:'danger',warning:'warning',info:'info',success:'success'};
  if(!Object.hasOwn(classes,type))throw Error('Unknown notice type');
  const status=typeof target==='string'?(target==='global-error'&&accessAlert()||$(target)):target;
  const shown=value?displayText(value):I18n.present("errors.engine.failed");
  const previous=noticeContexts.get(status);
  // The same message in the same region is the same problem: show it again in place, never as a second copy.
  const repeated=previous&&!status.hidden&&previous.type===type&&status.textContent===shown.text;
  if(!repeated)retainContextNotice(status,{lastingOnly:true});
  status.classList.remove('danger','warning','info','success');
  status.classList.add('notice',classes[type]);
  status.setAttribute('role',type==='error'?'alert':'status');
  I18n.applyResolvedText(status,shown);
  status.hidden=false;
  noticeContexts.set(status,{generation,type,lasting:lasting||isLastingOutcome(value,type)});
}
function showError(message,target="global-error"){
  showNotice(message,target);
}
// The owner of the region is retrying, has resolved the problem or is closing: an ordinary error goes with it.
function clearError(target="global-error"){
  retainContextNotice($(target),{lastingOnly:true});
  $(target).hidden=true;
}
// Only active outcomes are retained, in DOM order, for the current authority.
// No event history or message/key deduplication: separate operations may agree.
const essentialNotices=new Set(),noticeContexts=new WeakMap();
let essentialHost=null;
function removeEssentialNotice(notice,restore=false){
  if(!essentialNotices.has(notice))return;
  const focused=notice.node.contains(document.activeElement),context=notice.generation;
  const trigger=notice.trigger;
  essentialNotices.delete(notice);
  notice.close.onclick=null;notice.message.replaceChildren();notice.node.replaceChildren();notice.node.remove();
  notice.trigger=null;
  if(!essentialNotices.size){essentialHost?.remove();essentialHost=null;}
  if(restore&&focused&&context===generation){
    const next=[...essentialNotices].find(n=>n.generation===generation)?.close;
    const dialog=activeToastDialog();
    const previous=trigger?.isConnected&&!trigger.disabled&&trigger.getClientRects().length&&(!dialog||dialog.contains(trigger))?trigger:null;
    const available=[...(dialog||document).querySelectorAll('button:not(:disabled),input:not(:disabled):not([type=hidden]),select:not(:disabled),textarea:not(:disabled),a[href]')].find(e=>e.getClientRects().length);
    (next||previous||available||dialog)?.focus();
  }
}
function clearEssentialNotices(){
  for(const notice of [...essentialNotices])removeEssentialNotice(notice);
}
function syncEssentialHost(){
  for(const notice of [...essentialNotices])if(notice.generation!==generation)removeEssentialNotice(notice);
  if(!essentialHost)return;
  const dialog=activeToastDialog();
  const parent=dialog?.querySelector('.dialog-scroll')||dialog||
    (document.body.classList.contains('definitive-locked')?document.querySelector('.definitive-access'):document.querySelector('main'));
  if(!parent||essentialHost.parentElement===parent)return;
  // Moving a live node between native modal hosts must not announce old content.
  for(const notice of essentialNotices)notice.message.setAttribute('aria-live','off');
  parent.prepend(essentialHost);
  queueMicrotask(()=>{
    for(const notice of essentialNotices)if(notice.generation===generation)notice.message.setAttribute('aria-live',notice.live);
  });
}
function createEssentialNotice(value,type,source=null,announce=true){
  if(!essentialHost){essentialHost=text('div','','essential-notices');}
  const node=text('div','','toast essential-notice');node.dataset.type=type;
  const icon=text('span','','essential-icon');icon.setAttribute('aria-hidden','true');I18n.applyHTML(icon,remixIcon(toastIcons[type]));
  const message=text('div','','essential-message');message.id='notice-'+crypto.randomUUID();
  const live=announce?(type==='error'?'assertive':'polite'):'off';
  message.setAttribute('role',type==='error'?'alert':'status');message.setAttribute('aria-live','off');
  const close=text('button','','toast-close');close.type='button';I18n.applyAttribute(close,'aria-label','common.actions.close');
  close.setAttribute('aria-describedby',message.id);I18n.applyHTML(close,remixIcon('close-line'));
  node.append(icon,message,close);essentialHost.append(node);
  const notice={node,message,close,live,generation,trigger:document.activeElement};essentialNotices.add(notice);
  close.onclick=()=>removeEssentialNotice(notice,true);
  syncEssentialHost();
  if(source){
    // Transfer the resolved DOM, including language spans, rather than translating
    // displayed text back to a catalogue key or keeping a second message copy.
    if(source.hasAttribute('lang'))message.lang=source.lang;
    message.append(...source.childNodes);
  }else{
    message.setAttribute('aria-live',live);I18n.applyResolvedText(message,displayText(value));
  }
  queueMicrotask(()=>{if(essentialNotices.has(notice)&&notice.generation===generation)message.setAttribute('aria-live',live);});
  return true;
}
// Move a shown region message into the active outcomes. With lastingOnly, an ordinary error is dropped instead:
// its region is being cleared or reused by the same context.
function retainContextNotice(status,{lastingOnly=false}={}){
  const context=noticeContexts.get(status);
  noticeContexts.delete(status);
  if(!context||context.generation!==generation||status.hidden||!status.textContent)return;
  if(lastingOnly&&!context.lasting)return;
  createEssentialNotice(null,context.type,status,false);
  status.hidden=true;
}
function essentialNotice(value,type,announce){
  retainContextNotice($('global-error'));
  if(toastNotice&&(toastNotice.type==='error'||toastNotice.persistent)){
    createEssentialNotice(null,toastNotice.type,$('toast-message'),false);clearToast();
  }
  return createEssentialNotice(value,type,null,announce);
}
const toastDurations={success:4000,info:5000,warning:8000,error:0};
const toastIcons={success:'checkbox-circle-line',info:'information-fill',warning:'alert-line',error:'error-warning-line'};
let toastNotice=null,toastDialog=null,toastDialogHeight='',toastHover=false;
const toastDialogs=[];
function activeToastDialog(){
  return document.activeElement?.closest('dialog:modal')||toastDialogs.findLast(dialog=>dialog.matches(':modal'))||[...document.querySelectorAll('dialog:modal')].at(-1)||null;
}
function releaseToastDialog(){
  if(toastDialog)toastDialog.style.height=toastDialogHeight;
  toastDialog=null;toastDialogHeight='';
}
function clearToast({owner=null,key=null,focus=false}={}){
  if(!toastNotice||(owner&&toastNotice.owner!==owner)||(key&&toastNotice.key!==key))return;
  const previous=toastNotice,focused=$('toast').contains(document.activeElement);
  clearTimeout(toastTimer);toastTimer=null;toastNotice=null;toastHover=false;
  const node=$('toast');node.hidden=true;$('toast-message').textContent='';
  releaseToastDialog();document.body.append(node);
  if(focus&&focused){
    const dialog=activeToastDialog(),target=previous.focus;
    if(target?.isConnected&&!target.disabled&&target.getClientRects().length&&(!dialog||dialog.contains(target)))target.focus();
    else (dialog||document).querySelector('button:not(:disabled):not(#toast-close),input:not(:disabled):not([type=hidden]),[href]')?.focus();
  }
}
function syncToastHost(){
  syncEssentialHost();
  if(!toastNotice)return;
  const notice=toastNotice,node=$('toast');
  if(notice.generation!==generation||notice.view!==currentView&&!notice.persistent||notice.owner&&(!notice.owner.isConnected||!notice.owner.open)){
    clearToast();return;
  }
  const dialog=activeToastDialog(),parent=dialog||document.body;
  if(notice.owner&&dialog!==notice.owner){
    node.hidden=true;releaseToastDialog();return;
  }
  if(node.parentElement===parent&&(!dialog||toastDialog===dialog)){node.hidden=false;return;}
  node.hidden=true;
  // Keep the modal's geometry. Its native scroll area yields space below the
  // content, so the toast cannot cover its footer or escape into an inert layer.
  releaseToastDialog();
  if(dialog){toastDialogHeight=dialog.style.height;const height=dialog.getBoundingClientRect().height;toastDialog=dialog;dialog.style.height=height+'px';}
  const live=$('toast-message');live.setAttribute('aria-live','off');parent.append(node);node.hidden=false;
  queueMicrotask(()=>{if(toastNotice===notice)live.setAttribute('aria-live',notice.announce?(notice.type==='error'?'assertive':'polite'):'off');});
}
function pauseToast(){
  if(!toastNotice||!toastTimer)return;
  clearTimeout(toastTimer);toastTimer=null;
  toastNotice.remaining=Math.max(0,toastNotice.remaining-(performance.now()-toastNotice.started));
}
function resumeToast(){
  if(!toastNotice||toastTimer||toastNotice.type==='error'||toastNotice.persistent||toastHover||$('toast').contains(document.activeElement))return;
  const notice=toastNotice;notice.started=performance.now();
  toastTimer=setTimeout(()=>{if(toastNotice===notice)clearToast();},notice.remaining);
}
// The access screen hides <main>, and #global-error with it. An outcome reported
// after the session was lost (profile created but not opened, backup created but
// not delivered) must stay visible there, in the access form's own alert.
function accessAlert(){
  if(!document.body.classList.contains('definitive-locked'))return null;
  return document.getElementById('profile-open-error')||document.querySelector('.definitive-access form .notice.danger[role=alert]');
}
function contextualNotice(value,target,owner){
  const status=target==='global-error'&&((owner||activeToastDialog())?.querySelector('.notice.danger[role=alert]')||accessAlert());
  if(status)showNotice(value,status);else showError(value,target);
}
function toast(value,type='info',{owner=undefined,key=null,announce=true,fallback='global-error',persistent=false}={}){
  if(!value)return false;
  const shown=displayText(value),plain=shown.text;
  if(!Object.hasOwn(toastDurations,type))throw Error('Unknown notification type');
  syncToastHost();
  if(persistent)return essentialNotice(shown,type,announce);
  owner=owner===undefined?(type==='error'?activeToastDialog():null):owner;
  if(owner&&(!owner.isConnected||!owner.open))return false;
  if(toastNotice?.message===plain&&toastNotice.type===type&&toastNotice.owner===owner&&toastNotice.key===key&&toastNotice.persistent===persistent)return true;
  // One notification, no hidden queue. Errors and explicitly persistent outcomes
  // retain their place until dismissal; ordinary notices cannot erase them. Error callers
  // retain a contextual fallback when another problem already owns the toast.
  if((toastNotice?.type==='error'||toastNotice?.persistent)&&!(type==='error'&&key&&toastNotice.key===key&&toastNotice.owner===owner)){
    if(type==='error')contextualNotice(value,fallback,owner);
    return false;
  }
  clearToast();
  const node=$('toast'),live=$('toast-message');
  toastNotice={message:plain,type,owner,key,announce,persistent,generation,view:currentView,remaining:toastDurations[type],focus:document.activeElement};
  node.dataset.type=type;I18n.applyHTML($('toast-icon'),remixIcon(toastIcons[type]));
  live.setAttribute('role',announce?(type==='error'?'alert':'status'):'none');live.setAttribute('aria-live',announce?(type==='error'?'assertive':'polite'):'off');
  I18n.applyAttribute($('toast-close'),'aria-label','common.actions.close');
  syncToastHost();I18n.applyResolvedText(live,shown);resumeToast();return true;
}
function notifyError(error,target='global-error',{owner=null,key=null}={}){
  if(['action.cancelled','view.superseded'].includes(error.code))return;
  // This allowlist is deliberately small. Validation, conflicts, uncertain
  // writes, lifecycle and recovery failures keep their persistent context.
  if(['import.unreadable','import.limits'].includes(error.code)){
    toast(displayText(error),'error',{owner,key:key||error.code,fallback:target});return;
  }
  // API codes use the existing sanitised catalogue. Only a local editor's
  // uncoded validation error retains its already-authored, specific message.
  // A coded error is passed whole: showNotice resolves its text and recognises a lasting outcome by its key.
  const value=error.code||error.messageKey?error:target==='global-error'?{text:errorMessage(error),language:null}:(error.translation||error.message||errorMessage(error));
  contextualNotice(value,target,owner);
}
async function guarded(action,target="global-error"){
  clearError(target);
  try{
    await action();
  }catch(error){
    if(["action.cancelled","view.superseded"].includes(error.code))return;
    const global=/^(auth\.|session\.|instance\.|server\.)/.test(error.code||'');
    showError(error,global?"global-error":target);
  }
}
function restoreConfirmationFocus(){
  if(deletionConfirmation)return;
  if(confirmationFocus?.isConnected&&!confirmationFocus.disabled){
    const trigger=confirmationFocus;
    restoreFocus(()=>trigger);
    confirmationFocus=null;
  }
}
function finishDeletionConfirmation(accepted=false){
  const pending=deletionConfirmation;
  if(!pending)return;
  deletionConfirmation=null;
  $("delete-confirm-dialog").close();
  pending.resolve(Boolean(accepted&&pending.profile===activeProfile&&pending.library===generation));
  confirmationFocus=pending.trigger;
  restoreConfirmationFocus();
}
function confirmDeletion(message,options={
}){
  if(deletionConfirmation)return Promise.resolve(false);
  const result=new Promise(resolve=>{
    deletionConfirmation={
      resolve,profile:activeProfile,library:generation,trigger:confirmationFocus?.isConnected?confirmationFocus:document.activeElement
    };
  });
  I18n.applyResolvedText($("delete-confirm-title"),displayText(options.title||I18n.present("common.confirm_deletion")));
  I18n.applyHTML($("accept-delete-confirm"),actionMarkup((options.danger??!options.label)?"delete-bin-line":"checkbox-circle-line",options.label||I18n.present("common.actions.delete")));
  $("accept-delete-confirm").classList.toggle("danger-action",options.danger??!options.label);
  I18n.applyResolvedText($("delete-confirm-message"),displayText(message));
  $("delete-confirm-dialog").showModal();
  if(!$("delete-confirm-dialog").open){finishDeletionConfirmation(false);return result;}
  $("cancel-delete-confirm").focus();
  return result;
}
// A date field that is incomplete, impossible (badInput) or outside its min/max states its own range, so the
// reason is the same in every date field while each keeps its bounds (the plan confirmation ends today).
function fieldValidationMessage(field){
  const validity=field.validity;
  if(field.type==="date"&&(validity.badInput||validity.rangeUnderflow||validity.rangeOverflow)){
    return I18n.present("validation.date_invalid",{first:fmtDate(field.min),last:fmtDate(field.max)});
  }
  return I18n.present(validity.valueMissing?"validation.field_required":"validation.field_invalid");
}
// Shows the localised reason beside a field that failed native validation, without moving focus: the invalid
// event handler adds focus for a refused submission; a filter calls this when focus leaves it.
function showFieldValidation(field){
  let error=fieldValidation.get(field);
  if(!error){
    const message=document.createElement("span");message.className="field-validation";message.id="field-validation-"+(++fieldValidationSequence);message.setAttribute("role","alert");
    error={
      message,description:field.getAttribute("aria-describedby"),invalid:field.getAttribute("aria-invalid")
    };fieldValidation.set(field,error);
    (field.closest("label,.date-field")||field.parentElement).append(message);
    field.setAttribute("aria-describedby",[error.description,message.id].filter(Boolean).join(" "));field.setAttribute("aria-invalid","true");
  }
  I18n.applyResolvedText(error.message,fieldValidationMessage(field));
}
function clearFieldValidation(field){
  const error=fieldValidation.get(field);
  if(!error)return;
  error.message.remove();
  for(const [name,value] of [["aria-describedby",error.description],["aria-invalid",error.invalid]]){
    if(value===null)field.removeAttribute(name);
    else field.setAttribute(name,value);
  }
  fieldValidation.delete(field);
}
function options(values,empty="",current=""){
  const all=[...values];
  if(current&&!all.includes(current))all.push(current);
  const placeholder=empty&&typeof empty==='object'?empty:{text:empty,language:null};
  return (empty!==null?`<option value=""${placeholder.language?' lang="'+placeholder.language+'"':''}>${esc(placeholder.text)}</option>`:"")+all.map(v=>`<option value="${esc(v)}"${v===current?" selected":""}>${esc(v)}</option>`).join("");
}
function fillSelect(id,values,empty=null){
  const old=$(id).value;
  I18n.applyHTML($(id),options(values,empty));
  if([...$(id).options].some(o=>o.value===old))$(id).value=old;
}
function productTypes(){
  return state.product_types||fallbackProductTypes;
}
function typeDefinition(type){
  return productTypes()[type]||{
  };
}
// Keep product cards and effect summaries on the same approved icon mapping.
function productIcon(type){
  return type==='checking'?'bank-line':type==='cash'?'cash-line':type==='prepaid_card'?'bank-card-line':'wallet-3-line';
}
function productTypeLabel(type,withLanguage=false){
  if(withLanguage&&I18n.has('products.types.'+type))return I18n.present('products.types.'+type);
  return typeDefinition(type).label||type;
}
function productTone(type){
  return typeDefinition(type).tone||fallbackProductTypes[type]?.tone||"green";
}
function productTypeBadge(type){
  return `<span class="product-type-badge" data-product-tone="${esc(productTone(type))}">${I18n.markup(productTypeLabel(type,true))}</span>`;
}
function productSupports(account,capability){
  return Boolean(typeDefinition(productType(account))[capability]);
}
function fillProductSelect(id){
  const old=$(id).value,products=productsForConfig();
  $(id).replaceChildren(...products.map(p=>{const option=new Option("",p.id);I18n.applyResolvedText(option,I18n.join([p.name,productTypeLabel(p.type,true)]," · "));return option;}));
  const selected=products.find(p=>p.id===old||p.name===old);
  if(selected)$(id).value=selected.id;
}
function productsForConfig(){
  return state.config.products;
}
function groupOptions(selected){
  return I18n.optionHTML("products.groups.ungrouped","")+(state.config.product_groups||[]).map(g=>`<option value="${esc(g.id)}" ${g.id===selected?"selected":""}>${esc(g.name)}</option>`).join("");
}
function productGroupLabel(product,withLanguage=false){
  const group=(state.config.product_groups||[]).find(g=>g.id===product.group_id);
  const label=I18n.join([product.name,productTypeLabel(product.type,true),group?.name||I18n.present("products.groups.ungrouped")]," - ");
  return withLanguage?label:label.text;
}
function productFor(account){
  const products=productsForConfig();
  if(productIndex.products!==products){
    const map=new Map();
    for(const p of products){
      if(!map.has(p.name))map.set(p.name,p);
      if(!map.has(p.id))map.set(p.id,p);
    }
    productIndex={
      products,map
    };
  }
  const hit=productIndex.map.get(account);
  return hit&&(hit.name===account||hit.id===account)?hit:products.find(p=>p.name===account||p.id===account);
}
function productType(account){
  return productFor(account)?.type;
}
function movementLabel(row,withLanguage=false){
  if(withLanguage)return I18n.present(row.kind==='expense'&&row.amount_minor>0?'transactions.editor.refund':'transactions.kinds.'+row.kind);
  return row.kind==="expense"&&row.amount_minor>0?t("transactions.editor.refund"):kindNames[row.kind];
}

function hasFiscalDeduction(r){
  return productSupports(r.account,"supports_deductions")&&r.kind==="expense"&&r.amount_minor<0&&Boolean(r.fiscal_deduction_enabled);
}
const SPACE_SEPARATORS=" \u00a0\u202f"; // space, no-break space, narrow no-break space
const escapeRegExp=value=>value.replace(/[.*+?^${}()|[\]\\]/g,"\\$&");
// Exact amount input in the UI locale, with the separators of the profile currency's
// format in that locale (moneySymbols: fr-CH writes 12.34 CHF, not 12,34). Grammar, checked BEFORE any conversion:
//   [sign] [currency [space]] [sign] digits [decimal 1..minor_digits digits] [[space] currency]
// - at most one sign (+, - or the locale minus) and at most one currency writing, of the profile currency only;
// - digits are either ungrouped (1234) or grouped by three with the locale group separator (1.234 / 1,234); a
//   space-like group separator (fr) also accepts the other two space characters, as pasted text often has them;
// - only the locale decimal separator, never the convention of another language: "12.34" in Italian and "12,34"
//   in English are refused, not guessed. No float: BigInt from the digits, range checked before Number().
function parseAmount(value){
  const {decimal,group,minus}=moneySymbols;
  const spaces="[\\u0020\\u00a0\\u202f]";
  const sign="([+\\-"+(minus==="-"?"":escapeRegExp(minus))+"]?)";
  const currency="("+currencyTokens.map(escapeRegExp).join("|")+")";
  const separator=SPACE_SEPARATORS.includes(group)?spaces:escapeRegExp(group);
  const digits="([1-9]\\d{0,2}(?:"+separator+"\\d{3})+|\\d+)"; // a grouped number never starts with 0 (0.001)
  const fraction="(?:"+escapeRegExp(decimal)+"(\\d{1,"+monetary.minor_digits+"}))?";
  // Groups: 1 sign, 2 currency before, 3 sign, 4 digits, 5 decimals, 6 currency after. A space is allowed only
  // next to a currency writing (or as the group separator of a space-grouping locale).
  const pattern="^"+sign+"(?:"+currency+spaces+"?)?"+sign+digits+fraction+"(?:"+spaces+"?"+currency+")?$";
  const [match,firstSign,before,secondSign,whole,decimals,after]=new RegExp(pattern).exec(String(value).trim())||[];
  if(!match||(firstSign&&secondSign)||(before&&after))throw amountFormatError();
  const amount=BigInt(whole.replace(/\D/g,""))*BigInt(monetary.scale)+BigInt((decimals||"").padEnd(monetary.minor_digits,"0"));
  if(amount>BigInt(monetary.max_amount_minor))throw localError(undefined,"validation.amount_too_large");
  const negative=[firstSign,secondSign].some(found=>found&&found!=="+");
  return Number(negative?-amount:amount);
}
// The format message shows the money decimal separator and an example written by formatAmountInput, so
// it explains "12,34" or "12.34" in every registered language without a text per language.
function amountFormatError(){
  return localError(undefined,"validation.amount_format",{
    decimal:moneySymbols.decimal,example:formatAmountInput(1234)
  });
}
function positiveAmount(value){
  if(String(value).includes("-")||String(value).includes(moneySymbols.minus))throw localError(undefined,"validation.amount_positive");
  const minor_units=parseAmount(value);
  if(minor_units<=0)throw localError(undefined,"validation.amount_positive");
  return minor_units;
}
function badgeSortKey(name){
  return String(name).normalize("NFKD").replace(/[^\x00-\x7F]/g,"").toLowerCase().trim().replace(/\s+/g," ");
}
function formatAmountInput(minor_units){
  safeMinor(minor_units);
  const n=BigInt(minor_units),absolute=n<0n?-n:n;
  // Ungrouped digits, the money decimal separator and an ASCII minus: parseAmount reads it back exactly.
  return `${n<0n?"-":""}${absolute/BigInt(monetary.scale)}${moneySymbols.decimal}${String(absolute%BigInt(monetary.scale)).padStart(monetary.minor_digits,"0")}`;
}
function openNativeDate(field){
  if(typeof field.showPicker==="function"){
    try{
      field.showPicker();
      return;
    }catch{
    }
  }
  field.focus();
}
// A civil ISO date (YYYY-MM-DD) as numeric day, month and year in the order and with the separator of the UI
// locale (it-IT and en-GB: 26/11/2026). Built and formatted in UTC, so the day never moves with the time zone.
function fmtDate(value){
  const match=/^(\d{4})-(\d{2})-(\d{2})$/.exec(value??"");
  if(!match)return value?String(value):"";
  const [year,month,date]=match.slice(1).map(Number),day=new Date(0);
  day.setUTCFullYear(year,month-1,date);
  // Date rolls an impossible day over (2026-13-01 becomes January 2027, 2026-02-30 becomes March): only a date
  // that reads back as the same year, month and day is a real one. Anything else is shown as received.
  if(day.getUTCFullYear()!==year||day.getUTCMonth()!==month-1||day.getUTCDate()!==date)return String(value);
  if(dateFormatter?.locale!==I18n.locale)dateFormatter={
    locale:I18n.locale,format:new Intl.DateTimeFormat(I18n.locale,{day:"2-digit",month:"2-digit",year:"numeric",timeZone:"UTC"})
  };
  return dateFormatter.format.format(day);
}
const esc = value => String(value??"").replace(/[&<>"']/g,c=>({
  "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
}
[c]));
// Numeric keypad: its decimal key types "." or "," depending on the OS layout, whatever the UI language. In an
// amount field (every one has inputmode="decimal") it types the money decimal separator instead, through the
// browser's own text insertion, so caret, selection, undo and the input event stay native. Only this key with
// NumLock on: a "." of the main keyboard, a paste, a shortcut or an IME composition are left alone, and
// parseAmount stays strict ("12.34" pasted in Italian is still refused).
function numpadDecimal(event){
  const field=event.target,decimal=moneySymbols?.decimal;
  if(!decimal||event.code!=="NumpadDecimal"||event.ctrlKey||event.altKey||event.metaKey||event.isComposing)return;
  if(!(field instanceof HTMLInputElement)||field.inputMode!=="decimal"||field.readOnly||field.disabled)return;
  if(event.key===decimal||(event.key!=="."&&event.key!==","))return; // already right, or NumLock off (Delete)
  event.preventDefault();
  // execCommand("insertText") is the native insertion that keeps the undo history; if a browser stops offering
  // it, setRangeText and a native input event give the same text (without undo).
  if(!document.execCommand("insertText",false,decimal)){
    field.setRangeText(decimal,field.selectionStart,field.selectionEnd,"end");
    field.dispatchEvent(new InputEvent("input",{bubbles:true,inputType:"insertText",data:decimal}));
  }
}
function updateStickyFooter(scroller){
  if(!scroller.clientHeight)return; // Hidden dialogs have no usable measurements.
  const footer=scroller.querySelector(':scope>.dialog-footer'),height=footer.offsetHeight;
  // A wrapped footer can fill the whole viewport at high zoom. Let it scroll
  // with the form there; sticky positioning would hide every editable field.
  const fits=height<scroller.clientHeight;
  footer.style.position=fits?'':'static';
  scroller.style.scrollPaddingBlockEnd=(fits?height:0)+'px';
}
function bindViewportLayout(){
  const main=document.querySelector('main'),controls=document.querySelector('.dashboard-sticky-controls');
  const view=$('view-transactions'),actions=view.querySelector('.transaction-sticky-actions');
  const panel=view.querySelector('.table-panel'),region=panel.querySelector('.table-scroll'),table=region.querySelector('table');
  const reserve=document.querySelector('.dashboard-sticky-reserve');
  const actionReference=view.querySelector('.page-header > div');
  // The flow reference does not compact or stick. A frozen natural action height keeps the threshold stable
  // while CSS compacts the pinned controls. IntersectionObserver reports pinning; it never drives scrolling.
  function stickyState(container,reference,buttons,inset=()=>0){
    let observer=null,margin=null,naturalHeight=0;
    const enabled=()=>container.getClientRects().length&&getComputedStyle(container).position==='sticky';
    return ()=>{
      if(!enabled()){
        observer?.disconnect();observer=null;margin=null;
        container.removeAttribute('data-stuck');return;
      }
      if(buttons&&!container.hasAttribute('data-stuck'))naturalHeight=buttons.getBoundingClientRect().height;
      const next=Math.round((naturalHeight+inset())*100)/100;
      if(margin===next)return;
      margin=next;observer?.disconnect();
      observer=new IntersectionObserver(([entry])=>{
        const stuck=enabled()&&entry.boundingClientRect.bottom<=entry.rootBounds.top;
        if(stuck!==container.hasAttribute('data-stuck')){
          container.toggleAttribute('data-stuck',stuck);update();
        }
      },{rootMargin:`${-margin}px 0px 0px 0px`,threshold:0});
      observer.observe(reference);
    };
  }
  const dashboardState=stickyState(controls,$('dashboard-greeting').parentElement,controls.querySelector('.header-actions'));
  const transactionState=stickyState(actions,view.querySelector('.transaction-sticky-anchor'),null);
  // The header reaches its inset after the actions pin. Reuse their stable flow anchor with that extra distance.
  const headerState=stickyState(table.tHead,view.querySelector('.transaction-sticky-anchor'),null,()=>{
    const scale=main.getBoundingClientRect().width/main.offsetWidth;
    const anchor=view.querySelector('.transaction-sticky-anchor').getBoundingClientRect();
    return parseFloat(getComputedStyle(table.tHead).top)*scale-(table.getBoundingClientRect().top-anchor.bottom);
  });
  // Observe dimensions, not scroll position. CSS zoom can reduce usable space without changing media queries.
  const update=()=>{
    if(!main.offsetWidth){main.removeAttribute('data-roomy-viewport');return;}
    const scale=main.getBoundingClientRect().width/main.offsetWidth;
    const visibleControls=view.hidden?controls:actions;
    main.toggleAttribute('data-roomy-viewport',main.clientWidth>=650&&innerWidth/scale>=1000&&innerHeight/scale>=800
      &&visibleControls.getBoundingClientRect().height/scale<innerHeight/scale*.4);
    if(!view.hidden){
      view.style.setProperty('--transaction-sticky-width',view.clientWidth+'px');
      if(!actions.hasAttribute('data-stuck')){
        const height=actions.getBoundingClientRect().height/scale;
        view.style.setProperty('--transaction-actions-natural-height',height+'px');
        view.style.setProperty('--transaction-actions-leading',Math.max(0,actionReference.getBoundingClientRect().height/scale-height)+'px');
      }
      // Measure the actual table, also when overflow is visible. The same test releases BOTH overflow ancestors
      // on fit and restores the original local horizontal scrollport as soon as the table no longer fits.
      const fits=Math.ceil(table.getBoundingClientRect().width/scale)<=region.clientWidth;
      panel.toggleAttribute('data-table-fits',fits);
      const height=actions.getBoundingClientRect().height/scale;
      document.documentElement.style.setProperty('--transaction-sticky-clearance',height+'px');
      document.documentElement.style.setProperty('--transaction-focus-clearance',(height+(fits?table.tHead.getBoundingClientRect().height/scale:0)+18)+'px');
    }
    if(controls.getClientRects().length&&!controls.hasAttribute('data-stuck')){
      // Preserve the original flow height. Compaction must not move cards or change the scroll threshold.
      reserve.style.height='0px';
      reserve.style.height=controls.getBoundingClientRect().height/scale+'px';
    }
    const leading=getComputedStyle(controls).position==='sticky'?controls.querySelector('.header-actions').offsetTop:0;
    document.documentElement.style.setProperty('--dashboard-sticky-inset',-leading+'px');
    document.documentElement.style.setProperty('--dashboard-sticky-clearance',controls.getBoundingClientRect().height/scale-leading+18+'px');
    dashboardState();transactionState();headerState();
  };
  const observer=new ResizeObserver(update);
  for(const element of [main,controls,controls.querySelector('.header-actions'),actions,region,table,table.tHead])observer.observe(element);
  window.addEventListener('resize',update);
  update();
}
function bindUiEvents(){
  bindViewportLayout();
  bindModalPresentation();
  // CSS cannot derive a sticky sibling's wrapped height. Reserve its measured
  // space in the native scroll viewport, without intercepting Tab or scrolling.
  const footerObserver=new ResizeObserver(entries=>{
    const scrollers=new Set(entries.map(({target})=>target.matches('.dialog-scroll')?target:target.closest('.dialog-scroll')));
    for(const scroller of scrollers){
      updateStickyFooter(scroller);
    }
  });
  document.querySelectorAll('#edit-form>.dialog-footer,#planned-match-form>.dialog-footer').forEach(footer=>{
    footerObserver.observe(footer);footerObserver.observe(footer.closest('.dialog-scroll'));
  });
  document.addEventListener("keydown",numpadDecimal); // acts on amount fields only, see numpadDecimal
  $('toast-close').addEventListener('click',()=>clearToast({focus:true}));
  $('toast').addEventListener('pointerenter',()=>{toastHover=true;pauseToast();});
  $('toast').addEventListener('pointerleave',()=>{toastHover=false;resumeToast();});
  $('toast').addEventListener('focusin',pauseToast);
  $('toast').addEventListener('focusout',()=>queueMicrotask(resumeToast));
  new MutationObserver(records=>{
    let changed=false;
    for(const record of records){
      if(record.type==='attributes'&&record.target.tagName==='DIALOG'){
        const dialog=record.target,index=toastDialogs.indexOf(dialog);
        if(index!==-1)toastDialogs.splice(index,1);
        if(dialog.open)toastDialogs.push(dialog);changed=true;
      }
      if(record.type==='childList'&&[...record.removedNodes].some(node=>node.nodeName==='DIALOG'))changed=true;
    }
    for(let i=toastDialogs.length-1;i>=0;i--)if(!toastDialogs[i].isConnected||!toastDialogs[i].open)toastDialogs.splice(i,1);
    if(changed)syncToastHost();
  }).observe(document.body,{subtree:true,attributes:true,attributeFilter:['open'],childList:true});
  for(const input of document.querySelectorAll("#model-editor-dialog input[type='file']")){
    input.addEventListener("cancel",()=>{
      if(input.closest("dialog")?.open&&!input.disabled&&!input.hidden)input.focus({
        preventScroll:true
      });
    });
  }
  for(const button of document.querySelectorAll("[data-cancel-via]"))button.addEventListener("click",()=>$(button.dataset.cancelVia).click());
  document.addEventListener("pointerover",actionTooltip);
  document.addEventListener("focusin",actionTooltip);
  $("accept-delete-confirm").addEventListener("click",event=>{
    if(!(event?.detail>1))finishDeletionConfirmation(true);
  });
  for(const id of ["close-delete-confirm","cancel-delete-confirm"])$(id).addEventListener("click",()=>finishDeletionConfirmation());
  $("delete-confirm-dialog").addEventListener("cancel",event=>{
    event.preventDefault();finishDeletionConfirmation();
  });
  $("delete-confirm-dialog").addEventListener("close",()=>{
    if(!$("delete-confirm-dialog").open)finishDeletionConfirmation();
  });
  $("delete-confirm-dialog").addEventListener("keydown",event=>{
    if(event.key==="Tab"){
      const controls=[...$("delete-confirm-dialog").querySelectorAll("button")].filter(button=>!button.disabled&&!button.hidden);
    const first=controls[0],last=controls[controls.length-1];
    if(first&&event.shiftKey&&(document.activeElement===first||!controls.includes(document.activeElement))){
        event.preventDefault();last.focus();
      }
    else if(first&&!event.shiftKey&&(document.activeElement===last||!controls.includes(document.activeElement))){
        event.preventDefault();first.focus();
      }
    }
    const nativeImportDisclosure=event.target.matches('#import-category-confirmation > summary')&&!$("accept-delete-confirm").classList.contains('danger-action');
    if(event.key==="Enter"&&(event.repeat||!nativeImportDisclosure&&!["accept-delete-confirm","cancel-delete-confirm","close-delete-confirm"].includes(event.target.id)))event.preventDefault();
  });
  document.addEventListener("invalid",event=>{
    const field=event.target;if(!field?.validity)return;event.preventDefault();
  const first=field.form?.querySelector(":invalid");if(first&&field!==first)return;
  showFieldValidation(field);
  field.focus();field.scrollIntoView({
      block:"nearest",inline:"nearest"
    });
  },true);
  for(const type of ["input","change"])document.addEventListener(type,event=>{
    const field=event.target,error=fieldValidation.get(field);if(!error)return;
  if(field.validity.valid)clearFieldValidation(field);else I18n.applyResolvedText(error.message,fieldValidationMessage(field));
  });
  for(const type of ["close","submit"])document.addEventListener(type,event=>{
    for(const field of fieldValidation.keys())if(event.target.contains(field))clearFieldValidation(field);
  },true);
  for(const id of ["filter-from","filter-to","planned-date","edit-date"])$("open-"+id).addEventListener("click",()=>openNativeDate($(id)));
}
let onSessionUnavailable = async () => {
};
let fallbackProductTypes = {
};
function initializeUI({
  navigate, uncertain, sessionUnavailable
}) {
  onNavigate = navigate;
  onUncertain = uncertain;
  onSessionUnavailable = sessionUnavailable;
  monthNames = ['common.months.january','common.months.february','common.months.march','common.months.april','common.months.may','common.months.june','common.months.july','common.months.august','common.months.september','common.months.october','common.months.november','common.months.december'].map(key => I18n.present(key));
  kindNames = {
    expense: t('transactions.kinds.expense'), income: t('transactions.kinds.income'), transfer: t('transactions.kinds.transfer')
  };
  fallbackProductTypes = {
    checking: {
      label: t('products.types.checking'), tone: 'green', supports_deductions: true, tracks_recharges: false
    },
    prepaid_card: {
      label: t('products.types.prepaid_card'), tone: 'clay', supports_deductions: true, tracks_recharges: true
    },
    cash: {
      label: t('products.types.cash'), tone: 'blue', supports_deductions: true, tracks_recharges: false
    }
  };
}
// The existing route to create a product: Settings, with focus on the first available product action.
// Shared by the Dashboard introduction and the Import view when the profile has no products.
function showProductSettings() {
  setView('settings');
  const products = $('settings-products-panel');
  products.scrollIntoView({block: 'start', behavior: 'instant'});
  products.querySelector('button:not(:disabled)')?.focus({preventScroll: true});
}
function setView(name) {
  if (!views.includes(name)) name = 'dashboard';
  if (!state.report) {
    updatePageTitle();
    history.replaceState(null, '', '#' + name);
    return;
  }
  if (name !== currentView) {finishDeletionConfirmation();if(!toastNotice?.persistent)clearToast();}
  const previous = currentView;
  document.querySelectorAll('.view').forEach(view => view.hidden = view.id !== 'view-' + name);
  document.querySelectorAll('[data-view]').forEach(button => button.classList.toggle('active', button.dataset.view === name));
  currentView = name;
  rememberRoute(name);
  updatePageTitle();
  onNavigate(name, previous);
  history.replaceState(null, '', '#' + name);
  // Changing view neither resolves nor retries the problem shown in the shared region: keep it as an active outcome.
  retainContextNotice($('global-error'));
  $('global-error').hidden=true;
  window.scrollTo({
    top: 0, behavior: 'instant'
  });
}
function updatePageTitle() {
  // Only an authenticated, rendered report supplies the displayed balance year.
  if (!sessionId || document.body.classList.contains('definitive-locked')) {
    document.title = 'Pecunia';
    return;
  }
  const heading = document.querySelector('#view-' + currentView + ' h1');
  const label = currentView === 'dashboard'
    ? (state.report?.year ? I18n.present('app.titles.balance', {year:state.report.year}) : null)
    : heading?{text:heading.textContent.trim(),language:heading.closest('[lang]')?.lang||I18n.language}:null;
  document.title = label?.text ? 'Pecunia - ' + label.text : 'Pecunia';
  document.querySelector('title').lang=label?.language||I18n.language;
}
function confirmContextLoss() {
  return confirmDeletion(I18n.present('common.discard_unsaved_question'), {
    title: I18n.present('common.confirm_title'), label: I18n.present('rules.draft.discard_and_continue'), danger: true
  });
}
function clearSharedView() {
  clearEssentialNotices();
  closeDialogsImmediately();
  clearToast();
  toastDialogs.length=0;
  monetary = null;
  moneySymbols = null;
  productIndex = {
    products: null, map: null
  };
  fieldValidation.clear();
  finishDeletionConfirmation();
  for (const animation of document.getAnimations()) animation.cancel();
  for (const url of downloadURLs) URL.revokeObjectURL(url);
  downloadURLs.clear();
  for (const dialog of [...dialogs]) {
    dialog._pending = false;
    dialog._filePending = false;
    dialog.close();
  }
  for (const id of ['import-product-trigger','import-product-options','import-product-note','import-model-trigger','import-model-options','metrics','global-error','annual-description','annual-title','account-balances','deduction-summary','review-notice','planned-summary','filtered-summary','nav-count','transaction-count','category-chart','month-chart','recent-list','savings-panels','transactions-body','planned-body','annual-table','settings-categories','settings-models','rules-list','opening-balances-list','opening-dialog-fields','planned-match-description','planned-match-results','planned-match-results-status','planned-match-selected','planned-match-note','planned-match-error','edit-source-details','edit-error','planned-error','settings-save-error']) $(id)?.replaceChildren();
  for (const id of ['import-account','planned-product','planned-destination','edit-destination','filter-account','filter-category','edit-account','edit-category','annual-account','dashboard-group','product-group','planned-category']) $(id)?.replaceChildren();
  document.querySelectorAll('.annual-width-reference').forEach(element => element.remove());
  $('profile-heading').textContent = '';
  $('dashboard-year').replaceChildren();
  $('dashboard-month').replaceChildren();
  $('include-planned').checked=false;
  $('dashboard-greeting').textContent = '';
}
const fileError = code => Object.assign(new Error(['view.superseded','action.cancelled'].includes(code) ? '' : errorText(code)), {
  code
});
// A local validation outcome: `code` classifies it, `messageKey` names its specific text.
const localError = (code, messageKey, messageParams) => {
  const translation=I18n.present(messageKey,messageParams);
  return Object.assign(new Error(translation.text),{code,messageKey,messageParams,translation});
};

// Python str.strip includes these characters, but excludes JavaScript's BOM.
function nativeTrim(value){
  return String(value).replace(/^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/gu,'');
}
function nativeLength(value,strip=false){
  const normalized=String(value).normalize('NFC');
  return Array.from(strip?nativeTrim(normalized):normalized).length;
}
function validateEditorText(description,note=null){
  for(const [control,max,required]of [[description,500,true],...(note?[[note,2000,false]]:[])]){
    control.removeAttribute('aria-invalid');
    const size=nativeLength(control.value,required);
    if((required&&size===0)||size>max||/[\uD800-\uDFFF]/u.test(control.value)){
      control.setAttribute('aria-invalid','true');control.setAttribute('aria-describedby',description.id.startsWith('planned-')?'planned-error':'edit-error');control.focus();
      throw localError(undefined,'validation.text_length',{max});
    }
  }
}
export {
  restoreFocus,
  saveDownload,
  setDialogFocusReturn,
  closeDialogsImmediately,
  clearFieldValidation,
  showFieldValidation,
  summaryTable, passwordControl, concealPassword, updateStickyFooter, clearToast, displayText, notifyError, nativeTrim, nativeLength, validateEditorText, $, accountingModal, action, actionMarkup, alertAt, ask, badgeSortKey, bindUiEvents, check, clearError, clearSharedView, confirmContextLoss, confirmDeletion, consentForm, currencyLabel, currentView, download, effectRows, errorMessage, esc, field, fileDialog, fileError, localError, fillProductSelect, fillSelect, fmtDate, footer, form, formatAmountInput, formatMinor, groupOptions, guarded, handleDialogCancel, hasFiscalDeduction, heading, initializeUI, input, list, modal, monetary, money, monthNames, movementLabel, openNativeDate, operation, options, parseAmount, pending, positiveAmount, productFor, productGroupLabel, productIcon, productSupports, productTone, productTypeBadge, productTypeLabel, productTypes, productsForConfig, remixIcon, rowLine, safeMinor, setMonetaryContext, setView, showProductSettings, updatePageTitle, showNotice, showError, showProblem, text, toast, typeDefinition
};
