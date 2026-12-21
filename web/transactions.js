import {updateStickyFooter,displayText,localError,
  notifyError,
  validateEditorText, $, accountingModal, actionMarkup, ask, clearError, clearFieldValidation, showFieldValidation, consentForm, effectRows, esc, fmtDate, formatAmountInput, formatMinor, guarded, hasFiscalDeduction, list, money, movementLabel, parseAmount, positiveAmount, productTypeLabel, productSupports, productTypes, productsForConfig, remixIcon, rowLine, safeMinor, setView, showError, summaryTable, text, toast
}
from './ui.js';
import {I18n,
  t
}
from './i18n.js';
import {
  UNGROUPED_SCOPE, assertCurrent, capture, failure, hasLinkedPlan, minor, native, ordinaryPayload, present, product, read, refresh, revision, rows, state, write
}
from './state.js';
import {generation} from './api.js';
import {bindTableSort,bindTableResize} from './tables.js';
// Bulk selection.
let bulkActive=false;
let bulkSelection=new Set();
// Incremented by every selection change and every bulk preview request; a late
// preview response opens its consent dialog only if it is still the latest one.
let bulkSequence=0;
// Transaction list and movement editor.
let page=0;
let filtered=[];
let transactionView=null;
let transactionSort=null;
let transactionResize=null;
let movementEditor=null;
let searchTimer=null;
async function saveMovement(body){
  if(body.kind!=='transfer'){
    const payload=ordinaryPayload(body),old=native.movements.find(row=>row.id===body.id);
    if(old?.matched_planned_id&&(old.product_id!==payload.product_id||old.kind!==payload.kind)){
      const owner=capture(payload.expected_revision);
      await ask('common.actions.confirm_changes','transactions.dialog_context',parent=>parent.append(text('p',I18n.present('errors.movement.plan_match_conflict'),'notice warning')),'transactions.editor.drop_plan_match');
      assertCurrent(owner);
      payload.drop_plan_match=true;
    }
    return write('/api/transactions/save',payload);
  }
  const expected_revision=revision(body),amount_minor=minor(body.input_amount_minor,{
    positive:true
  });
  const from=product(body.account).id,to=product(body.destination).id,old=native.movements.find(r=>r.id===body.id);
  if(!old)return write('/api/transfers/save',{
    expected_revision,operation:'create',from_product_id:from,to_product_id:to,amount_minor,date:body.date,description:body.description,note:body.note||''
  });
  if(old.kind!=='transfer'||!old.transfer_id)throw failure('engine.transfer_combined');
  const peer=native.movements.find(r=>r.id===old.transfer_peer_id);
  if(!peer)throw failure('data.invalid');
  const out=old.transfer_leg==='out'?old:peer,incoming=old.transfer_leg==='in'?old:peer;
  const detailChanged=old.date!==body.date||old.description!==body.description||old.note!==(body.note||'')||amount_minor!==(old.amount_minor<0?-old.amount_minor:old.amount_minor);
  const changedFrom=from!==out.product_id,changedTo=to!==incoming.product_id;
  if(changedFrom||changedTo){
    if(from===incoming.product_id&&to===out.product_id){
      if(detailChanged)throw failure('engine.transfer_combined');
      return write('/api/transfers/save',{
        expected_revision,operation:'reverse',transfer_id:old.transfer_id
      });
    }
    if(changedFrom&&changedTo)throw failure('engine.transfer_combined');
    if(detailChanged){
      const leg=old.transfer_leg;
      return write('/api/transfers/save',{
        expected_revision,operation:'update',transfer_id:old.transfer_id,
        leg:changedFrom?'out':'in',new_product_id:changedFrom?from:to,
        amount_minor,[leg+'_date']:body.date,[leg+'_description']:body.description,[leg+'_note']:body.note||''
      });
    }
    return write('/api/transfers/save',{
      expected_revision,operation:'change_product',transfer_id:old.transfer_id,leg:changedFrom?'out':'in',new_product_id:changedFrom?from:to
    });
  }
  const leg=old.transfer_leg;
  return write('/api/transfers/save',{
    expected_revision,operation:'update',transfer_id:old.transfer_id,amount_minor,[leg+'_date']:body.date,[leg+'_description']:body.description,[leg+'_note']:body.note||''
  });
}
async function openDeletion(ids,bulkRequest=null){
  const opening=movementEditor;
  const owner=capture(),result=await read('/api/transactions/delete/preview',{
    ids:[...ids]
  },owner),effects=result.preview;
  // The selection changed, or a newer bulk preview was requested, while this one loaded.
  if(bulkRequest!==null&&bulkRequest!==bulkSequence)throw failure('view.superseded');
  if(opening&&!isOpenEditor(opening))throw failure("view.superseded");
  if(effects.revision!==owner.revision)throw failure('data.conflict');
  const selected=effects.movements_to_delete.map(row=>row.id);
  accountingModal('transactions.bulk.delete_selected','transactions.dialog_context',(parent,dialog)=>{
    dialog.classList.replace('modal-standard','modal-large');
    dialog.classList.add('batch-deletion-dialog');
    effectRows(parent,effects,{showType:true,headingKey:'transactions.delete.to_delete_count'});consentForm(parent,dialog,{
      key:'transactions.bulk.delete_selected',consentKey:'transactions.delete.consent',destructive:true,submit:async()=>{
        assertCurrent(owner);await write('/api/transactions/delete/confirm',{
          expected_revision:effects.revision,as_of_date:effects.as_of_date,ids:selected
        });
        if(isOpenEditor(opening))$("edit-dialog").close();
        await refresh();
      }
    });
  });
}
function transferLinkIssue(rows=selectedRows()){
  if(rows.length!==2)return 'transfer.link_select_two';
  if(rows.some(row=>row.transfer_id||row.transfer_pair_id||row.matched_planned_id||hasLinkedPlan(row.id)))return 'transfer.link_already_linked';
  if(rows[0].product_id===rows[1].product_id)return 'transfer.link_products';
  if(!rows.every(row=>Number.isSafeInteger(row.amount_minor))||rows[0].amount_minor===0||rows[1].amount_minor===0||(rows[0].amount_minor>0)===(rows[1].amount_minor>0))return 'transfer.link_signs';
  if(rows[0].amount_minor!==-rows[1].amount_minor)return 'transfer.link_amounts';
  return null;
}
function openLink(){
  const rows=selectedRows(),issue=transferLinkIssue(rows);
  if(issue)throw failure(issue);
  const owner=capture(),ids=rows.map(row=>row.id);
  accountingModal('transactions.link.title','transactions.dialog_context',(parent,dialog)=>{
    list(parent,rows.map(rowLine));consentForm(parent,dialog,{
      key:'transactions.link.confirm',consentKey:'common.actions.confirm_changes',submit:async()=>{
        assertCurrent(owner);await write('/api/transfers/link',{
          expected_revision:owner.revision,a_id:ids[0],b_id:ids[1]
        });await refresh();
      }
    });
  });
}
function openUnlink(rows){
  const opening=movementEditor;
  const transfers=new Set(rows.map(row=>row.transfer_id));
  if(rows.length===0||transfers.size!==1||transfers.has(null)||transfers.has(undefined))throw failure('transfer.unlink_mixed');
  const transfer_id=rows[0].transfer_id,owner=capture(),sides=native.movements.filter(row=>row.transfer_id===transfer_id);
  accountingModal('transactions.unlink.title','transactions.dialog_context',(parent,dialog)=>{
    dialog.classList.replace('modal-standard','modal-large');
    parent.append(text('p',I18n.present('transactions.unlink.intro')));
    // The columns of the counterparts kept by a deletion: each side becomes an ordinary movement of its sign.
    const table=summaryTable(parent,I18n.present('transactions.unlink.movements'),
      ['common.fields.date','common.fields.description','common.fields.product','common.fields.type','common.fields.amount'],
      sides.map(row=>{
        const shown=present(row);
        return [fmtDate(shown.date),shown.description||shown.id,shown.account||'',
          I18n.present(row.amount_minor<0?'transactions.kinds.expense':'transactions.kinds.income'),money(shown.amount_minor)];
      }),[4]);
    table.closest('.summary-table').classList.add('transfer-unlink-table');table.caption.classList.add('sr-only');
    parent.append(text('p',I18n.present('transactions.unlink.categories_restored')));
        if(sides.length===2)parent.append(text('p',I18n.present('transactions.unlink.balances_unchanged',{
      first:product(sides[0].product_id).name,second:product(sides[1].product_id).name
    }),'notice info'));
        consentForm(parent,dialog,{
      key:'transactions.unlink.confirm',consentKey:'common.actions.confirm_changes',submit:async()=>{
        assertCurrent(owner);await write('/api/transfers/unlink',{
          expected_revision:owner.revision,transfer_id
        });
        if(isOpenEditor(opening))$("edit-dialog").close();
        await refresh();
      }
    });
  });
}
function renderTransactionFilters(){
  const scopes=[{id:'',name:I18n.present('dashboard.filters.all_products')}];
  for(const group of state.config.product_groups||[])scopes.push({id:'group:'+group.id,name:I18n.present('transactions.filters.group_scope',{name:group.name})});
  if(state.config.products.some(product=>product.group_id===null))scopes.push({id:'ungrouped',name:I18n.present('products.groups.ungrouped')});
  for(const product of state.config.products)scopes.push({id:'product:'+product.id,name:product.name});
  const categories=[{id:'',name:I18n.present('dashboard.filters.all_categories')},...native.settings.categories];
  for(const [id,choices] of [['filter-account',scopes],['filter-category',categories]]){
    const select=$(id),previous=select.value;
    select.replaceChildren(...choices.map(choice=>{
      const option=new Option('',choice.id);
      I18n.applyResolvedText(option,choice.name);
      return option;
    }));
    // Retain unavailable identities as an explicit empty filter, never broaden to all rows.
    if(previous&&!choices.some(choice=>choice.id===previous))select.append(I18n.option('transactions.filters.unavailable',previous));
    select.value=previous;
  }
}
function matchesProductScope(row){
  const scope=$("filter-account").value;
  if(!scope)return true;
  const product=state.config.products.find(product=>product.id===row.product_id);
  if(!product)return false;
  if(scope==='ungrouped')return product.group_id===null;
  if(scope.startsWith('group:'))return product.group_id===scope.slice(6);
  return scope==='product:'+product.id;
}
// A date filter applies only a valid day. Incomplete or impossible text already reads as "" (no bound), and a day
// outside the field's bounds is not applied either; the field shows why when focus leaves it.
function filterDate(id){
  const field=$(id);
  return field.validity.valid?field.value:"";
}
// One filter predicate for actual and planned rows. A plan has no note and no deduction, so "Tax deductions only"
// never keeps it.
function rowFilter(){
  // Search folds case with the default Unicode mapping: the same results in every UI language.
  const search=$("filter-search").value.toLowerCase(),from=filterDate("filter-from"),to=filterDate("filter-to");
  return r=>(!search||[r.description,r.note,r.raw_description].some(t=>t.toLowerCase().includes(search)))&&matchesProductScope(r)&&(!$("filter-category").value||r.category_id===$("filter-category").value)&&(!$("filter-kind").value||r.kind===$("filter-kind").value)&&(!from||r.date>=from)&&(!to||r.date<=to)&&(!$("filter-deduction").checked||hasFiscalDeduction(r))&&(!$("filter-unclassified").checked||(!r.category&&r.kind!=="transfer"));
}
// Actual movements only: totals, bulk actions, export and print use this list and never see a plan.
function getFiltered(){
  return state.rows.filter(rowFilter());
}
// With "Include planned transactions" checked, the plans the engine reports as pending. Matched plans are already
// represented by their actual movement and expired plans stay on the Dashboard; no date is compared here.
// `is_planned` marks the record type for rendering and actions; identifiers alone never tell the two lists apart.
function getFilteredPlans(){
  if(!$("filter-include-planned").checked)return [];
  return (state.planned||[]).filter(plan=>plan.status==="pending").filter(rowFilter()).map(plan=>({...plan,is_planned:true}));
}
// Default order: newest day first; on one day the actual movements, then the plans, each in engine order
// (movements arrive newest first, plans oldest first). Array sort is stable, so equal days keep that order.
function combineRows(actual,planned){
  if(!planned.length)return actual;
  return [...actual,...[...planned].reverse()].sort((a,b)=>a.date<b.date?1:a.date>b.date?-1:0);
}
function transactionViewKey(){
  return JSON.stringify(["filter-search","filter-account","filter-category","filter-kind","filter-from","filter-to"].map(id=>$(id).value).concat($("filter-unclassified").checked,$("filter-deduction").checked,$("filter-include-planned").checked));
}
function filteredTotals(rows){
  const totals={
    income:0n,expenses:0n,fiscal_deduction_minor:0n
  };
  for(const row of rows){
    safeMinor(row.amount_minor);
    const amount=BigInt(row.amount_minor);
    if(row.kind==='income'||row.kind==='transfer'&&amount>0n)totals.income+=amount;
    if(row.kind==='expense'||row.kind==='transfer'&&amount<0n)totals.expenses-=amount;
    if(hasFiscalDeduction(row)){
      safeMinor(row.fiscal_deduction_minor);
      totals.fiscal_deduction_minor+=BigInt(row.fiscal_deduction_minor);
    }
  }
  return totals;
}
// Summary totals of the view. Without plans they are the actual totals unchanged. With plans, income and net
// expenses add the pending planned rows of the whole filtered result (every page) by the same rules, so transfers
// and refunds count as they do for actual movements; tax deductions remain those of actual movements only.
function viewTotals(actual,planned){
  const totals=filteredTotals(actual);
  if(!planned.length)return totals;
  const plannedTotals=filteredTotals(planned);
  return {...totals,income:totals.income+plannedTotals.income,expenses:totals.expenses+plannedTotals.expenses};
}
function currentTransactionView(reuse){
  const key=transactionViewKey(),products=productsForConfig(),types=productTypes();
  const v=transactionView;
  if(!reuse||!v||v.state!==state||v.rows!==state.rows||v.length!==state.rows.length||v.products!==products||v.types!==types||v.key!==key){
    const actual=getFiltered(),planned=getFilteredPlans();
    transactionView={
      state,rows:state.rows,length:state.rows.length,products,types,key,actual,planned,
      filtered:combineRows(actual,planned),summary:viewTotals(actual,planned)
    };
  }
  return transactionView;
}
function transactionCategoryMarkup(row){
  if(row.kind==="transfer"){
    return `<span class="muted" aria-hidden="true">-</span><span class="sr-only">${I18n.html("transactions.list.category_not_applicable")}</span>`;
  }
  return `<span class="category-pill ${!row.category?"unclassified":""}">${I18n.markup(row.category||I18n.present("categories.uncategorised"))}</span>`;
}
function actualRowMarkup(r){
  return `<tr><td class="bulk-cell" ${bulkActive?"":"hidden"}><input type="checkbox" data-bulk-id="${esc(r.id)}" ${bulkSelection.has(r.id)?"checked":""} ${I18n.htmlAttribute("aria-label","transactions.bulk.select_row",{date:fmtDate(r.date),description:r.description})}></td><td class="date-cell">${fmtDate(r.date)}</td><td class="desc"><span class="description-text">${esc(r.description)}</span>${(r.note||"")?`<span class="sub-text">${esc((r.note||""))}</span>`:""}${hasFiscalDeduction(r)?`<span class="deduction-badge">${I18n.html("transactions.list.deductions_title",{amount:(money(r.fiscal_deduction_minor))})}</span>`:""}</td><td>${transactionCategoryMarkup(r)}</td><td><span class="kind-label">${esc(r.account)}</span></td><td><span class="kind-label">${I18n.markup(movementLabel(r,true))}</span></td><td class="number ${r.amount_minor>0?"income":""}">${money(r.amount_minor)}</td><td><div class="movement-actions"><button type="button" class="icon-button action-edit" ${I18n.htmlAttribute("title","transactions.editor.edit_title")} ${I18n.htmlAttribute("aria-label","transactions.list.edit_dated",{date:(fmtDate(r.date))})} data-edit="${esc(r.id)}">${remixIcon("edit-line")}</button><button type="button" class="icon-button danger-text" ${I18n.htmlAttribute("title","transactions.editor.delete")} ${I18n.htmlAttribute("aria-label","transactions.list.delete_dated",{date:(fmtDate(r.date))})} data-delete="${esc(r.id)}">${remixIcon("delete-bin-line")}</button></div></td></tr>`;
}
// A plan row: same columns, no bulk checkbox, the textual "Planned" badge and the plan actions. Its buttons carry
// data-plan-edit/data-plan-delete, never data-edit/data-delete, so the actual-movement handlers cannot receive a plan
// identifier (a plan and a movement may share one). plans.js handles these buttons as on the Dashboard.
function plannedRowMarkup(r){
  return `<tr data-planned-row><td class="bulk-cell" ${bulkActive?"":"hidden"}></td><td class="date-cell">${fmtDate(r.date)}</td><td class="desc"><span class="description-text">${esc(r.description)}</span><span class="status-badge planned-row-badge" data-status="info" ${I18n.htmlAttribute("title","transactions.list.planned_hint")}><span aria-hidden="true">${I18n.html("plans.status.planned")}</span><span class="sr-only">${I18n.html("transactions.list.planned_hint")}</span></span></td><td>${transactionCategoryMarkup(r)}</td><td><span class="kind-label">${esc(r.account)}</span></td><td><span class="kind-label">${I18n.markup(movementLabel(r,true))}</span></td><td class="number ${r.amount_minor>0?"income":""}">${money(r.amount_minor)}</td><td><div class="movement-actions"><button type="button" class="icon-button action-edit" ${I18n.htmlAttribute("title","plans.editor.edit_title")} ${I18n.htmlAttribute("aria-label","transactions.list.edit_planned_dated",{date:(fmtDate(r.date))})} data-plan-edit="${esc(r.id)}">${remixIcon("edit-line")}</button><button type="button" class="icon-button danger-text" ${I18n.htmlAttribute("title","common.actions.delete")} ${I18n.htmlAttribute("aria-label","transactions.list.delete_planned_dated",{date:(fmtDate(r.date))})} data-plan-delete="${esc(r.id)}">${remixIcon("delete-bin-line")}</button></div></td></tr>`;
}
function renderTransactions(options={
}){
  const includePlanned=$("filter-include-planned").checked;
  const noteKey=includePlanned?'transactions.filters.combined_note':'transactions.filters.actual_only';
  let note=$("transactions-actual-note");
  if(!note){
    note=text('p',I18n.present(noteKey),'muted small-text');
    note.id='transactions-actual-note';
    $("view-transactions").querySelector('.filter-panel').before(note);
  }
  I18n.applyResolvedText(note,I18n.present(noteKey));
  const view=currentTransactionView(options.reuse===true);
  filtered=transactionSort?transactionSort.sort(view.filtered):view.filtered;
  const pages=Math.max(1,Math.ceil(filtered.length/50));
  page=Math.min(page,pages-1);
  const emptyMessage=$("filter-unclassified").checked
    ?I18n.join([$("filter-deduction").checked?I18n.present("transactions.list.empty_uncategorised_deductions"):I18n.present("transactions.list.empty_uncategorised"),I18n.present("transactions.list.change_filters")]," ")
    :$("filter-deduction").checked?I18n.present("transactions.list.empty_deductions")
    :I18n.present("transactions.list.empty");
  // The count and the totals cover the whole filtered result, every page; with plans included the count also says
  // how many of the rows are planned ("none" when no plan matches the filters).
  const s=view.summary,amounts={
    income:(formatMinor(s.income)),expenses:(formatMinor(s.expenses)),deductions:(formatMinor(s.fiscal_deduction_minor))
  };
  const summary=includePlanned
    ?I18n.present("transactions.list.totals_with_planned",{...amounts,count:(view.filtered.length),
      planned:view.planned.length?I18n.present("transactions.list.planned_count",{count:view.planned.length}):I18n.present("transactions.list.planned_count_none")})
    :I18n.present("transactions.list.totals",{...amounts,count:(view.actual.length)});
  I18n.applyResolvedText($("filtered-summary"),summary);
  I18n.applyHTML($("transactions-body"),filtered.length?filtered.slice(page*50,(page+1)*50).map(r=>r.is_planned?plannedRowMarkup(r):actualRowMarkup(r)).join(""):'<tr><td colspan="8"><div class="chart-empty">'+I18n.markup(emptyMessage)+'</div></td></tr>');
  I18n.applyResolvedText($("page-label"),I18n.present("common.pagination.page_of",{
    page:(page+1),total:(pages)
  }));
  if(!filtered.length)$("transactions-body").querySelector("td").colSpan=bulkActive?8:7;
  $("previous-page").disabled=page===0;
  $("next-page").disabled=page>=pages-1;
  renderBulkControls();
  transactionResize?.render();
}
function requirePlanning(){
  if(!state.capabilities?.planning)throw localError(undefined,"plans.restart_and_reload");
}
function openEdit(id){
  openMovementEditor(state.rows.find(row=>row.id===id),false);
}
function openPlannedEdit(id=""){
  requirePlanning();
  const plan=state.planned.find(row=>row.id===id);
  if(id&&!plan)throw localError(undefined,"plans.editor.not_found");
  if(plan?.transaction_id)throw localError(undefined,"plans.unmatch.first");
  openMovementEditor(plan,true);
}
function openMovementEditor(record,planned){
  const dialog=$("edit-dialog");
  if(dialog.open)return;
  const products=productsForConfig();
  if(!record&&!products.length)throw localError(undefined,"transactions.editor.product_required");
  const opening={id:record?.id||"",planned,owner:capture(),saving:false};
  movementEditor=opening;
  clearMovementValidation();
  const form=$("edit-form"), mode=$("edit-planned");
  $("edit-mode-field").hidden=Boolean(record)||!state.capabilities?.planning;
  mode.disabled=$("edit-mode-field").hidden;
  form.querySelector("[type=submit]").disabled=false;
  $("edit-id").value=opening.id;
  $("edit-date").value=record?.date||new Date().toLocaleDateString("sv-SE");
  $("edit-amount").value=record?formatAmountInput(Math.abs(record.amount_minor)):"";
  $("edit-kind").value=record?.kind||"expense";
  $("edit-description").value=record?.description||"";
  const pairId=record?.paired_id||record?.transfer_pair_id;
  const pair=(planned?state.planned:state.rows).find(row=>row.id===pairId);
  const incoming=record?.kind==="transfer"&&record.amount_minor>0;
  setMovementOptions(incoming&&pair?pair.product_id:record?.product_id||products[0]?.id,
    incoming?record.product_id:pair?.product_id||"",record?.category_id||"uncategorised");
  applyMovementMode();
  $("edit-note").value=planned?"":record?.note||"";
  $("edit-deduction-enabled").checked=!planned&&Boolean(record&&hasFiscalDeduction(record));
  $("edit-deduction-amount").value=!planned&&record?.fiscal_deduction_enabled?formatAmountInput(record.fiscal_deduction_minor):"";
  $("delete-movement").hidden=planned||!record;
  $("unlink-movement").hidden=planned||!(record?.kind==="transfer"&&(record.transfer_id||record.transfer_pair_id));
  $("delete-movement").disabled=false;
  $("unlink-movement").disabled=false;
  const provenance=$("edit-provenance");
  provenance.open=false;
  provenance.hidden=planned||!record;
  const source=$("edit-source-details");
  source.replaceChildren();
  if(!planned&&record)I18n.applyResolvedText(source,I18n.join([record.source_file?I18n.present("transactions.source.file",{
    file:record.source_file
  }):"",sourceLocation(record.source_row,true)].filter(Boolean),"\n"));

  updateMovementFields();
  dialog.showModal();
  if(!dialog.open){movementEditor=null;return;}
  updateStickyFooter(form);
  if(!planned&&record?.import_batch_id){
    // Use the authoritative batch name and discard a read for a closed or replaced editor.
    guarded(async()=>{
      let result;
      try{result=await read('/api/imports',undefined,opening.owner);}
      catch(error){if(!isOpenEditor(opening))return;throw error;}
      if(!isOpenEditor(opening))return;
      const batch=result.batches.find(batch=>batch.id===record.import_batch_id);
      if(!batch)throw failure('data.conflict');
      I18n.applyResolvedText(source,I18n.join([I18n.present('transactions.source.file',{file:batch.file_name}),
        sourceLocation(batch.sheet_name?batch.sheet_name+':'+record.source_row:record.source_row,true)],'\n'));
    });
  }
}
function isOpenEditor(opening){
  return Boolean(opening&&movementEditor===opening&&$("edit-dialog").open);
}
function clearMovementValidation(){
  clearError("edit-error");
  const status=$("edit-selection-status");
  status.replaceChildren();
  status.classList.add("sr-only");
  for(const field of $("edit-form").elements){
    clearFieldValidation(field);
    if(field.getAttribute("aria-describedby")==="edit-error"){
      field.removeAttribute("aria-describedby");
      field.removeAttribute("aria-invalid");
    }
  }
}
function setMovementOptions(account,destination,category){
  const products=productsForConfig(), planned=movementEditor.planned;
  const origin=$("edit-account"), target=$("edit-destination"), classification=$("edit-category");
  const emptyProduct=I18n.option("common.fields.product","");
  emptyProduct.disabled=true;
  emptyProduct.hidden=true;
  origin.replaceChildren(emptyProduct,...products.map(p=>new Option(planned?p.name+" · "+productTypeLabel(p.type):p.name,p.id)));
  target.replaceChildren(I18n.option("transactions.editor.choose_destination",""),...products.map(p=>new Option(p.name,p.id)));
  classification.replaceChildren(I18n.option("categories.uncategorised","uncategorised"),
    ...native.settings.categories.map(item=>new Option(item.name,item.id)));
  origin.value=account||"";
  target.value=products.some(p=>p.id===destination)?destination:"";
  classification.value=category;
  const categoryUnavailable=!classification.value;
  if(categoryUnavailable){
    // Choosing Uncategorised remains valid, but losing a selection requires a new choice.
    const emptyCategory=I18n.option("common.fields.category","");
    emptyCategory.disabled=true;
    emptyCategory.hidden=true;
    classification.prepend(emptyCategory);
    classification.value="";
  }
  return Boolean((account&&!origin.value)||(destination&&!target.value)||(category&&categoryUnavailable));
}
function applyMovementMode(){
  const {planned,id}=movementEditor;
  $("edit-form").toggleAttribute("data-planned",planned);
  $("edit-planned").checked=planned;
  $("edit-note-field").hidden=planned;
  $("edit-note").disabled=planned;
  I18n.applyAttributes($("edit-amount"),{title:planned?{text:"",language:null}:"validation.amount_positive"});
  I18n.applyText($("edit-title"),planned?(id?"plans.editor.edit_title":"plans.editor.new_title"):
    (id?"transactions.editor.edit_title":"transactions.editor.new_title"));
  I18n.applyText($("edit-context"),planned?"plans.dialog_context":"transactions.dialog_context");
  I18n.applyText($("edit-intro"),planned?"plans.editor.intro":"transactions.editor.intro");
  I18n.applyText($("edit-date-label"),planned?"plans.fields.planned_date":"common.fields.date");
  I18n.applyText($("edit-save-label"),planned?(id?"plans.editor.save":"plans.editor.save_new"):
    (id?"transactions.editor.save":"common.actions.save"));
}
function changeMovementMode(){
  const opening=movementEditor, mode=$("edit-planned");
  if(!isOpenEditor(opening)||opening.id||opening.saving||mode.disabled)return;
  opening.planned=mode.checked;
  clearMovementValidation();
  const lostSelection=setMovementOptions($("edit-account").value,$("edit-destination").value,$("edit-category").value);
  $("edit-note").value="";
  $("edit-deduction-enabled").checked=false;
  $("edit-deduction-amount").value="";
  applyMovementMode();
  updateMovementFields();
  if(lostSelection){
    const status=$("edit-selection-status");
    status.classList.remove("sr-only");
    I18n.applyText(status,"transactions.editor.selection_unavailable");
  }
  updateStickyFooter($("edit-form"));
}
function updateMovementFields(){
  const kind=$("edit-kind"), origin=$("edit-account"), destination=$("edit-destination"), category=$("edit-category");
  const transfer=kind.value==="transfer", grid=kind.closest(".form-grid");
  if(!grid.classList.contains("preview-movement-fields")||grid.classList.contains("preview-transfer-fields")!==transfer){
    const typeField=kind.closest("label"), productField=origin.closest("label"), targetField=destination.closest("label");
    const date=$("edit-date").closest(".date-field"), amount=$("edit-amount").closest("label");
    if(transfer)typeField.after(productField,targetField,date,amount);
    else {
      typeField.after(productField,date,amount,category.closest("label"));
      category.closest("label").after(targetField);
    }
    grid.classList.add("preview-movement-fields");
    grid.classList.toggle("preview-transfer-fields",transfer);
  }
  I18n.applyText($("edit-product-label"),kind.value==="income"?"transactions.editor.destination_product":"transactions.editor.source_product");
  category.closest("label").hidden=transfer;
  category.disabled=transfer;
  category.required=!transfer&&!category.value;
  $("edit-destination-field").hidden=!transfer;
  destination.disabled=!transfer;
  destination.required=transfer;
  if(transfer&&destination.value===origin.value)destination.value="";
  for(const option of destination.options)option.disabled=transfer&&option.value!==""&&option.value===origin.value;
  updateDeductionFields();
}
function sourceLocation(value,withLanguage=false){
  if(!value){const shown=I18n.present('transactions.source.manual');return withLanguage?shown:shown.text;}
  const match=String(value).match(/^(.*):(\d+)$/);
  if(!match)return withLanguage?{text:String(value),language:null}:value;
  const shown=I18n.present('transactions.source.sheet_row',{sheet:match[1],row:match[2]});
  return withLanguage?shown:shown.text;
}
function updateDeductionFields(){
  const applicable=!movementEditor.planned&&$("edit-kind").value==="expense";
  $("edit-deduction-enabled").closest(".deduction-fields").hidden=!applicable;
  let outgoing=false;
  try{
    outgoing=applicable&&productSupports($("edit-account").value,"supports_deductions")&&positiveAmount($("edit-amount").value)>0;
  }catch{
  }
  $("edit-deduction-enabled").disabled=!outgoing;
  if(!outgoing)$("edit-deduction-enabled").checked=false;
  const enabled=$("edit-deduction-enabled").checked;
  $("edit-deduction-amount").disabled=!enabled;
  $("edit-deduction-amount").required=enabled;
  $("copy-deduction-amount").disabled=!enabled;
}
function copyDeductionAmount(){
  if($("copy-deduction-amount").disabled)return;
  const amount=BigInt(Math.abs(parseAmount($("edit-amount").value)));
  $("edit-deduction-amount").value=formatAmountInput(Number(amount));
}
function deductionEditValues(){
  const fiscal_deduction_enabled=$("edit-deduction-enabled").checked;
  const fiscal_deduction_minor=fiscal_deduction_enabled?parseAmount($("edit-deduction-amount").value):0;
  if(fiscal_deduction_enabled&&fiscal_deduction_minor<=0)throw localError(undefined,"transactions.editor.deduction_positive");
  return {
    fiscal_deduction_enabled,fiscal_deduction_minor
  };
}
function resetMovementFilters({render=true}={}){
  clearTimeout(searchTimer);
  searchTimer=null;
  for(const id of ["filter-search","filter-account","filter-category","filter-kind","filter-from","filter-to"])$(id).value="";
  for(const id of ["filter-from","filter-to"])clearFieldValidation($(id));
  $("filter-unclassified").checked=false;
  $("filter-deduction").checked=false;
  clearBulkSelection(false,{render});
  page=0;
}
function showCategoryMovements(categoryId,snapshot){
  if(snapshot!==native)return;
  resetMovementFilters();
  // The list shows the scenario the Dashboard shows: its pending plans only when the Dashboard includes them.
  $("filter-include-planned").checked=snapshot.include_planned===true;
  setMovementPeriod(snapshot.year,snapshot.month);
  $("filter-kind").value='expense';
  $("filter-category").value=categoryId;
  $("filter-unclassified").checked=!categoryId;
  $("filter-account").value=snapshot.group_id===UNGROUPED_SCOPE?'ungrouped':snapshot.group_id?'group:'+snapshot.group_id:'';
  setView('transactions');
  $("filter-category").focus();
}
function setMovementPeriod(year,month){
  const period=`${year}-${String(month).padStart(2,"0")}`;
  $("filter-from").value=month?`${period}-01`:`${year}-01-01`;
  $("filter-to").value=month?`${period}-${String(new Date(year,month,0).getDate()).padStart(2,"0")}`:`${year}-12-31`;
}
function showDeductionMovements(){
  resetMovementFilters();
  setMovementPeriod(native.year,native.month);
  $("filter-unclassified").checked=false;
  $("filter-deduction").checked=true;
  page=0;
  setView("transactions");
}
async function saveEdit(event,savePlan){
  event.preventDefault();
  const opening=movementEditor;
  if(!isOpenEditor(opening)||opening.saving)return;
  const {planned,owner,id}=opening;
  const button=$("edit-form").querySelector("[type=submit]"),mode=$("edit-planned");
  clearMovementValidation();
  opening.saving=true;
  button.disabled=true;
  mode.disabled=true;
  $("delete-movement").disabled=true;
  $("unlink-movement").disabled=true;
  let refused=false;
  try{
    validateEditorText($("edit-description"),planned?null:$("edit-note"));
    if(planned)requirePlanning();
    if(!state.capabilities?.unsigned_manual_amounts)throw localError(undefined,"transactions.editor.restart_required");
    const kind=$("edit-kind").value,account=$("edit-account").value;
    const destination=kind==="transfer"?$("edit-destination").value:null;
    if(destination===account)throw localError(undefined,"transactions.editor.distinct_products");
    const category=$("edit-category").value;
    const fields={
      expected_revision:owner.revision,date:$("edit-date").value,
      input_amount_minor:positiveAmount($("edit-amount").value),destination,account,
      category:kind==="transfer"||category==="uncategorised"?"":category,kind,description:$("edit-description").value
    };
    if(planned){
      await savePlan({...fields,id:id||null});
    }else{
      const old=state.rows.find(row=>row.id===id);
      if(!state.capabilities?.fiscal_deductions&&($("edit-deduction-enabled").checked||old?.fiscal_deduction_enabled))
        throw localError(undefined,"transactions.editor.deduction_restart_required");
      try{
        await saveMovement({...fields,id,note:$("edit-note").value,...deductionEditValues()});
      }catch(error){
        // A conflict without a message is the local revision check. The transport names
        // every refusal of a sent write, including a potentially uncertain earlier outcome.
        if(error.code==="data.conflict"&&!error.messageKey)error.messageKey="transactions.editor.stale_draft";
        throw error;
      }
    }
    if(isOpenEditor(opening))$("edit-dialog").close();
    await refresh(owner.profile);
    if(owner.generation!==generation)return;
    toast(I18n.present(planned?"plans.editor.saved":"transactions.editor.saved"),'success');
  }catch(error){
    if(["view.superseded","action.cancelled"].includes(error.code))return;
    if(isOpenEditor(opening)){
      refused=true;
      if(!error.reported)showError(error,"edit-error");
    }else if(!error.reported&&owner.generation===generation&&native?.profile.id===owner.profile){
      // A late outcome belongs to the submitted write, not to the next draft's alert.
      toast(error,"error",{owner:null,persistent:true});
    }
  }finally{
    opening.saving=false;
    if(isOpenEditor(opening)){
      button.disabled=false;
      mode.disabled=$("edit-mode-field").hidden;
      $("delete-movement").disabled=false;
      $("unlink-movement").disabled=false;
      // Preserve focus chosen while saving and recover the browser's fallback to body.
      if(refused&&document.activeElement===document.body)button.focus();
    }
  }
}
function updateTransactionFilters(){
  clearTimeout(searchTimer);
  searchTimer=null;
  clearBulkSelection();
  page=0;
  renderTransactions();
}
function flushSearch(){
  if(searchTimer===null)return false;
  updateTransactionFilters();
  return true;
}
function goToPageAfterSearch(requested){
  const pages=Math.max(1,Math.ceil(filtered.length/50));
  page=Math.max(0,Math.min(requested,pages-1));
  renderTransactions({
    reuse:true
  });
  if(page!==requested)toast(I18n.present("transactions.search.page_unavailable",{
    page:page+1,pages
  }),'info');
}
function selectAfterSearch(id){
  // Only an actual movement can be selected: a plan may share the identifier.
  const index=filtered.findIndex(row=>!row.is_planned&&row.id===id);
  if(index<0){
    toast(I18n.present("transactions.search.row_not_in_results"),'info');
    return;
  }
  bulkSelection.add(id);
  page=Math.floor(index/50);
  renderTransactions({
    reuse:true
  });
}
function invalidateBulkPreview(){
  bulkSequence++;
}
function clearBulkSelection(notify=true,{render=true}={}){
  const had=bulkSelection.size;
  bulkSelection.clear();
  invalidateBulkPreview();
  if(render)renderBulkControls();
  if(had&&notify)toast(I18n.present("transactions.bulk.selection_cleared"),'info');
}
function renderBulkControls(){
  $("bulk-selection-bar").hidden=!bulkActive;
  $("bulk-select-column").hidden=!bulkActive;
  I18n.applyHTML($("toggle-bulk"),actionMarkup("list-check-2",I18n.present(bulkActive?"transactions.bulk.finish":"transactions.bulk.select")));
  I18n.applyResolvedText($("bulk-selection-count"),I18n.present("transactions.bulk.selected_count",{
    count:bulkSelection.size
  }));
  $("bulk-preview").disabled=!bulkSelection.size;
  {
    const link=$("bulk-link-transfer");
    const issue=bulkSelection.size===2?transferLinkIssue():"transfer.link_select_two";
    link.hidden=!bulkActive;
    link.disabled=!bulkActive||Boolean(issue);
    I18n.applyAttributes(link,{title:issue?displayText({code:issue}):{text:"",language:null}});
    const unlink=$("bulk-unlink-transfer"),transfers=[...bulkSelection].some(id=>state.rows.find(row=>row.id===id)?.kind==="transfer");
    unlink.hidden=!bulkActive;
    unlink.disabled=!bulkActive||!transfers;
    I18n.applyAttributes(unlink,{title:transfers?{text:"",language:null}:I18n.present("transactions.unlink.select_pair")});
  }
  // Plan rows have no checkbox: "Select this page" covers the actual movements of the page only.
  const visible=filtered.slice(page*50,(page+1)*50).filter(r=>!r.is_planned),count=visible.filter(r=>bulkSelection.has(r.id)).length;
  $("bulk-select-page").checked=Boolean(visible.length)&&count===visible.length;
  $("bulk-select-page").indeterminate=count>0&&count<visible.length;
  $("bulk-select-page").disabled=!visible.length;
}
function bindTransactionsEvents(savePlan){
  transactionResize=bindTableResize($('transactions-body').closest('table'),{
    rows:()=>filtered,fixed:{0:38},equal:[['date','actions'],['kind','amount']],
    shares:{description:1,category:1,product:1},
    values:{
      date:row=>fmtDate(row.date),
      description:row=>[row.description,row.note||'',row.is_planned?I18n.present('plans.status.planned').text:hasFiscalDeduction(row)
        ?I18n.present('transactions.list.deductions_title',{amount:money(row.fiscal_deduction_minor)}).text:''],
      category:row=>row.kind==='transfer'?'-':row.category||I18n.present('categories.uncategorised').text,
      product:row=>row.account,
      kind:row=>movementLabel(row,true).text,
      amount:row=>money(row.amount_minor)
    }
  });
  transactionSort=bindTableSort($('transactions-body').closest('table'),{
    date:{value:row=>row.date},
    description:{value:row=>row.description,text:true},
    category:{value:row=>row.category,text:true,group:row=>row.kind==='transfer'?2:row.category?0:1},
    product:{value:row=>row.account,text:true},
    kind:{value:row=>movementLabel(row,true).text,text:true},
    amount:{value:row=>BigInt(safeMinor(row.amount_minor))}
  },()=>{
    flushSearch();
    page=0;
    renderTransactions({reuse:true});
  });
  const run=callback=>event=>{
    Promise.resolve().then(()=>callback(event)).catch(error=>{
      if(!['action.cancelled','view.superseded'].includes(error.code))notifyError(error);
    });
  };
  $('bulk-link-transfer')?.addEventListener('click',run(openLink));
  $('bulk-unlink-transfer')?.addEventListener('click',run(()=>openUnlink(selectedRows())));
  $('unlink-movement')?.addEventListener('click',run(()=>openUnlink(rows().filter(row=>row.id===$('edit-id').value))));
  for(const id of ["edit-kind","edit-account","edit-destination","edit-date"]){
    $(id).addEventListener("change",updateMovementFields);
  }
  $("edit-amount").addEventListener("input",updateMovementFields);
  $("edit-planned").addEventListener("change",changeMovementMode);
  $("edit-deduction-enabled").addEventListener("input",updateDeductionFields);
  $("copy-deduction-amount").addEventListener("click",copyDeductionAmount);
  $("filter-search").addEventListener("input",()=>{
  // The selection belongs to the previous filter: it is cleared at once, as before; only the list recomputation waits.

    if(bulkSelection.size){
      clearBulkSelection();for(const box of document.querySelectorAll("#transactions-body [data-bulk-id],#bulk-select-page"))box.checked=false;
    }
    clearTimeout(searchTimer);searchTimer=setTimeout(updateTransactionFilters,180);
  });
  $("filter-search").addEventListener("change",flushSearch);
  document.addEventListener("click",event=>{
    if(event.target.closest?.("#filter-search"))return;
  const pageButton=event.target.closest?.("#previous-page,#next-page"),rowBox=event.target.closest?.("[data-bulk-id]");
  const requested=page+(pageButton?.id==="next-page"?1:-1),rowId=rowBox?.dataset.bulkId,wanted=Boolean(rowBox?.checked);
  if(!flushSearch())return;
  if(!event.target.closest?.("#previous-page,#next-page,#bulk-select-page,[data-bulk-id],#bulk-preview"))return;
  event.preventDefault();event.stopImmediatePropagation();
  if(pageButton)goToPageAfterSearch(requested);
  else if(rowBox){
      if(wanted)selectAfterSearch(rowId);
    }
  else toast(I18n.present("transactions.search.selection_list_changed"),'info');
  },true);
  for(const id of ["filter-account","filter-category","filter-kind","filter-from","filter-to","filter-unclassified","filter-deduction"]){
    $(id).addEventListener("input",updateTransactionFilters);
  }
  for(const id of ["filter-unclassified","filter-deduction","filter-include-planned"]){
    $(id).addEventListener("change",updateTransactionFilters);
  }
  // Typing into an empty date field fires no event until the day is complete, so the reason for an incomplete or
  // impossible day is given when focus leaves the field; the shared input listener removes it once the day is valid.
  for(const id of ["filter-from","filter-to"])$(id).addEventListener("focusout",()=>{
    if(!$(id).validity.valid)showFieldValidation($(id));
  });
  $("reset-filters").addEventListener("click",()=>{
    resetMovementFilters();
    renderTransactions();
  });
  $("previous-page").addEventListener("click",()=>{
    page--;renderTransactions({
      reuse:true
    });
  });
  $("next-page").addEventListener("click",()=>{
    page++;renderTransactions({
      reuse:true
    });
  });
  // The Movements and Dashboard actions open the same editor with the same defaults and save path.
  for(const id of ["new-movement","dashboard-new-movement"]){
    $(id).addEventListener("click",()=>guarded(()=>openEdit()));
  }
  $("close-edit").addEventListener("click",()=>$("edit-dialog").close());
  $("edit-dialog").addEventListener("beforetoggle",event=>{
    if(event.target===$("edit-dialog")&&event.newState==="closed")movementEditor=null;
  });
  $("edit-form").addEventListener("submit",event=>saveEdit(event,savePlan));
  $("delete-movement").addEventListener("click",()=>guarded(()=>openDeletion([$("edit-id").value])));
  $("transactions-body").addEventListener("focusin",event=>{
    const action=event.target.closest(".movement-actions button");if(!action)return;
  const container=action.closest(".table-scroll"),bounds=container.getBoundingClientRect(),button=action.getBoundingClientRect();
  if(button.left<bounds.left||button.right>bounds.right)action.scrollIntoView({
      block:"nearest",inline:"nearest"
    });
  });
  $("toggle-bulk").addEventListener("click",()=>{
    bulkActive=!bulkActive;clearBulkSelection(false);renderTransactions({
      reuse:true
    });
  });
  $("bulk-select-page").addEventListener("change",event=>{
    invalidateBulkPreview();for(const row of filtered.slice(page*50,(page+1)*50).filter(row=>!row.is_planned)){
      if(event.target.checked)bulkSelection.add(row.id);else bulkSelection.delete(row.id);
    }
    renderTransactions({
      reuse:true
    });
  });
  document.addEventListener("change",event=>{
    if(event.target.dataset.bulkId!==undefined){
      invalidateBulkPreview();if(event.target.checked)bulkSelection.add(event.target.dataset.bulkId);else bulkSelection.delete(event.target.dataset.bulkId);renderBulkControls();
    }
  });
  $("bulk-preview").addEventListener("click",()=>{
    invalidateBulkPreview();const request=bulkSequence;
    guarded(()=>openDeletion([...bulkSelection],request));
  });
}
function selectedRows() {
  return state.rows.filter(row => bulkSelection.has(row.id));
}
function clearTransactions({render=true}={}) {
  transactionSort?.clear();
  transactionResize?.clear();
  // Keep invalidation and clearing on terminal shutdown without rebuilding the hidden bulk button.
  resetMovementFilters({render});
  // The planned view is volatile: "Reset filters" keeps it, a profile change or the end of the session does not.
  $("filter-include-planned").checked=false;
  movementEditor=null;
  clearMovementValidation();
  $("edit-form").reset();
  transactionView = null;
  filtered = [];
  bulkSelection.clear();
  bulkActive = false;
  page = 0;
  clearTimeout(searchTimer);
}
export {
  renderTransactionFilters, showCategoryMovements, currentTransactionView, saveMovement, bindTransactionsEvents, clearBulkSelection, clearTransactions, filteredTotals, getFiltered, openDeletion, openEdit, renderTransactions, showDeductionMovements, sourceLocation, openPlannedEdit, requirePlanning
};
