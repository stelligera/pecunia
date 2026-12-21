import {displayText,localError,restoreFocus,
  summaryTable, accountingModal, consentForm, errorMessage, nativeLength, nativeTrim, $, actionMarkup, ask, badgeSortKey, clearError, confirmDeletion, currencyLabel, esc, fmtDate, formatAmountInput, groupOptions, guarded as guardAction, heading, list, money, moneyMarkup, clearFieldValidation, showFieldValidation, openNativeDate, options, parseAmount, productFor, productIcon, productTypeBadge, productTypeLabel, productTypes, productsForConfig, remixIcon, setView, showError, text, toast, typeDefinition
}
from './ui.js';
import {
  I18n, t
}
from './i18n.js';
import {
  Theme
}
from './theme.js';
import {message} from './api.js';
import {
  activeProfile, assertCurrent, capture, category, compareNames, failure, native, product, products, read, refresh, revision, state, write
}
from './state.js';
import {
  activeSettingsModels, hasPendingImport, nativeModel, pendingModelDeletes, resetModelDrafts, settingsModels, settingsModelsBaseline, settingsModelsPayload
}
from './imports.js';
import {
  openDeletion, openEdit, showDeductionMovements
}
from './transactions.js';
// Local settings drafts. settingsBaseline is the snapshot of the last native read for settingsOwner;
// a different current snapshot means unsaved changes.
let settingsBadges={
  categories:[],accounts:[]
};
let settingsProducts=[];
let categoryOrigins=[];
let pendingBadgeDeletes={
  categories:new Set(),accounts:new Set()
};
let openingDraft=new Map();
let settingsRevision=null;
let settingsOwner=null;
let settingsBaseline=null;
let settingsRefreshRequired=false;
let settingsSaving=false;
let settingsRendering=false;
// Open editors and the profile/revision context they were opened for.
let badgeEdit=null;
let editingGroupId=null;
let groupEditorOwner=null;
let openingOwner=null;
const productExpansion=new Map();
// Rule row keys, and drag-and-drop of rules and products.
let ruleSequence=0;
let ruleDrag=null;
let ruleTouchDrag=null;
let ruleDragClick=false;
let productDrag=null;
let touchProductDrag=null;
let productDragBlocked=false;
// Keep failures next to their owning settings section or open editor.
function settingsErrorTarget(operation){
  const dialog=[...document.querySelectorAll('dialog[open]')].at(-1);
  // The editor's own alert, never an active outcome that only follows the open dialog.
  const local=dialog?.querySelector('[role="alert"][id]:not(.essential-message)');
  if(local)return local.id;
  const section=operation==='accounts'||operation==='groups'||operation==='openings'?'products':operation;
  if(section&&$('settings-'+section+'-error'))return 'settings-'+section+'-error';
  return document.activeElement?.closest('.settings-panel')?.querySelector('[data-settings-error]')?.id||'settings-save-error';
}
// A refused settings write leaves this window stale: it must be reloaded before another save. mutate() names the
// refusal of a write that was really sent, whose outcome stays uncertain (the change may already be saved); any
// other conflict was refused before writing.
function settingsConflictKey(error){
  const sent=['errors.data.conflict_write','errors.data.conflict_write_unread','settings.reload.concurrent_write'].includes(error.messageKey);
  return sent?'settings.reload.concurrent_write':'settings.reload.concurrent';
}
function guarded(action,operation){
  return guardAction(async()=>{
    try{
      await action();
    }catch(error){
      // guardAction() shows the error again where persistSettings() has already shown the settings message: the
      // error carries that message, so the reload instruction is not replaced.
      if(error.code==='data.conflict'&&settingsRefreshRequired)error.messageKey=settingsConflictKey(error);
      throw error;
    }
  },settingsErrorTarget(operation));
}
function productInput(p){
  const mode=p.savings_enabled===false?'none':p.savings_enabled===true?p.savings_target_mode:p.savings_mode||'none';
  return {
    id:p.id||null,name:p.name,type:p.type,opening_date:p.opening_date??null,opening_balance_minor:p.opening_balance_minor??null,
        savings_mode:mode,savings_bps:mode==='percentage'?(p.savings_target_bps??p.savings_bps):0,savings_fixed_minor:mode==='fixed'?(p.savings_target_minor??p.savings_fixed_minor):0
  };
}
function settingsPayload(body){
  const expected_revision=revision(body),snapshot=native,operation=body._operation;
  const payload={
    expected_revision
  };
  if(operation==='categories'){
    const renames=body.category_renames||{
    };
    payload.categories=body.categories.map(name=>({
      id:snapshot.settings.categories.find(c=>(renames[c.name]||c.name)===name)?.id||null,name
    }));
  }else if(operation==='models'){
    payload.import_models=body.import_templates.map(model=>nativeModel(model));
  }else if(operation==='rules'){
    payload.rules=body.rules.map(rule=>({
      id:rule.id||snapshot.settings.rules.find(r=>r.pattern===rule.contains&&r.category_id===category(rule.category,snapshot))?.id||null,
      pattern:rule.contains,category_id:category(rule.category,snapshot)
    }));
  }else if(['accounts','groups','openings'].includes(operation)){
    const layout=snapshot.settings.product_layout;
    const groupRows=operation==='groups'?body.product_groups:layout.groups;
    const source=operation==='accounts'?body.products:products(snapshot).map(p=>({
      ...p,group_id:layout.groups.find(g=>g.products.some(v=>v.id===p.id))?.id||null
    }));
    const groupIds=new Set(groupRows.map(g=>g.id));
    const mapped=source.map(p=>({
      group:groupIds.has(p.group_id)?p.group_id:null,value:productInput(p)
    }));
    if(operation==='openings'){
      for(const entry of body.openings||[]){
        const p=mapped.find(item=>item.value.id===entry.account)?.value;
        if(!p)throw failure('data.invalid');
        if(!Number.isSafeInteger(entry.amount_minor))throw failure('data.invalid');
        p.opening_date=entry.start_date;
        p.opening_balance_minor=entry.amount_minor;
      }
      for(const id of body.removed_openings||[]){
        const p=mapped.find(item=>item.value.id===id)?.value;
        if(!p)throw failure('data.invalid');
        p.opening_date=null;
        p.opening_balance_minor=null;
      }
    }
    payload.product_layout={
      groups:groupRows.map(g=>({
        id:g.id||null,name:g.name,products:g.id?mapped.filter(p=>p.group===g.id).map(p=>p.value):[]
      })),
          ungrouped_products:mapped.filter(p=>p.group===null).map(p=>p.value),ungrouped_position:Math.min(operation==='groups'?(body.product_ungrouped_position??layout.ungrouped_position):layout.ungrouped_position,groupRows.length)
    };
  }else throw failure('engine.pending');
      // Omission is the native contract for preserving unrelated sections, especially import models.

  return payload;
}
function styleOpeningSummary(table){
  table.classList.add('exchange-config-table');
  table.parentElement.classList.add('opening-summary');
}
function openingEffectsTable(parent,change){
  const table=summaryTable(parent,I18n.present('products.opening.effects'),['common.fields.information','common.fields.value'],[
    [I18n.present('products.opening.balance_delta'),money(change.balance_delta_minor)],
    [I18n.present('products.opening.included'),String(change.included_transaction_ids.length)],
    [I18n.present('products.opening.excluded'),String(change.excluded_transaction_ids.length)]
  ],[1]);
  styleOpeningSummary(table);
}
async function saveSettings(body,openingConfirmation=null){
  const payload=settingsPayload(body),owner=capture(payload.expected_revision);
  const section=body._deleteAllSection;
  const view=section?$('view-settings'):null;
  let contextValid=!section||!view.hidden,consentDialog=null;
  // Leaving settings permanently invalidates this consent, even if the user
  // returns before a delayed preview arrives. Profile/session guards remain native.
  const observer=section?new MutationObserver(records=>{
    if(records.some(record=>record.oldValue===null)||view.hidden){contextValid=false;consentDialog?.close();}
  }):null;
  observer?.observe(view,{attributes:true,attributeFilter:['hidden'],attributeOldValue:true});
  try{
    if(section){Object.freeze(payload[section==='models'?'import_models':'rules']);Object.freeze(payload);}
    if(body._deleteAllCategories){Object.freeze(payload.categories);Object.freeze(payload);}
    const reviewed=openingConfirmation?.reviewed;
    if(reviewed&&(body._operation!=='openings'||JSON.stringify(reviewed.payload)!==JSON.stringify(payload)))
      throw failure('data.conflict');
    const preview=(await read('/api/settings/preview',payload,owner)).preview;
    if(preview.revision!==owner.revision)throw failure('data.conflict');
    // The effects are measured on the server's civil day. A rollover can change them at the same revision.
    if(reviewed&&JSON.stringify(reviewed.preview)!==JSON.stringify(preview))throw failure('data.conflict');
    if(body._deleteAllCategories&&$('view-settings').hidden)throw failure('view.superseded');
    const consequential=preview.opening_changes.length||preview.removed_products.length||preview.removed_categories.length;
    if(!preview.can_save)throw failure('product.in_use');
    const deletion=body._deletion,openingStep=body._operation==='openings';
    if(section){
      if(!contextValid)throw failure('view.superseded');
      const count=section==='models'?native.settings.import_models.length:native.settings.rules.length;
      if(!count)throw failure('view.superseded');
      await ask(section+'.delete_all.title','settings.dialog_context',parent=>{
        consentDialog=parent.closest('dialog');consentDialog.id='delete-'+section+'-dialog';
        parent.append(text('p',I18n.present(section+'.delete_all.description',{count}),'muted definitive-onboarding-copy'));
        parent.append(text('p',I18n.present(section+'.delete_all.preserved'),'notice info'));
      },section+'.delete_all.consent',{actionKey:section+'.delete_all.title',destructive:true});
    }else if(body._deleteAllCategories)await ask('categories.delete_all.title','settings.dialog_context',parent=>{
      parent.closest('dialog').id='delete-categories-dialog';
      const removed=preview.removed_categories,categoryCount=new Set(removed.map(row=>row.category_id)).size;
      parent.append(text('p',I18n.present('categories.delete_all.description',{count:categoryCount}),'muted definitive-onboarding-copy'));
      parent.append(text('p',I18n.present('categories.delete_all.preserved'),'notice info'));
      const summary=text('div','','deletion-effect-summary');
      heading(summary,'categories.delete_all.effects');
      for(const [key,icon,count] of [
        ['categories','price-tag-3-line',categoryCount],
        ['movements','exchange-line',new Set(removed.flatMap(row=>row.transaction_ids)).size],
        ['plans','calendar-2-line',new Set(removed.flatMap(row=>row.planned_ids)).size],
        ['rules','list-check-2',new Set(removed.flatMap(row=>row.removed_rule_ids)).size]
      ]){
        const line=text('div','','deletion-effect-delta'),label=text('span','','deletion-effect-label'),image=text('span');
        I18n.applyHTML(image,remixIcon(icon));label.append(image,text('span',I18n.present('categories.delete_all.effect.'+key,{count})));
        const value=text('span',String(count),'deletion-effect-amount');value.dataset.categoryEffect=key;
        line.append(label,value);summary.append(line);
      }
      parent.append(summary);
      const previous=new Set(removed.flatMap(row=>row.previous_category_transaction_ids)).size;
      if(previous)parent.append(text('p',I18n.present('categories.delete_all.previous_references',{count:previous}),'small-text'));
      parent.append(text('p',I18n.present('categories.delete_all.irreversible'),'notice warning'));
    },'categories.delete_all.consent',{actionKey:'categories.delete_all.title',destructive:true});
    else if(consequential&&!reviewed){
      const finish=await ask(deletion?deletion.title:'common.actions.confirm_changes','settings.dialog_context',parent=>{
      if(deletion)parent.append(text('p',I18n.present(deletion.kind==='accounts'?'products.delete.question':'categories.delete.question',{name:deletion.name}),'muted definitive-onboarding-copy'));
      for(const item of preview.opening_changes){
        heading(parent,'products.opening.preview_heading',{
          product:item.name
        });
        const comparison=summaryTable(parent,I18n.present('products.opening.title'),['common.fields.information','common.fields.previous','common.fields.proposed'],[
          [I18n.present('common.fields.date'),item.previous_date?fmtDate(item.previous_date):I18n.present('products.opening.unset'),item.proposed_date?fmtDate(item.proposed_date):I18n.present('products.opening.unset')],
          [I18n.present('common.fields.amount'),item.previous_minor===null?I18n.present('products.opening.unset'):money(item.previous_minor),item.proposed_minor===null?I18n.present('products.opening.unset'):money(item.proposed_minor)]
        ],[1,2]);
        styleOpeningSummary(comparison);
        openingEffectsTable(parent,item);
      }
      for(const item of preview.removed_products)if(deletion?.kind!=='accounts'||item.movement_count||item.forecast_count)parent.append(text('p',I18n.present('products.delete.in_use_counts',{
        product:product(item.product_id).name,movements:item.movement_count,plans:item.forecast_count
      }),item.movement_count||item.forecast_count?'notice danger':'notice info'));
      if(deletion?.kind==='accounts'){
        parent.append(text('p',I18n.present('products.delete.unused'),'notice info'));
        for(const item of preview.removed_products){
          const p=product(item.product_id);
          if(p.opening_date!==null&&p.opening_date!==undefined)list(parent,[I18n.present('products.opening.previous',{date:p.opening_date,amount:money(p.opening_balance_minor)})]);
          if(p.savings_mode&&p.savings_mode!=='none')parent.append(text('p',I18n.present('products.delete.goal_removed'),'notice warning'));
        }
        parent.append(text('p',I18n.present('products.delete.balance_effect',{amount:money(preview.global_balance_delta_minor)}),'small-text'));
      }
          for(const item of preview.removed_categories)parent.append(text('p',I18n.present('categories.delete.consequences',{
        movements:item.transaction_ids.length,plans:item.planned_ids.length,rules:item.removed_rule_ids.length
      })));
    },deletion?deletion.consent:openingStep?'products.opening.confirm_effects':'common.actions.confirm_changes',
      deletion?{actionKey:deletion.title,destructive:true}:{openingStep,holdOpen:openingStep&&Boolean(openingConfirmation)});
      if(openingStep&&openingConfirmation)openingConfirmation.finish=finish;
    }
    assertCurrent(owner);
    if(section&&(!contextValid||view.hidden))throw failure('view.superseded');
    if(body._deleteAllCategories&&$('view-settings').hidden)throw failure('view.superseded');
    if(!preview.can_save)throw failure('product.in_use');
    return await write('/api/settings/save',payload);
  }finally{observer?.disconnect();}
}
function ruleRemoval(rule){
  return I18n.join([I18n.present('common.delete_named_question',{
    name:rule.contains
  }),'\n',I18n.present('rules.delete.consequences',{
    category:rule.category
  })]);
}
function orderedProductGroups(){
  const groups=[...(state.config.product_groups||[])];
  groups.splice(Math.min(state.config.product_ungrouped_position??groups.length,groups.length),0,{
    id:'',name:t('products.groups.ungrouped')
  });
  return groups;
}
function productGroupKey(id){
  return JSON.stringify([activeProfile,id||null]);
}
function renderProductCards(){
  if(!settingsProducts)return;
  const owner=activeProfile,groups=orderedProductGroups();
  const valid=new Set(groups.map(g=>productGroupKey(g.id)));
  for(const key of productExpansion.keys())if(JSON.parse(key)[0]===owner&&!valid.has(key))productExpansion.delete(key);
  const focus=document.activeElement?.dataset?.productFocus;
  $("accounts-heading").tabIndex=-1;
  I18n.applyHTML($("opening-balances-list"),groups.map((group,gindex)=>{
    const key=productGroupKey(group.id),expanded=productExpansion.get(key)!==false;
    const indices=activeBadgeIndices("accounts").filter(i=>(settingsProducts[i].group_id||'')===group.id);
    return `<section class="product-section" data-drop-group="${esc(group.id||'')}"><div class="product-section-heading">${productMoveHandle("group",group.id,group.name)}<span id="product-group-label-${gindex}" class="product-section-label">${group.id?esc(group.name):I18n.html("products.groups.ungrouped")} · ${I18n.html("products.groups.product_count",{count:indices.length})}</span>${group.id?`<button type="button" class="icon-button" data-edit-product-group="${esc(group.id)}" ${I18n.htmlAttribute("aria-label","products.groups.rename")}>${remixIcon("edit-line")}</button><button type="button" class="icon-button" data-delete-product-group="${esc(group.id)}" ${I18n.htmlAttribute("aria-label","products.groups.delete")}>${remixIcon("delete-bin-line")}</button>`:""}<button type="button" class="icon-button product-section-toggle" data-product-group="${esc(key)}" data-product-focus="group-${esc(key)}" aria-labelledby="product-group-label-${gindex}" aria-expanded="${expanded}" aria-controls="product-group-panel-${gindex}">${remixIcon("arrow-right-s-line")}</button></div><div id="product-group-panel-${gindex}" class="product-card-grid" data-drop-group="${esc(group.id||'')}" ${expanded?"":"hidden"}>${indices.length?indices.map(index=>{
      const p=settingsProducts[index],opening=(state.openings||[]).find(o=>o.product_id===p.id);
      const goal=!p.savings_enabled?I18n.present("products.opening.unset"):p.savings_target_mode==="fixed"?money(p.savings_target_minor):`${(p.savings_target_bps/100).toLocaleString(I18n.locale)}%`;
      return `<article class="product-card opening-product" data-product-tone="${esc(typeDefinition(p.type).tone)}" data-drop-product="${esc(p.id)}">${productMoveHandle("product",p.id,p.name)}<div class="product-card-content"><header><h3>${remixIcon(productIcon(p.type))}${esc(p.name)}</h3>${productTypeBadge(p.type)}</header><dl><div><dt>${I18n.html("products.goal.label")}</dt><dd>${I18n.markup(goal)}</dd></div><div><dt>${I18n.html("products.opening.label")}</dt><dd>${opening?money(opening.amount_minor):I18n.html("products.opening.unset")}</dd></div></dl><div class="product-card-actions"><div class="product-card-buttons"><button type="button" class="secondary small button-with-icon" data-rename-badge="accounts" data-badge-index="${index}" data-product-focus="edit-${esc(p.id)}">${actionMarkup("edit-line",I18n.present("common.actions.edit"))}</button><button type="button" class="secondary small button-with-icon" data-open-opening="${esc(p.id)}">${actionMarkup("money-euro-circle-line",I18n.present("products.opening.title"))}</button></div><button type="button" class="icon-button product-delete" data-remove-badge="accounts" data-badge-index="${index}" ${I18n.htmlAttribute("aria-label","common.delete_named_question",{name:p.name})}>${remixIcon("delete-bin-line")}</button></div></div></article>`;
    }).join(""):`<p class="muted product-group-empty">${I18n.html("products.groups.empty")}</p>`}</div></section>`;
  }).join(""));
  for(const [index,section] of [...$("opening-balances-list").children].entries()){
    const group=groups[index],heading=section.querySelector(".product-section-heading");
    const button=document.createElement("button"),label=I18n.present("products.groups.sort_named",{
      name:group.id?group.name:I18n.present('products.groups.ungrouped')
    });
    button.type="button";
    button.className="icon-button";
    I18n.applyHTML(button,remixIcon("sort-alphabet-asc"));
    I18n.applyAttributes(button,{"aria-label":label,title:label});
    button.addEventListener("click",()=>guarded(async()=>{
      const products=structuredClone(productsForConfig()),indices=products.flatMap((p,i)=>(p.group_id||"")===group.id?[i]:[]);
      const ordered=indices.map(i=>products[i]).sort((a,b)=>compareNames(a.name,b.name));
      indices.forEach((position,i)=>{
        products[position]=ordered[i];
      });
      await persistSettings("accounts",{
        products,accounts:products.map(p=>p.name),product_order_mode:"manual"
      });
      $("opening-balances-list").children[index]?.querySelector('button[title]')?.focus();
    }));
    (heading.querySelector("[data-edit-product-group]")||heading.querySelector("[data-product-group]")).before(button);
  }
  if(focus)[...document.querySelectorAll("[data-product-focus]")].find(e=>e.dataset.productFocus===focus)?.focus();
}
function openGroupEditor(group=null){
  editingGroupId=group?.id||null;
  groupEditorOwner={revision:settingsRevision,baseline:JSON.stringify(group||null)};
  $("group-dialog").querySelector("[data-reload-settings]").hidden=!settingsRefreshRequired;
  I18n.applyResolvedText($("group-dialog-title"),I18n.present(group?"products.groups.rename":"products.groups.new"));
  $("group-name").value=group?.name||"";
  clearError("group-error");
  $("group-dialog").showModal();
  $("group-name").focus();
}
function activeBadgeIndices(key){
  return settingsBadges[key].map((_,i)=>i).filter(i=>!pendingBadgeDeletes[key].has(settingsBadges[key][i]));
}
function activeCategoryNames(){
  return activeBadgeIndices("categories").map(i=>settingsBadges.categories[i]);
}
function readSettingsRules(){
  return [...document.querySelectorAll('.rule-row')].filter(row=>{
    const value=ruleInputs(row);return Number(row.dataset.ruleIndex)>=0||value.contains.trim()||value.category||value.kind;
  }).map(ruleInputs);
}
function settingsSnapshot(capture=true){
  if(capture)captureOpeningDraft();
  return JSON.stringify({
    models:activeSettingsModels(),deleted_models:[...pendingModelDeletes].sort(),categories:activeCategoryNames(),category_origins:activeBadgeIndices("categories").map(i=>categoryOrigins[i]),products:activeBadgeIndices("accounts").map(i=>settingsProducts[i]),category_order_mode:$("categories-order").value,product_order_mode:$("accounts-order").value,rules:readSettingsRules(),openings:[...openingDraft].filter(([id,value])=>value.enabled!==false||state.openings.some(item=>item.product_id===id)).sort(([a],[b])=>a<b?-1:a>b?1:0),deleted_categories:[...pendingBadgeDeletes.categories].sort(),deleted_products:[...pendingBadgeDeletes.accounts].sort()
  });
}
function hasPendingSettings(){
  return settingsOwner===activeProfile&&settingsBaseline!==null&&settingsSnapshot()!==settingsBaseline;
}
function hasPendingNonRuleSettings(){
  if(!hasPendingSettings())return false;
  const before=JSON.parse(settingsBaseline),current=JSON.parse(settingsSnapshot());
  return JSON.stringify({
    ...before,rules:[]
  })!==JSON.stringify({
    ...current,rules:[]
  });
}
function confirmRuleContextLoss(){
  return confirmDeletion(I18n.present('rules.draft.leave_question'),{
    title:I18n.present('common.confirm_title'),label:I18n.present('rules.draft.discard_and_continue'),danger:true
  });
}
function updateSettingsStatus(){
  if(settingsRendering)return;
  // Pull the values typed in an open opening-balance editor into the draft, under the same
  // condition in which hasPendingSettings() compares drafts. No dirty flag is stored.
  if(settingsOwner===activeProfile&&settingsBaseline!==null)captureOpeningDraft();
  $("view-settings").setAttribute("aria-busy",String(settingsSaving));
  $("delete-all-categories").disabled=settingsSaving||settingsRefreshRequired||settingsOwner!==activeProfile||!native?.settings.categories.length;
  for(const section of ['models','rules']){
    const button=$('delete-all-'+section),dirty=section==='rules'?ruleRows().some(ruleChanged):pendingModelDeletes.size>0||JSON.stringify(settingsModels)!==settingsModelsBaseline;
    button.disabled=settingsSaving||settingsRefreshRequired||settingsOwner!==activeProfile||!native?.settings[section==='models'?'import_models':'rules'].length||dirty;
    I18n.applyAttributes(button,{title:dirty?I18n.present(section+'.delete_all.blocked_by_draft'):{text:'',language:null}});
    if(dirty)button.setAttribute('aria-description',button.title);else button.removeAttribute('aria-description');
  }
}

function renderBadges(key,focusIndex=null){
  if(key==="accounts"){
    const product=focusIndex===null?null:settingsProducts[focusIndex];
    if(product)productExpansion.set(productGroupKey(product.group_id),true);
    renderProductCards();
    if(product){
      const target=[...document.querySelectorAll('[data-rename-badge="accounts"]')].find(e=>Number(e.dataset.badgeIndex)===focusIndex);
      restoreFocus(()=>target?.isConnected?target:$("accounts-heading"));
    }
    return;
  }
  const list=$("settings-"+key), values=settingsBadges[key];
  if(key==="categories"){
    reorderBadgeArrays(key,values.map((_,index)=>index).sort((a,b)=>compareNames(values[a],values[b])));
    return renderCategoryPreview(list,focusIndex);
  }
}
function renderCategoryPreview(list,focusIndex){
  const names=settingsBadges.categories;
  list.replaceChildren(...names.map((name,index)=>{
    const badge=document.createElement("div");badge.className="settings-badge";badge.setAttribute("role","listitem");
    for(const [operation,icon,label] of [["rename","edit-line",name],["remove","close-line",I18n.present("common.delete_named_question",{
      name
    })]]){
      const button=document.createElement("button");button.type="button";
      button.className=operation==="rename"?"badge-name":"badge-remove";
      button.dataset[operation+"Badge"]="categories";button.dataset.badgeIndex=String(index);
      I18n.applyHTML(button,remixIcon(icon)+(operation==="rename"?esc(label):""));I18n.applyAttributes(button,{"aria-label":displayText(label)});
      badge.append(button);
    }
    return badge;
  }));
  filterCategoryBadges();
  if(focusIndex!==null)focusCategoryBadge(names[focusIndex]);
}
function categorySearchText(value){
  return value.normalize('NFD').replace(/\p{M}/gu,'').toLowerCase();
}
function filterCategoryBadges(){
  const search=$('category-search');
  const query=search.value.trim();
  const comparison=categorySearchText(query);
  const badges=$('settings-categories').children;
  let count=0;
  // Hide whole list items so their original indices and both actions stay together.
  for(let index=0;index<badges.length;index++){
    const name=settingsBadges.categories[index];
    const matches=!query||(comparison!==''&&categorySearchText(name).includes(comparison));
    badges[index].hidden=!matches;
    if(matches)count++;
  }
  $('clear-category-search').hidden=search.value==='';
  $('category-search-icon').toggleAttribute('hidden',search.value!=='');
  const scope=$('category-search-delete-scope'),bulk=$('delete-all-categories');
  scope.hidden=!query;
  if(query)bulk.setAttribute('aria-describedby',scope.id);
  else bulk.removeAttribute('aria-describedby');

  const status=$('category-search-status');
  const key=!badges.length?'categories.list.empty':count?'categories.search.results':'categories.search.no_results';
  const message=I18n.present(key,{count});
  status.classList.toggle('sr-only',count>0);
  // Avoid repeating an unchanged message when a refresh or another keystroke has the same result count.
  if(status.textContent!==message.text||status.getAttribute('lang')!==message.language){
    I18n.applyResolvedText(status,message);
  }
}
function focusCategoryBadge(name,action='rename'){
  restoreFocus(()=>{
    const index=settingsBadges.categories.indexOf(name);
    const badge=$('settings-categories').children[index];
    return badge&&!badge.hidden?badge.querySelector('[data-'+action+'-badge]'):$('category-search');
  });
}
function reorderBadgeArrays(key,indices){
  const values=settingsBadges[key],metadata=key==="accounts"?settingsProducts:categoryOrigins;
  settingsBadges[key]=indices.map(i=>values[i]);
  if(key==="accounts")settingsProducts=indices.map(i=>metadata[i]);
  else categoryOrigins=indices.map(i=>metadata[i]);
}
function sortBadgeArrays(key){
  if($(key+"-order").value!=="alphabetical")return;
  const indices=settingsBadges[key].map((_,i)=>i).sort((a,b)=>{
    const left=badgeSortKey(settingsBadges[key][a]),right=badgeSortKey(settingsBadges[key][b]);return left<right?-1:left>right?1:0;
  });
  reorderBadgeArrays(key,indices);
}
function refreshOpeningOrder(){
  captureOpeningDraft();
  renderProductCards();
}
function setupBadgeOrdering(){
  $("sort-accounts").addEventListener("click",()=>guarded(async()=>{
    if(settingsSaving)return;
    if(settingsRefreshRequired)throw failure('data.conflict');
    const owner=capture(settingsRevision);
    assertCurrent(owner);
    const original=orderedProductGroups();
    // Sort only this copy. The native groups operation preserves every product
    // and represents the virtual group through its existing position field.
    const groups=[...original].sort((a,b)=>compareNames(a.name,b.name));
    if(groups.some((group,index)=>group.id!==original[index].id)){
      const result=await persistSettings('groups',{
        settings_revision:owner.revision,product_groups:groups.filter(group=>group.id),
        product_ungrouped_position:groups.findIndex(group=>!group.id)
      });
      if(!result?.committed||!result.refreshed)return;
    }
    if(owner.profile!==activeProfile||owner.generation!==capture().generation)return;
    I18n.applyResolvedText($("badge-order-status"),I18n.present('products.groups.sort_applied'));
    $("sort-accounts").focus();
  },'groups'));
}

function openBadgeEditor(key,index=null){
  clearError();
  if(index!==null&&pendingBadgeDeletes[key].has(settingsBadges[key][index]))return;
  badgeEdit={
    key,index,id:key==="accounts"&&index!==null?settingsProducts[index].id:null,profile:activeProfile,revision:settingsRevision,
    categoryName:key==="categories"&&index!==null?settingsBadges.categories[index]:null
  };
  const category=key==="categories", editing=index!==null;
  $("product-fields").hidden=category;
  const product=!category&&editing?settingsProducts[index]:null;
  I18n.applyHTML($("product-type"),Object.entries(productTypes()).map(([type,definition])=>`<option value="${esc(type)}" lang="${esc(productTypeLabel(type,true).language||I18n.language)}">${esc(definition.label)}</option>`).join(""));
  $("product-type").value=product?.type||"checking";
  I18n.applyHTML($("product-group"),groupOptions(product?.group_id));
  fillProductGoal(product);
  I18n.applyResolvedText($("badge-dialog-title"),editing?(category?I18n.present("categories.editor.rename_title"):I18n.present("products.editor.edit_title")):(category?I18n.present("categories.editor.new_title"):I18n.present("products.editor.new_title")));
  I18n.applyResolvedText($("badge-dialog-intro"),I18n.present(category?"categories.editor.intro":"products.editor.intro"));
  $("badge-name").value=editing?settingsBadges[key][index]:"";
  I18n.applyResolvedText($("save-badge"),editing?I18n.present("common.actions.confirm_changes"):I18n.present("common.actions.add"));
  clearError("badge-error");
  delete $("badge-error").dataset.reloadRelated;
  $("badge-dialog").querySelector("[data-reload-settings]").hidden=!settingsRefreshRequired;
  $("badge-dialog").showModal();
  $("badge-name").focus();
  $("badge-name").select();
}
function updateBadgeRules(){
  document.querySelectorAll(".rule-category").forEach(select=>{
    const current=select.value;I18n.applyHTML(select,options(activeCategoryNames(),I18n.present("rules.keep_category"),current));select.value=current;
  });
}
async function saveBadge(event){
  event.preventDefault();
  if(settingsSaving||badgeEdit?.blocked)return;
  clearError("badge-error");
  delete $("badge-error").dataset.reloadRelated;
  assertProductContext(badgeEdit);
  const {key}=badgeEdit;
  let index=badgeEdit.index;
  if(badgeEdit.id)index=settingsProducts.findIndex(product=>product.id===badgeEdit.id);
  if(badgeEdit.categoryName!==null)index=settingsBadges.categories.indexOf(badgeEdit.categoryName);
  if(index===-1)throw localError(undefined,"common.confirmation_changed");
  const values=settingsBadges[key],name=$("badge-name").value;
  let error="";
  if(!nativeLength(name,true)||nativeLength(name,true)>80)error=I18n.present("validation.name_length");
  else if(index===null&&values.length>=200)error=I18n.present("settings.item_limit");
  let product;
  if(!error&&key==="accounts"){
    const previous=index!==null?settingsProducts[index]:{
    };
    product={
      ...previous,id:previous.id||null,name,type:$("product-type").value,savings_enabled:previous.savings_enabled??false,savings_target_mode:previous.savings_target_mode||"percentage",savings_target_bps:previous.savings_target_bps??3000,savings_target_minor:previous.savings_target_minor??50000
    };
    product.group_id=$("product-group").value||null;
    try{
      product=readProductGoal(product);
      if(typeDefinition(previous.type).supports_deductions&&!typeDefinition(product.type).supports_deductions&&state.rows.some(r=>r.product_id===previous.id&&r.fiscal_deduction_enabled))throw localError(undefined,"products.editor.remove_deductions_first");
    }catch(e){
      error=e;
    }
  }
  if(error){
    showError(error,"badge-error");
    return;
  }
  const originalValues=[...values],originalProducts=[...settingsProducts],originalOrigins=[...categoryOrigins],editor=badgeEdit;
  const originalRuleCategories=[...document.querySelectorAll('.rule-category')].map(control=>({control,value:control.value}));
  const oldName=index!==null?values[index]:null;
  if(index===null){
    values.push(name);
    if(key==="accounts")settingsProducts.push(product);
    else categoryOrigins.push(null);
  }
  else{
    values[index]=name;
    if(key==="accounts")settingsProducts[index]=product;
    else document.querySelectorAll(".rule-category").forEach(select=>{
      if(select.value===oldName){
        I18n.applyHTML(select,options(settingsBadges.categories,I18n.present("rules.keep_category"),name));select.value=name;
      }
    });
  }
  sortBadgeArrays(key);
  renderBadges(key);
  if(key==="categories")updateBadgeRules();
  else refreshOpeningOrder();
  try{
    await persistSettings(key,{settings_revision:badgeEdit.revision});
  }catch(error){
    if(badgeEdit!==editor||activeProfile!==editor.profile)return;
    // Restore only the local list projection. Keep the open editor and its raw
    // input so a native refusal can be corrected without a phantom new item.
    settingsBadges[key]=originalValues;settingsProducts=originalProducts;categoryOrigins=originalOrigins;
    renderBadges(key);
    for(const {control,value}of originalRuleCategories)if(control.isConnected)I18n.applyHTML(control,options(activeCategoryNames(),I18n.present("rules.keep_category"),value));
    if(!["action.cancelled","view.superseded"].includes(error.code)){
      $('badge-error').dataset.reloadRelated=String(error.code==='data.conflict');
      showError(error.code==="data.conflict"?I18n.present(settingsConflictKey(error)):errorMessage(error,true),'badge-error');
    }
    updateSettingsStatus();return;
  }
  if(key==="categories"&&(badgeEdit!==editor||activeProfile!==editor.profile))return;
  $("badge-dialog").close();
  const savedName=key==="categories"?nativeTrim(name.normalize('NFC')):name;
  renderBadges(key,settingsBadges[key].indexOf(savedName));
  updateSettingsStatus();
}
async function removeBadge(key,index){
  clearError();
  const values=settingsBadges[key];
  if(!values||!values[index]||pendingBadgeDeletes[key].has(values[index]))return;
  const error="";
  if(error){
    showError(error);
    return;
  }
  const deletion={kind:key,name:values[index],title:key==='accounts'?'products.delete.title':'categories.delete.title',consent:key==='accounts'?'products.delete.consent':'categories.delete.consent'};
  const owner=capture();
  pendingBadgeDeletes[key].add(values[index]);
  renderBadges(key,key==="categories"?null:index);
  if(key==="categories")updateBadgeRules();
  else refreshOpeningOrder();
  try{
    await persistSettings(key,{_deletion:deletion});
  }catch(error){
    if(key!=="accounts"||error.code!=="product.in_use")throw error;
    toast(errorMessage(error,true),'error',{owner:null,key:'product-delete-refusal',persistent:true});
  }finally{
    if(key==="categories"&&owner.profile===activeProfile&&owner.generation===capture().generation){
      focusCategoryBadge(deletion.name,'remove');
    }
  }
  updateSettingsStatus();
}
function captureOpeningDraft(){
  document.querySelectorAll("#opening-dialog[open] .opening-row").forEach(row=>{
    openingDraft.set(row.dataset.openingProduct,{
      enabled:row.querySelector(".opening-enabled").checked,start_date:row.querySelector(".opening-date").value,amount:row.querySelector(".opening-amount").value
    });
  });
}
function renderSettings(force=false){
  if(!force&&settingsOwner===activeProfile&&hasPendingSettings()){
    updateSettingsStatus();
    return;
  }
  settingsRendering=true;
  pendingBadgeDeletes={
    categories:new Set(),accounts:new Set()
  };
  resetModelDrafts();
  settingsBadges={
    categories:[...state.config.categories],accounts:[...state.config.accounts]
  };
  $("categories-order").value=state.config.category_order_mode||"manual";
  $("accounts-order").value=state.config.product_order_mode||"manual";
  settingsProducts=productsForConfig().map(p=>({
    ...p
  }));
  categoryOrigins=[...settingsBadges.categories];
  sortBadgeArrays("categories");
  sortBadgeArrays("accounts");
  renderBadges("categories");
  renderBadges("accounts");
  openingDraft=new Map((state.openings||[]).map(o=>[o.product_id||productFor(o.account)?.id||o.account,{
    enabled:true,start_date:o.start_date,amount:formatAmountInput(o.amount_minor)
  } ]));
  renderProductCards();
  $("rules-list").innerHTML="";
  state.config.rules.forEach((rule,index)=>addRule(rule,index));
  settingsRevision=state.settings_revision;
  settingsOwner=activeProfile;
  settingsRendering=false;
  updateRuleRows();
  settingsBaseline=settingsSnapshot(false);
  updateSettingsStatus();
}
function ruleRows(){
  return [...$('rules-list').children];
}
function ruleInputs(row){
  return {
    ...({
      id:row._nativeRuleId||null
    }),contains:row.querySelector('.rule-contains').value,category:row.querySelector('.rule-category').value,kind:""
  };
}
function ruleChanged(row){
  return Number(row.dataset.ruleIndex)<0||Boolean(row.dataset.ruleConflict)||JSON.stringify(ruleInputs(row))!==JSON.stringify(row._savedRule);
}
function ruleExpanded(row,expanded){
  row.querySelector('[data-rule-toggle]').setAttribute('aria-expanded',String(expanded));
  row.querySelector('.rule-fields').hidden=!expanded;
}
function updateRuleRows(){
  const rows=ruleRows();
  rows.forEach((row,index)=>{
    const draft=Number(row.dataset.ruleIndex)<0,dirty=ruleChanged(row);
  row.classList.toggle('rule-draft',draft);row.classList.toggle('rule-modified',!draft&&dirty);
  I18n.applyAttribute(row.querySelector('[data-rule-handle]'),'aria-label','rules.move.menu',{position:index+1});
  I18n.applyResolvedText(row.querySelector('.rule-priority'),I18n.present('rules.move.priority',{
      position:index+1
    }));
  row.querySelector('.rule-draft-badge').hidden=!draft;row.querySelector('.rule-modified-badge').hidden=draft||!dirty;
  row.querySelector('[data-save-rule]').hidden=!dirty;
  });
}
function addRule(rule={
  contains:'',category:'',kind:''
},index=-1){
  const row=document.createElement('section'),key=++ruleSequence;
  row.className='rule-row';
  row.dataset.ruleIndex=index;
  row.dataset.ruleOwner=activeProfile;
  row.dataset.ruleKey=key;
  row._nativeRuleId=rule.id||null;
  row._savedRule=index<0?null:structuredClone(rule);
  I18n.applyHTML(row,`<div class="rule-heading"><button type="button" class="rule-drag-handle" data-rule-handle aria-expanded="false" draggable="true" ${I18n.htmlAttribute("aria-label",'rules.move.menu',{position:ruleRows().length+1})} ${I18n.htmlAttribute("title",'rules.move.drag_hint')} aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown">${remixIcon('draggable')}</button><span class="rule-priority" id="rule-title-${key}"></span><span class="rule-modified-badge" hidden>${I18n.html('rules.draft.modified')}</span><span class="rule-draft-badge">${I18n.html('rules.draft.label')}</span><button type="button" class="icon-button remove-rule" ${I18n.htmlAttribute("aria-label",'rules.remove')} ${I18n.htmlAttribute("title",'rules.remove')}>${remixIcon('delete-bin-line')}</button><button type="button" data-save-rule class="icon-button save-rule" ${I18n.htmlAttribute("aria-label",'rules.editor.save')} ${I18n.htmlAttribute("title",'rules.editor.save')}>${remixIcon('checkbox-circle-line')}</button><button type="button" class="icon-button rule-toggle" data-rule-toggle aria-expanded="true" aria-controls="rule-fields-${key}" aria-labelledby="rule-title-${key}">${remixIcon('arrow-right-s-line')}</button></div><div class="rule-fields" id="rule-fields-${key}"><label>${I18n.html('rules.description_contains')}<input class="rule-contains" ${I18n.htmlAttribute("placeholder",'rules.text_placeholder')} value="${esc(rule.contains)}" aria-describedby="rule-error-${key}"></label><label>${I18n.html('rules.assign_category')}<select class="rule-category" aria-describedby="rule-error-${key}">${options(activeCategoryNames(),I18n.present('rules.keep_category'),rule.category)}</select></label><div id="rule-error-${key}" class="rule-error notice danger" role="alert" hidden></div></div>`);
  $('rules-list').append(row);
  if(!settingsRendering)updateRuleRows();
  updateSettingsStatus();
  return row;
}
function ruleError(row,message,fields=[],focus=true){
  ruleExpanded(row,true);
  const error=row.querySelector('.rule-error');
  I18n.applyResolvedText(error,displayText(message));
  error.hidden=false;
  const selectors=typeof fields==='string'?[fields]:fields;
  selectors.forEach(selector=>row.querySelector(selector).setAttribute('aria-invalid','true'));
  if(focus&&selectors.length)row.querySelector(selectors[0]).focus();
}
function clearRuleErrors(row){
  const error=row.querySelector('.rule-error');
  error.hidden=true;
  error.textContent='';
  delete row.dataset.ruleValidationErrors;
  row.querySelectorAll('[aria-invalid]').forEach(e=>e.removeAttribute('aria-invalid'));
}
function validateRuleEditor(row,focus=true){
  const rule=ruleInputs(row),messages=[],fields=[];
  if(!nativeTrim(rule.contains.normalize("NFC"))||nativeLength(rule.contains,true)>200){
    messages.push(I18n.present('rules.validation.text_length'));
    fields.push('.rule-contains');
  }
  if(!rule.category&&!rule.kind){
    messages.push(I18n.present('rules.validation.category_required'));
    fields.push('.rule-category');
    ;
  }
  if(rule.category&&!state.config.categories.includes(rule.category)){
    messages.push(I18n.present('rules.validation.category_unsaved'));
    fields.push('.rule-category');
  }
  clearRuleErrors(row);
  if(messages.length){
    row.dataset.ruleValidationErrors='true';
    ruleError(row,I18n.join(messages,'\n'),fields,focus);
    return false;
  }
  return true;
}
function assertRuleContext(){
  const rows=ruleRows(),saved=rows.filter(row=>Number(row.dataset.ruleIndex)>=0);
  if(rows.some(row=>row.dataset.ruleOwner!==activeProfile)||saved.length!==state.config.rules.length||saved.some(row=>JSON.stringify(row._savedRule)!==JSON.stringify(state.config.rules[Number(row.dataset.ruleIndex)]))){
    showError(I18n.present('rules.reload.required'),'settings-save-error');
    $('reload-settings').hidden=false;
    throw localError(undefined,'rules.reload.required');
  }
}
function syncRuleRows(nodes,savedRows){
  $('rules-list').replaceChildren(...nodes);
  savedRows.forEach((row,index)=>{
    row.dataset.ruleIndex=index;row._savedRule=structuredClone(state.config.rules[index]);row._nativeRuleId=row._savedRule?.id||null;
  });
  updateRuleRows();
  updateSettingsStatus();
}
async function reorderRuleRows(nodes,source){
  if(settingsSaving)return;
  clearRuleErrors(source);
  try{
    assertRuleContext();
    const saved=nodes.filter(row=>Number(row.dataset.ruleIndex)>=0),rules=saved.map(row=>row._savedRule);
  // Moving a draft cannot change the relative priority of persisted rules.

    if(Number(source.dataset.ruleIndex)>=0&&JSON.stringify(rules)!==JSON.stringify(state.config.rules))await persistSettings('rules',{
      rules
    });
    syncRuleRows(nodes,Number(source.dataset.ruleIndex)<0?ruleRows().filter(row=>Number(row.dataset.ruleIndex)>=0):saved);
    source.querySelector('[data-rule-handle]').focus();
    I18n.applyResolvedText($('rules-order-status'),I18n.present('rules.move.saved',{
      position:nodes.indexOf(source)+1
    }));
    return true;
  }catch(error){
    ruleError(source,error);
    return false;
  }
}
function moveRuleBy(row,delta){
  const nodes=ruleRows(),from=nodes.indexOf(row),to=from+delta;
  if(to<0||to>=nodes.length)return;
  nodes.splice(from,1);
  nodes.splice(to,0,row);
  return reorderRuleRows(nodes,row);
}
async function removeAllCategories(){
  if(settingsSaving||!native?.settings.categories.length)return;
  const incompatible=ruleRows().find(row=>ruleChanged(row)&&(ruleInputs(row).category||row._savedRule?.category));
  if(incompatible){
    ruleError(incompatible,I18n.present('categories.delete_all.blocked_by_draft'));incompatible.querySelector('.rule-contains').focus();return;
  }
  const count=native.settings.categories.length,owner=capture();
  const result=await persistSettings('categories',{categories:[],category_renames:{},_deleteAllCategories:true});
  if(result.committed&&result.refreshed&&owner.profile===activeProfile&&owner.generation===capture().generation)toast(I18n.present('categories.delete_all.done',{count}),'success',{persistent:true});
}
async function removeAllSettingsSection(section){
  if(settingsSaving||settingsRefreshRequired||settingsOwner!==activeProfile)return;
  const count=native.settings[section==='models'?'import_models':'rules'].length;
  if(!count)return;
  const dirty=section==='rules'?ruleRows().some(ruleChanged):pendingModelDeletes.size>0||JSON.stringify(settingsModels)!==settingsModelsBaseline;
  if(dirty){showError(I18n.present(section+'.delete_all.blocked_by_draft'),settingsErrorTarget(section));return;}
  if(section==='rules')assertRuleContext();
  const owner=capture(),result=await persistSettings(section,{[section==='models'?'import_templates':'rules']:[],_deleteAllSection:section});
  if(result.committed&&result.refreshed&&owner.profile===activeProfile&&owner.generation===capture().generation)
    toast(I18n.present(section+'.delete_all.done',{count}),'success',{owner:null,persistent:true});
}
function lockSettingsControls(){
  const controls=[...document.querySelectorAll('#view-settings button, #view-settings input, #view-settings select, dialog[open] button, dialog[open] input, dialog[open] select')].filter(el=>el.id!=="settings-language"&&el.id!=="settings-theme"&&!el.classList.contains("toast-close"));
  const disabled=controls.map(el=>el.disabled);
  controls.forEach((el,i)=>{
    if(el.tagName==='BUTTON'&&!disabled[i])el.setAttribute('data-settings-operation-disabled','');
    el.disabled=true;
  });
  return ()=>controls.forEach((el,i)=>{
    el.disabled=disabled[i];
    el.removeAttribute('data-settings-operation-disabled');
  });
}
async function persistSettings(operation, extra={},openingConfirmation=null){
  if(settingsSaving)throw localError(undefined,"common.saving");
  if(settingsRefreshRequired)throw failure("data.conflict");
  const payload={
    ...structuredClone(state.config),settings_revision:settingsRevision,...({
      _operation:operation
    })
  };
  if(operation==="categories"){
    const indices=activeBadgeIndices("categories");
    payload.categories=indices.map(i=>settingsBadges.categories[i]);
    payload.category_renames=Object.fromEntries(indices.flatMap(i=>categoryOrigins[i]&&categoryOrigins[i]!==settingsBadges.categories[i]?[[categoryOrigins[i],settingsBadges.categories[i]]]:[]));
    payload.category_order_mode=$("categories-order").value;
  }else if(operation==="accounts"){
    payload.products=activeBadgeIndices("accounts").map(i=>settingsProducts[i]);
    payload.accounts=payload.products.map(p=>p.name);
    payload.product_order_mode=$("accounts-order").value;
  }else if(operation==="models"){
    payload.import_templates=settingsModelsPayload();
    payload.import_templates_baseline=JSON.parse(settingsModelsBaseline);
  }else if(operation!=="rules"&&operation!=="openings"&&operation!=="groups")throw Error("Unknown settings operation");
  Object.assign(payload,extra);
  const errorTarget=settingsErrorTarget(operation);
  const priorSettingsRevision=settingsRevision;
  const owner=capture(priorSettingsRevision),bulkCategories=extra._deleteAllCategories===true,bulkSection=extra._deleteAllSection,bulk=bulkCategories||Boolean(bulkSection);
  const ruleNodes=[...$("rules-list").children];
  captureOpeningDraft();
  const localOpenings=new Map(openingDraft);
  const focus=document.activeElement;
  settingsSaving=true;
  const unlock=lockSettingsControls();
  clearError(errorTarget);
  updateSettingsStatus();
  let committed=false;
  try{
    await saveSettings(payload,openingConfirmation);
    committed=true;
    try{
      await refresh();
    }catch(error){
      settingsRefreshRequired=true;
      showError(I18n.present("settings.reload.required"),errorTarget);
      return {committed:true,refreshed:false,reported:error.reported===true};
    }
    if(payload.category_renames)for(const row of ruleNodes){
      const select=row.querySelector(".rule-category"),name=payload.category_renames[select.value];
      if(name){
        I18n.applyHTML(select,options(state.config.categories,I18n.present("rules.keep_category"),name));
        select.value=name;
      }
      if(row._savedRule&&payload.category_renames[row._savedRule.category])row._savedRule.category=payload.category_renames[row._savedRule.category];
    }
  }catch(error){
    const productDeleteRefused=operation==='accounts'&&extra._deletion?.kind==='accounts'&&error.code==='product.in_use';
    if(!productDeleteRefused&&!["action.cancelled","view.superseded"].includes(error.code)){
      if(error.code==="data.conflict")settingsRefreshRequired=true;
      // Keys rather than resolved text, so that the notice recognises an uncertain outcome and keeps it.
      showError(error.code==="data.conflict"?{messageKey:settingsConflictKey(error)}:error.code||error.messageKey?error:errorMessage(error,true),errorTarget);
    }
    throw error;
  }
  finally{
    // Revert optimistic badges after failure, but retain all unconfirmed form input.

    const sameContext=owner.profile===activeProfile&&owner.generation===capture().generation;
    if(!bulk||sameContext){
      const categoriesReadBack=bulkCategories&&!settingsRefreshRequired&&native.revision!==priorSettingsRevision;
      if(bulkCategories&&(committed||categoriesReadBack)){
        // Keep independent drafts and persisted rules still in the authoritative
        // reread. Never resurrect rules removed by the native FK.
        ruleNodes.splice(0,ruleNodes.length,...ruleNodes.filter(row=>Number(row.dataset.ruleIndex)<0||!committed&&state.config.rules.some(rule=>rule.id===row._nativeRuleId)));
      }
      if(bulkCategories&&(committed&&!settingsRefreshRequired||categoriesReadBack)){
        // A confirmed reread is authoritative even when the write reply was lost.
        // Adopting it does not turn an uncertain write into a success. Other independent drafts
        // keep their values and their original baseline, without being saved.
        settingsBadges.categories=[...state.config.categories];categoryOrigins=[...settingsBadges.categories];
        pendingBadgeDeletes.categories.clear();renderBadges('categories');
        const baseline=JSON.parse(settingsBaseline);
        Object.assign(baseline,{categories:[...state.config.categories],category_origins:[...state.config.categories],deleted_categories:[],rules:structuredClone(state.config.rules)});
        settingsBaseline=JSON.stringify(baseline);settingsRevision=state.settings_revision;
        for(const row of ruleNodes)I18n.applyHTML(row.querySelector('.rule-category'),options(state.config.categories,I18n.present('rules.keep_category'),''));
      }else if(bulkSection){
        // Adopt only the section actually saved. An independent rule/model or
        // opening-balance draft must never be replaced by this operation.
        const readBack=!settingsRefreshRequired&&native.revision!==priorSettingsRevision;
        if(readBack){
          const baseline=JSON.parse(settingsBaseline);
          if(bulkSection==='models'){
            resetModelDrafts();baseline.models=structuredClone(activeSettingsModels());baseline.deleted_models=[];
          }else{
            ruleNodes.splice(0,ruleNodes.length);baseline.rules=structuredClone(state.config.rules);
          }
          settingsBaseline=JSON.stringify(baseline);settingsRevision=state.settings_revision;
        }
      }else if(!bulk)renderSettings(true);
      $("rules-list").replaceChildren(...ruleNodes);
      openingDraft=localOpenings;renderProductCards();
      if((!bulkCategories||!committed)&&!bulkSection&&(!committed||operation!=="rules"&&ruleNodes.some(row=>ruleChanged(row))))settingsRevision=priorSettingsRevision;
    }
    unlock();
    settingsSaving=false;
    updateRuleRows();
    updateSettingsStatus();
    $("reload-settings").hidden=!settingsRefreshRequired;
    document.querySelectorAll("[data-reload-settings]").forEach(button=>button.hidden=!settingsRefreshRequired);
    if(focus?.isConnected)restoreFocus(()=>focus);
  }
  return {committed,refreshed:true};
}
async function saveRule(row,remove=false){
  if(settingsSaving)return;
  clearRuleErrors(row);
  try{
    const index=Number(row.dataset.ruleIndex),raw=ruleInputs(row),rule={
      ...raw,contains:raw.contains
    };
    if(remove&&index<0){
      if((raw.contains||raw.category||raw.kind)&&!await confirmDeletion(I18n.present('rules.draft.discard_question')))return;
      row.remove();
      updateRuleRows();
      updateSettingsStatus();
      $('add-rule').focus();
      return;
    }
    if(row.dataset.ruleConflict)throw localError(undefined,'rules.conflict');
    assertRuleContext();
    if(remove){
      if(!await confirmDeletion(ruleRemoval(row._savedRule)))return;
    }
  else if(!validateRuleEditor(row))return;
    const nodes=ruleRows().filter(other=>!remove||other!==row),saved=nodes.filter(other=>other===row||Number(other.dataset.ruleIndex)>=0),rules=saved.map(other=>other===row?rule:other._savedRule);
    await persistSettings('rules',{
      rules
    });
    if(!remove&&!settingsRefreshRequired){
      // Use the confirmed native spelling only after the write and reread.
      const confirmed=state.config.rules[saved.indexOf(row)];
      if(confirmed){row.querySelector('.rule-contains').value=confirmed.contains;row.querySelector('.rule-category').value=confirmed.category;}
    }
    syncRuleRows(nodes,saved);
    if(remove)$('add-rule').focus();
    else row.querySelector('[data-rule-toggle]').focus();
  }catch(error){
    ruleError(row,error);
  }
}
function openingSettingsChange(id,expectedRevision,startDate,amount){
  return {
    settings_revision:expectedRevision,
    ...(startDate===null?{removed_openings:[id]}:{openings:[{account:id,start_date:startDate,amount_minor:amount}]})
  };
}
async function saveOpeningBalance(id,openingConfirmation,calculation=null){
  captureOpeningDraft();
  assertProductContext(openingOwner);assertCurrent(openingOwner);
  if(settingsRefreshRequired||openingOwner.revision!==settingsRevision)throw failure('data.conflict');
  if(calculation&&calculation.revision!==openingOwner.revision)throw failure('data.conflict');
  const value=calculation?{enabled:true,start_date:calculation.start_date,amount:formatAmountInput(calculation.opening_balance_minor)}:openingDraft.get(id);
  const previous=state.openings.find(item=>item.product_id===id),remove=!value?.enabled;
  if(remove&&!previous)return true;
  if(!remove&&(!value.start_date||!value.amount.trim()))throw localError(undefined,'products.opening.instructions');
  const amount=remove?null:parseAmount(value.amount);
  if(!remove&&previous?.start_date===value.start_date&&previous.amount_minor===amount)return true;
  // A removal is confirmed by the engine preview that persistSettings() shows, not by a separate dialog.
  await persistSettings("openings",
    openingSettingsChange(id,openingOwner.revision,remove?null:value.start_date,amount),openingConfirmation);
  if(remove)openingDraft.delete(id);
  else{
    const saved=state.openings.find(o=>o.product_id===id);
    if(saved)openingDraft.set(id,{
      enabled:true,start_date:saved.start_date,amount:formatAmountInput(saved.amount_minor)
    });
  }
  renderProductCards();
  updateSettingsStatus();
  return true;
}
function updateTargetFields(){
  $("product-goal-fields").hidden=!$("product-savings-enabled").checked;
  const fixed=$("settings-target-mode").value==="fixed", enabled=$("product-savings-enabled").checked;
  $("settings-target-mode").disabled=!enabled;
  $("settings-target").disabled=!enabled||fixed;
  $("settings-target-fixed").disabled=!enabled||!fixed;
  $("settings-percentage-field").hidden=fixed;
  $("settings-fixed-field").hidden=!fixed;
}
function closeBadgeEditor(){
  if(settingsSaving)return;
  $("badge-dialog").close();
  if(badgeEdit?.profile===activeProfile&&badgeEdit.index!==null){
    if(badgeEdit.key==="categories")focusCategoryBadge(badgeEdit.categoryName);
    else{
      const index=settingsProducts.findIndex(product=>product.id===badgeEdit.id);
      if(index>=0)renderBadges(badgeEdit.key,index);
    }
  }
}
async function reloadSettings(){
  if(settingsSaving)return;
  const context=capture(),editor=document.querySelector('#badge-dialog[open],#group-dialog[open],#opening-dialog[open],#opening-calculator-dialog[open]');
  const badge=badgeEdit;
  const section=editor?.id==='badge-dialog'&&badge?.key==='categories'?$('settings-categories').closest('.settings-panel'):
    editor?$('settings-products-panel'):document.activeElement?.closest('.settings-panel');
  const target=editor?.querySelector('[role=alert][id]:not(.essential-message)')?.id||settingsErrorTarget();
  const nodes=[...$('rules-list').children],previous=state.config.rules;
  captureOpeningDraft();const openings=new Map(openingDraft);
  const openingEditor=['opening-dialog','opening-calculator-dialog'].includes(editor?.id);
  if(openingEditor)openings.delete(openingOwner?.id);
  settingsSaving=true;const unlock=lockSettingsControls();updateSettingsStatus();
  let adopted=false;
  try{
    await refresh();
    if(context.generation!==capture().generation||context.profile!==activeProfile)return;
    if(editor&&(!editor.open||editor.id==='badge-dialog'&&badgeEdit!==badge))return;
    renderSettings(true);
    // Drafts outside the editor being abandoned keep their existing conflict handling.
    if(JSON.stringify(previous)!==JSON.stringify(state.config.rules)){
      for(const row of nodes.filter(ruleChanged)){
        row.dataset.ruleIndex=-1;row._savedRule=null;row.dataset.ruleConflict='true';
        $('rules-list').append(row);ruleError(row,I18n.present('rules.conflict'));
      }
    }else $('rules-list').replaceChildren(...nodes);
    openingDraft=openings;renderProductCards();settingsRefreshRequired=false;
    clearError('settings-save-error');
    $('reload-settings').hidden=true;
    document.querySelectorAll('[data-reload-settings]').forEach(button=>button.hidden=true);
    if(editor){
      editor.querySelector('form')?.reset();editor.close();
      if(editor.id==='badge-dialog')badgeEdit=null;
      if(editor.id==='group-dialog')groupEditorOwner=null;
      if(openingEditor)openingOwner=null;
    }
    toast(I18n.present('settings.reload.done'),'success');adopted=true;
  }catch(error){
    if(context.generation===capture().generation&&context.profile===activeProfile){
      showError(I18n.join([errorMessage(error,true),I18n.present('settings.reload.failed_draft_kept')],' '),target);
    }
  }finally{
    unlock();settingsSaving=false;updateRuleRows();updateSettingsStatus();
    if(adopted&&section?.isConnected){
      section.scrollIntoView({block:'nearest',behavior:'instant'});
      section.querySelector('button:not(:disabled)')?.focus({preventScroll:true});
    }
  }
}
function productMoveHandle(type,id,name){
  const labelName=type==="group"&&!id?I18n.present("products.groups.ungrouped"):name;
  return `<span role="button" tabindex="0" aria-expanded="false" data-move-name="${esc(name)}" class="product-move-handle" aria-keyshortcuts="${type==="group"?"Alt+ArrowUp Alt+ArrowDown":"Alt+ArrowUp Alt+ArrowDown Alt+ArrowLeft Alt+ArrowRight"}" ${type==="product"?'aria-describedby="product-move-help"':""} draggable="true" data-product-handle="${type}" data-move-id="${esc(id)}" data-product-focus="move-${esc(id)}" ${I18n.htmlAttribute("aria-label",type==="group"?"products.move.group_handle":"products.move.handle",{name:labelName})} ${I18n.htmlAttribute("title",type==="group"?"products.move.group_handle":"products.move.handle",{name:labelName})}>${remixIcon("draggable")}</span>`;
}
function productContext(id){
  return {
    id,profile:activeProfile,revision:settingsRevision
  };
}
function assertProductContext(owner){
  if(!owner||owner.profile!==activeProfile)throw localError(undefined,"common.confirmation_changed");
}
function focusProduct(id){
  [...document.querySelectorAll('[data-product-focus]')].find(e=>e.dataset.productFocus==='move-'+id)?.focus();
}
function closeProductDialog(kind,finishConfirmation=null){
  if(settingsSaving)return;
  const owner=openingOwner;
  if(kind==='opening'&&owner){
    openingDraft.delete(owner.id);
    const old=(state.openings||[]).find(o=>o.product_id===owner.id);
    if(old)openingDraft.set(owner.id,{
      enabled:true,start_date:old.start_date,amount:formatAmountInput(old.amount_minor)
    });
  }
  const dialog=$(kind+'-dialog');
  dialog.close();
  if(kind==='opening')dialog.hidden=false;
  // Close the hidden editor first, then the confirmation, then restore page focus.
  finishConfirmation?.();
  openingOwner=null;
  updateSettingsStatus();
  if(owner&&kind==='opening'){
    restoreFocus(()=>[...document.querySelectorAll('[data-open-opening]')].find(e=>e.dataset.openOpening===owner.id)
      ||[...document.querySelectorAll('[data-product-focus]')].find(e=>e.dataset.productFocus==='move-'+owner.id));
  }else if(owner)focusProduct(owner.id);
}
async function productDialogAction(kind,action){
  clearError(kind+'-error');
  try{
    await action();
  }catch(error){
    if(!["action.cancelled","view.superseded"].includes(error.code))showError(error.code==='data.conflict'?I18n.present(settingsConflictKey(error)):error,kind+'-error');
  }
}
function fillProductGoal(product){
  $('product-savings-enabled').checked=product?.savings_enabled??false;
  $('settings-target-mode').value=product?.savings_target_mode==='fixed'?'fixed':'percentage';
  $('settings-target').value=(product?.savings_target_bps??3000)/100;
  $('settings-target-fixed').value=formatAmountInput(product?.savings_target_minor??50000);
  updateTargetFields();
}
function readProductGoal(previous){
  const reject=(id,key)=>{const control=$(id);control.setAttribute('aria-invalid','true');control.setAttribute('aria-describedby','badge-error');control.focus();throw localError(undefined,key);};
  for(const id of ['settings-target','settings-target-fixed'])$(id).removeAttribute('aria-invalid');
  const product={
    ...previous,savings_enabled:$('product-savings-enabled').checked,savings_target_mode:$('settings-target-mode').value
  };
  if(product.savings_enabled){
    if(product.savings_target_mode==='fixed'){
      product.savings_target_minor=parseAmount($('settings-target-fixed').value);
      if(product.savings_target_minor<=0||product.savings_target_minor>1e13)reject('settings-target-fixed','products.goal.amount_invalid');
    }else{
      const input=$('settings-target').value,match=/^(\d{1,3})(?:\.(\d{1,2}))?$/.exec(input);
      if(!match)reject('settings-target','products.goal.percentage_invalid');
      const bps=BigInt(match[1])*100n+BigInt((match[2]||'').padEnd(2,'0'));
      if(bps===0n||bps>10000n)reject('settings-target','products.goal.percentage_invalid');
      product.savings_target_bps=Number(bps);
    }
  }
  return product;
}
function openOpeningCalculator(row,owner,trigger){
  const manual=$('opening-dialog'),start=row.querySelector('.opening-date');
  if(settingsSaving||openingOwner!==owner||!manual.open||trigger.disabled)return;
  if(!start.validity.valid){
    showFieldValidation(start);
    start.focus();
    return;
  }
  captureOpeningDraft();
  const startDate=start.value;
  let request=0,proposal=null,saved=false,effectsViewed=false;
  // Close the editor before opening the calculator. Its DOM keeps the unconfirmed manual input.
  manual.close();
  const dialog=accountingModal('products.opening.calculator.title','settings.dialog_context',(body,node)=>{
    node.id='opening-calculator-dialog';
    node.dataset.modalRequestedDirection='forward';
    node.setAttribute('aria-describedby','opening-calculation-intro');
    const {consent,button:confirm,error}=consentForm(body,node,{
      key:'common.actions.confirm_changes',
      consentKey:'products.opening.confirm_effects',
      build:form=>I18n.applyHTML(form,`
      <p class="muted definitive-onboarding-copy" id="opening-calculation-intro">${I18n.html('products.opening.calculator.intro')}</p>
      <button type="button" class="secondary button-with-icon" data-reload-settings ${settingsRefreshRequired?'':'hidden'}>${actionMarkup('refresh-line',I18n.present('settings.reload.action'))}</button>
      <div class="opening-calculator-dates">
        <div class="date-field"><label for="opening-calculation-start">${I18n.html('products.opening.start_date')}</label><span class="date-input-wrap"><input id="opening-calculation-start" type="date" min="1900-01-01" max="2199-12-31" required value="${esc(startDate)}"><button type="button" class="date-picker-button" ${I18n.htmlAttribute('aria-label','common.open_calendar')}>${remixIcon('calendar-2-line')}</button></span></div>
        <div class="date-field"><label for="opening-reference-date">${I18n.html('products.opening.calculator.reference_date')}</label><span class="date-input-wrap"><input id="opening-reference-date" type="date" min="1900-01-01" max="2199-12-31" required><button type="button" class="date-picker-button" ${I18n.htmlAttribute('aria-label','common.open_calendar')}>${remixIcon('calendar-2-line')}</button></span></div>
      </div>
      <div class="opening-calculator-amount">
        <label for="opening-reference-balance"><span data-field-caption>${I18n.markup(currencyLabel('products.opening.calculator.reference_balance'))}</span><input id="opening-reference-balance" aria-describedby="opening-calculation-note" inputmode="decimal" value="${esc(formatAmountInput(0))}" required></label>
        <button type="button" class="secondary button-with-icon" id="opening-calculate-result">${actionMarkup('calculator-line',I18n.present('products.opening.calculator.calculate'))}</button>
      </div>
      <p class="sr-only" id="opening-calculation-status" role="status"></p>
      <div id="opening-result" hidden>
        <p class="opening-calculation-total"><span>${I18n.html('products.opening.calculator.result')}</span><strong data-calculated="opening_balance_minor"></strong></p>
        <details id="opening-calculation-details">
          <summary>${remixIcon('arrow-right-s-line')}<span>${I18n.html('products.opening.calculator.details')}</span></summary>
          <div class="opening-calculation-disclosure">
            <div id="opening-calculation-breakdown"></div>
            <p class="small-text" id="opening-calculation-note">${I18n.html('products.opening.calculator.note')}</p>
          </div>
        </details>
        <details id="opening-calculation-effects">
          <summary>${remixIcon('arrow-right-s-line')}<span>${I18n.html('products.opening.calculator.effects')}</span></summary>
          <div class="opening-calculation-disclosure" id="opening-calculation-effects-content"></div>
        </details>
        <p class="small-text muted" id="opening-calculation-review-hint">${I18n.html('products.opening.calculator.review_hint')}</p>
      </div>`),
      canSubmit:()=>ownsDialog()&&Boolean(proposal)&&effectsViewed&&!settingsSaving,
      submit:saveCalculation
    });
    const consentLabel=consent.closest('label');
    consentLabel.hidden=true;
    consent.disabled=true;
    error.id='opening-calculation-error';
    const periodStart=$('opening-calculation-start'),reference=$('opening-reference-date');
    const balance=$('opening-reference-balance');
    const calculate=$('opening-calculate-result'),result=$('opening-result'),status=$('opening-calculation-status');
    const breakdown=$('opening-calculation-details'),effectsDisclosure=$('opening-calculation-effects');
    const reviewHint=$('opening-calculation-review-hint');
    const incoming=text('span'),outgoing=text('span'),net=text('span');
    const opening=result.querySelector('[data-calculated=opening_balance_minor]');
    const table=summaryTable($('opening-calculation-breakdown'),I18n.present('products.opening.calculator.details'),
      ['common.fields.information','common.fields.value'],[
        [I18n.present('products.opening.calculator.incoming'),incoming],
        [I18n.present('products.opening.calculator.outgoing'),outgoing],
        [I18n.present('products.opening.calculator.net'),net]
      ],[1]);
    styleOpeningSummary(table);
    const effects=$('opening-calculation-effects-content');
    table.caption.classList.add('sr-only');
    const amounts={incoming_minor:incoming,outgoing_minor:outgoing,net_minor:net,opening_balance_minor:opening};
    for(const [field,cell] of Object.entries(amounts))cell.dataset.calculated=field;
    const alert='opening-calculation-error';
    const ownsDialog=()=>openingOwner===owner&&node.open;
    effectsDisclosure.addEventListener('toggle',()=>{
      if(!ownsDialog()||!proposal||!effectsDisclosure.open)return;
      effectsViewed=true;
      consent.disabled=false;
      consent.removeAttribute('aria-describedby');
      reviewHint.hidden=true;
    });

    function clearResult(){
      request++;
      proposal=null;
      result.hidden=true;
      breakdown.open=false;
      effectsDisclosure.open=false;
      effects.replaceChildren();
      effectsViewed=false;
      reviewHint.hidden=false;
      consent.setAttribute('aria-describedby',reviewHint.id);
      consent.checked=false;
      consent.disabled=true;
      consentLabel.hidden=true;
      confirm.disabled=true;
      status.textContent='';
      calculate.removeAttribute('aria-disabled');
    }
    function clearInputErrors(){
      for(const field of [periodStart,reference,balance]){
        field.setCustomValidity('');
        clearFieldValidation(field);
      }
      clearError(alert);
    }
    function fieldProblem(field,message){
      if(message)field.setCustomValidity(message);
      showFieldValidation(field);
      field.focus();
    }

    async function saveCalculation(){
      if(!ownsDialog()||!proposal||settingsSaving)throw failure('view.superseded');
      try{
        assertCurrent(owner);
        if(proposal.start_date!==periodStart.value||proposal.reference_date!==reference.value||proposal.input!==balance.value)
          throw failure('data.conflict');
        if(await saveOpeningBalance(owner.id,{reviewed:proposal.reviewed},proposal)&&ownsDialog()){
          saved=true;
          node.close();
          closeProductDialog('opening');
        }
      }catch(error){
        if(!ownsDialog())throw failure('view.superseded');
        clearResult();
        if(error.code==='data.conflict')error.messageKey=settingsConflictKey(error);
        throw error;
      }
    }
    confirm.id='opening-confirm-calculation';
    confirm.disabled=true;
    reference.value=new Date().toLocaleDateString('sv-SE');
    for(const field of [periodStart,reference,balance])field.addEventListener('input',()=>{
      clearResult();
      clearInputErrors();
    });
    for(const field of [periodStart,reference])
      field.nextElementSibling.addEventListener('click',()=>openNativeDate(field));
    calculate.addEventListener('click',async()=>{
      if(!ownsDialog()||calculate.hasAttribute('aria-disabled'))return;
      clearResult();
      clearInputErrors();
      for(const field of [periodStart,reference,balance]){
        if(!field.validity.valid){fieldProblem(field);return;}
      }
      if(reference.value<periodStart.value){fieldProblem(reference,t('products.opening.calculator.date_order'));return;}
      const input=balance.value;
      let referenceMinor;
      try{referenceMinor=parseAmount(input,Number.MAX_SAFE_INTEGER);}
      catch(error){fieldProblem(balance,error.message);return;}
      const body={expected_revision:owner.revision,product_id:owner.id,start_date:periodStart.value,
        reference_date:reference.value,reference_balance_minor:referenceMinor};
      const sequence=request;
      const current=()=>ownsDialog()&&request===sequence&&periodStart.value===body.start_date&&
        reference.value===body.reference_date&&balance.value===input;
      calculate.setAttribute('aria-disabled','true');
      status.textContent=t('products.opening.calculator.pending');
      try{
        assertCurrent(owner);
        const response=await read('/api/settings/opening-balance/calculate',body,owner);
        if(!current())return;
        if(response.product_id!==owner.id||response.currency_code!==native.currency_code||
            response.start_date!==body.start_date||response.reference_date!==body.reference_date)throw failure('data.conflict');
        const payload=settingsPayload({
          _operation:'openings',
          ...openingSettingsChange(owner.id,response.revision,response.start_date,response.opening_balance_minor)
        });
        const {preview}=await read('/api/settings/preview',payload,owner);
        if(!current())return;
        if(preview.revision!==response.revision||preview.currency_code!==response.currency_code)
          throw failure('data.conflict');
        if(!preview.can_save)throw failure('product.in_use');
        const [change]=preview.opening_changes;
        const previous=state.openings.find(item=>item.product_id===owner.id);
        // A no-op is omitted from the engine's list of changes. Confirm this against the same snapshot.
        const unchanged=!change&&previous?.start_date===response.start_date&&previous.amount_minor===response.opening_balance_minor;
        if(!unchanged&&(preview.opening_changes.length!==1||change.product_id!==owner.id||
            change.proposed_date!==response.start_date||change.proposed_minor!==response.opening_balance_minor))
          throw failure('data.conflict');

        for(const [field,cell] of Object.entries(amounts))I18n.applyHTML(cell,moneyMarkup(response[field]));
        const previousDate=unchanged?previous.start_date:change.previous_date;
        const previousMinor=unchanged?previous.amount_minor:change.previous_minor;
        effects.append(text('p',previousDate===null?
          I18n.join([I18n.present('common.fields.previous'),I18n.present('products.opening.unset')],' · '):
          I18n.present('products.opening.previous',{date:fmtDate(previousDate),amount:money(previousMinor)}),'small-text'));
        openingEffectsTable(effects,unchanged?
          {balance_delta_minor:0,included_transaction_ids:[],excluded_transaction_ids:[]}:change);
        proposal={...response,input,reviewed:{payload,preview}};
        result.hidden=false;
        consentLabel.hidden=false;
        status.textContent=t('products.opening.calculator.ready');
      }catch(error){
        if(!current()||error.code==='view.superseded')return;
        status.textContent='';
        if(error.field==='opening_balance_minor')fieldProblem(balance,t('products.opening.calculator.outside_limit'));
        else if(error.field==='start_date')fieldProblem(periodStart,t('validation.field_invalid'));
        else if(error.field==='reference_date')fieldProblem(reference,t('products.opening.calculator.date_order'));
        else if(error.field==='reference_balance_minor')fieldProblem(balance,message(error));
        else showError(error.code==='engine.uncertain'?failure('engine.failed'):error,alert);
      }finally{
        if(current())calculate.removeAttribute('aria-disabled');
      }
    });
  });
  dialog.addEventListener('close',()=>{
    const context=capture();
    if(saved||openingOwner!==owner||owner.profile!==context.profile||owner.generation!==context.generation||
       dialog.hasAttribute('data-modal-immediate')||document.querySelector('dialog:modal'))return;
    manual.dataset.modalRequestedDirection='back';
    manual.showModal();
    if(manual.open)trigger.focus();
  });
  $('opening-reference-date').focus();
}

function openOpeningEditor(id){
  const product=productFor(id);
  if(!product||settingsSaving)return;
  openingOwner={...capture(settingsRevision),id};
  const old=(state.openings||[]).find(o=>o.product_id===id);
  openingDraft.set(id,old?{
    enabled:true,start_date:old.start_date,amount:formatAmountInput(old.amount_minor)
  }:{
    enabled:false,start_date:'',amount:''
  });
  const value=openingDraft.get(id);
  I18n.applyHTML($('opening-dialog-fields'),`<div class="opening-row" data-opening-product="${esc(id)}">
    <p class="notice info opening-note" role="status">${I18n.html(value.enabled?'products.opening.present_note':'products.opening.absent_note')}</p>
    <label class="check-label"><input class="opening-enabled" type="checkbox" ${value.enabled?'checked':''}><span>${I18n.html('products.opening.enable')}</span></label>
    <div class="opening-fields" ${value.enabled?'':'hidden'}>
      <div class="date-field"><label for="opening-balance-date"><span data-field-caption>${I18n.html('products.opening.start_date')}</span></label><span class="date-input-wrap"><input id="opening-balance-date" class="opening-date" type="date" min="1900-01-01" max="2199-12-31" required value="${esc(value.start_date)}"><button type="button" class="date-picker-button" data-opening-calendar ${I18n.htmlAttribute('aria-label','common.open_calendar')}>${remixIcon('calendar-2-line')}</button></span></div>
      <div class="opening-amount-field date-field">
        <label for="opening-balance-amount"><span data-field-caption>${I18n.markup(currencyLabel('products.opening.balance_before_day'))}</span></label>
        <span class="date-input-wrap"><input id="opening-balance-amount" class="opening-amount" inputmode="decimal" required value="${esc(value.amount)}"><button type="button" class="date-picker-button" id="opening-calculate" ${I18n.htmlAttribute('aria-label','products.opening.calculator.open_name')} ${I18n.htmlAttribute('title','products.opening.calculator.open_name')}>${remixIcon('calculator-line')}</button></span>
      </div>
    </div></div>`);
  const row=$('opening-dialog-fields').firstElementChild,enabled=row.querySelector('.opening-enabled');
  const fields=row.querySelector('.opening-fields');
  let initialized=Boolean(old);
  const updatePresence=()=>{
    // Default only on the first activation. Later toggles preserve the editor draft.
    if(enabled.checked&&!initialized){
      row.querySelector('.opening-date').value=new Date().toLocaleDateString('sv-SE');
      row.querySelector('.opening-amount').value=formatAmountInput(0);
      initialized=true;
    }
    fields.hidden=!enabled.checked;
    for(const control of fields.querySelectorAll('input,button'))control.disabled=!enabled.checked;
    captureOpeningDraft();
  };
  enabled.addEventListener('change',()=>{
    updatePresence();
    I18n.applyText(row.querySelector('.opening-note'),enabled.checked?'products.opening.present_note':'products.opening.absent_note');
  });
  updatePresence();
  const owner=openingOwner,calculator=row.querySelector('#opening-calculate');
  calculator.addEventListener('click',()=>openOpeningCalculator(row,owner,calculator));
  $('opening-form').querySelector('[type=submit]').dataset.saveOpening=id;
  $('opening-form').querySelector('.dialog-footer [data-close-product-dialog]').dataset.cancelOpening=id;
  clearError('opening-error');
  $('opening-dialog').showModal();
  $('opening-dialog').querySelector('.opening-enabled').focus();
  updateSettingsStatus();
}
async function placeProduct(owner,groupId,beforeId){
  assertProductContext(owner);
  if(settingsSaving)throw localError(undefined,'common.saving');
  if(owner.revision!==settingsRevision)throw localError(undefined,'common.confirmation_changed');
  if(groupId&&!state.config.product_groups.some(g=>g.id===groupId))throw localError(undefined,'products.groups.invalid');
  const products=structuredClone(productsForConfig()),from=products.findIndex(p=>p.id===owner.id);
  if(from<0)throw localError(undefined,'common.confirmation_changed');
  const [item]=products.splice(from,1);
  item.group_id=groupId||null;
  let position;
  if(beforeId){
    position=products.findIndex(p=>p.id===beforeId&&(p.group_id||null)===(groupId||null));
    if(position<0)throw localError(undefined,'common.confirmation_changed');
  }
 else{
    const last=products.map((p,i)=>(p.group_id||null)===(groupId||null)?i:-1).filter(i=>i>=0).pop();
    position=last===undefined?products.length:last+1;
  }
  products.splice(position,0,item);
  await persistSettings('accounts',{
    settings_revision:owner.revision,products,accounts:products.map(p=>p.name),product_order_mode:'manual'
  });
  productExpansion.set(productGroupKey(item.group_id),true);
  renderProductCards();
  I18n.applyResolvedText($('badge-order-status'),I18n.present('products.move.saved',{
    name:item.name
  }));
  focusProduct(item.id);
}
async function placeGroup(owner,beforeId){
  assertProductContext(owner);
  if(owner.revision!==settingsRevision)throw localError(undefined,'common.confirmation_changed');
  const groups=orderedProductGroups(),from=groups.findIndex(g=>g.id===owner.id);
  if(from<0)throw localError(undefined,'products.groups.invalid');
  const [group]=groups.splice(from,1);
  let to=beforeId?groups.findIndex(g=>(g.id||'__ungrouped__')===beforeId):groups.length;
  if(to<0)throw localError(undefined,'products.groups.invalid');
  groups.splice(to,0,group);
  const position=groups.findIndex(g=>!g.id);
  await persistSettings('groups',{
    settings_revision:owner.revision,product_groups:groups.filter(g=>g.id),product_ungrouped_position:position
  });
  I18n.applyResolvedText($('badge-order-status'),I18n.present('products.move.saved',{
    name:group.id?group.name:I18n.present("products.groups.ungrouped")
  }));
  focusProduct(group.id);
}
function clearProductDrag(){
  productDrag=null;
  document.querySelectorAll('.product-drop-before,.product-drop-after,.product-drop-group').forEach(e=>e.classList.remove('product-drop-before','product-drop-after','product-drop-group'));
}
function productDropTarget(element,x,y){
  if(!productDrag)return null;
  if(productDrag.type==='group'){
    const section=element.closest('.product-section');
    if(!section)return null;
    const group=section.dataset.dropGroup||'',groups=orderedProductGroups(),at=groups.findIndex(g=>g.id===group),rect=section.querySelector('.product-section-heading').getBoundingClientRect();
    const before=y>rect.top+rect.height/2?(at+1<groups.length?(groups[at+1].id||'__ungrouped__'):''):(group||'__ungrouped__');
    return {
      element:section,before,after:y>rect.top+rect.height/2
    };
  }
  const card=element.closest('[data-drop-product]'),section=element.closest('[data-drop-group]');
  if(!section)return null;
  const group=section.dataset.dropGroup||'';
  let before='';
  let after=false;
  if(card){
    const rect=card.getBoundingClientRect();
    after=x>rect.left+rect.width/2;
    const items=productsForConfig().filter(p=>(p.group_id||'')===group),index=items.findIndex(p=>p.id===card.dataset.dropProduct);
    before=after?(items[index+1]?.id||''):card.dataset.dropProduct;
  }
  return {
    element:card||section,group,before,after
  };
}
function showProductDrop(target){
  document.querySelectorAll('.product-drop-before,.product-drop-after,.product-drop-group').forEach(e=>e.classList.remove('product-drop-before','product-drop-after','product-drop-group'));
  if(target)target.element.classList.add(productDrag?.type==='group'||target.element.matches('.product-card')?(target.after?'product-drop-after':'product-drop-before'):'product-drop-group');
}
async function finishProductDrop(target){
  const owner=productDrag;
  clearProductDrag();
  if(!owner||!target||target.before===(owner.id||'__ungrouped__'))return;
  try{
    await(owner.type==='group'?placeGroup(owner,target.before):placeProduct(owner,target.group,target.before));
  }catch(error){
    I18n.applyResolvedText($('badge-order-status'),I18n.present('products.move.failed',{
      message:error.message
    }));
    throw error;
  }
}
function productDragSource(target){
  const source=target.closest('[data-product-handle]');
  return source;
}
async function moveProductWithKeyboard(handle,key){
  const owner=productContext(handle.dataset.moveId),type=handle.dataset.productHandle;
  const groups=orderedProductGroups(),delta=key==='ArrowUp'||key==='ArrowLeft'?-1:1;
  try{
    if(type==='group'){
      if(key==='ArrowLeft'||key==='ArrowRight')return;
      const at=groups.findIndex(g=>g.id===owner.id),next=at+delta;
      if(at<0||next<0||next>=groups.length)return;
      const before=delta<0?groups[next]:(groups[at+2]||null);
      await placeGroup(owner,before?(before.id||'__ungrouped__'):'');
      I18n.applyResolvedText($('badge-order-status'),I18n.present('products.move.group_position_saved',{
        name:groups[at].name,position:next+1,count:groups.length
      }));
    }else{
      const product=productFor(owner.id);
      if(!product)throw localError(undefined,'common.confirmation_changed');
      if(key==='ArrowLeft'||key==='ArrowRight'){
        const at=groups.findIndex(g=>g.id===(product.group_id||'')),next=groups[at+delta];
        if(!next)return;
        await placeProduct(owner,next.id,'');
      }else{
        const items=productsForConfig().filter(p=>(p.group_id||null)===(product.group_id||null)),at=items.findIndex(p=>p.id===owner.id),next=at+delta;
        if(next<0||next>=items.length)return;
        await placeProduct(owner,product.group_id||'',delta<0?items[next].id:(items[at+2]?.id||''));
      }
      const updated=productFor(owner.id),items=productsForConfig().filter(p=>(p.group_id||null)===(updated.group_id||null));
      I18n.applyResolvedText($('badge-order-status'),I18n.present('products.move.position_saved',{
        name:updated.name,group:groups.find(g=>g.id===(updated.group_id||''))?.name,position:items.findIndex(p=>p.id===owner.id)+1,count:items.length
      }));
    }
  }catch(error){
    I18n.applyResolvedText($('badge-order-status'),I18n.present('products.move.failed',{
      message:error.message
    }));
    throw error;
  }
}
function productMoveOptions(handle){
  const id=handle.dataset.moveId,groups=orderedProductGroups();
  if(handle.dataset.productHandle==='group'){
    const at=groups.findIndex(g=>g.id===id);
    return [['ArrowUp','products.move.up',at<=0],['ArrowDown','products.move.down',at<0||at>=groups.length-1]];
  }
  const product=productFor(id);
  if(!product)return [];
  const items=productsForConfig().filter(p=>(p.group_id||null)===(product.group_id||null)),at=items.findIndex(p=>p.id===id),group=groups.findIndex(g=>g.id===(product.group_id||''));
  return [['ArrowUp','products.move.earlier',at<=0],['ArrowDown','products.move.later',at<0||at>=items.length-1],
  ['ArrowLeft','products.move.previous_group',group<=0],['ArrowRight','products.move.next_group',group<0||group>=groups.length-1]];
}
function closeProductMoveMenu(focusHandle=false){
  const menu=document.querySelector('.product-move-menu:not(.rule-move-menu)');
  if(!menu)return;
  const handle=menu.previousElementSibling;
  menu.remove();
  if(handle?.matches('[data-product-handle]')){
    handle.setAttribute('aria-expanded','false');
    handle.removeAttribute('aria-controls');
    if(focusHandle)handle.focus();
  }
}
function openProductMoveMenu(handle,focusKey=''){
  closeProductMoveMenu();
  const menu=document.createElement('div');
  menu.className='product-move-menu';
  menu.id='product-move-menu';
  menu.setAttribute('role','group');
  I18n.applyAttribute(menu,'aria-label','products.move.menu',{
    name:handle.dataset.productHandle==='group'&&!handle.dataset.moveId?I18n.present('products.groups.ungrouped'):handle.dataset.moveName||''
  });
  for(const [key,label,disabled] of productMoveOptions(handle)){
    const button=document.createElement('button');
    button.type='button';
    button.dataset.productMoveKey=key;
    I18n.applyResolvedText(button,I18n.present(label));
    button.disabled=disabled;
    menu.append(button);
  }
  handle.after(menu);
  handle.setAttribute('aria-expanded','true');
  handle.setAttribute('aria-controls',menu.id);
  (menu.querySelector(`[data-product-move-key="${focusKey}"]:not(:disabled)`)||menu.querySelector('button:not(:disabled)')||handle).focus();
}
function closeRuleMoveMenu(focusHandle=false){
  const menu=document.querySelector('.rule-move-menu');
  if(!menu)return;
  const handle=menu.previousElementSibling;
  menu.remove();
  if(handle?.matches('[data-rule-handle]')){
    handle.setAttribute('aria-expanded','false');
    handle.removeAttribute('aria-controls');
    if(focusHandle)handle.focus();
  }
}
function openRuleMoveMenu(handle,focusDelta=null){
  closeRuleMoveMenu();
  const row=handle.closest('.rule-row'),rows=ruleRows(),position=rows.indexOf(row);
  if(position<0||settingsSaving)return;
  const menu=document.createElement('div');
  // Reuse the product move menu's presentation, not its product-order logic.
  menu.className='product-move-menu rule-move-menu';
  menu.id='rule-move-menu';
  menu.setAttribute('role','group');
  I18n.applyAttribute(menu,'aria-label','rules.move.menu',{position:position+1});
  for(const [delta,key,disabled]of [[-1,'rules.move.up',position===0],[1,'rules.move.down',position===rows.length-1]]){
    const button=document.createElement('button');
    button.type='button';button.dataset.ruleMove=delta;
    I18n.applyResolvedText(button,I18n.present(key));button.disabled=disabled;
    menu.append(button);
  }
  handle.after(menu);handle.setAttribute('aria-expanded','true');handle.setAttribute('aria-controls',menu.id);
  (menu.querySelector('[data-rule-move="'+focusDelta+'"]:not(:disabled)')||menu.querySelector('button:not(:disabled)')||handle).focus();
}
function clearRuleDrag(){
  ruleDrag=null;
  document.querySelectorAll('.rule-drop-before,.rule-drop-after').forEach(row=>row.classList.remove('rule-drop-before','rule-drop-after'));
}
function ruleDropTarget(element,y){
  const row=element?.closest('.rule-row');
  if(!ruleDrag||!row||row===ruleDrag.row)return null;
  const rect=row.getBoundingClientRect();
  return {
    row,after:y>rect.top+rect.height/2
  };
}
function showRuleDrop(target){
  document.querySelectorAll('.rule-drop-before,.rule-drop-after').forEach(row=>row.classList.remove('rule-drop-before','rule-drop-after'));
  if(target)target.row.classList.add(target.after?'rule-drop-after':'rule-drop-before');
}
function finishRuleDrop(target){
  const drag=ruleDrag;
  clearRuleDrag();
  if(!drag||!target)return;
  const row=drag.row;
  if(drag.profile!==activeProfile||drag.revision!==settingsRevision||!ruleRows().includes(row)){
    if(row.isConnected)ruleError(row,I18n.present('rules.move.changed'));
    return;
  }
  const nodes=ruleRows().filter(other=>other!==row),to=nodes.indexOf(target.row)+(target.after?1:0);
  nodes.splice(to,0,row);
  return reorderRuleRows(nodes,row);
}
function bindSettingsEvents(){
  for(const [section,selector] of [['products','#settings-products-panel'],['categories','#settings-categories'],['rules','#settings-rules-panel'],['models','#settings-models-panel'],['interface','#settings-language']]){
    const panel=document.querySelector(selector).closest('.settings-panel'),error=text('p','','notice danger');
    error.id='settings-'+section+'-error';error.dataset.settingsError='';error.hidden=true;error.setAttribute('role','alert');
    panel.querySelector('.panel-heading').after(error);
  }
  document.addEventListener("click",event=>{
    const bar=event.target.closest(".product-section-heading");
  const toggle=event.target.closest("[data-product-group]")||(bar&&!event.target.closest("button,[role=button],[data-product-handle],.product-move-menu")?bar.querySelector("[data-product-group]"):null);
  if(toggle){
      const expanded=toggle.getAttribute("aria-expanded")!=="true";
      productExpansion.set(toggle.dataset.productGroup,expanded);
      toggle.setAttribute("aria-expanded",String(expanded));
      toggle.querySelector('svg:last-child use').setAttribute('href','/assets/arrow-right-s-line.svg');
      $(toggle.getAttribute("aria-controls")).hidden=!expanded;
    }
    const edit=event.target.closest("[data-edit-product-group]");if(edit)openGroupEditor(state.config.product_groups.find(g=>g.id===edit.dataset.editProductGroup));
  const remove=event.target.closest("[data-delete-product-group]");if(remove)guarded(async()=>{
      const group=state.config.product_groups.find(g=>g.id===remove.dataset.deleteProductGroup);if(group&&await confirmDeletion(I18n.present("products.groups.delete_question",{
        name:group.name,count:productsForConfig().filter(p=>p.group_id===group.id).length
      })))await persistSettings("groups",{
        product_groups:state.config.product_groups.filter(g=>g.id!==group.id)
      });
    });
  });
  $("new-group").addEventListener("click",()=>openGroupEditor());
  for(const id of ["cancel-group","close-group"])$(id).addEventListener("click",()=>{
    if(!settingsSaving)$("group-dialog").close();
  });
  $("group-dialog").addEventListener("cancel",event=>{
    if(settingsSaving)event.preventDefault();
  });
  $("group-form").addEventListener("submit",async event=>{
    event.preventDefault();clearError("group-error");
  const groups=structuredClone(state.config.product_groups||[]),name=$("group-name").value;
  try{
      if(editingGroupId){
        const group=groups.find(g=>g.id===editingGroupId);if(!group)throw localError(undefined,"products.groups.invalid");group.name=name;
      }
    else groups.push({
        id:null,name
      });
    await persistSettings("groups",{
        product_groups:groups,settings_revision:groupEditorOwner.revision
      });$("group-dialog").close();
    }catch(error){
      if(!["action.cancelled","view.superseded"].includes(error.code))showError(error.code==='data.conflict'?I18n.present(settingsConflictKey(error)):errorMessage(error,true),"group-error");
    }
  });
  $("badge-form").addEventListener("submit",e=>{
    e.preventDefault();saveBadge(e).catch(error=>showError(error,"badge-error"));
  });
  for(const id of ["close-badge","cancel-badge"])$(id).addEventListener("click",closeBadgeEditor);
  $("badge-dialog").addEventListener("cancel",event=>{
    event.preventDefault();closeBadgeEditor();
  });
  setupBadgeOrdering();
  const categorySearch=$('category-search');
  categorySearch.addEventListener('input',filterCategoryBadges);
  $('clear-category-search').addEventListener('click',()=>{
    categorySearch.value='';
    filterCategoryBadges();
    categorySearch.focus();
  });
  document.addEventListener("click",event=>{
  const calendar=event.target.closest("[data-opening-calendar]");if(calendar)openNativeDate(calendar.closest(".date-input-wrap").querySelector("input"));
  const addBadge=event.target.closest("[data-add-badge]");if(addBadge)openBadgeEditor(addBadge.dataset.addBadge);
  const renameBadge=event.target.closest("[data-rename-badge]");if(renameBadge)openBadgeEditor(renameBadge.dataset.renameBadge,Number(renameBadge.dataset.badgeIndex));
  const deleteBadge=event.target.closest("[data-remove-badge]");
  if(deleteBadge)guarded(()=>removeBadge(deleteBadge.dataset.removeBadge,Number(deleteBadge.dataset.badgeIndex)),deleteBadge.dataset.removeBadge);
  const nav=event.target.closest("[data-view],[data-go]");if(nav)setView(nav.dataset.view||nav.dataset.go);
  if(event.target.closest("#show-deduction-movements"))showDeductionMovements();
  const edit=event.target.closest("[data-edit]");if(edit)openEdit(edit.dataset.edit);
  const deletion=event.target.closest("[data-delete]");if(deletion)guarded(()=>openDeletion([deletion.dataset.delete]));
  const remove=event.target.closest(".remove-rule");if(remove)guarded(()=>saveRule(remove.closest(".rule-row"),true));
  const save=event.target.closest("[data-save-rule]");if(save)guarded(()=>saveRule(save.closest(".rule-row")));
  });
  $("settings-target-mode").addEventListener("change",updateTargetFields);
  $("product-savings-enabled").addEventListener("change",updateTargetFields);
  for(const dialog of document.querySelectorAll("dialog"))dialog.addEventListener("cancel",event=>{
    if(settingsSaving){
      event.preventDefault();event.stopImmediatePropagation();
    }
  });
  $("reload-settings").addEventListener("click",()=>guarded(reloadSettings));
  document.addEventListener("click",event=>{
    if(event.target.closest("[data-reload-settings]"))guarded(reloadSettings);
  });
  $("add-rule").addEventListener("click",()=>{
    const row=addRule();row.querySelector(".rule-contains").focus();
  });
  for(const type of ["input","change"])document.addEventListener(type,event=>{
    if(event.target===categorySearch)return;
    const row=event.target.closest(".rule-row");if(row){
      if(row.dataset.ruleValidationErrors)validateRuleEditor(row,false);else clearRuleErrors(row);updateRuleRows();
    }
    if(event.target.closest("#view-settings"))updateSettingsStatus();
  });
  window.addEventListener("beforeunload",event=>{
    if(hasPendingSettings()){
      event.preventDefault();event.returnValue="";
    }
  });
  $("delete-all-categories").addEventListener("click",()=>guarded(removeAllCategories,"categories"));
  for(const section of ['models','rules'])$('delete-all-'+section).addEventListener('click',()=>guarded(()=>removeAllSettingsSection(section),section));
  // System is a preference; actual languages follow in registry order, named in their own language.
  $("settings-language").replaceChildren(I18n.option("settings.interface.language_system","system"),...I18n.languages.map(language=>{
    const option=text("option",language.name);
    option.value=language.code;option.lang=language.code;
    return option;
  }));
  $("settings-language").value=I18n.preference;
  Theme?.bind($("settings-theme"),$("settings-theme-notice"),key=>I18n.present(key),null,error=>errorMessage(error,true));
  $("settings-language").addEventListener("change",()=>guarded(async()=>{
    const language=$("settings-language").value;
  if(language===I18n.preference)return;
  if(hasPendingNonRuleSettings()||document.querySelector("dialog[open]")){
      $("settings-language").value=I18n.preference;
    throw localError(undefined,"settings.language_change.pending");
    }
    if(hasPendingImport({languageChange:true})){
      $("settings-language").value=I18n.preference;
    throw localError(undefined,"settings.language_change.import_pending");
    }
    if(hasPendingSettings()){
      $('settings-language').value=I18n.preference;
    if(!await confirmRuleContextLoss())return;
    }
    try{
      await I18n.saveLanguage(language);
    }catch(error){
      $("settings-language").value=I18n.preference;throw error;
    }
    settingsBaseline=null;settingsOwner=null;
  location.reload();
  }));
  $('opening-form').addEventListener('submit',event=>{
    event.preventDefault();
    if(!openingOwner||!$('opening-dialog').open)return;
    productDialogAction('opening',async()=>{
      const owner=openingOwner,confirmation={finish:null};
      try{
        assertProductContext(owner);
        if(await saveOpeningBalance(owner.id,confirmation)&&openingOwner===owner)
          closeProductDialog('opening',confirmation.finish);
      }finally{
        // On refusal, restore the original editor with its draft and error.
        confirmation.finish?.();
      }
    });
  });
  $('opening-dialog').addEventListener('cancel',event=>{
    event.preventDefault();closeProductDialog('opening');
  });
  document.addEventListener('click',event=>{
    const close=event.target.closest('[data-close-product-dialog]');if(close)closeProductDialog(close.dataset.closeProductDialog);
 const opening=event.target.closest('[data-open-opening]');if(opening)openOpeningEditor(opening.dataset.openOpening);
  });
  document.addEventListener('dragstart',event=>{
    const handle=productDragSource(event.target);if(!handle){
      if(event.target.closest('.product-card'))event.preventDefault();return;
    }
    if(settingsSaving||productDragBlocked){
      event.preventDefault();return;
    }
    productDrag={
      ...productContext(handle.dataset.moveId),type:handle.dataset.productHandle
    };event.dataTransfer.effectAllowed='move';event.dataTransfer.setData('text/plain','pecunia-product');
  });
  document.addEventListener('dragenter',event=>{
    if(productDrag&&!productDropTarget(event.target,event.clientX,event.clientY))showProductDrop(null);
  });
  document.addEventListener('dragover',event=>{
    if(!productDrag)return;const target=productDropTarget(event.target,event.clientX,event.clientY);if(target)event.preventDefault();showProductDrop(target);
  });
  document.addEventListener('drop',event=>{
    if(!productDrag)return;event.preventDefault();guarded(()=>finishProductDrop(productDropTarget(event.target,event.clientX,event.clientY)));
  });
  document.addEventListener('dragend',clearProductDrag);
  document.addEventListener('keydown',event=>{
    const handle=productDragSource(event.target);
 if(!handle||event.target!==handle||!event.altKey||event.ctrlKey||event.metaKey||!['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(event.key))return;
 event.preventDefault();
 if(!settingsSaving&&!productDrag&&!touchProductDrag?.active&&!event.repeat)guarded(()=>moveProductWithKeyboard(handle,event.key));
  });
  document.addEventListener('click',event=>{
    const option=event.target.closest('.product-move-menu [data-product-move-key]');
 if(option){
      const handle=option.closest('.product-move-menu').previousElementSibling,type=handle.dataset.productHandle,id=handle.dataset.moveId,key=option.dataset.productMoveKey;
  if(settingsSaving||productDrag)return;
  guarded(async()=>{
        await moveProductWithKeyboard(handle,key);
   const moved=[...document.querySelectorAll('[data-product-handle]')].find(h=>h.dataset.productHandle===type&&h.dataset.moveId===id);if(moved)openProductMoveMenu(moved,key);
      });
  return;
    }
    const handle=productDragSource(event.target);
 if(handle){
      if(touchProductDrag?.active)return;if(handle.getAttribute('aria-expanded')==='true')closeProductMoveMenu();else openProductMoveMenu(handle);return;
    }
    if(!event.target.closest('.product-move-menu'))closeProductMoveMenu();
  });
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&(event.target.closest?.('.product-move-menu:not(.rule-move-menu)')||event.target.matches?.('[data-product-handle][aria-expanded="true"]'))){
      event.preventDefault();closeProductMoveMenu(true);return;
    }
    const handle=productDragSource(event.target);
 if(handle&&event.target===handle&&(event.key==='Enter'||event.key===' ')&&!event.altKey&&!event.ctrlKey&&!event.metaKey&&!event.repeat){
      event.preventDefault();if(handle.getAttribute('aria-expanded')==='true')closeProductMoveMenu();else openProductMoveMenu(handle);
    }
  });
  document.addEventListener('pointerdown',event=>{
    const handle=productDragSource(event.target);
    productDragBlocked=Boolean(event.target.closest('.product-card')&&!handle);
    if(!handle||event.pointerType!=='touch'||settingsSaving)return;
    touchProductDrag={
      handle,x:event.clientX,y:event.clientY,pointer:event.pointerId,active:false
    };handle.setPointerCapture(event.pointerId);
  });
  document.addEventListener('pointermove',event=>{
    const drag=touchProductDrag;if(!drag||drag.pointer!==event.pointerId)return;if(!drag.active&&Math.hypot(event.clientX-drag.x,event.clientY-drag.y)>8){
      drag.active=true;productDrag={
        ...productContext(drag.handle.dataset.moveId),type:drag.handle.dataset.productHandle
      };
    }
    if(drag.active){
      event.preventDefault();const element=document.elementFromPoint(event.clientX,event.clientY);showProductDrop(element?productDropTarget(element,event.clientX,event.clientY):null);
    }
  });
  document.addEventListener('pointerup',event=>{
    const drag=touchProductDrag;if(!drag||drag.pointer!==event.pointerId)return;if(drag.active){
      event.preventDefault();
      const element=document.elementFromPoint(event.clientX,event.clientY);
      guarded(()=>finishProductDrop(element?productDropTarget(element,event.clientX,event.clientY):null));
      setTimeout(()=>touchProductDrag=null,0);
    }else touchProductDrag=null;
  });
  document.addEventListener('pointercancel',()=>{
    if(touchProductDrag){
      touchProductDrag=null;clearProductDrag();
    }
  });
  document.addEventListener('click',event=>{
    const option=event.target.closest('[data-rule-move]');
    if(option){
      const handle=option.closest('.rule-move-menu').previousElementSibling;
      if(!handle||settingsSaving||ruleDrag||ruleTouchDrag?.active)return;
      const row=handle.closest('.rule-row'),delta=Number(option.dataset.ruleMove),owner=capture(settingsRevision);
      // Keep a connected focus target even if persistence rejects the move.
      closeRuleMoveMenu(true);
      guarded(async()=>{
        const moved=await moveRuleBy(row,delta);
        if(moved&&row.isConnected&&owner.profile===activeProfile&&owner.generation===capture().generation)openRuleMoveMenu(handle,delta);
      },'rules');
      return;
    }
    const handle=event.target.closest('[data-rule-handle]');
    if(handle){
      // A touch drag may end with a compatibility click; it must not open a menu.
      if(ruleDragClick&&event.detail!==0){ruleDragClick=false;return;}
      if(settingsSaving||ruleDrag||ruleTouchDrag?.active)return;
      if(handle.getAttribute('aria-expanded')==='true')closeRuleMoveMenu(true);else openRuleMoveMenu(handle);
      return;
    }
    if(!event.target.closest('.rule-move-menu'))closeRuleMoveMenu();
    const toggle=event.target.closest('[data-rule-toggle]');if(toggle)ruleExpanded(toggle.closest('.rule-row'),toggle.getAttribute('aria-expanded')!=='true');
  });
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&(event.target.closest('.rule-move-menu')||event.target.matches('[data-rule-handle][aria-expanded="true"]'))){
      event.preventDefault();closeRuleMoveMenu(true);return;
    }
    const handle=event.target.closest('[data-rule-handle]');if(handle&&event.altKey&&['ArrowUp','ArrowDown'].includes(event.key)){
      event.preventDefault();if(!settingsSaving&&!ruleDrag&&!event.repeat)moveRuleBy(handle.closest('.rule-row'),event.key==='ArrowUp'?-1:1);
    }
  });
  document.addEventListener('dragstart',event=>{
    const handle=event.target.closest('[data-rule-handle]');if(!handle)return;if(settingsSaving){
      event.preventDefault();return;
    }
    closeRuleMoveMenu();ruleDragClick=true;
    ruleDrag={
      row:handle.closest('.rule-row'),profile:activeProfile,revision:settingsRevision
    };event.dataTransfer.effectAllowed='move';event.dataTransfer.setData('text/plain','pecunia-rule');
  });
  document.addEventListener('dragover',event=>{
    if(!ruleDrag)return;const target=ruleDropTarget(event.target,event.clientY);if(target)event.preventDefault();showRuleDrop(target);
  });
  document.addEventListener('drop',event=>{
    if(!ruleDrag)return;event.preventDefault();finishRuleDrop(ruleDropTarget(event.target,event.clientY));
  });
  document.addEventListener('dragend',clearRuleDrag);
  document.addEventListener('pointerdown',event=>{
    const handle=event.target.closest('[data-rule-handle]');if(!handle)return;
    ruleDragClick=false;
    if(event.pointerType!=='touch'||settingsSaving)return;ruleTouchDrag={
      handle,x:event.clientX,y:event.clientY,pointer:event.pointerId,active:false
    };handle.setPointerCapture(event.pointerId);
  });
  document.addEventListener('pointermove',event=>{
    const drag=ruleTouchDrag;if(!drag||drag.pointer!==event.pointerId)return;if(!drag.active&&Math.hypot(event.clientX-drag.x,event.clientY-drag.y)>8){
      closeRuleMoveMenu();ruleDragClick=true;
      drag.active=true;ruleDrag={
        row:drag.handle.closest('.rule-row'),profile:activeProfile,revision:settingsRevision
      };
    }
    if(drag.active){
      event.preventDefault();showRuleDrop(ruleDropTarget(document.elementFromPoint(event.clientX,event.clientY),event.clientY));
    }
  });
  document.addEventListener('pointerup',event=>{
    const drag=ruleTouchDrag;if(!drag||drag.pointer!==event.pointerId)return;if(drag.active){
      event.preventDefault();finishRuleDrop(ruleDropTarget(document.elementFromPoint(event.clientX,event.clientY),event.clientY));
    }
    ruleTouchDrag=null;
  });
  document.addEventListener('pointercancel',()=>{
    if(ruleTouchDrag){
      ruleTouchDrag=null;clearRuleDrag();
    }
  });
}
function clearSettings() {
  closeRuleMoveMenu();
  ruleDragClick=false;
  settingsBaseline = null;
  settingsOwner = null;
  settingsProducts = [];
  settingsBadges = {
    categories: [], accounts: []
  };
  openingDraft.clear();
  categoryOrigins = [];
  $('category-search').value='';
  $('clear-category-search').hidden=true;
  $('category-search-icon').removeAttribute('hidden');
  $('category-search-delete-scope').hidden=true;
  $('delete-all-categories').removeAttribute('aria-describedby');
  $('category-search-status').textContent='';
  $('category-search-status').classList.add('sr-only');
  settingsRevision = null;
  productExpansion.clear();
  for(const error of document.querySelectorAll('[data-settings-error]')){error.textContent='';error.hidden=true;}
  badgeEdit = null;
  groupEditorOwner=null;
  settingsRefreshRequired=false;
  openingOwner = null;
  productDrag = null;
  touchProductDrag = null;
  ruleDrag = null;
  ruleTouchDrag = null;
}
export {
  readProductGoal, saveSettings, bindSettingsEvents, clearSettings, hasPendingSettings, persistSettings, renderSettings, updateSettingsStatus
};
