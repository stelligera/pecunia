import {updateStickyFooter,displayText,localError,
  notifyError,
  validateEditorText, $, accountingModal, clearError, confirmDeletion, consentForm, currentView, errorMessage, esc, field, fmtDate, formatAmountInput, guarded, heading, input, list, monetary, money, movementLabel, options, positiveAmount, productFor, productTypeLabel, productsForConfig, remixIcon, rowLine, safeMinor, showError, text, toast
}
from './ui.js';
import {
  I18n, t
}
from './i18n.js';
import {
  activeProfile, assertCurrent, capture, failure, minor, native, ordinaryPayload, present, product, read, refresh, revision, state, write
}
from './state.js';
import {generation} from './api.js';
import {
  updateMovementFields
}
from './transactions.js';
import {bindTableSort,bindTableResize} from './tables.js';
let plannedRevision=null,planMatch=null,matchCapture=null;
let plannedSort=null;
let plannedResize=null;
const matchPageSize=50;
async function savePlan(body){
  if(body.kind!=='transfer')return write('/api/plans/save',ordinaryPayload(body,true));
  const old=native.plans.find(p=>p.id===body.id),peer=old&&native.plans.find(p=>p.transfer_id===old.transfer_id&&p.id!==old.id);
  if(old&&!peer)throw failure('data.invalid');
  const payload={
    expected_revision:revision(body),operation:old?'update_transfer':'create_transfer',from_product_id:product(body.account).id,to_product_id:product(body.destination).id,
        amount_minor:minor(body.input_amount_minor,{
      positive:true
    }),out_date:body.date,in_date:body.date,out_description:body.description,in_description:body.description
  };
  if(old){
    payload.planned_id=old.id;
    if(old.amount_minor<0){
      payload.in_date=peer.date;
      payload.in_description=peer.description;
    }else{
      payload.out_date=peer.date;
      payload.out_description=peer.description;
    }
  }
  return write('/api/plans/save',payload);
}
async function candidates(body){
  const owner=capture(revision(body)),value=await read('/api/plans/candidates?planned_id='+encodeURIComponent(body.id),undefined,owner);
  if(value.revision!==owner.revision)throw failure('data.conflict');
  const box=$('definitive-match-differences');
  if(box){
    box.hidden=true;
    box.querySelector('ul').replaceChildren();
    box.querySelector('input').checked=false;
  }
  matchCapture={
    ...owner,planned:value.planned,candidates:value.candidates
  };
  return {
    ...value,planned:present(value.planned),candidates:value.candidates.map(row=>present(row))
  };
}
function decoratePlans(body,plans){
  if(!body)return;
  const counts={
    pending:0,expired:0,matched:0
  };
  const statusTones={
    pending:'info',expired:'error',matched:'verified'
  };
  [...body.rows].forEach((row,index)=>{
    const plan=plans[index];
    if(!plan)return;
    const status=plan.status;
    if(Object.hasOwn(counts,status))counts[status]++;
    const badge=row.querySelector('.planned-status');
    if(badge){
      I18n.applyResolvedText(badge,I18n.present('plans.status.'+status));
      badge.dataset.status=statusTones[status]||'info';
    }
    // Only unmatched rows have a match button; confirmation is offered only where the engine accepts it.
    const match=row.querySelector('[data-plan-match]');
    if(!match)return;
    if(partiallyMatched(plan.id)){
      // No confirm action the engine would refuse: explain and keep match/unlink available.
      const note=text('span',I18n.present('errors.plan.partial_match'),'sub-text');
      note.dataset.planPartial=plan.id;
      match.before(note);
      return;
    }
    match.before(confirmPlanButton(plan.id));
  });
  if(plans.length)I18n.applyResolvedText($('planned-summary'),I18n.join([
    ...Object.entries(counts).map(([key,count])=>I18n.present('plans.summary.count.'+key,{count})),
    ...(counts.expired?[I18n.present('plans.summary.expired_note')]:[])
  ],' · '));
}
// Same icon-only markup as the other row actions; the click is handled by the delegated planned-body listener.
function confirmPlanButton(id){
  const label=I18n.present('plans.confirm.title'),button=text('button','','icon-button');
  button.type='button';
  I18n.applyAttributes(button,{title:label,'aria-label':label});
  button.dataset.planConfirm=id;
  I18n.applyHTML(button,remixIcon('checkbox-circle-line'));
  return button;
}
// A planned transfer whose other side is still matched (unmatching affects one side only) cannot be confirmed as a whole:
// the engine refuses it. Decided from the native statuses of the two sides, never from dates, amounts or error text.
function partiallyMatched(id){
  const plans=native?.plans||[],plan=plans.find(row=>row.id===id);
  if(!plan||plan.kind!=='transfer'||plan.status==='matched')return false;
  return plans.some(row=>row.transfer_id===plan.transfer_id&&row.id!==plan.id&&row.status==='matched');
}
function openPlanConfirm(id){
  const snapshot=native,plan=snapshot.plans.find(row=>row.id===id);
  if(!plan||plan.status==='matched')throw failure('plan.gone');
  if(partiallyMatched(id))throw failure('plan.partial_match');
  const owner=capture(),transfer=plan.kind==='transfer',peer=transfer?snapshot.plans.find(row=>row.transfer_id===plan.transfer_id&&row.id!==plan.id):null;
  if(transfer&&!peer)throw failure('plan.data_missing');
  accountingModal('plans.confirm.title','plans.dialog_context',(parent,dialog)=>{
    parent.append(text('p',I18n.present('plans.confirm.intro'),'notice info'),text('p',I18n.present('plans.confirm.double_warning'),'notice warning'));
    heading(parent,'plans.confirm.planned_values');list(parent,[rowLine(present(plan)),...(peer?[rowLine(present(peer))]:[])]);
        const split=peer&&peer.date!==plan.date,date=input('date','actual_date',false),amount=input('text','actual_amount',false);
        date.value=split?'':plan.date;
        date.min='1900-01-01';
        date.max=snapshot.as_of_date;
        amount.inputMode='decimal';
        amount.value=formatAmountInput(plan.amount_minor<0?-plan.amount_minor:plan.amount_minor);
        if(split)parent.append(text('p',I18n.present('plans.confirm.transfer_dates_differ'),'notice warning'));
        let controls;const comparison=text('ul','','profile-management-list');comparison.id='definitive-plan-actual-comparison';comparison.setAttribute('aria-live','polite');
        const actual=()=>{
      if(!date.value)throw failure('plan.actual_date_choose');if(date.value>native.as_of_date)throw failure('plan.actual_date_future');return {
        date:date.value,size:minor(positiveAmount(amount.value),{
          positive:true
        })
      };
    };
        const update=()=>{
      if(controls)controls.consent.checked=false;let value;try{
        value=actual();comparison.replaceChildren(text('li',I18n.present('plans.confirm.common_date_line',{
          date:fmtDate(value.date)
        })),text('li',I18n.present('plans.confirm.amount_difference',{
          planned:money(plan.amount_minor),actual:money(plan.amount_minor<0?-value.size:value.size)
        })));
      }catch(error){
        comparison.replaceChildren(text('li',errorMessage(error,true)));
      }
      if(controls)controls.button.disabled=true;
    };
        controls=consentForm(parent,dialog,{
      key:'plans.confirm.title',consentKey:'plans.confirm.not_recorded_consent',build:form=>{
        heading(form,'plans.confirm.actual_values');
        form.append(field(split?'plans.confirm.common_date':'plans.confirm.actual_date',date),field(transfer?'plans.confirm.transferred_amount':'plans.confirm.actual_amount',amount,{currency:monetary.currency_code}),comparison);
          heading(form,'plans.confirm.effects');
          list(form,[...(transfer?[I18n.present('plans.confirm.effect_transfer'),I18n.present('plans.confirm.effect_atomic')]:[]),I18n.present('plans.confirm.effect_matched')]);
      },submit:async()=>{
        assertCurrent(owner);const value=actual();await write('/api/plans/confirm',{
          expected_revision:owner.revision,operation:transfer?'transfer':'ordinary',planned_id:plan.id,date:value.date,amount_minor:transfer||plan.amount_minor>0?value.size:-value.size,description:plan.description
        });await refresh();
      }
    });
        date.addEventListener('input',update);amount.addEventListener('input',update);update();
  });
}
function renderForecastStatus(){
  const forecast=state.forecast,enabled=Boolean(forecast?.enabled);
  document.body.classList.toggle("forecast-active",enabled);
  I18n.applyResolvedText($("forecast-note"),enabled?I18n.present("plans.projection_as_of",{
    date:(fmtDate(forecast.as_of))
  }):"");
  $("forecast-note").hidden=!enabled;
  const suppressed=forecast?.suppressed?.length||0,ambiguous=forecast?.ambiguous?.length||0;
  $("forecast-warning").hidden=!enabled||!suppressed&&!ambiguous;
  I18n.applyResolvedText($("forecast-warning"),I18n.join([
    suppressed?I18n.present("plans.suggestions.unique_count",{
    count:(suppressed)
  }):"",
    ambiguous?I18n.present("plans.suggestions.ambiguous_count",{
    count:(ambiguous)
  }):""
  ].filter(Boolean)," "));
}
function requirePlanning(){
  if(!state.capabilities?.planning)throw localError(undefined,"plans.restart_and_reload");
}
function renderPlans(){
  const plans=plannedSort?plannedSort.sort(state.planned||[]):state.planned||[],today=state.forecast?.today||new Date().toLocaleDateString("sv-SE");
  const pending=plans.filter(p=>!p.transaction_id),overdue=pending.filter(p=>p.date<today).length;
  I18n.applyResolvedText($("planned-summary"),plans.length?I18n.present("plans.summary.counts",{
    pending:(pending.length),expired:(overdue),matched:I18n.present("plans.match.matched_count",{
      count:plans.length-pending.length
    })
  }):"");
  $("planned-summary").hidden=!plans.length;
  I18n.applyHTML($("planned-body"),plans.length?plans.map(p=>{
    const matches=state.plan_candidates?.[p.id]||[],linked=Boolean(p.transaction_id);
    const status=linked?I18n.present("plans.status.matched_label"):matches.length?I18n.present("plans.status.needs_matching"):p.date<today?I18n.present("plans.status.date_passed"):I18n.present("plans.status.planned");
    const statusTone=linked?"verified":matches.length?"warning":p.date<today?"error":"info";
    return `<tr><td class="date-cell">${fmtDate(p.date)}</td><td><span class="planned-description">${esc(p.description)}</span><span class="sub-text">${I18n.markup(p.category||I18n.present("categories.uncategorised"))} · ${I18n.markup(movementLabel(p,true))}</span></td><td>${esc(p.account)}</td><td class="number ${p.amount_minor>0?"income":""}">${money(p.amount_minor)}</td><td><span class="planned-status status-badge" data-status="${statusTone}">${I18n.markup(status)}</span></td><td><div class="planned-actions">${linked?`<button type="button" class="icon-button" ${I18n.htmlAttribute("title","plans.unmatch.title")} ${I18n.htmlAttribute("aria-label","plans.unmatch.title")} data-plan-unlink="${esc(p.id)}">${remixIcon("exchange-line")}</button>`:`<button type="button" class="icon-button action-edit" ${I18n.htmlAttribute("title","common.actions.edit")} ${I18n.htmlAttribute("aria-label","common.actions.edit")} data-plan-edit="${esc(p.id)}">${remixIcon("edit-line")}</button><button type="button" class="icon-button" ${I18n.htmlAttribute("title","plans.match.title")} ${I18n.htmlAttribute("aria-label","plans.match.title")} data-plan-match="${esc(p.id)}">${remixIcon("exchange-line")}</button>${matches.length?`<button type="button" class="icon-button" ${I18n.htmlAttribute("title","plans.match.keep_separate")} ${I18n.htmlAttribute("aria-label","plans.match.keep_separate")} data-plan-distinct="${esc(p.id)}">${remixIcon("list-check-2")}</button>`:""}`}<button type="button" class="icon-button danger-text" ${I18n.htmlAttribute("title","common.actions.delete")} ${I18n.htmlAttribute("aria-label","common.actions.delete")} data-plan-delete="${esc(p.id)}">${remixIcon("delete-bin-line")}</button></div></td></tr>`;
  }).join(""):`<tr><td colspan="6"><div class="chart-empty">${I18n.html("plans.list.empty")}</div></td></tr>`);
  decoratePlans($("planned-body"),plans);   // Use the engine statuses to keep matching and confirmation separate.
  plannedResize?.render();

}
function openPlan(id=""){
  plannedRevision=state.data_revision;
  requirePlanning();
  const plan=(state.planned||[]).find(p=>p.id===id);
  if(id&&!plan)throw localError(undefined,"plans.editor.not_found");
  if(plan?.transaction_id)throw localError(undefined,"plans.unmatch.first");
  I18n.applyResolvedText($("planned-title"),plan?I18n.present("plans.editor.edit_title"):I18n.present("plans.editor.new_title"));
  $("planned-id").value=plan?.id||"";
  $("planned-date").value=plan?.date||new Date().toLocaleDateString("sv-SE");
  $("planned-amount").value=plan?formatAmountInput(Math.abs(plan.amount_minor)):"";
  I18n.applyHTML($("planned-product"),productsForConfig().map(p=>`<option value="${esc(p.id)}"${p.id===plan?.product_id?" selected":""}>${esc(p.name)} · ${esc(productTypeLabel(p.type))}</option>`).join(""));
  I18n.applyHTML($("planned-category"),options(state.config.categories,I18n.present("categories.uncategorised"),plan?.category||""));
  $("planned-kind").value=plan?.kind||"expense";
  $("planned-description").value=plan?.description||"";
  $("planned-suggestions").checked=plan?Boolean(plan.suggest_matches??true):true;
  const pair=plan?.paired_id?(state.planned||[]).find(p=>p.id===plan.paired_id):null;
  if(plan?.kind==="transfer"&&plan.amount_minor>0&&pair)$("planned-product").value=pair.product_id;
  I18n.applyHTML($("planned-destination"),options(productsForConfig().map(p=>p.id),I18n.present("transactions.editor.choose_destination"),plan?.amount_minor>0?plan.product_id:pair?.product_id||""));
  // Product option labels are names, values remain stable IDs.

  for(const option of $("planned-destination").options||[])if(option.value)option.textContent=productFor(option.value)?.name||option.value;
  updateMovementFields("planned");
  clearError("planned-error");
  $("planned-dialog").showModal();
}
async function savePlanned(event){
  event.preventDefault();
  const submitter=event.submitter||$("planned-form").querySelector("[type=submit]");
  if(submitter.disabled)return;
  clearError("planned-error");
  if(submitter)submitter.disabled=true;
  try{
    validateEditorText($("planned-description"));
    requirePlanning();
    if(!state.capabilities?.unsigned_manual_amounts)throw localError(undefined,"transactions.editor.restart_required");
    if($("planned-kind").value==="transfer"&&$("planned-product").value===$("planned-destination").value)throw localError(undefined,"transactions.editor.distinct_products");
    await savePlan({
      ...({
        expected_revision:plannedRevision
      }),id:$("planned-id").value||null,date:$("planned-date").value,
      input_amount_minor:positiveAmount($("planned-amount").value),destination:$("planned-kind").value==="transfer"?$("planned-destination").value:null,account:$("planned-product").value,
      category:$("planned-category").value,kind:$("planned-kind").value,description:$("planned-description").value,suggest_matches:$("planned-suggestions").checked
    });
    $("planned-dialog").close();
    await refresh();
    toast(I18n.present("plans.editor.saved"),'success');
  }catch(error){
    showError(error,"planned-error");
  }finally{
    if(submitter)submitter.disabled=false;
  }
}
function matchSearchText(value){
  return String(value).normalize("NFD").replace(/[\u0300-\u036f]/g,"").toLocaleLowerCase(I18n.locale);
}
function matchAmount(value){
  const text=money(value);
  return text.includes(monetary.currency_code)?text:text+" · "+monetary.currency_code;
}
function matchChoiceText(entry){
  return I18n.present("plans.match.choice",{
    index:entry.index+1,date:fmtDate(entry.row.date),amount:matchAmount(entry.row.amount_minor),description:entry.row.description
  });
}
function updatePlanMatchSelection(){
  if(!planMatch)return;
  const selected=planMatch.rows.find(entry=>entry.row.id===$("planned-match-transaction").value);
  $("planned-match-selected").classList.toggle("success",Boolean(selected));
  I18n.applyResolvedText($("planned-match-selected"),selected?I18n.present("plans.match.selected",{
    choice:matchChoiceText(selected)
  }):I18n.present("plans.match.none_selected"));
  $("planned-match-save").disabled=planMatch.busy||!selected;
}
function renderPlanMatchResults(){
  if(!planMatch)return;
  const terms=matchSearchText($("planned-match-search").value).trim().split(/\s+/).filter(Boolean);
  const rows=planMatch.rows.filter(entry=>terms.every(term=>entry.search.includes(term)));
  const pages=Math.max(1,Math.ceil(rows.length/matchPageSize));
  planMatch.page=Math.min(planMatch.page,pages-1);
  const start=planMatch.page*matchPageSize,selected=$("planned-match-transaction").value;
  I18n.applyHTML($("planned-match-results"),rows.length?rows.slice(start,start+matchPageSize).map(entry=>
    `<label class="match-option"><input type="radio" name="planned-match-choice" data-match-id="${esc(entry.row.id)}" value="${esc(entry.row.id)}" ${selected===entry.row.id?"checked":""}><span><strong>${esc(entry.row.description)}</strong><span>${esc(fmtDate(entry.row.date))} · ${esc(matchAmount(entry.row.amount_minor))}</span><small>${I18n.html("plans.match.index",{index:entry.index+1})}${entry.suggested?" · "+I18n.html("plans.match.suggested"):""}</small></span></label>`).join(""):`<p class="small-text muted">${I18n.html("plans.match.no_results")}</p>`);
  I18n.applyResolvedText($("planned-match-results-status"),I18n.present("plans.match.results_range",{
    first:rows.length?start+1:0,last:Math.min(start+matchPageSize,rows.length),count:rows.length
  }));
  $("planned-match-previous").disabled=planMatch.busy||!planMatch.page;
  $("planned-match-next").disabled=planMatch.busy||planMatch.page>=pages-1;
  updatePlanMatchSelection();
}
function closePlanMatch(force=false){
  if(planMatch?.busy&&!force)return;
  const trigger=planMatch?.trigger;
  planMatch=null;
  $("planned-match-dialog").close();
  if(trigger?.isConnected)trigger.focus();
}
async function openPlanMatch(id){
  if(planMatch?.busy)return;
  requirePlanning();
  const plan=(state.planned||[]).find(p=>p.id===id);
  if(!plan||plan.transaction_id)throw localError(undefined,"plans.match.not_available");
  const used=new Set((state.planned||[]).map(p=>p.transaction_id).filter(Boolean));
  const today=state.forecast?.today||new Date().toLocaleDateString("sv-SE"),suggested=state.plan_candidates?.[id]||[];
  const baseProfile=activeProfile,baseRevision=state.data_revision;
  const nativeCandidates=await candidates({
    id,expected_revision:baseRevision
  });
  if(baseProfile!==activeProfile||baseRevision!==state.data_revision)return;
  const rows=nativeCandidates?nativeCandidates.candidates:state.rows.filter(r=>!used.has(r.id)&&r.product_id===plan.product_id&&r.kind===plan.kind&&
    (r.amount_minor>0)===(plan.amount_minor>0)&&r.date<=today)
    .sort((a,b)=>Number(suggested.includes(b.id))-Number(suggested.includes(a.id))||b.date.localeCompare(a.date));
  $("close-planned-match").disabled=false;
  $("planned-match-form").querySelectorAll("input,button").forEach(control=>control.disabled=false);
  $("planned-match-id").value=id;
  $("planned-match-description").textContent=`${fmtDate(plan.date)} · ${plan.description} · ${matchAmount(plan.amount_minor)} · ${plan.account}`;
  planMatch={
    profile:activeProfile,library:generation,revision:baseRevision,trigger:document.activeElement,busy:false,page:0,rows:rows.map((row,index)=>({
      row,index,suggested:suggested.includes(row.id),search:matchSearchText([row.description,row.date,fmtDate(row.date),money(row.amount_minor),formatAmountInput(row.amount_minor),formatAmountInput(row.amount_minor).replace(",","."),monetary.currency_code].join(" "))
    }))
  };
  I18n.applyAttribute($("planned-match-search"),"aria-label","plans.match.search_with_currency",{
    currency:monetary.currency_code
  });
  $("planned-match-transaction").value="";
  $("planned-match-search").value="";
  renderPlanMatchResults();
  I18n.applyResolvedText($("planned-match-note"),rows.length?"":I18n.present("plans.match.import_actual_first"));
  clearError("planned-match-error");
  $("planned-match-dialog").showModal();
  updateStickyFooter($("planned-match-form"));
  $("planned-match-search").focus();
}
async function savePlanMatch(event){
  event.preventDefault();
  clearError("planned-match-error");
  const owner=planMatch;
  if(!owner||owner.busy)return;
  if(owner.profile!==activeProfile||owner.library!==generation){
    showError(I18n.present("common.confirmation_changed"),"planned-match-error");
    return;
  }
  const submitter=event.submitter;
  if(submitter)submitter.disabled=true;
  owner.busy=true;
  $("close-planned-match").disabled=true;
  $("planned-match-form").querySelectorAll("input,button").forEach(control=>control.disabled=true);
  try{
    const id=$("planned-match-id").value,transaction_id=$("planned-match-transaction").value;
    if(!owner.rows.some(entry=>entry.row.id===transaction_id))throw localError(undefined,"plans.match.select_actual");
    await linkPlan({
      id,transaction_id,...({
        expected_revision:owner.revision,accept_differences:$("engine-match-accept")?.checked===true
      })
    });
    if(planMatch!==owner)return;
    owner.busy=false;
    closePlanMatch();
    await refresh();
    toast(I18n.present("plans.match.done"),'success');
    if(currentView==="dashboard"&&!document.querySelector("dialog[open]"))[...$("planned-body").querySelectorAll("[data-plan-edit]")].find(button=>button.dataset.planEdit===id)?.focus();
  }catch(error){
    if(planMatch===owner)showError(error,"planned-match-error");
  }
  finally{
    owner.busy=false;
    if(!planMatch||planMatch===owner){
      $("close-planned-match").disabled=false;
      $("planned-match-form").querySelectorAll("input,button").forEach(control=>control.disabled=false);
      if(submitter)submitter.disabled=false;
      if(planMatch===owner)renderPlanMatchResults();
    }
  }
}
function bindPlansEvents(){
  plannedResize=bindTableResize($('planned-body').closest('table'),{
    rows:()=>state.planned||[],equal:[['amount','status']],
    values:{
      date:row=>fmtDate(row.date),
      description:row=>[row.description,(row.category||I18n.present('categories.uncategorised').text)+' · '+movementLabel(row,true).text],
      product:row=>row.account,
      amount:row=>money(row.amount_minor),
      status:row=>I18n.present('plans.status.'+row.status).text
    }
  });
  plannedSort=bindTableSort($('planned-body').closest('table'),{
    date:{value:row=>row.date},
    description:{value:row=>row.description,text:true},
    product:{value:row=>row.account,text:true},
    amount:{value:row=>BigInt(safeMinor(row.amount_minor))},
    status:{value:row=>I18n.present('plans.status.'+row.status).text,text:true}
  },renderPlans);
  const run=callback=>event=>{
    Promise.resolve().then(()=>callback(event)).catch(error=>{
      if(!['action.cancelled','view.superseded'].includes(error.code))notifyError(error);
    });
  };
  $('planned-body')?.addEventListener('click',run(event=>{
    const target=event.target.closest('[data-plan-confirm]');if(target)openPlanConfirm(target.dataset.planConfirm);
  }));
  const form=$('planned-match-form');
  if(form){
    const box=text('div','','definitive-form');
    box.id='definitive-match-differences';
    box.hidden=true;
    // The explicit match guard owns this error message; native required would intercept submission first.
    const lines=text('ul','','profile-management-list'),accept=input('checkbox','accept_differences',false);
    accept.id='engine-match-accept';
    box.append(text('p',I18n.present('plans.match.differences'),'notice warning'),lines,field('plans.match.accept_differences',accept));
    $('planned-match-note').before(box);
    $('planned-match-results').addEventListener('change',event=>{
      if(!planMatch||planMatch.busy||!event.target.matches('[data-match-id]'))return;
      $('planned-match-transaction').value=event.target.value;
      updatePlanMatchSelection();
      accept.checked=false;const row=matchCapture?.candidates.find(row=>row.id===$('planned-match-transaction').value),plan=matchCapture?.planned;
          const differences=row&&plan?[row.date!==plan.date&&I18n.present('plans.match.date_difference',{
        planned:fmtDate(plan.date),actual:fmtDate(row.date)
      }),row.amount_minor!==plan.amount_minor&&I18n.present('plans.match.amount_difference',{
        planned:money(plan.amount_minor),actual:money(row.amount_minor)
      })].filter(Boolean):[];
          lines.replaceChildren(...differences.map(line=>text('li',line)));box.hidden=!differences.length;
    });
    form.addEventListener('submit',event=>{
      if(!box.hidden&&!accept.checked){
        event.preventDefault();event.stopImmediatePropagation();const error=$('planned-match-error');I18n.applyResolvedText(error,I18n.present('plans.match.accept_required'));error.hidden=false;
      }
    },true);
  }
  $("planned-match-search").addEventListener("input",()=>{
    if(planMatch&&!planMatch.busy){
      planMatch.page=0;renderPlanMatchResults();
    }
  });
  $("planned-match-search").addEventListener("keydown",event=>{
    if(event.key==="ArrowDown"){
      const first=$("planned-match-results").querySelector("input");if(first){
        event.preventDefault();first.focus();
      }
    }
    if(event.key==="Enter")event.preventDefault();
  });
  $("planned-match-form").addEventListener("keydown",event=>{
    if(event.key==="Enter"&&!event.target.matches("button"))event.preventDefault();
  });
  for(const [id,offset] of [["planned-match-previous",-1],["planned-match-next",1]])$(id).addEventListener("click",()=>{
    if(!planMatch||planMatch.busy)return;planMatch.page+=offset;renderPlanMatchResults();$("planned-match-results").querySelector("input")?.focus();
  });
  $("new-plan").addEventListener("click",()=>guarded(()=>openPlan()));
  $("planned-form").addEventListener("submit",savePlanned);
  $("planned-match-form").addEventListener("submit",savePlanMatch);
  $("close-planned").addEventListener("click",()=>$("planned-dialog").close());
  $("close-planned-match").addEventListener("click",()=>closePlanMatch());
  $("planned-match-dialog").addEventListener("cancel",event=>{
    event.preventDefault();closePlanMatch();
  });
  $("planned-match-dialog").addEventListener("keydown",event=>{
    if(event.key==="Escape"){
      event.preventDefault();closePlanMatch();
    }
  },true);
  $("planned-match-dialog").addEventListener("close",()=>{
    if(!$("planned-match-dialog").open)planMatch=null;
  });
  $("planned-body").addEventListener("click",event=>guarded(async()=>{
    const button=event.target.closest("[data-plan-edit],[data-plan-delete],[data-plan-match],[data-plan-unlink],[data-plan-distinct]");
  if(!button)return;
  const data=button.dataset,expected_revision=state.data_revision;
  if(data.planEdit!==undefined)return openPlan(data.planEdit);
  if(data.planMatch!==undefined)return openPlanMatch(data.planMatch);
  if(data.planDistinct!==undefined){
      await savePlan({
        id:data.planDistinct,suggest_matches:false
      });
    }else if(data.planDelete!==undefined){
      const plan=(state.planned||[]).find(p=>p.id===data.planDelete);
    if(!(await confirmDeletion(I18n.join([I18n.present("plans.delete.question"),...(plan?.paired_id?[I18n.present("plans.delete.one_side")]:[])],"\n\n"))))return;
    await deletePlan({
        id:data.planDelete,...({
          expected_revision
        })
      });
    }else if(data.planUnlink!==undefined){
      if(!await confirmDeletion(I18n.present("plans.unmatch.description"),{
        title:I18n.present("common.confirm_title"),label:I18n.present("common.actions.confirm_changes")
      }))return;
    await linkPlan({
        id:data.planUnlink,transaction_id:null,...({
          expected_revision
        })
      });
    }
    await refresh();
  }));
}
async function deletePlan(body) {
  return write('/api/plans/delete', {
    expected_revision: revision(body), planned_id: body.id
  });
}
async function linkPlan(body) {
  const expected_revision = revision(body);
  if (body.transaction_id === null) return write('/api/plans/unmatch', {
    expected_revision, planned_id: body.id
  });
  if (!matchCapture || matchCapture.planned.id !== body.id) throw failure('data.conflict');
  assertCurrent(matchCapture);
  if (!matchCapture.candidates.some(row => row.id === body.transaction_id)) throw failure('data.invalid');
  const accept = body.accept_differences ?? Boolean($('engine-match-accept')?.checked);
  if (typeof accept !== 'boolean') throw failure('data.invalid');
  return write('/api/plans/match', {
    expected_revision, planned_id: body.id, transaction_id: body.transaction_id, accept_differences: accept
  });
}
function clearPlans() {
  plannedSort?.clear();
  plannedResize?.clear();
  plannedRevision = null;
  planMatch = null;
  matchCapture = null;
  const differences = $('definitive-match-differences');
  if (differences) {
    differences.hidden = true;
    differences.querySelector('ul').replaceChildren();
    differences.querySelector('input').checked = false;
  }
}
export {
  savePlan, candidates, linkPlan, bindPlansEvents, clearPlans, renderForecastStatus, renderPlans
};
