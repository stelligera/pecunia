import {updateStickyFooter,displayText,localError,
  notifyError,
  validateEditorText, $, accountingModal, actionMarkup, ask, clearError, clearFieldValidation, showFieldValidation, consentForm, effectRows, esc, fmtDate, formatAmountInput, formatMinor, guarded, hasFiscalDeduction, list, money, movementLabel, options, parseAmount, positiveAmount, productSupports, productTypes, productsForConfig, remixIcon, rowLine, safeMinor, setView, showError, summaryTable, text, toast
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
let editRevision=null;
let searchTimer=null;
let editSequence=0;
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
  const owner=capture(),result=await read('/api/transactions/delete/preview',{
    ids:[...ids]
  },owner),effects=result.preview;
  // The selection changed, or a newer bulk preview was requested, while this one loaded.
  if(bulkRequest!==null&&bulkRequest!==bulkSequence)throw failure('view.superseded');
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
          $('edit-dialog')?.close();await refresh();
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
        });$('edit-dialog')?.close();await refresh();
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
function getFiltered(){
  // Search folds case with the default Unicode mapping: the same results in every UI language.
  const search=$("filter-search").value.toLowerCase(),from=filterDate("filter-from"),to=filterDate("filter-to");
  return state.rows.filter(r=>(!search||[r.description,r.note,r.raw_description].some(t=>t.toLowerCase().includes(search)))&&matchesProductScope(r)&&(!$("filter-category").value||r.category_id===$("filter-category").value)&&(!$("filter-kind").value||r.kind===$("filter-kind").value)&&(!from||r.date>=from)&&(!to||r.date<=to)&&(!$("filter-deduction").checked||hasFiscalDeduction(r))&&(!$("filter-unclassified").checked||(!r.category&&r.kind!=="transfer")));
}
function transactionViewKey(){
  return JSON.stringify(["filter-search","filter-account","filter-category","filter-kind","filter-from","filter-to"].map(id=>$(id).value).concat($("filter-unclassified").checked,$("filter-deduction").checked));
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
function currentTransactionView(reuse){
  const key=transactionViewKey(),products=productsForConfig(),types=productTypes();
  const v=transactionView;
  if(!reuse||!v||v.state!==state||v.rows!==state.rows||v.length!==state.rows.length||v.products!==products||v.types!==types||v.key!==key){
    const rows=getFiltered();
    transactionView={
      state,rows:state.rows,length:state.rows.length,products,types,key,filtered:rows,summary:filteredTotals(rows)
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
function renderTransactions(options={
}){
  let note=$("transactions-actual-note");
  if(!note){
    note=text('p',I18n.present('transactions.filters.actual_only'),'muted small-text');
    note.id='transactions-actual-note';
    $("view-transactions").querySelector('.filter-panel').before(note);
  }
  I18n.applyResolvedText(note,I18n.present('transactions.filters.actual_only'));
  const view=currentTransactionView(options.reuse===true);
  filtered=transactionSort?transactionSort.sort(view.filtered):view.filtered;
  const pages=Math.max(1,Math.ceil(filtered.length/50));
  page=Math.min(page,pages-1);
  const emptyMessage=$("filter-unclassified").checked
    ?I18n.join([$("filter-deduction").checked?I18n.present("transactions.list.empty_uncategorised_deductions"):I18n.present("transactions.list.empty_uncategorised"),I18n.present("transactions.list.change_filters")]," ")
    :$("filter-deduction").checked?I18n.present("transactions.list.empty_deductions")
    :I18n.present("transactions.list.empty");
  const s=view.summary;
  I18n.applyResolvedText($("filtered-summary"),I18n.present("transactions.list.totals",{
    count:(filtered.length),income:(formatMinor(s.income)),expenses:(formatMinor(s.expenses)),deductions:(formatMinor(s.fiscal_deduction_minor))
  }));
  I18n.applyHTML($("transactions-body"),filtered.length?filtered.slice(page*50,(page+1)*50).map(r=>`<tr><td class="bulk-cell" ${bulkActive?"":"hidden"}><input type="checkbox" data-bulk-id="${esc(r.id)}" ${bulkSelection.has(r.id)?"checked":""} ${I18n.htmlAttribute("aria-label","transactions.bulk.select_row",{date:fmtDate(r.date),description:r.description})}></td><td class="date-cell">${fmtDate(r.date)}</td><td class="desc"><span class="description-text">${esc(r.description)}</span>${(r.note||"")?`<span class="sub-text">${esc((r.note||""))}</span>`:""}${hasFiscalDeduction(r)?`<span class="deduction-badge">${I18n.html("transactions.list.deductions_title",{amount:(money(r.fiscal_deduction_minor))})}</span>`:""}</td><td>${transactionCategoryMarkup(r)}</td><td><span class="kind-label">${esc(r.account)}</span></td><td><span class="kind-label">${I18n.markup(movementLabel(r,true))}</span></td><td class="number ${r.amount_minor>0?"income":""}">${money(r.amount_minor)}</td><td><div class="movement-actions"><button type="button" class="icon-button action-edit" ${I18n.htmlAttribute("title","transactions.editor.edit_title")} ${I18n.htmlAttribute("aria-label","transactions.list.edit_dated",{date:(fmtDate(r.date))})} data-edit="${esc(r.id)}">${remixIcon("edit-line")}</button><button type="button" class="icon-button danger-text" ${I18n.htmlAttribute("title","transactions.editor.delete")} ${I18n.htmlAttribute("aria-label","transactions.list.delete_dated",{date:(fmtDate(r.date))})} data-delete="${esc(r.id)}">${remixIcon("delete-bin-line")}</button></div></td></tr>`).join(""):'<tr><td colspan="8"><div class="chart-empty">'+I18n.markup(emptyMessage)+'</div></td></tr>');
  I18n.applyResolvedText($("page-label"),I18n.present("common.pagination.page_of",{
    page:(page+1),total:(pages)
  }));
  if(!filtered.length)$("transactions-body").querySelector("td").colSpan=bulkActive?8:7;
  $("previous-page").disabled=page===0;
  $("next-page").disabled=page>=pages-1;
  renderBulkControls();
  transactionResize?.render();
}
function openEdit(id){
  const r=state.rows.find(r=>r.id===id);
  // Every new actual movement opens here, from Movements or the Dashboard. A movement always belongs to a product,
  // so without one the editor stays closed; hiding the Dashboard actions alone is not the guard.
  if(!r&&!productsForConfig().length)throw localError(undefined,"transactions.editor.product_required");
  const sequence=++editSequence;
  editRevision=state.data_revision;
  I18n.applyResolvedText($("edit-title"),r?I18n.present("transactions.editor.edit_title"):I18n.present("transactions.editor.new_title"));
  $("edit-id").value=r?.id||"";
  $("edit-date").type="date";
  $("edit-date").value=r?.date||new Date().toLocaleDateString("sv-SE");
  $("edit-amount").value=r?formatAmountInput(Math.abs(r.amount_minor)):"";
  I18n.applyHTML($("edit-account"),options(state.config.accounts,null,r?.account||state.config.accounts[0]));
  I18n.applyHTML($("edit-category"),options(state.config.categories,I18n.present("categories.uncategorised"),r?.category||""));
  $("edit-description").value=r?.description||"";
  $("edit-note").value=r?(r.note||""):"";
  $("edit-kind").value=r?.kind||"expense";
  $("edit-deduction-enabled").checked=r?hasFiscalDeduction(r):false;
  $("edit-deduction-amount").value=r?.fiscal_deduction_enabled?formatAmountInput(r.fiscal_deduction_minor):"";
  const pairId=r?.paired_id||(r?.transfer_pair_id);
  const pair=pairId?state.rows.find(row=>row.id===pairId):null;
  const incoming=r?.kind==="transfer"&&r.amount_minor>0;
  if(incoming&&pair)$("edit-account").value=pair.account;
  I18n.applyHTML($("edit-destination"),options(state.config.accounts,I18n.present("transactions.editor.choose_destination"),incoming?r?.account:pair?.account||""));
  updateMovementFields("edit");
  $("delete-movement").hidden=!r;
  $("unlink-movement").hidden=!(r?.kind==="transfer"&&(r.transfer_id||r.transfer_pair_id));
  $("edit-provenance").open=false;
  $("edit-provenance").hidden=!r;
  I18n.applyResolvedText($("edit-source-details"),r?I18n.join([r.source_file?I18n.present("transactions.source.file",{
    file:r.source_file
  }):"",sourceLocation(r.source_row,true)].filter(Boolean),"\n"):{text:"",language:null});
  clearError("edit-error");
  $("edit-dialog").showModal();
  updateStickyFooter($("edit-form"));
  if(r?.import_batch_id){
    const owner=capture(editRevision);
    // Movement snapshots carry the source row and batch ID. Read the filename
    // from the existing native batch reader, never from the source bank file.
    guarded(async()=>{
      const result=await read('/api/imports',undefined,owner);
      if(sequence!==editSequence||!$("edit-dialog").open)return;
      const batch=result.batches.find(batch=>batch.id===r.import_batch_id);
      if(!batch)throw failure('data.conflict');
      I18n.applyResolvedText($("edit-source-details"),I18n.join([I18n.present('transactions.source.file',{file:batch.file_name}),
        sourceLocation(batch.sheet_name?batch.sheet_name+':'+r.source_row:r.source_row,true)].filter(Boolean),'\n'));
    });
  }
}
function updateMovementLayout(prefix,transfer){
  const kind=$(prefix+"-kind").closest("label");
  const origin=$(prefix==="edit"?"edit-account":"planned-product");
  const destination=$(prefix+"-destination");
  const category=$(prefix+"-category").closest("label");
  const grid=kind.parentElement;
  if(!grid.classList.contains("preview-movement-fields")||grid.classList.contains("preview-transfer-fields")!==transfer){
    const products=origin.closest("label"),target=destination.closest("label");
    const date=$(prefix+"-date").closest(".date-field"),amount=$(prefix+"-amount").closest("label");
    if(transfer)kind.after(products,target,date,amount);
    else {
      kind.after(products,date,amount,category);
      category.after(target);
    }
    grid.classList.add("preview-movement-fields");
    grid.classList.toggle("preview-transfer-fields",transfer);
  }
  category.hidden=transfer;
  if(transfer&&destination.value===origin.value)destination.value="";
  for(const option of destination.options)option.disabled=transfer&&option.value!==""&&option.value===origin.value;
}
function updateMovementFields(prefix){
  const transfer=$(prefix+"-kind").value==="transfer";
  I18n.applyResolvedText($(prefix+"-product-label"),I18n.present($(prefix+"-kind").value==="income"?"transactions.editor.destination_product":"transactions.editor.source_product"));
  $(prefix+"-destination-field").hidden=!transfer;
  $(prefix+"-destination").required=transfer;
  updateMovementLayout(prefix,transfer);
  if(prefix==="edit")updateDeductionFields();
}
function sourceLocation(value,withLanguage=false){
  if(!value){const shown=I18n.present('transactions.source.manual');return withLanguage?shown:shown.text;}
  const match=String(value).match(/^(.*):(\d+)$/);
  if(!match)return withLanguage?{text:String(value),language:null}:value;
  const shown=I18n.present('transactions.source.sheet_row',{sheet:match[1],row:match[2]});
  return withLanguage?shown:shown.text;
}
function updateDeductionFields(){
  $("edit-deduction-enabled").closest(".deduction-fields").hidden=$("edit-kind").value!=="expense";
  let outgoing=false;
  try{
    outgoing=productSupports($("edit-account").value,"supports_deductions")&&$("edit-kind").value==="expense"&&positiveAmount($("edit-amount").value)>0;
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
async function saveEdit(event){
  event.preventDefault();
  const button=event.submitter||$("edit-form").querySelector("[type=submit]");
  if(button.disabled)return;
  clearError("edit-error");
  button.disabled=true;
  let refused=false;
  try{
    validateEditorText($("edit-description"),$("edit-note"));
    const old=state.rows.find(r=>r.id===$("edit-id").value);
    if(!state.capabilities?.unsigned_manual_amounts)throw localError(undefined,"transactions.editor.restart_required");
    if($("edit-kind").value==="transfer"&&$("edit-account").value===$("edit-destination").value)throw localError(undefined,"transactions.editor.distinct_products");
    if(!state.capabilities?.fiscal_deductions&&($("edit-deduction-enabled").checked||old?.fiscal_deduction_enabled))throw localError(undefined,"transactions.editor.deduction_restart_required");
    try{
      await saveMovement({
        ...({
          expected_revision:editRevision
        }),id:$("edit-id").value,date:$("edit-date").value,
        input_amount_minor:positiveAmount($("edit-amount").value),
        destination:$("edit-kind").value==="transfer"?$("edit-destination").value:null,account:$("edit-account").value,category:$("edit-category").value,kind:$("edit-kind").value,description:$("edit-description").value,note:$("edit-note").value,...deductionEditValues()
      });
    }catch(error){
      // A conflict without its own message is the local revision check: this draft was opened on older data and
      // nothing was sent now. mutate() names every refusal of a write that was really sent, so an uncertain earlier
      // outcome is never restated or denied here.
      if(error.code==="data.conflict"&&!error.messageKey)error.messageKey="transactions.editor.stale_draft";
      throw error;
    }
    $("edit-dialog").close();
    await refresh();
    toast(I18n.present("transactions.editor.saved"),'success');
  }catch(e){
    refused=true;
    showError(e,"edit-error");
  }finally{
    button.disabled=false;
    // Disabling the focused Save makes Chromium move focus to the body. When the save is refused and the editor is
    // still open, focus goes back to Save; a control the user has focused meanwhile keeps it.
    if(refused&&$("edit-dialog").open&&(document.activeElement===null||document.activeElement===document.body))button.focus();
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
  if(!filtered.some(row=>row.id===id)){
    toast(I18n.present("transactions.search.row_not_in_results"),'info');
    return;
  }
  bulkSelection.add(id);
  page=Math.floor(filtered.findIndex(row=>row.id===id)/50);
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
  const visible=filtered.slice(page*50,(page+1)*50),count=visible.filter(r=>bulkSelection.has(r.id)).length;
  $("bulk-select-page").checked=Boolean(visible.length)&&count===visible.length;
  $("bulk-select-page").indeterminate=count>0&&count<visible.length;
  $("bulk-select-page").disabled=!visible.length;
}
function bindTransactionsEvents(){
  transactionResize=bindTableResize($('transactions-body').closest('table'),{
    rows:()=>filtered,fixed:{0:38},equal:[['date','actions'],['kind','amount']],
    shares:{description:1,category:1,product:1},
    values:{
      date:row=>fmtDate(row.date),
      description:row=>[row.description,row.note||'',hasFiscalDeduction(row)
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
  for(const prefix of ["edit","planned"]){
    for(const field of ["kind","destination"]){
      $(prefix+"-"+field).addEventListener("change",()=>updateMovementFields(prefix));
    }
  }
  for(const field of ["account","date"]){
    $("edit-"+field).addEventListener("change",()=>updateMovementFields("edit"));
  }
  $("planned-product").addEventListener("change",()=>{
    updateMovementFields("planned");
  });
  $("edit-amount").addEventListener("input",()=>updateMovementFields("edit"));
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
  for(const id of ["filter-unclassified","filter-deduction"]){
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
  $("edit-form").addEventListener("submit",saveEdit);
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
    invalidateBulkPreview();for(const row of filtered.slice(page*50,(page+1)*50)){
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
  editRevision = null;
  editSequence++;
  transactionView = null;
  filtered = [];
  bulkSelection.clear();
  bulkActive = false;
  page = 0;
  clearTimeout(searchTimer);
}
export {
  renderTransactionFilters, showCategoryMovements, currentTransactionView, saveMovement, bindTransactionsEvents, clearBulkSelection, clearTransactions, filteredTotals, getFiltered, openDeletion, openEdit, renderTransactions, showDeductionMovements, sourceLocation, updateMovementFields
};
