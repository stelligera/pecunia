import {bindColumnResize,bindTableResize} from './tables.js';
import {displayText,restoreFocus,
  summaryTable, clearToast, monetary, clearFieldValidation, showFieldValidation, notifyError, nativeLength, $, accountingModal, action, actionMarkup, badgeSortKey, check, clearError, confirmDeletion, consentForm, download, effectRows, errorMessage, esc, field, fileError, localError, fmtDate, guarded, handleDialogCancel, heading, list, money, operation, productFor, productIcon, productTone, productTypeBadge, productTypeLabel, productTypes, productsForConfig, remixIcon, showError, showProductSettings, text, toast
}
from './ui.js';
import {
  I18n, t
}
from './i18n.js';
import {
  activeProfile, assertCurrent, capture, failure, mutate, native, read, refresh, state, write
}
from './state.js';
import {
  generation, rpc
}
from './api.js';
const MODEL_KEYS=['name','columns','description_headers','currency_headers','sheet_names','header_row','amount_mode','delimiter','decimal','date_format'];
// Amount modes read from separate income and expense columns. The engine accepts the current-import-only mode for the
// model test, preview and import, and refuses to save or exchange it: Pecunia 1.0.0 could not read such a template.
const SEPARATE_AMOUNT_MODES=['split','split_negative_expense'],CURRENT_IMPORT_ONLY_AMOUNT_MODES=['split_negative_expense'];
// Import page state. The serial, epoch, generation and sequence counters let a late
// reply detect that the view it was started for has been replaced in the meantime.
let serial=0;
let previewEpoch=0;
let importGeneration=0;
let customSequence=0;
let upload=null;
let review=null;
// The shared column resizing of the review table (Description, Product, Category), bound once with the events.
let reviewResize=null;
let modelOwner=null;
let customModelSaving=false;
let customBusy=false;
let previewPage=0;
let preview=null;
let customUpload=null;
let customInspection=null;
let pickerSearch='';
let pickerSearchAt=0;
const customFields=['date','description','amount','income','expense','category','note','currency'];
// Settings model projection, pending immediate deletions and the model editor dialog.
let settingsModels=[];
let pendingModelDeletes=new Set();
let settingsModelsBaseline='[]';
let newModelSequence=0;
let modelEditorBase=null;
let modelEditorId=null;
let modelEditorGeneration=0;
let modelEditorUpload=null;
let modelSampleSequence=0;
let modelPreviewInspection=null;
let modelExchange=null;
let modelExchangeGeneration=0;
const modelMappingPrefix='model-preview';
let persistModelSettings=()=>{
},updateModelStatus=()=>{
};
// Only one history/detail view owns navigation; a closed view cannot publish a late read.
let batchView=null,batchSequence=0;
function ownBatchDialog(dialog,owner){
  const view={dialog,owner,controls:null};batchView=view;
  dialog.addEventListener('close',()=>{
    if(batchView===view){batchView=null;batchSequence++;restoreFocus(()=>$('open-import-batches'));}
  });
  return view;
}
function replaceBatchDialog(view){
  if(!view)return;
  if(batchView===view)batchView=null;
  view.dialog.close();
}
function batchCurrent(view){
  return batchView===view&&!view.invalid&&view.dialog.open&&view.owner.generation===generation&&view.owner.profile===native?.profile.id&&view.owner.revision===native?.revision;
}
function batchReadError(view,error){
  if(!view.dialog.open||batchView!==view||['action.cancelled','view.superseded'].includes(error.code))return;
  const problem=view.controls?.error||view.error;
  problem.textContent=errorMessage(error);problem.hidden=false;
}
async function openBatches(fromView=null,focusBatch=null){
  const sequence=++batchSequence,owner=captureFile(),value=await read('/api/imports',undefined,owner);
  if(sequence!==batchSequence||fromView&&!fromView.dialog.open||$('view-import').hidden)return;
  if(value.revision!==owner.revision)throw failure('data.conflict');
  replaceBatchDialog(fromView);
  const dialog=accountingModal('imports.batches.title','imports.dialog_context',(parent,dialog)=>{
    if(fromView)dialog.dataset.modalRequestedDirection='back';
    dialog.id='import-batches-dialog';dialog.classList.replace('modal-standard','modal-large');dialog.classList.add('import-history-dialog');
    const view=ownBatchDialog(dialog,owner);
    parent.append(text('p',I18n.present('imports.batches.description'),'muted definitive-onboarding-copy'));
    view.error=text('p','','notice danger');view.error.hidden=true;view.error.setAttribute('role','alert');parent.append(view.error);
    if(!value.batches.length)parent.append(text('p',I18n.present('imports.batches.empty')));
    else{
      const region=text('div','','table-scroll custom-sample import-history-table');
      region.tabIndex=0;
      region.setAttribute('role','region');
      I18n.applyAttribute(region,'aria-label','imports.batches.title');
      const table=text('table'),head=text('thead'),labels=text('tr'),body=text('tbody');
      for(const key of ['imports.batches.file_sheet','common.fields.date','transactions.title','common.fields.actions']){const cell=text('th',I18n.present(key));cell.scope='col';labels.append(cell);}
      head.append(labels);
      for(const batch of value.batches){
        const row=text('tr');row.dataset.importBatch=batch.id;
        const file=text('td');file.append(text('span',batch.file_name));
        if(batch.sheet_name)file.append(text('span',batch.sheet_name,'sub-text'));
        const count=text('td',String(batch.remaining_count),'number');
        if(batch.created_count!==batch.remaining_count)count.append(text('span',I18n.present('imports.batches.original_count',{count:batch.created_count}),'sub-text'));
        const commands=text('td'),details=action('imports.batches.view_details','file-search-line',async()=>{
          const buttons=[...dialog.querySelectorAll('[data-view-import-batch]')];buttons.forEach(button=>button.disabled=true);view.error.hidden=true;
          try{await openBatch(batch.id,view);}catch(error){batchReadError(view,error);}
          finally{buttons.forEach(button=>button.disabled=false);}
        },'secondary small');
        details.dataset.viewImportBatch=batch.id;commands.append(details);row.append(file,text('td',fmtDate(batch.created_at.slice(0,10))),count,commands);body.append(row);
      }
      table.append(head,body);region.append(table);parent.append(region);
    }
    const footer=text('div','','dialog-footer');footer.append(action('common.actions.close','close-line',()=>dialog.close(),'secondary'));parent.append(footer);
  });
  if(focusBatch)[...dialog.querySelectorAll('[data-view-import-batch]')].find(button=>button.dataset.viewImportBatch===focusBatch)?.focus();
}
async function backToBatches(view,id){
  view.controls.consent.checked=false;view.controls.button.disabled=true;view.controls.consent.disabled=true;view.controls.cancel.disabled=true;
  try{
    // After a confirmed write whose reread failed, refresh before reading history.
    // This is a read-only return, never a repetition of the deletion.
    if(view.invalid&&view.owner.revision===native?.revision)await refresh();
    await openBatches(view,id);
  }catch(error){batchReadError(view,error);}
  finally{if(view.dialog.open){view.controls.cancel.disabled=false;view.controls.consent.disabled=!batchCurrent(view);}}
}
function batchModifiedRowsValid(preview){
  const modified=preview.modified_movements;
  if(typeof preview.needs_second_confirmation!=='boolean'||!Array.isArray(modified))return false;
  if(preview.needs_second_confirmation!==(modified.length>0))return false;
  const deleted=new Map(preview.effects.movements_to_delete.map(row=>[row.id,row]));
  return new Set(modified.map(row=>row?.id)).size===modified.length&&modified.every(row=>{
    const movement=deleted.get(row?.id);
    return movement&&row.date===movement.date&&row.description===movement.description&&
      Number.isSafeInteger(row.source_row)&&row.source_row>0&&Number.isSafeInteger(row.change_count)&&row.change_count>0;
  });
}
async function openBatch(id,fromView){
  const sequence=++batchSequence,owner=captureFile(),preview=(await read('/api/imports/delete/preview',{batch_id:id},owner)).preview,effects=preview.effects;
  if(sequence!==batchSequence||!fromView.dialog.open||$('view-import').hidden)return;
  if(effects.revision!==owner.revision)throw failure('data.conflict');
  replaceBatchDialog(fromView);
  accountingModal('imports.batches.detail_title','imports.dialog_context',(parent,dialog)=>{
    dialog.dataset.modalRequestedDirection='forward';
    const view=ownBatchDialog(dialog,owner);
    dialog.classList.replace('modal-standard','modal-large');dialog.classList.add('batch-deletion-dialog');
    parent.append(text('p',I18n.present('imports.batches.detail_description'),'muted definitive-onboarding-copy'));
    heading(parent,'imports.batches.heading',{file:preview.file_name});
    parent.append(text('p',[preview.sheet_name||'',fmtDate(preview.imported_at.slice(0,10)),preview.batch_id].filter(Boolean).join(' · '),'small-text muted'));
    const coherent=batchModifiedRowsValid(preview),requiresModifiedConsent=preview.needs_second_confirmation===true;
    effectRows(parent,effects,{tabular:true,modifiedIds:coherent?preview.modified_movements.map(row=>row.id):[]});
    const keptTable=parent.querySelector('.summary-table');
    if(keptTable){
      keptTable.classList.add('deletion-effect-table');
      keptTable.querySelector('caption').classList.add('sr-only');
    }
    if(coherent&&requiresModifiedConsent){
      // The shared warning box draws its own icon (components.css).
      const warning=text('div','','notice warning import-modified-warning'),copy=text('div');warning.setAttribute('role','note');
      copy.append(text('strong',I18n.present('imports.batches.modified_count',{count:preview.modified_movements.length})),text('p',I18n.present('imports.batches.modified_warning')));
      warning.append(copy);parent.append(warning);
    }
    const send=async confirm_modified=>{
      try{
        assertCurrent(owner);await write('/api/imports/delete/confirm',{
          expected_revision:effects.revision,as_of_date:effects.as_of_date,batch_id:preview.batch_id,confirm_modified
        });await refresh();
        const completed=capture();
        // The native consent form closes after submit resolves. Publish in the
        // surviving view, only while this refreshed profile/session still owns it.
        if(dialog.open)dialog.addEventListener('close',()=>{
          if(completed.generation===generation&&completed.profile===native?.profile.id&&completed.revision===native?.revision&&!$('view-import').hidden)
            toast(I18n.present('imports.batches.deleted'),'success',{owner:null});
        },{once:true});
      }catch(error){
        // A failed/uncertain confirmation needs a fresh detail and fresh consent.
        view.invalid=true;view.controls.consent.checked=false;throw error;
      }
    };
    const controls=consentForm(parent,dialog,{
      onCancel:()=>backToBatches(view,id),canSubmit:()=>coherent&&batchCurrent(view),
      key:'imports.batches.delete',
      consentKey:requiresModifiedConsent?'imports.batches.delete_modified_consent':'imports.batches.delete_consent',destructive:true,
      submit:async()=>{
        // This one checkbox authorizes both the deletion and, only when disclosed
        // by this authoritative preview, the loss of later edits. The engine rechecks it.
        assertCurrent(owner);await send(requiresModifiedConsent);
      }
    });
    if(!coherent){controls.consent.disabled=true;I18n.applyResolvedText(controls.error,I18n.present('imports.batches.modified_unverifiable'));controls.error.hidden=false;}
    I18n.applyHTML(controls.cancel,actionMarkup('arrow-left-s-line',I18n.present('common.actions.back')));
    view.controls=controls;
  });
}
// Import mapping problems follow one presentation contract (docs/DESIGN.md): a problem of one control is shown under
// it by the shared field validation, a problem of two related controls (income or expense) once under the first of
// them, a problem of the file's header row in the section's box, and only what belongs to no control in a toast.
// Each marked control records why in data-mapping-invalid, so that a change resolves only the marks it concerns:
//   required: a required column is not chosen; resolved when a column is chosen.
//   columns:  neither income nor expense is chosen; resolved for both when either gets a column.
//   refused:  the engine could not decide this setting from the file; resolved when the value differs from the
//             refused one (the new value is not known to be right: the next check tells).
//   native:   the browser's own constraint (the header row's range); resolved when the value is valid.
//   source:   the header row could not be read (sheet and row, described by the section's box); resolved only by
//             the next action, which reads the file again.
// Amount indication changes which columns are required, so it resolves the required, columns marks of the amount
// controls. A new action, a new file or a model clears every mark first (clearMappingError without a control).
function clearMappingError(prefix,changed=null){
  const panel=$(prefix+'-mapping-panel');
  if(!changed){
    clearError(prefix+'-mapping-error');
    for(const control of panel.querySelectorAll('[data-mapping-invalid]'))unmarkMappingControl(control);
    return;
  }
  const control=id=>mappingControl(prefix,id),amountControls=[control('map-amount'),control('map-income'),control('map-expense')];
  if(changed===control('amount-mode')){
    for(const marked of amountControls)if(['required','columns'].includes(marked.dataset.mappingInvalid))unmarkMappingControl(marked);
    return;
  }
  const kind=changed.dataset.mappingInvalid;
  if(kind==='columns'){
    if(control('map-income').value||control('map-expense').value)for(const marked of amountControls.slice(1))unmarkMappingControl(marked);
  }else if(kind==='required'){
    if(changed.value.trim())unmarkMappingControl(changed);
  }else if(kind==='refused'){
    if(changed.value!==changed.dataset.mappingRefusedValue)unmarkMappingControl(changed);
  }else if(kind==='native'){
    if(changed.validity.valid)unmarkMappingControl(changed);
  }
}
// Marks one control. With a message key (or a native constraint) the reason is shown under the control; its label
// would then put the reason in the control's name too, so the name comes from the label's caption alone. Without a
// key the control is described by another element (the shared income or expense reason, the section's box).
function markMappingControl(control,kind,{key=null,describedBy=null}={}){
  if(control.dataset.mappingInvalid)unmarkMappingControl(control);
  control.dataset.mappingInvalid=kind;
  if(key)control.dataset.mappingKey=key;
  if(kind==='refused')control.dataset.mappingRefusedValue=control.value;
  if(key||kind==='native'){
    const caption=control.closest('label').firstElementChild;
    caption.id||=control.id+'-caption';control.setAttribute('aria-labelledby',caption.id);
    if(key)control.setCustomValidity(t(key));
    showFieldValidation(control);
  }else{
    control.dataset.mappingDescription=control.getAttribute('aria-describedby')||'';
    control.setAttribute('aria-describedby',[control.dataset.mappingDescription,describedBy].filter(Boolean).join(' '));
    control.setAttribute('aria-invalid','true');
  }
}
function unmarkMappingControl(control){
  control.setCustomValidity('');clearFieldValidation(control);
  control.removeAttribute('aria-labelledby');
  if('mappingDescription' in control.dataset){
    if(control.dataset.mappingDescription)control.setAttribute('aria-describedby',control.dataset.mappingDescription);
    else control.removeAttribute('aria-describedby');
    control.removeAttribute('aria-invalid');
  }
  for(const name of ['mappingInvalid','mappingKey','mappingRefusedValue','mappingDescription'])delete control.dataset[name];
}
// The import settings the engine may refuse to decide from the file, by the `field` of its data.invalid answer
// (pecunia/api.py), with the control of each and the reason shown under it. Each reason covers every refusal the
// engine has for that setting. Any other field, or none, gives no control: the refusal stays where it was shown.
const SETTING_REFUSALS={
  'model.date_format':['-date-format','imports.setting_refused.date_format'],
  'model.delimiter':['-delimiter','imports.setting_refused.delimiter'],
  'model.decimal':['-decimal','imports.setting_refused.decimal'],
  'model.header_row':['-header','imports.setting_refused.header_row'],
  'sheet_name':['-sheet','imports.setting_refused.sheet']
};
function showSettingRefusal(prefix,error){
  if(error.code!=='data.invalid'||!Object.hasOwn(SETTING_REFUSALS,error.field||''))return;
  const [suffix,key]=SETTING_REFUSALS[error.field],control=$(prefix+suffix);
  if(!control||control.closest('[hidden]'))return;
  markMappingControl(control,'refused',{key});error.shownUnderControl=true;control.focus();
}
// The header row of the chosen sheet has no usable column names. The engine cannot tell whether the row or the
// sheet is wrong, so neither alone is blamed: both (the sheet only when the file has sheets) are marked and
// described by the section's box, which names them. Focus moves only when the user asked for a check.
function showSourceProblem(prefix,box){
  for(const id of ['sheet','header']){
    const control=mappingControl(prefix,id);
    if(control&&!control.closest('[hidden]'))markMappingControl(control,'source',{describedBy:box});
  }
}
// A single control's own problem (the model name): shown under it, focus on it.
function mappingError(prefix,id,key){
  const control=$(id),error=localError('import.mapping_invalid',key);
  markMappingControl(control,'required',{key});error.shownUnderControl=true;
  control.focus();throw error;
}
// Every mapping problem that can be known before the engine reads the file is shown at once: the browser's own
// constraints of the reading settings and each required column (date, description, the amount or at least one of income and expense, as the
// amount indication needs; the same rule as pecunia/settings.py). validity is read, not checkValidity(), so that no
// native bubble or invalid event competes with these messages. Focus goes to the first marked control in the
// document order, which is also the visual and reading order. Problems only the engine can find (a date order, a
// separator) come from its answer afterwards, one per request.
function validateMapping(prefix){
  const panel=$(prefix+'-mapping-panel'),options=customOptions(prefix),mapping=options.mapping;
  const control=id=>mappingControl(prefix,id),required=(field,key='imports.mapping.required.'+field)=>{
    if(!mapping[field])markMappingControl(control('map-'+field),'required',{key});
  };
  // The reading settings (today the header row's range). The model name keeps its own check where it is saved.
  for(const input of panel.querySelectorAll('.custom-source-options :is(input,select)'))if(!input.disabled&&!input.closest('[hidden]')&&!input.validity.valid)markMappingControl(input,'native');
  const split=SEPARATE_AMOUNT_MODES.includes(options.amount_mode);
  required('date');
  if(split&&!mapping.income&&!mapping.expense){
    const income=control('map-income');
    markMappingControl(income,'columns',{key:'imports.mapping.required.income_or_expense'});
    markMappingControl(control('map-expense'),'columns',{describedBy:income.closest('label').querySelector('.field-validation').id});
  }
  required('description');
  if(!split)required('amount','imports.mapping.required.amount');
  const first=panel.querySelector('[data-mapping-invalid]');
  if(!first)return;
  const error=localError('import.mapping_invalid',first.dataset.mappingKey||'validation.field_invalid');error.shownUnderControl=true;
  first.focus();throw error;
}
async function mappingAction(action){
  clearMappingError('custom');clearError('custom-source-error');
  try{await action();clearToast({key:'import-file'});}catch(error){
    if(['action.cancelled','view.superseded'].includes(error.code))return;
    // A setting the file could not decide is marked under its control, and only there.
    showSettingRefusal('custom',error);
    // Sheet, header row and separator problems belong to the section's box above those controls, whichever action
    // found them. From the preview or save button, far below, focus moves to the control to correct, which also
    // brings the box in view.
    if(['import.header_invalid','files.reinspect_required'].includes(error.code)){
      showError(error,'custom-source-error');
      if(error.code==='import.header_invalid')showSourceProblem('custom','custom-source-error');
      if([previewImport,saveCustomModel].includes(action))$(error.code==='import.header_invalid'?'custom-header':'custom-reinspect').focus();
      return;
    }
    // A problem already shown under its control is not repeated in a toast or a box.
    if(error.shownUnderControl)return;
    const contextual=error.importModelSave===true||error.code==='import.mapping_invalid'||['data.invalid','import.columns_missing'].includes(error.code);
    const global=/^(auth\.|session\.|instance\.|server\.)/.test(error.code||'');
    // Other preview errors belong to this page's persistent notification; session failures keep their own.
    if(action===previewImport&&error.code!=='import.mapping_invalid'&&!global){
      const value=error.code==='import.model_product_incompatible'
        ?I18n.present('imports.mapping.incompatible_product_type',{model_type:productTypeLabel(error.modelType,true),product_type:productTypeLabel(error.productType,true)})
        :errorMessage(error,true);
      toast(value,'error',{key:'import-file',fallback:'custom-mapping-error'});
    }else if(contextual)showError(error,'custom-mapping-error');
    else notifyError(error,'global-error',{key:'import-file'});
  }
}
function updateAutoCategories(){
  const selected=$('custom-map-category').value;
  const mapped=Boolean(customInspection?.columns.some(column=>column.id===selected&&column.usable!==false));
  $('import-auto-categories-panel').hidden=!mapped;
  $('import-auto-categories').disabled=!mapped;
  if(!mapped)$('import-auto-categories').checked=false;
}
function modelAt(prefix,base={
}){
  // Without a usable header row there are no columns to choose: report that cause, not the empty mappings it leaves.
  if(fileInspection(prefix)?.valid===false)throw fileError('import.header_invalid');
  validateMapping(prefix);
  const options=customOptions(prefix),inspection=fileInspection(prefix);
  requireSampleMapping(prefix);
  const columns=[...(inspection?.columns||[]),...(inspection?.unseenColumns||[])];
  const labels=Object.fromEntries(Object.entries(options.mapping).map(([key,id])=>[key,columns.find(column=>column.id===id)?.label||'']));
  const {
    description,currency,...ordinary
  }
  =labels;
  const keep=(values,label)=>label?(values?.[0]===label?values:[label]):[];
  const result={
    name:base.name||t('imports.mapping.current'),columns:Object.fromEntries(Object.entries(ordinary).filter(([,label])=>label)),
        description_headers:keep(base.description_headers,description),currency_headers:keep(base.currency_headers,currency),
        sheet_names:base.sheet_names||[],header_row:options.header_row||null,amount_mode:options.amount_mode,delimiter:options.delimiter,decimal:options.decimal,date_format:options.date_format,
        ...(base.product_type?{
      product_type:base.product_type
    }:{
    })
  };
  requireSampleMapping(prefix,[...result.description_headers,...result.currency_headers]);
  return result;
}
function requireSampleMapping(prefix,headers=[]){
  const inspected=fileInspection(prefix);
  if(!inspected||inspected.valid===false)throw fileError('import.header_invalid');
  const now=customOptions(prefix),read=inspected.options;
  if(now.sheet!==Number(read.sheet)||Number(now.header_row)!==Number(read.header_row)||now.delimiter!==read.delimiter)throw fileError('files.reinspect_required');
  for(const id of Object.values(now.mapping))if(id){
    const column=inspected.columns.find(c=>c.id===id);
    if(!column||column.usable===false)throw fileError('import.columns_missing');
  }
  // Retained multi-column descriptions/currencies must also exist, not just their first visible header.
  for(const label of headers)if(!inspected.columns.some(column=>column.usable&&column.label===label))throw fileError('import.columns_missing');
}
function inspectionView(raw,base={
},prior=null){
  const options=prior?{...prior}:{
    sheet:0,header_row:base.header_row===null&&base.columns?.date?0:base.header_row??1,delimiter:base.delimiter||'auto',amount_mode:base.amount_mode||'signed',decimal:base.decimal||'auto',date_format:base.date_format||'auto',mapping:{
    }
  };
  const table=raw.tables[options.sheet],header=table?.sample.find(row=>row.row===Number(options.header_row))||(!options.header_row?table?.sample[0]:null);
      // These are real inspection cells or the saved model's exact header names,
      // never a guessed mapping or a synthetic sample of financial transactions.

  // `id` stays the 1-based physical position used by the controls; `letter` only displays it.
  const columns=(header?.values||[]).map((value,index)=>({
    id:String(index+1),letter:columnLetter(index+1),label:displayCell(value),usable:typeof value==='string'&&value!==''&&header.values.filter(v=>v===value).length===1,samples:(table?.sample||[]).filter(row=>row.row>header.row).map(row=>displayCell(row.values[index]??null))
  }));
  const labels={
    ...base.columns,description:base.description_headers?.[0],currency:base.currency_headers?.[0]
  },unseenColumns=[];
  const mapping={
  };
  for(const [key,label] of Object.entries(labels)){
    if(!label)continue;
    let column=columns.find(item=>item.label===label&&item.usable);
    if(!column){
      column={
        id:'saved-'+unseenColumns.length,label,samples:[],unseen:true
      };
      unseenColumns.push(column);
    }
    mapping[key]=column.id;
  }
  return {
    valid:Boolean(header?.values.some(value=>typeof value==='string'&&value!=='')),file_format:raw.file_format,native_notes:warnings(raw.warnings,raw.encoding),sheets:raw.tables.map((item,index)=>({
      id:index,name:item.name
    })),columns,unseenColumns,missing_headers:unseenColumns.map(column=>column.label),options:{
      ...options,mapping
    },initialSheet:options.sheet
  };
}
// A row problem names the field with the label of its own mapping control. A field this table does not know keeps
// the generic word: the problem is never attributed to another field.
const ISSUE_FIELD_LABELS={
  date:'common.fields.date',amount:'common.fields.amount',income:'dashboard.metrics.income',expense:'dashboard.metrics.expenses',
  description:'common.fields.description',note:'common.fields.notes',category:'common.fields.category',currency:'imports.mapping.currency'
};
// The engine's stable problem codes (docs/FINANCIAL-ENGINE.md, "Row problems and warnings") and the reason each one
// shows. The three "not text" codes have one meaning, so they share one text. A code missing here (a newer engine)
// shows the generic "check the field" text, never the raw code, as the other unknown codes do.
const ISSUE_PROBLEM_KEYS={
  'date.missing':'imports.issues.problems.date_missing',
  'date.invalid':'imports.issues.problems.date_invalid',
  'date.out_of_range':'imports.issues.problems.date_out_of_range',
  'date.has_time':'imports.issues.problems.date_has_time',
  'date.not_a_date':'imports.issues.problems.date_not_a_date',
  'date.ambiguous_excel_serial':'imports.issues.problems.date_ambiguous_excel_serial',
  'amount.missing':'imports.issues.problems.amount_missing',
  'amount.invalid':'imports.issues.problems.amount_invalid',
  'amount.zero':'imports.issues.problems.amount_zero',
  'amount.too_many_decimals':'imports.issues.problems.amount_too_many_decimals',
  'amount.out_of_range':'imports.issues.problems.amount_out_of_range',
  'amount.both_split_columns':'imports.issues.problems.amount_both_split_columns',
  'amount.negative_in_split':'imports.issues.problems.amount_negative_in_split',
  'amount.expense_not_negative':'imports.issues.problems.amount_expense_not_negative',
  'description.invalid':'imports.issues.problems.description_invalid',
  'note.invalid':'imports.issues.problems.note_invalid',
  'description.not_text':'imports.issues.problems.not_text',
  'note.not_text':'imports.issues.problems.not_text',
  'category.not_text':'imports.issues.problems.not_text',
  'category.invalid':'imports.issues.problems.category_invalid',
  'category.too_long':'imports.issues.problems.category_too_long',
  'currency.empty':'imports.issues.problems.currency_empty',
  'currency.unrecognised':'imports.issues.problems.currency_unrecognised'
};
function issueFieldLabel(field){
  return Object.hasOwn(ISSUE_FIELD_LABELS,field)?I18n.present(ISSUE_FIELD_LABELS[field]):I18n.present('imports.issues.unknown_field');
}
// Row problems grouped by source row, rows in ascending order and each row's problems in the engine's order. Only
// the row, field and problem code the engine reports are shown, one item per problem: nothing is merged, inferred or
// dropped. The engine returns every problem (no cap), so the summary gives its own count of excluded rows and the
// number of problems, which can be larger: one row can have several, even two on the same field.
function renderRowIssues(issues,invalidRowCount=0){
  const box=$('preview-row-issues'),rows=new Map();
  for(const issue of issues){
    if(!rows.has(issue.source_row))rows.set(issue.source_row,[]);
    rows.get(issue.source_row).push(issue);
  }
  const summary=text('p');summary.id='preview-row-issues-summary';
  summary.append(text('strong',I18n.present('imports.issues.rows_excluded',{count:invalidRowCount})),' ',text('span',I18n.present('imports.issues.count',{count:issues.length})));
  const list=text('ul');
  for(const row of [...rows.keys()].sort((first,second)=>first-second)){
    const item=text('li'),fields=text('ul');
    item.append(text('strong',I18n.present('imports.issues.row_heading',{row})),fields);
    for(const issue of rows.get(row))fields.append(text('li',fieldMessage(issue)));
    list.append(item);
  }
  const scroll=text('div','','row-issue-scroll');
  scroll.tabIndex=0;scroll.setAttribute('role','region');scroll.setAttribute('aria-labelledby',summary.id);
  scroll.append(list);
  box.replaceChildren(...(issues.length?[summary,scroll]:[]));
  box.hidden=!issues.length;
}
function fieldMessage(issue){
  const field=issueFieldLabel(issue.field);
  if(!Object.hasOwn(ISSUE_PROBLEM_KEYS,issue.problem))return I18n.present('imports.issues.field',{field});
  return I18n.present('imports.issues.field_problem',{field,problem:I18n.present(ISSUE_PROBLEM_KEYS[issue.problem])});
}
function warnings(values,encoding){
  const keys={
    'csv.encoding_fallback_windows_1252':'imports.warnings.encoding_fallback','csv.delimiter_ambiguous':'imports.warnings.delimiter','csv.delimiter_not_recognised':'imports.warnings.delimiter','xlsx.sample_limit_reached':'imports.warnings.sample_limit','currency.column_missing':'imports.warnings.currency_missing','date.header_looks_like_value_date':'imports.warnings.value_date'
  };
  return [...(encoding?[I18n.present('imports.warnings.encoding',{
    encoding
  })]:[]),...(values||[]).map(value=>I18n.present(keys[value]||'imports.warnings.generic'))];
}
function invalidateReview(messageKey=null){
  previewEpoch++;
  review=null;
  $('import-categories-dialog')?.close();
  for(const control of $('preview-body').querySelectorAll('input,select'))control.disabled=true;
  fileReview(null);
  if(messageKey){
    // The message replaces the stale review's notes, as one box did before the row problems had their own.
    I18n.applyResolvedText($('preview-errors'),I18n.present(messageKey));
    $('preview-errors').hidden=false;
    renderRowIssues([]);
  }
  $('confirm-import').disabled=true;
  $('match-import-transfers').disabled=true;
  // The consent was given for the review that is gone; a new review asks for it again.
  const consent=$('files-missing-currency').querySelector('input');consent.checked=false;consent.disabled=true;
}
async function uploadFile(file,purpose){
  // Checked again here because a stale view or a drop can still reach this point after the last product is gone.
  if(purpose==='import'&&!productsForConfig().length)throw localError('data.conflict','imports.no_products_hint');
  if(!file||file.size>15*1024*1024)throw fileError('files.import_limit');
  const version=++serial,owner=captureFile();
  upload=null;
  invalidateReview();
  let value;
  try{
    value=await rpc('/api/files',undefined,{
      file,filename:file.name
    });
  }finally{
    const chooser=$(purpose==='model'?'model-preview-file':'import-file');
    if(chooser)chooser.value='';
  }
  currentFile(owner,{
    file:true
  });
  if(version!==serial)throw fileError('view.superseded');
  upload={
    id:value.file_id,name:file.name,purpose,raw:null
  };
  const prefix=purpose==='model'?'model-preview':'custom',inspection=fileInspection(prefix);
  const format=/\.xlsx$/i.test(file.name)?'xlsx':'csv';
  if(inspection){inspection.file_format=format;inspection.valid=false;}
  // Even a refused header must leave the new file's CSV controls available for correction.
  mappingControl(prefix,'delimiter').closest('label').hidden=format==='xlsx';
  mappingControl(prefix,'sheet').closest('label').hidden=format==='csv';
  broadcast('import');
  return upload;
}
async function inspect(prefix='custom',base={},options=null){
  if(!upload)throw fileError('files.choose_file');
  const prior=options??(fileInspection(prefix)?customOptions(prefix):base);
  const result=await inspectRequest({options:prior,base,prefix});
  fileRenderInspection(prefix,result,upload.name);
  return result;
}

async function loadFile(file){
  $('import-auto-categories').checked=false;
  const owner=captureFile();
  setCustomBusy(true);
  const pendingUpload=uploadFile(file,'import'),version=serial;
  try{
    await pendingUpload;
    if($('custom-template').value)await applyModel();
    else await inspect('custom',{}, {...(customInspection?customOptions():{}),sheet:0,header_row:1});
  }finally{
    if(owner.generation===generation&&version===serial)setCustomBusy(false);
  }
}
async function applyModel(){
  if(!upload)return;
  invalidateReview();
  // A model replaces the matches and settings, so the marks on the old ones go.
  clearMappingError('custom');clearError('custom-source-error');
  const model=native.settings.import_models.find(item=>item.id===$('custom-template').value)||{
  };
  fileForgetInspection('custom');
  await inspect('custom',model);
}
async function previewImport(){
  if(!upload||upload.purpose!=='import')throw fileError('files.choose_file');
  const selectedModel=native.settings.import_models.find(item=>item.id===$('custom-template').value);
  const product=$('import-account').value,productType=productFor(product)?.type;
  if(selectedModel?.product_type&&productType&&selectedModel.product_type!==productType){
    const error=localError('import.model_product_incompatible','imports.mapping.incompatible_product_type');
    error.modelType=selectedModel.product_type;error.productType=productType;throw error;
  }
  const owner=captureFile(),file=upload,model=modelAt('custom',selectedModel);
  const sheet=file.raw?.tables[customOptions('custom').sheet]?.name||null;
  setCustomBusy(true);
  invalidateReview();
  const epoch=previewEpoch;
  try{
    const value=await rpc('/api/import/preview',{
      file_id:file.id,model,product_id:product,sheet_name:sheet,auto_create_categories:$('import-auto-categories').checked
    });
    currentFile(owner,{
      revision:true,file:true
    });
    if(epoch!==previewEpoch)throw fileError('view.superseded');
    if($('import-account').value!==product)throw fileError('data.conflict');
    if(value.revision!==owner.revision)throw fileError('data.conflict');
    const choices=new Map(value.rows.map(row=>[row.source_row,{
      selected:row.selected&&row.selectable,category_id:row.suggested_category_id,confirm_possible:false,confirm_contended:false,link_transaction_id:null,match_planned_id:null,accept_differences:false
    }]));
    review={
      owner,file_id:file.id,model,product_id:value.product_id,value,choices,groupChoices:new Map(),bySource:new Map(value.rows.map(row=>[row.source_row,row])),confirm_missing_currency:false
    };
    fileReview(value);
    renderPreview();
    if(!value.auto_create_categories&&value.category_groups.length)openCategoryMatches(true);
  }catch(problem){
    if(owner.generation===generation&&owner.serial===serial&&epoch===previewEpoch)invalidateReview();
    throw problem;
  }finally{
    if(owner.generation===generation&&owner.serial===serial)setCustomBusy(false);
  }
}
async function confirmModelUpdate(name){
  return new Promise(resolve=>{
    let accepted=false;
    const dialog=accountingModal('models.update','imports.categories.dialog_context',(parent,node)=>{
      node.id='update-import-model-dialog';
      parent.append(text('p',I18n.present('models.update_description',{name}),'dialog-description'),
        text('p',I18n.present('models.update_notice'),'notice info'));
      const footer=text('div','','dialog-footer');
      const cancel=action('common.actions.cancel','close-line',()=>node.close(),'secondary');
      const update=action('models.update','save-3-line',()=>{accepted=true;node.close();},'primary');
      update.id='confirm-update-import-model';footer.append(cancel,update);parent.append(footer);
    });
    dialog.addEventListener('close',()=>resolve(accepted));
  });
}
async function saveCustomModel(){
  if(customModelSaving)return;
  if(currentImportOnly())throw localError('import.mapping_invalid','imports.mapping.current_import_only');
  if(!$('custom-template-name').value.trim()||nativeLength($('custom-template-name').value,true)>80)mappingError('custom','custom-template-name','models.validation.name_length');
  if(!upload)throw fileError('files.choose_file');
  const owner=captureFile(),base=native.settings.import_models.find(model=>model.id===$('custom-template').value)||{};
  const proposal=()=>({...modelAt('custom',base),name:$('custom-template-name').value});
  const original=proposal(),signature=JSON.stringify(original);
  customModelSaving=true;setCustomBusy(true);
  clearToast({key:"model-save"});
  try{
    const resolved=await rpc('/api/models/validate',{model:nativeModel(original,{portable:true}),resolve_name:true});
    currentFile(owner,{revision:true,file:true});
    if(resolved.revision!==owner.revision)throw fileError('data.conflict');
    const matching=resolved.matching_model;
    if(matching&&!await confirmModelUpdate(matching.name))return;
    currentFile(owner,{revision:true,file:true});
    if(signature!==JSON.stringify(proposal()))throw fileError('data.conflict');
    const model={...resolved.models[0],...(matching?{id:matching.id,name:matching.name}:{})};
    // Replace only the named model in the authoritative list, preserving every other model.
    const models=matching?native.settings.import_models.map(item=>item.id===matching.id?model:item):[...native.settings.import_models,model];
    const outcome=await persistModelSettings({import_templates:models,settings_revision:owner.revision});
    if(owner.generation!==generation||owner.serial!==serial)return;
    if(!outcome?.committed)throw fileError('engine.uncertain');
    // The state layer may already have shown this outcome; one operation gets one essential notice.
    if(!outcome.refreshed){if(!outcome.reported)toast(I18n.present('errors.engine.completed_refresh'),'warning',{persistent:true,key:'engine.completed_refresh'});return;}
    const saved=native.settings.import_models.find(item=>matching?item.id===matching.id:item.name===model.name);
    if(saved){renderImportModels(saved.id);$('custom-template-name').value=saved.name;}
    toast(I18n.present('models.saved'),'success',{key:'model-save'});
  }catch(error){
    if(error.code==='engine.completed_refresh'){if(!error.reported)toast(I18n.present('errors.engine.completed_refresh'),'warning',{persistent:true,key:'engine.completed_refresh'});return;}
    if(error.code==='data.conflict'){error.messageKey='models.editor.conflict';error.message=t(error.messageKey);}
    if(!/^(auth|session|instance|server)\./.test(error.code||''))error.importModelSave=true;
    throw error;
  }finally{
    customModelSaving=false;
    if(owner.generation===generation&&owner.serial===serial){setCustomBusy(false);restoreFocus(()=>$('save-custom-template'));}
  }
}
function savedModelInspection(model){
  const labels={
    ...model.columns,description:model.description_headers?.[0],currency:model.currency_headers?.[0]
  };
  const columns=[...new Set([...Object.values(model.columns),...model.description_headers,...model.currency_headers])].map((label,index)=>({
    id:String(index+1),label,samples:[]
  }));
  return {
    columns,unseenColumns:[],missing_headers:[],sheets:model.sheet_names.map((name,index)=>({
      id:index,name
    })),initialSheet:0,options:{
      sheet:0,header_row:model.header_row??'',delimiter:model.delimiter,amount_mode:model.amount_mode,decimal:model.decimal,date_format:model.date_format,mapping:Object.fromEntries(Object.entries(labels).filter(([,label])=>label).map(([key,label])=>[key,columns.find(column=>column.label===label).id]))
    }
  };
}
function signed(candidate){
  return candidate.kind==='expense'?-candidate.amount_minor:candidate.amount_minor;
}
function categorySelection(saved,row){
  const choice=saved.choices.get(row.source_row);
  if(choice.individualCategory!==undefined)return choice.individualCategory;
  if(saved.groupChoices.has(row.category_group))return saved.groupChoices.get(row.category_group);
  return row.suggested_creation_group?'new:'+row.suggested_creation_group:row.suggested_category_id||'';
}
function openCategoryMatches(initial=false){
  if(!review?.value.category_groups.length)return;
  const saved=review,groups=saved.value.category_groups,draft=new Map(saved.groupChoices);let page=0,applied=false;
  const dialog=accountingModal('imports.categories.title','imports.categories.dialog_context',(parent,node)=>{
    node.id='import-categories-dialog';node.classList.replace('modal-standard','modal-large');
    parent.append(text('p',I18n.present('imports.categories.note'),'dialog-description'));
    const content=text('div'),navigation=text('div','','pagination');
    content.id='import-category-groups';
    const render=()=>{
      content.replaceChildren();
      for(const group of groups.slice(page*20,(page+1)*20)){
        const box=text('section','','settings-section-row'),copy=text('div');
        for(const variant of group.variants)copy.append(text('p',variant));
        copy.append(text('p',I18n.present('imports.categories.importable_count',{count:group.count}),'small-text muted'));
        if(group.existing_category_id)copy.append(text('p',I18n.present('imports.categories.existing',{name:saved.value.categories.find(c=>c.id===group.existing_category_id).name}),'small-text'));
        if(group.invalid_name)copy.append(text('p',I18n.present('imports.categories.invalid_name'),'notice warning'));
        const select=document.createElement('select');select.dataset.categoryGroup=group.reference;
        select.setAttribute('aria-label',group.variants.join(' · '));
        select.add(I18n.option('imports.categories.keep_automatic','@auto'));select.add(I18n.option('categories.uncategorised',''));
        for(const category of saved.value.categories)select.add(new Option(category.name,category.id));
        if(group.creation_name)select.add(I18n.option('imports.categories.to_create','new:'+group.reference,{name:group.creation_name}));
        select.value=draft.has(group.reference)?draft.get(group.reference):'@auto';
        select.addEventListener('change',()=>{if(select.value==='@auto')draft.delete(group.reference);else draft.set(group.reference,select.value);});
        box.append(copy,select);content.append(box);
      }
      previous.disabled=page===0;next.disabled=(page+1)*20>=groups.length;
      I18n.applyResolvedText(label,I18n.present('imports.preview.page_of',{page:page+1,pages:Math.ceil(groups.length/20)}));
    };
    const previous=action('common.pagination.previous','arrow-left-s-line',()=>{page--;render();},'secondary small'),label=text('span','','small-text'),next=action('common.pagination.next','arrow-right-s-line',()=>{page++;render();},'secondary small');
    navigation.append(previous,label,next);
    const reset=action('imports.categories.reset','refresh-line',()=>{draft.clear();render();},'secondary small');reset.id='reset-category-matches';
    const footer=text('div','','dialog-footer');
    const cancel=action('common.actions.cancel','close-line',()=>node.close(),'secondary');
    const apply=action('imports.categories.apply','checkbox-circle-line',()=>guarded(()=>{
      currentFile(saved.owner,{file:true,revision:true});if(review!==saved)throw fileError('data.conflict');
      saved.groupChoices=draft;applied=true;renderPreview();node.close();
    }),'primary');apply.id='apply-category-matches';footer.append(cancel,apply);
    parent.append(content,navigation,reset,footer);render();
  });
  dialog.addEventListener('close',()=>{
    if(initial&&!applied&&review===saved){
      invalidateReview();$('preview-panel').hidden=true;$('upload-panel').hidden=false;setImportStep('file');$('custom-preview').focus();
      // Reuse ordinary inspection to revoke abandoned server authority; no new invalidation protocol.
      mappingAction(()=>rpc('/api/import/inspect',{file_id:saved.file_id,sheet_name:saved.value.application.sheet_name,
        header_row:saved.value.application.header_row,delimiter:saved.value.application.file_format==='xlsx'?'auto':saved.value.application.delimiter}));
    }
  });
}
// Propose only an already-authorized candidate with one row in both directions.
// Incidence uses original candidates, never a greedy elimination of reserved IDs.
function transferProposals(saved){
  const reserved=new Set([...saved.choices.values()].map(choice=>choice.link_transaction_id).filter(Boolean));
  const incidence=new Map(),counts={proposed:0,ambiguous:0,none:0,unchanged:0,excluded:0},proposals=[];
  for(const row of saved.value.rows){
    if(!saved.choices.get(row.source_row)?.selected)continue;
    for(const candidate of row.transfer_suggestions){
      if(!incidence.has(candidate.transaction_id))incidence.set(candidate.transaction_id,new Set());
      incidence.get(candidate.transaction_id).add(row.source_row);
    }
  }
  for(const row of saved.value.rows){
    const choice=saved.choices.get(row.source_row),candidates=row.transfer_suggestions;
    if(row.classification!=='new'||!row.selectable||!choice.selected){counts.excluded++;continue;}
    if(choice.link_transaction_id||choice.match_planned_id||choice.link_decided){counts.unchanged++;continue;}
    if(row.matching_contended||row.needs_confirmation||row.plan_suggestions.length){counts.ambiguous++;continue;}
    if(!candidates.length){counts.none++;continue;}
    const id=candidates[0].transaction_id;
    if(candidates.length!==1||incidence.get(id)?.size!==1||reserved.has(id)){counts.ambiguous++;continue;}
    proposals.push({source_row:row.source_row,transaction_id:id});counts.proposed++;
  }
  return {counts,proposals};
}
function transferChoiceSignature(saved){
  return JSON.stringify({choices:[...saved.choices],groups:[...saved.groupChoices],currency:saved.confirm_missing_currency});
}
function openTransferMatches(){
  if(!review||operation.filesBusy)return;
  const saved=review;currentFile(saved.owner,{file:true,revision:true});
  const signature=transferChoiceSignature(saved),analysis=transferProposals(saved);
  accountingModal('imports.transfers.title','imports.dialog_context',(parent,dialog)=>{
    dialog.id='import-transfer-matches';
    parent.append(text('p',I18n.present('imports.transfers.scope'),'notice info'));
    if(analysis.proposals.length===0){
      // No unique match is a warning, not an error: the import itself can go on.
      const empty=text('div','','notice warning');
      empty.append(text('strong',I18n.present('imports.transfers.empty_title')),
        text('p',I18n.present('imports.transfers.empty_description')));
      parent.append(empty);
    }
    const table=summaryTable(parent,I18n.present('imports.transfers.summary'),['common.fields.information','common.fields.value'],[
      [I18n.present('imports.transfers.proposed'),String(analysis.counts.proposed)],
      [I18n.present('imports.transfers.ambiguous'),String(analysis.counts.ambiguous)],
      [I18n.present('imports.transfers.none'),String(analysis.counts.none)],
      [I18n.present('imports.transfers.unchanged'),String(analysis.counts.unchanged)],
      [I18n.present('imports.transfers.excluded'),String(analysis.counts.excluded)]
    ],[1]);
    table.classList.add('exchange-config-table');
    parent.append(text('p',I18n.present(analysis.proposals.length?'imports.transfers.not_saved':'imports.transfers.not_saved_empty'),'small-text'));
    const error=text('p','','notice danger');error.hidden=true;error.setAttribute('role','alert');parent.append(error);
    const footer=text('div','','dialog-footer');
    footer.append(action(analysis.proposals.length?'common.actions.cancel':'common.actions.close','close-line',()=>dialog.close()));
    if(analysis.proposals.length)footer.append(action('imports.transfers.apply','exchange-line',()=>{
      try{
        currentFile(saved.owner,{file:true,revision:true});
        if(operation.filesBusy||review!==saved||transferChoiceSignature(saved)!==signature)throw fileError('data.conflict');
        for(const proposal of analysis.proposals)saved.choices.get(proposal.source_row).link_transaction_id=proposal.transaction_id;
        renderPreview();dialog.close();
      }catch(problem){I18n.applyResolvedText(error,errorMessage(problem,true));error.hidden=false;}
    },'primary'));
    parent.append(footer);
  });
}
function rowChoice(row,choice){
  const selection=categorySelection(review,row),creation=selection.startsWith('new:');
  return {
    source_row:row.source_row,category_id:creation?null:selection||null,...(creation?{create_category_group:selection.slice(4)}:{}),
    confirm_possible:choice.confirm_possible,confirm_contended:choice.confirm_contended,
    ...(choice.link_transaction_id?{link_transaction_id:choice.link_transaction_id}:{}),
    ...(choice.match_planned_id?{match_planned_id:choice.match_planned_id}:{}),
    ...(choice.accept_differences?{accept_differences:true}:{})
  };
}
function updateSelection(){
  if(!review)return;
  const selected=[...review.choices.values()].filter(choice=>choice.selected).length;
  I18n.applyResolvedText($('selection-count'),I18n.present('imports.preview.selected_count',{
    count:selected
  }));
  $('confirm-import').disabled=operation.filesBusy||!selected;
  $('match-import-transfers').disabled=operation.filesBusy||!review.value.rows.some(row=>row.classification==='new'&&row.selectable&&review.choices.get(row.source_row).selected);
  const fresh=review.value.rows.filter(row=>row.selected&&row.selectable);
  $('select-new').checked=Boolean(fresh.length)&&fresh.every(row=>review.choices.get(row.source_row).selected);
}
function renderPreview(){
  if(!review)return;
  $('match-import-categories').hidden=!review.value.category_groups.length;
  const snapshot=native,value=review.value,page=getPreviewPage(),pages=Math.max(1,Math.ceil(value.rows.length/50));
  $('upload-panel').hidden=true;
  $('preview-panel').hidden=false;
  $('import-done').hidden=true;
  setImportStep('review');
  I18n.applyResolvedText($('preview-page-label'),I18n.present('imports.preview.page_of',{
    page:page+1,pages
  }));
  $('preview-previous').disabled=page===0;
  $('preview-next').disabled=page>=pages-1;
  const product=productsForConfig().find(item=>item.id===value.product_id);
  $('preview-destination').textContent=product?.name||'';
  I18n.applyResolvedText($('confirm-import-label'),I18n.present('imports.commit.confirm'));
  $('preview-summary').replaceChildren(...[[value.new_count,'imports.classification.new'],[value.possible_count,'imports.classification.possible'],[value.existing_count,'imports.classification.existing'],[value.invalid_row_count,'imports.preview.invalid_rows']].map(([count,key])=>{
    const box=text('div','','preview-stat');box.append(text('strong',String(count)),text('span',I18n.present(key)));return box;
  }));
  // File warnings (with the encoding note) and row problems are separate boxes: a warning asks for attention or
  // for the currency consent below, a row problem excludes its row. Neither changes what the engine decided.
  const notes=warnings(value.application.warnings,value.application.encoding);
  $('preview-errors').className='notice '+(value.application.warnings.length?'warning':'info');
  I18n.applyResolvedText($('preview-errors'),I18n.join(notes,' '));
  $('preview-errors').hidden=!notes.length;
  renderRowIssues(value.application.row_issues,value.invalid_row_count);
  // The consent belongs to this review: it starts unticked with every new review and lives in the review footer, so it
  // is never shown on the file or done steps. The commit and the engine still refuse an import without it.
  const missing=$('files-missing-currency'),consent=missing.querySelector('input');
  missing.hidden=!value.application.warnings.includes('currency.column_missing');
  consent.checked=review.confirm_missing_currency;consent.disabled=false;
  const categoryGroups=new Map(value.category_groups.map(group=>[group.reference,group]));
  const body=$('preview-body');
  body.replaceChildren();
  for(const row of value.rows.slice(page*50,(page+1)*50)){
    const choice=review.choices.get(row.source_row),candidate=row.candidate,tr=text('tr'),selection=Object.assign(document.createElement('input'),{
      type:'checkbox',checked:choice.selected,disabled:!row.selectable
    });
    selection.dataset.fileSelect=row.source_row;
    I18n.applyAttribute(selection,'aria-label','imports.preview.select_row',{
      row:row.source_row
    });
    const first=text('td');
    first.append(selection);
    const description=text('td','','desc');
    description.append(text('span',candidate.description,'description-text'),text('span',candidate.bank_category||'','sub-text'));
    const category=document.createElement('select');
    category.dataset.fileCategory=row.source_row;
    I18n.applyAttribute(category,'aria-label','imports.categories.for_row',{
      row:row.source_row
    });
    category.add(I18n.option('categories.uncategorised',''));
    category.add(I18n.option('imports.categories.keep_automatic','@auto'));
    for(const item of value.categories)category.add(new Option(item.name,item.id));
    const group=categoryGroups.get(row.category_group);
    if(group?.creation_name)category.add(I18n.option('imports.categories.to_create','new:'+group.reference,{name:group.creation_name}));
    category.value=categorySelection(review,row);
    category.disabled=!row.selectable;
    const categoryCell=text('td');
    categoryCell.append(category);
    if(group?.invalid_name)categoryCell.append(text('p',I18n.present('imports.categories.invalid_name'),'small-text'));
    // The review column's content is one group as wide as its widest control (badge, list), so the column fits it.
    const statusCell=text('td'),status=text('div','','review-status');statusCell.append(status);
    const statusBadge=text('span',I18n.present('imports.classification.'+row.classification),'status-badge');
    statusBadge.dataset.status=row.classification==='new'?'verified':row.classification==='possible'?'warning':'not_executable';status.append(statusBadge);
    for(const [flag,needed,key] of [['confirm_possible',row.classification==='possible','imports.preview.possible_consent'],['confirm_contended',row.matching_contended,'imports.preview.contended_consent']])if(needed){
      const control=check(key,flag);
      control.input.dataset.fileFlag=flag;
      control.input.dataset.sourceRow=row.source_row;
      control.input.checked=choice[flag];
      status.append(control.label);
    }
    for(const [kind,items,idField] of [['transfer',row.transfer_suggestions,'transaction_id'],['plan',row.plan_suggestions,'planned_id']])if(items.length&&row.selectable){
      const select=document.createElement('select');
      select.dataset.fileSuggestion=kind;
      select.dataset.sourceRow=row.source_row;
      I18n.applyAttribute(select,'aria-label','imports.suggestion.'+kind);
      select.add(I18n.option('imports.suggestion.none',''));
      for(const item of items){
        const name=kind==='transfer'?snapshot.movements.find(m=>m.id===item.transaction_id)?.description:snapshot.plans.find(p=>p.id===item.planned_id)?.description;
        select.add(new Option([fmtDate(item.date),name||'',money(item.amount_minor)].join(' · '),item[idField]));
      }
      select.value=choice[kind==='transfer'?'link_transaction_id':'match_planned_id']||'';
      status.append(field('imports.suggestion.'+kind,select));
    }
    const proposal=row.plan_suggestions.find(item=>item.planned_id===choice.match_planned_id);
    if(proposal?.has_differences){
      status.append(text('p',I18n.present('imports.preview.match_differences',{
        date:fmtDate(proposal.date),amount:money(proposal.amount_minor)
      }),'small-text'));
      const accept=check('imports.preview.accept_differences','accept_differences');
      accept.input.dataset.fileFlag='accept_differences';
      accept.input.dataset.sourceRow=row.source_row;
      accept.input.checked=choice.accept_differences;
      status.append(accept.label);
    }
    tr.append(first,text('td',fmtDate(candidate.date),'date-cell'),description,text('td',product?.name||''),categoryCell,text('td',I18n.present(candidate.kind==='income'?'transactions.kinds.income':'transactions.kinds.expense')),text('td',money(signed(candidate)),'number'),statusCell);
    body.append(tr);
  }
  updateSelection();
  reviewResize?.render();
}
// The text a review row's category list shows, for fitting the Category column to every row of the review.
function categoryLabel(row){
  const value=categorySelection(review,row);
  if(value==='')return I18n.present('categories.uncategorised').text;
  if(value==='@auto')return I18n.present('imports.categories.keep_automatic').text;
  if(value.startsWith('new:'))return I18n.present('imports.categories.to_create',{name:review.value.category_groups.find(group=>'new:'+group.reference===value)?.creation_name||''}).text;
  return review.value.categories.find(item=>item.id===value)?.name||'';
}
// Defensive guard: the interface asks for these consents before enabling the
// commit. If one is missing, the message repeats the consent still to give.
const consentMissing=key=>localError('import.consent_missing',key);
async function commitImport(){
  if(operation.filesBusy||!review)return;
  const saved=review;
  currentFile(saved.owner,{
    file:true,revision:true
  });
  const rows=saved.value.rows.filter(row=>saved.choices.get(row.source_row).selected).map(row=>rowChoice(row,saved.choices.get(row.source_row)));
  if(!rows.length)return;
  if(saved.value.application.warnings.includes('currency.column_missing')&&!saved.confirm_missing_currency)throw consentMissing('imports.preview.currency_consent');
  for(const row of rows){
    const source=saved.bySource.get(row.source_row);
    if(source.classification==='possible'&&!row.confirm_possible)throw consentMissing('imports.preview.possible_consent');
    if(source.matching_contended&&!row.confirm_contended)throw consentMissing('imports.preview.contended_consent');
    if(source.plan_suggestions.find(item=>item.planned_id===row.match_planned_id)?.has_differences&&!row.accept_differences)throw consentMissing('imports.preview.accept_differences');
  }
  const signature=JSON.stringify({rows,currency:saved.confirm_missing_currency});
  const needed=new Set(rows.map(row=>row.create_category_group).filter(Boolean));
  const names=saved.value.category_groups.filter(group=>needed.has(group.reference)).map(group=>group.creation_name);
  const consent=await confirmFileImport(I18n.present('imports.commit.question',{count:rows.length}),names);
  if(!consent)return;
  currentFile(saved.owner,{
    file:true,revision:true
  });
  if(review!==saved||JSON.stringify({rows:saved.value.rows.filter(row=>saved.choices.get(row.source_row).selected).map(row=>rowChoice(row,saved.choices.get(row.source_row))),currency:saved.confirm_missing_currency})!==signature)throw fileError('data.conflict');
  operation.filesBusy=true;
  updateSelection();
  try{
    const result=await mutate('/api/import/commit',{
      preview_id:saved.value.preview_id,expected_revision:saved.value.revision,rows,confirm_missing_currency:saved.confirm_missing_currency
    });
    review=null;
    upload=null;
    fileReview(null);
    // The consent belonged to the review just imported: it is not carried to the next one.
    $('files-missing-currency').querySelector('input').checked=false;
    await refresh();
    $('preview-panel').hidden=true;
    $('upload-panel').hidden=true;
    $('import-done').hidden=false;
    setImportStep('done');
    I18n.applyResolvedText($('import-done-text'),I18n.present('imports.commit.done',{
      count:result.created_count
    }));
  }
      catch(problem){
    if(saved.owner.generation===generation&&saved.owner.serial===serial){
      invalidateReview();
      if(['engine.uncertain','view.superseded'].includes(problem.code))upload=null;
    }
    throw problem;
  }
      finally{
    operation.filesBusy=false;
    if(review)updateSelection();
  }
}
async function inspectRequest(body){
  if(!upload)throw fileError('files.choose_file');
  const owner=captureFile(),file=upload,prefix=body.prefix||(body.model_sample?'model-preview':'custom');
  const previous=fileInspection(prefix),labels=previous?fileLabels(prefix):null;
  const options={...(body.options||{})},base=body.base||body.options||{};
  const xlsx=/\.xlsx$/i.test(file.name),initial=!file.raw;
  const automatic=base.header_row===null&&Boolean(base.columns?.date)&&(options.header_row===null||options.header_row===undefined);
  const headerRow=options.header_row===undefined?(base.header_row??1):Number(options.header_row);
  const delimiter=xlsx?'auto':options.delimiter||base.delimiter||'auto';
  const readOptions={sheet:options.sheet??0,header_row:automatic?null:headerRow,
    delimiter:options.delimiter||base.delimiter||'auto',amount_mode:options.amount_mode||base.amount_mode||'signed',
    decimal:options.decimal||base.decimal||'auto',date_format:options.date_format||base.date_format||'auto',mapping:{}};
  const chooseSheet=tables=>{
    if(options.sheet!==undefined){
      const table=tables[options.sheet];
      if(!table)throw fileError('import.sheet_not_found');
      return table.name;
    }
    if(base.sheet_names?.length){
      const allowed=tables.filter(table=>base.sheet_names.includes(table.name));
      if(allowed.length!==1)throw fileError(allowed.length?'import.sheet_required':'import.sheet_not_found');
      return allowed[0].name;
    }
    return tables[0]?.name??null;
  };
  invalidateReview();const epoch=previewEpoch;
  if(previous)previous.valid=false;
  mappingControl(prefix,'sample-head').replaceChildren();mappingControl(prefix,'sample-body').replaceChildren();
  const check=()=>{currentFile(owner,{file:true});if(upload!==file||epoch!==previewEpoch)throw fileError('view.superseded');};
  try{
    // First obtain actual sheet metadata. Saved model sheet names are not evidence of this file's sheets.
    let sheetName=xlsx&&!initial?chooseSheet(file.raw.tables):null;
    let value=await rpc('/api/import/inspect',{file_id:file.id,delimiter,sheet_name:sheetName,header_row:initial||automatic?null:headerRow});check();
    file.raw=value.inspection;
    if(xlsx){sheetName=chooseSheet(file.raw.tables);readOptions.sheet=file.raw.tables.findIndex(table=>table.name===sheetName);}
    if(automatic){
      let tested;
      try{
        tested=await rpc('/api/models/test',{file_id:file.id,model:nativeModel(base),sheet_name:sheetName});
      }catch(error){
        // The saved model is applied only to find its header row. A setting the file cannot decide (date order,
        // separator, decimal separator, header row, sheet) keeps its field and is shown under that control. Any
        // other data.invalid of a saved, already validated model on this route is its headers not found, each once,
        // in one row (pecunia/import_mapping.py): the model's columns are missing here.
        if(error.code==='data.invalid'&&!Object.hasOwn(SETTING_REFUSALS,error.field||''))throw fileError('import.columns_missing');
        throw error;
      }
      check();
      value=await rpc('/api/import/inspect',{file_id:file.id,delimiter,sheet_name:sheetName,header_row:tested.application.header_row});check();
      file.raw=value.inspection;
    }else if(initial&&(headerRow!==1||(xlsx&&readOptions.sheet!==0))){
      value=await rpc('/api/import/inspect',{file_id:file.id,delimiter,sheet_name:sheetName,header_row:headerRow});check();
      file.raw=value.inspection;
    }
    const result=inspectionView(file.raw,base,readOptions);
    if(!result.valid)throw fileError('import.header_invalid');
    if(labels){
      result.options.mapping={};result.unseenColumns=[];result.missing_headers=[];
      for(const [field,label]of Object.entries(labels))if(label){
        const column=result.columns.find(column=>column.usable&&column.label===label);
        if(column)result.options.mapping[field]=column.id;else result.missing_headers.push(label);
      }
    }
    return result;
  }catch(error){
    check();
    if(initial&&file.raw){
      // An unusable initial header still leaves real sheet/row controls available, with no valid mapping.
      const invalid=inspectionView(file.raw,base,readOptions);
      invalid.valid=false;invalid.options.mapping={};invalid.unseenColumns=[];
      fileRenderInspection(prefix,invalid,file.name);
      $(prefix+'-mapping-panel').hidden=false;
    }
    throw error;
  }
}

async function sample(file){
  const owner=captureFile();
  await uploadFile(file,'model');
  if(owner.generation!==generation)throw fileError('view.superseded');
  return {
    filename:file.name,native_id:upload.id
  };
}
function startModel(){
  modelOwner=captureFile();
}
function requireModel(){
  if(!modelOwner)throw fileError('data.conflict');
  currentFile(modelOwner,{
    revision:true
  });
}
async function validateModel(model){
  requireModel();
  const value=await rpc('/api/models/validate',{
    model:nativeModel(model),resolve_name:true
  });
  requireModel();
  return {
    model:value.models[0],matching:value.revision===modelOwner.revision?value.matching_model:null
  };
}
async function testModel(body){
  requireModel();
  if(!upload||upload.purpose!=='model')throw fileError('files.choose_file');
  const owner=captureFile(),index=body.options?.sheet||0;
  const value=await rpc('/api/models/test',{
    file_id:upload.id,model:nativeModel(body.model),sheet_name:upload.raw?.tables[index]?.name||null
  });
  currentFile(owner,{
    file:true,revision:true
  });
  const application=value.application;
  fileWarning('model-preview',I18n.join(warnings(application.warnings,application.encoding),' '));
  return {
    // The test's row problems have the import preview's form: each line gives the field and its reason, and the count
    // is of rows, as its text says, not of problems (a row can have several).
    count:application.candidates.length,error_count:new Set(application.row_issues.map(issue=>issue.source_row)).size,rows:application.candidates.map(row=>({
      ...row,amount_minor:signed(row)
    })),errors:application.row_issues.map(issue=>({
      row:issue.source_row,message:fieldMessage(issue)
    }))
  };
}
async function importModels(textValue){
  const owner=captureFile(),value=await rpc('/api/models/import-preview',undefined,{
    rawJson:textValue
  });
  currentFile(owner,{
    revision:true
  });
  return value;
}
async function validateModels(models){
  const owner=captureFile(),value=await rpc('/api/models/import-preview',{
    format:'pecunia-import-templates',format_version:1,templates:models.map(model=>nativeModel(model,{
      portable:true
    }))
  });
  currentFile(owner,{
    revision:true
  });
  return value;
}
function productChanged(){
  if(review&&review.product_id!==$('import-account').value)invalidateReview('imports.preview.conflict');
}
function stateChanged(){
  if(batchView?.controls&&!batchView.dialog._pending&&!batchCurrent(batchView)){
    batchView.controls.consent.checked=false;batchView.controls.consent.disabled=true;batchView.controls.button.disabled=true;
    batchReadError(batchView,failure('data.conflict'));
  }
  if(review&&review.owner.revision!==native?.revision)invalidateReview('imports.preview.conflict');
}
function resetFile(){
  serial++;
  upload=null;
  invalidateReview();
}
function renderImportPicker(){
  const selected=productFor($("import-account").value),trigger=$("import-product-trigger");
  trigger.disabled=$("import-account").disabled||!selected;
  I18n.applyHTML(trigger,selected?`<span class="product-picker-name">${esc(selected.name)}</span>${productTypeBadge(selected.type)}<svg class="picker-chevron" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" focusable="false"><use href="/assets/arrow-right-s-line.svg" transform="rotate(90 12 12)"></use></svg>`:I18n.html("imports.no_products"));
  I18n.applyHTML($("import-product-options"),productsForConfig().map(product=>`<button type="button" role="option" tabindex="-1" class="product-picker-option" data-product-choice="${esc(product.id)}" aria-selected="${product.id===selected?.id}">${remixIcon(productIcon(product.type))}<span class="product-picker-name">${esc(product.name)}</span>${productTypeBadge(product.type)}<span class="picker-check" aria-hidden="true">${product.id===selected?.id?remixIcon("checkbox-circle-line"):""}</span></button>`).join(""));
}
function closeImportPicker(focus=false){
  $("import-product-options").hidden=true;
  $("import-product-trigger").setAttribute("aria-expanded","false");
  if(focus)$("import-product-trigger").focus();
}
function openImportPicker(index=null){
  if($("import-product-trigger").disabled)return;
  $("import-product-options").hidden=false;
  $("import-product-trigger").setAttribute("aria-expanded","true");
  const buttons=[...$("import-product-options").querySelectorAll("[data-product-choice]")];
  const selected=buttons.findIndex(button=>button.dataset.productChoice===$("import-account").value);
  buttons[index===null?Math.max(0,selected):Math.max(0,Math.min(index,buttons.length-1))]?.focus();
}
function chooseImportProduct(id){
  if($("import-account").disabled||!productFor(id))return;
  $("import-account").value=id;
  updateImportProduct();
  closeImportPicker(true);
}
function setImportBusy(busy){
  $("import-account").disabled=busy;
  renderImportPicker();
  if(busy)closeImportPicker();
}
function setupImportPicker(){
  $("import-product-trigger").addEventListener("click",()=>{
    if($("import-product-options").hidden)openImportPicker();else closeImportPicker(true);
  });
  document.addEventListener("click",event=>{
    const choice=event.target.closest("[data-product-choice]");if(choice)chooseImportProduct(choice.dataset.productChoice);
    else if(!event.target.closest("#import-product-picker"))closeImportPicker();
  });
  $("import-product-picker").addEventListener("keydown",event=>{
    if(event.key==="Escape"){
      event.preventDefault();closeImportPicker(true);return;
    }
    if(event.key==="Tab"){
      closeImportPicker();return;
    }
    const buttons=[...$("import-product-options").querySelectorAll("[data-product-choice]")],current=buttons.indexOf(event.target);
    if(["ArrowDown","ArrowUp","Home","End"].includes(event.key)){
      event.preventDefault();
      let index=event.key==="Home"?0:event.key==="End"?buttons.length-1:current<0?null:Math.max(0,Math.min(buttons.length-1,current+(event.key==="ArrowDown"?1:-1)));
      openImportPicker(index);return;
    }
    if(event.key.length===1&&event.key!==" "&&!event.ctrlKey&&!event.altKey&&!event.metaKey){
      const now=Date.now();pickerSearch=now-pickerSearchAt<700?pickerSearch+event.key:event.key;pickerSearchAt=now;
      const index=productsForConfig().findIndex(product=>badgeSortKey(product.name).startsWith(badgeSortKey(pickerSearch)));
      if(index>=0){
        event.preventDefault();openImportPicker(index);
      }
    }
  });
}
function updateImportProduct(){
  productChanged();
  // Without products a new import cannot be completed: CSS hides its controls while this explanation is shown.
  // An import begun before the last product was removed is abandoned, including an upload still in flight
  // (customBusy): resetImport advances `serial`, so uploadFile discards the late reply as superseded. resetImport
  // clears these four values before it calls this function again, so the reset runs once.
  const noProducts=!productsForConfig().length;
  if(noProducts&&(customBusy||customUpload||customInspection||upload?.purpose==='import'))resetImport();
  $("import-no-products").hidden=!noProducts;
  $("import-file").disabled=noProducts||customBusy;
  const product=productFor($("import-account").value);
  renderImportPicker();
  I18n.applyResolvedText($("import-title"),I18n.present("imports.title"));
  I18n.applyResolvedText($("import-file-label"),I18n.present("imports.file.choose"));
  // Amounts without a currency are read in the profile's currency: it is stated with the destination. The three
  // facts are separate items so that CSS can set them on one line and wrap them when the column is narrow.
  I18n.applyHTML($("import-product-note"),product?`<span class="import-note-item"><strong>${I18n.html("imports.preview.destination")}</strong> ${esc(product.name)} · ${I18n.markup(productTypeLabel(product.type,true))}.</span><span class="import-note-item"><strong>${I18n.html("imports.preview.profile_currency")}</strong> ${esc(monetary?.currency_code||'')}.</span><span class="import-note-item">${I18n.html("imports.categories.kept")}</span>`:I18n.html("imports.no_products_hint"));
}
function resetImport(){
  clearToast({key:'import-file'});
  // A new file starts without the messages of the previous one.
  clearMappingError('custom');clearError('custom-source-error');
  resetFile();
  $('import-auto-categories').checked=false;updateAutoCategories();
  importGeneration++;
  customSequence++;
  customUpload=null;
  customInspection=null;
  $("custom-mapping-panel").hidden=true;
  closeModelPicker();
  setCustomBusy(false);
  $("custom-template").value="";
  renderImportModels();
  setImportBusy(false);
  I18n.applyResolvedText($("confirm-import-label"),I18n.present("imports.commit.confirm"));
  $("preview-destination").textContent="";
  updateImportProduct();
  preview=null;
  $("upload-panel").hidden=false;
  $("preview-panel").hidden=true;
  $("import-done").hidden=true;
  $("upload-status").textContent="";
  $("import-file").value="";
  setImportStep("file");
  $("dropzone").hidden=false;
}
function setImportStep(current){
  const steps=["file","review","done"],index=steps.indexOf(current);
  steps.forEach((s,i)=>{
    const node=$("step-"+s);node.classList.toggle("active",i<=index);if(s===current)node.setAttribute("aria-current","step");else node.removeAttribute("aria-current");
  });
}
function importModelChoices(){
  return [{
    id:"",name:t("imports.mapping.no_model")
  },...(state.import_templates||[])];
}
function importModelBadge(model){
  return model?.product_type?productTypeBadge(model.product_type):model?.id?`<span class="product-type-badge model-generic-badge">${I18n.html("models.options.all_product_types")}</span>`:"";
}
function renderModelPicker(){
  const choices=importModelChoices(),selected=choices.find(model=>model.id===$("custom-template").value)||choices[0];
  const trigger=$("import-model-trigger");
  trigger.disabled=$("custom-template").disabled;
  I18n.applyHTML(trigger,'<span class="product-picker-name">'+I18n.markup(selected.id?selected.name:I18n.present('imports.mapping.no_model'))+'</span>'+importModelBadge(selected)+'<svg class="picker-chevron" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" focusable="false"><use href="/assets/arrow-right-s-line.svg" transform="rotate(90 12 12)"></use></svg>');
  I18n.applyHTML($("import-model-options"),choices.map(model=>'<button type="button" role="option" tabindex="-1" class="product-picker-option" data-model-choice="'+esc(model.id)+'" aria-selected="'+(model.id===selected.id)+'">'+remixIcon("file-list-3-line")+'<span class="product-picker-name">'+I18n.markup(model.id?model.name:I18n.present('imports.mapping.no_model'))+'</span>'+importModelBadge(model)+'<span class="picker-check" aria-hidden="true">'+(model.id===selected.id?remixIcon("checkbox-circle-line"):"")+'</span></button>').join(""));
}
function closeModelPicker(focus=false){
  $("import-model-options").hidden=true;
  $("import-model-trigger").setAttribute("aria-expanded","false");
  if(focus)$("import-model-trigger").focus();
}
function openModelPicker(index=null){
  if($("import-model-trigger").disabled)return;
  $("import-model-options").hidden=false;
  $("import-model-trigger").setAttribute("aria-expanded","true");
  const buttons=[...$("import-model-options").querySelectorAll("[data-model-choice]")];
  const selected=buttons.findIndex(button=>button.dataset.modelChoice===$("custom-template").value);
  buttons[index===null?Math.max(0,selected):Math.max(0,Math.min(index,buttons.length-1))]?.focus();
}
async function chooseImportModel(id){
  if($("custom-template").disabled||!importModelChoices().some(model=>model.id===id))return;
  $("custom-template").value=id;
  renderImportModels(id);
  closeModelPicker(true);
  // Through mappingAction, as when a file is loaded with a model: a problem goes under its control or in the
  // section, not to a generic notice.
  if(customUpload)await mappingAction(applyModel);
}
function setupModelPicker(){
  let search="",searchedAt=0;
  $("import-model-trigger").addEventListener("click",()=>{
    if($("import-model-options").hidden)openModelPicker();else closeModelPicker(true);
  });
  document.addEventListener("click",event=>{
    const choice=event.target.closest("[data-model-choice]");
    if(choice)guarded(()=>chooseImportModel(choice.dataset.modelChoice));
    else if(!event.target.closest("#import-model-picker"))closeModelPicker();
  });
  $("import-model-picker").addEventListener("keydown",event=>{
    if(event.key==="Escape"){
      event.preventDefault();closeModelPicker(true);return;
    }
    if(event.key==="Tab"){
      closeModelPicker();return;
    }
    const buttons=[...$("import-model-options").querySelectorAll("[data-model-choice]")],current=buttons.indexOf(event.target);
    if(["ArrowDown","ArrowUp","Home","End"].includes(event.key)){
      event.preventDefault();
      openModelPicker(event.key==="Home"?0:event.key==="End"?buttons.length-1:current<0?null:Math.max(0,Math.min(buttons.length-1,current+(event.key==="ArrowDown"?1:-1))));return;
    }
    if(event.key.length===1&&event.key!==" "&&!event.ctrlKey&&!event.altKey&&!event.metaKey){
      const now=Date.now();search=now-searchedAt<700?search+event.key:event.key;searchedAt=now;
      const index=importModelChoices().findIndex(model=>badgeSortKey(model.name).startsWith(badgeSortKey(search)));
      if(index>=0){
        event.preventDefault();openModelPicker(index);
      }
    }
  });
}
function renderImportModels(selectedId=$("custom-template").value){
  const templates=state.import_templates||[];
  I18n.applyHTML($("custom-template"),I18n.optionHTML("imports.mapping.no_model","")+templates.map(t=>'<option value="'+esc(t.id)+'">'+esc(t.name)+'</option>').join(""));
  $("custom-template").value=templates.some(t=>t.id===selectedId)?selectedId:"";
  I18n.applyResolvedText($("save-custom-template-label"),$("custom-template").value?I18n.present("models.update"):I18n.present("models.save"));
  $("custom-template").disabled=!state.capabilities?.model_only_import;
  renderModelPicker();
}
function setCustomBusy(busy){
  customBusy=busy;
  for(const id of ["custom-sheet","custom-header","custom-delimiter","custom-reinspect","custom-amount-mode","custom-decimal","custom-date-format","custom-preview","custom-template","custom-reset",...customFields.map(f=>"custom-map-"+f)])$(id).disabled=busy;
  updateCurrentImportOnly();
  $("custom-template").disabled=busy||!state.capabilities?.model_only_import;
  $("custom-delimiter").disabled=busy||customInspection?.file_format==='xlsx';
  $("import-file").disabled=busy||!productsForConfig().length;
  setImportBusy(busy);
  renderModelPicker();
  if(busy)closeModelPicker();
}
function mappingControl(prefix,id){
  return $(prefix+"-"+id);
}
function customOptions(prefix="custom"){
  const value=id=>mappingControl(prefix,id).value;
  return {
    sheet:Number(value("sheet")),header_row:value("header")===""?null:Number(value("header")),delimiter:value("delimiter")||"auto",amount_mode:value("amount-mode")||"signed",decimal:value("decimal")||"auto",date_format:value("date-format")||"auto",mapping:Object.fromEntries(activeCustomFields(prefix).map(field=>[field,value("map-"+field)]))
  };
}
function activeCustomFields(prefix){
  const split=SEPARATE_AMOUNT_MODES.includes(mappingControl(prefix,"amount-mode").value);
  return customFields.filter(field=>split?field!=="amount":field!=="income"&&field!=="expense");
}
function updateCustomMappingChoices(prefix="custom",inspection=customInspection){
  if(!inspection)return;
  const fields=activeCustomFields(prefix),values={
  },used=new Set();
  for(const field of fields){
    const value=mappingControl(prefix,"map-"+field).value;
    values[field]=value&&!used.has(value)?value:"";
    if(values[field])used.add(value);
  }
  for(const field of customFields){
    const current=values[field]||"";
    const select=mappingControl(prefix,"map-"+field);
    const required=field==="date"||field==="description"||(field==="amount"&&!SEPARATE_AMOUNT_MODES.includes(mappingControl(prefix,"amount-mode").value));
    I18n.applyHTML(select,I18n.optionHTML(required?"imports.mapping.choose_column":field==="currency"?"imports.mapping.not_present":"imports.mapping.do_not_import","")+[...inspection.columns,...(inspection.unseenColumns||[])].filter(c=>!used.has(c.id)||c.id===current).map(c=>'<option '+(c.usable===false||c.unseen?'disabled ':'')+'value="'+esc(c.id)+'"'+(c.unseen?' lang="'+esc(I18n.present("models.sample.column_missing").language)+'"':'')+'>'+esc(c.label)+(c.unseen?' · '+esc(t("models.sample.column_missing")):c.letter?' ['+c.letter+']':'')+'</option>').join(""));
    select.value=current;
  }
}
function currentImportOnly(){
  return CURRENT_IMPORT_ONLY_AMOUNT_MODES.includes($("custom-amount-mode").value);
}
// Before saving can be attempted, explain that these matches cannot become a template and disable saving them.
function updateCurrentImportOnly(){
  const only=currentImportOnly(),note=$("custom-current-import-only");
  if(only&&note.hidden){note.hidden=false;I18n.applyResolvedText(note,I18n.present("imports.mapping.current_import_only"));}
  else if(!only){note.hidden=true;note.replaceChildren();}
  if(only)$("custom-amount-mode").setAttribute("aria-describedby","custom-current-import-only");
  else $("custom-amount-mode").removeAttribute("aria-describedby");
  for(const id of ["custom-template-name","save-custom-template"])$(id).disabled=customBusy||only;
}
function updateCustomAmountFields(prefix="custom",inspection=customInspection){
  const split=SEPARATE_AMOUNT_MODES.includes(mappingControl(prefix,"amount-mode").value);
  mappingControl(prefix,"field-amount").hidden=split;
  mappingControl(prefix,"field-income").hidden=!split;
  mappingControl(prefix,"field-expense").hidden=!split;
  // Income and expense are required together, not each: one of the two columns is enough (pecunia/settings.py).
  // Their shared asterisk is explained by a note shown with them, which both describe; neither is aria-required.
  const hint=mappingControl(prefix,"income-expense-hint");
  if(hint)hint.hidden=!split;
  mappingControl(prefix,"map-amount").setAttribute("aria-required",String(!split));
  updateCustomMappingChoices(prefix,inspection);
  if(prefix==="custom"){updateAutoCategories();updateCurrentImportOnly();}
}
function renderCustomInspection(result){
  customInspection=result;
  renderColumnMapping("custom",result);
  $("custom-mapping-panel").hidden=false;
  const filename=text('strong',customUpload?.filename||I18n.present('imports.file.selected_placeholder'));
  I18n.applyResolvedText($("upload-status"),I18n.present('imports.file.ready',{filename:{text:filename.textContent,node:filename}}));
}
function renderColumnMapping(prefix,result){
  const control=id=>mappingControl(prefix,id);
  if(prefix===modelMappingPrefix){
    // Saved header names support editing, but are not a freshly read sample.
    const hasSample=Boolean(modelEditorUpload);
    control('sample-table').closest('.custom-sample-preview').hidden=!hasSample;
    $('model-preview-mapping-panel').querySelector('[data-i18n="models.sample.real_file"]').hidden=!hasSample;
  }
  I18n.applyHTML(control("sheet"),result.sheets.map(s=>'<option value="'+esc(s.id)+'">'+esc(s.name)+'</option>').join(""));
  control("sheet").value=result.options.sheet;
  control("header").value=result.options.header_row;
  control("delimiter").value=result.options.delimiter;
  control("delimiter").closest("label").hidden=result.file_format==='xlsx';
  control("sheet").closest("label").hidden=result.file_format==='csv';
  control("delimiter").disabled=result.file_format==='xlsx';
  control("amount-mode").value=result.options.amount_mode;
  control("decimal").value=result.options.decimal;
  control("date-format").value=result.options.date_format;
  for(const field of customFields){
    I18n.applyHTML(control("map-"+field),[...result.columns,...(result.unseenColumns||[])].map(c=>'<option '+(c.usable===false||c.unseen?'disabled ':'')+'value="'+esc(c.id)+'">'+esc(c.label)+'</option>').join(""));
    control("map-"+field).value=result.options.mapping[field]||"";
  }
  control("sample-table").classList.remove("table-user-widths");
  // No usable columns leave the heading empty, which hides the whole sample (title and box).
  I18n.applyHTML(control("sample-head"),result.columns.length?'<tr>'+result.columns.map(c=>{
    const label=esc(c.label),resize=I18n.present("imports.preview.resize_column",{
      name:c.label
    }),width=I18n.present("common.table.resize_column",{name:c.label});
    // The movements table's heading: a width button shown on hover or focus, then the draggable divider.
    return `<th scope="col" class="table-resizable-heading"><span class="custom-sample-text" title="${label}">${label}</span><button type="button" class="table-column-width" ${I18n.htmlAttribute("aria-label",width)}>${remixIcon('arrow-right-up-box-line')}</button><button type="button" class="import-column-resize" ${I18n.htmlAttribute("aria-label",resize)}></button></th>`;
  }).join("")+'</tr>':'');
  const count=Math.max(0,...result.columns.map(c=>c.samples.length));
  I18n.applyHTML(control("sample-body"),Array.from({
    length:count
  },(_,i)=>'<tr>'+result.columns.map(c=>'<td><span class="custom-sample-text" title="'+esc(c.samples[i]||"")+'">'+esc(c.samples[i]||"")+'</span></td>').join("")+'</tr>').join(""));
  control("warning").hidden=!result.missing_headers.length;
  I18n.applyResolvedText(control("warning"),I18n.join([I18n.present("models.test.missing_columns")," ",result.missing_headers.join(", "),I18n.present("models.test.correct_matches")]));
  updateCustomAmountFields(prefix,result);
  if(result.native_notes?.length){
    const warning=control('warning');
    if(warning.hidden)warning.replaceChildren();
    else if(warning.textContent)warning.append(' ');
    warning.append(text('span',I18n.join(result.native_notes,' ')));
    warning.hidden=false;
  }
}
async function inspectCustom(templateId="", options={
}){
  return inspect("custom",(state.import_templates||[]).find(model=>model.id===templateId)||{},options);
}


function hasPendingImport({languageChange=false}={}){
  // Language changes reload the page; ordinary navigation can retain an unchanged mapping.
  if(languageChange&&(operation.filesBusy||$('import-file').disabled&&productsForConfig().length>0))return true;
  if(preview&&$('import-done').hidden)return true;
  if(!$('import-done').hidden)return false;
  if(!customUpload||!customInspection||$('custom-mapping-panel').hidden)return false;
  if(languageChange)return true;
  const read=customInspection.options,now=customOptions();
  return ['sheet','header_row','delimiter','amount_mode','decimal','date_format'].some(key=>String(now[key])!==String(read[key]))||
    Object.entries(now.mapping).some(([field,value])=>value!==(read.mapping?.[field]||''));
}

function bindImportDropzone(zone,input,load){
  input.addEventListener("change",event=>load(event.target.files[0]));
  zone.addEventListener("dragover",event=>{
    event.preventDefault();if(!input.disabled)zone.classList.add("dragover");
  });
  zone.addEventListener("dragleave",()=>zone.classList.remove("dragover"));
  zone.addEventListener("drop",event=>{
    event.preventDefault();zone.classList.remove("dragover");if(!input.disabled)load(event.dataTransfer.files[0]);
  });
}
function activeSettingsModels(){
  return settingsModels.filter(model=>!pendingModelDeletes.has(model.id));
}
function settingsModelsPayload(){
  const known=new Set((state.import_templates||[]).map(model=>model.id));
  return activeSettingsModels().map(model=>({
    ...model,id:known.has(model.id)?model.id:null
  }));
}
function renderSettingsModels(){
  $("settings-models-panel").hidden=!state.capabilities?.settings_import_models;
  for(const id of ["import-models","export-models"])$(id).hidden=!state.capabilities?.import_template_exchange;
  $("export-models").disabled=!activeSettingsModels().length;
  I18n.applyHTML($("settings-models"),settingsModels.length?settingsModels.map((model,index)=>{
    const pending=pendingModelDeletes.has(model.id),tone=model.product_type?' data-product-tone="'+esc(productTone(model.product_type))+'"':"";
    return '<div class="settings-badge'+(pending?' model-removing':'')+'" role="listitem" data-badge-list="models" data-badge-index="'+index+'"'+tone+'><button type="button" class="button-with-icon badge-name" data-edit-model="'+esc(model.id)+'" '+(pending?'disabled':'')+'>'+remixIcon("edit-line")+'<span>'+esc(model.name)+'</span><span class="badge-detail">'+importModelBadge(model)+'</span></button>'+(state.capabilities?.import_template_exchange?'<button type="button" class="button-with-icon badge-remove" data-export-model="'+esc(model.id)+'" '+(pending?'disabled ':'')+I18n.htmlAttribute('aria-label',I18n.join([I18n.present('models.exchange.export_title'),model.name],' · '))+'>'+remixIcon("download-2-line")+'</button>':'')+'<button type="button" class="button-with-icon badge-remove" '+'data-remove-model'+'="'+esc(model.id)+'" '+(pending?'disabled ':'')+I18n.htmlAttribute('aria-label',I18n.join([I18n.present('common.actions.delete'),model.name],' '))+'>'+remixIcon("close-line")+'</button></div>';
  }).join(""):`<p class="badges-empty">${I18n.html("models.list.empty")}</p>`);
}
async function removeSettingsModel(id){
  if(pendingModelDeletes.has(id)||!settingsModels.some(model=>model.id===id))return;
  if(!await confirmDeletion(I18n.present("common.delete_named_question",{
    name:settingsModels.find(m=>m.id===id).name
  })))return;
  if(pendingModelDeletes.has(id))return;
  pendingModelDeletes.add(id);
  renderSettingsModels();
  try{await persistModelSettings();}
  finally{pendingModelDeletes.delete(id);renderSettingsModels();updateModelStatus();}
}
function closeModelEditor(){
  clearModelNameError();clearModelFileError();clearToast({owner:$("model-editor-dialog")});
  modelEditorGeneration++;
  modelSampleSequence++;
  modelEditorUpload=null;
  resetPreviewModelForm();
  $("model-editor-dialog").close();
  $("model-sample-preview").hidden=true;
  $("model-sample-head").innerHTML="";
  $("model-sample-body").innerHTML="";
  $("model-test-status").textContent="";
}
function openModelEditor(id=null){
  if(!state.capabilities?.model_only_import){
    showError(I18n.present("models.restart_required"));
    return;
  }
  const model=id===null?null:settingsModels.find(item=>item.id===id);
  if(id!==null&&(!model||pendingModelDeletes.has(id)))return;
  startModel();
  modelEditorGeneration++;
  modelSampleSequence++;
  modelEditorUpload=null;
  modelEditorId=id;
  modelEditorBase=JSON.parse(JSON.stringify(model||{
    format_version:1,name:"",columns:{
    },description_headers:[],currency_headers:[],sheet_names:[],header_row:1,amount_mode:"signed",delimiter:"auto",decimal:"auto",date_format:"auto"
  }));
  I18n.applyResolvedText($("model-editor-title"),model?I18n.present("models.editor.edit_title"):I18n.present("models.editor.new_title"));
  $("model-name").value=modelEditorBase.name;
  I18n.applyHTML($("model-product-type"),I18n.optionHTML("models.options.all_product_types","")+Object.entries(productTypes()).map(([type,definition])=>'<option value="'+esc(type)+'" lang="'+esc(productTypeLabel(type,true).language||I18n.language)+'">'+esc(definition.label)+'</option>').join(""));
  $("model-product-type").value=modelEditorBase.product_type||"";
  $("model-test-status").textContent="";
  $("model-sample-preview").hidden=true;
  clearError("model-editor-error");
  setModelEditorBusy(false);
  $("model-editor-dialog").showModal();
  if(model){
    modelPreviewInspection=savedModelInspection(model);
    renderColumnMapping(modelMappingPrefix,modelPreviewInspection);
    $('model-preview-mapping-panel').hidden=false;
    I18n.applyResolvedText($('model-preview-status'),I18n.present('models.sample.saved_mapping'));
    setModelEditorBusy(false);
  }
  $("model-preview-file").focus();
}
function readModelEditor(testing=false){
  const name=$("model-name").value||(testing?t("models.sample.file"):"");
  const model={
    ...JSON.parse(JSON.stringify(modelEditorBase)),format_version:1,name
  };
  if(!model.name.trim()||nativeLength(model.name,true)>80)mappingError(modelMappingPrefix,"model-name","models.validation.name_length");
  if($("model-product-type").value)model.product_type=$("model-product-type").value;
  else delete model.product_type;
  return readPreviewModel(model);
}
function setModelEditorBusy(busy){
  {
    for(const control of $("model-preview-mapping-panel").querySelectorAll("input, select, button"))control.disabled=busy;
    $("model-preview-delimiter").disabled=busy||modelPreviewInspection?.file_format==='xlsx';
    for(const id of ["model-preview-file","model-change-file"])$(id).disabled=busy;
    for(const id of ["apply-model-editor","model-test"])$(id).disabled=busy||!modelPreviewInspection||(id==="model-test"&&!modelEditorUpload);
    return;
  }
}
async function modelEditorAction(action){
  const owner=activeProfile,generation=modelEditorGeneration;
  clearError("model-editor-error");
  clearMappingError(modelMappingPrefix);
  clearModelNameError();clearModelFileError();clearToast({owner:$("model-editor-dialog")});
  try{
    await action();
  }catch(error){
    if(owner!==activeProfile||generation!==modelEditorGeneration||['view.superseded','action.cancelled'].includes(error.code))return;
    showSettingRefusal(modelMappingPrefix,error);
    if(error.shownUnderControl)return;
    if(error.code==='model.name_conflict'){
      const name=$('model-name'),reason=text('span',error.message,'sr-only');reason.id='model-name-feedback';$('model-editor-form').append(reason);
      name.setAttribute('aria-invalid','true');name.setAttribute('aria-describedby',[(name.getAttribute('aria-describedby')||''),reason.id].filter(Boolean).join(' '));
      name.focus();name.scrollIntoView({block:'center',inline:'nearest'});
      // Focusing the field announces its description; do not repeat it in a live alert.
      toast(error,'error',{owner:$('model-editor-dialog'),key:'model-name',announce:false,fallback:'model-editor-error'});
    }else if(error.code==='files.choose_file'){
      const input=$('model-preview-file'),reason=text('span',error.message,'sr-only');reason.id='model-file-feedback';$('model-editor-form').append(reason);
      input.setAttribute('aria-describedby',[(input.getAttribute('aria-describedby')||''),reason.id].filter(Boolean).join(' '));
      input.focus();input.scrollIntoView({block:'center',inline:'nearest'});
      toast(error,'error',{owner:$('model-editor-dialog'),key:'model-file',announce:false,fallback:'model-editor-error'});
    }else if(error.code!=='import.mapping_invalid')notifyError(error,'model-editor-error',{owner:$('model-editor-dialog'),key:'model-file'});
  }
}
function clearModelNameError(){
  const reason=$('model-name-feedback');if(!reason)return;
  const name=$('model-name');name.removeAttribute('aria-invalid');
  const ids=(name.getAttribute('aria-describedby')||'').split(/\s+/).filter(id=>id&&id!==reason.id);
  if(ids.length)name.setAttribute('aria-describedby',ids.join(' '));else name.removeAttribute('aria-describedby');reason.remove();
}
function clearModelFileError(){
  const reason=$('model-file-feedback');if(!reason)return;
  const input=$('model-preview-file'),ids=(input.getAttribute('aria-describedby')||'').split(/\s+/).filter(id=>id&&id!==reason.id);
  if(ids.length)input.setAttribute('aria-describedby',ids.join(' '));else input.removeAttribute('aria-describedby');reason.remove();
}
function modelDefinitionKey(model){
  return JSON.stringify(model,(_key,value)=>value&&typeof value==="object"&&!Array.isArray(value)?Object.fromEntries(Object.keys(value).sort().map(key=>[key,value[key]])):value);
}
function clearPreviewModelTest(){
  $("model-test-status").textContent="";
  $("model-sample-preview").hidden=true;
}
function resetPreviewModelForm(){
  modelPreviewInspection=null;
  $("model-editor-form").scrollTop=0;
  $("model-preview-mapping-panel").hidden=true;
  $("model-preview-dropzone").hidden=false;
  $("model-preview-file").value="";
  $("model-preview-status").textContent="";
  $("model-change-file").hidden=true;
  clearPreviewModelTest();
}
function modelPreviewLabels(mapping){
  const columns=[...modelPreviewInspection.columns,...modelPreviewInspection.unseenColumns];
  return Object.fromEntries(Object.entries(mapping).map(([field,id])=>[field,columns.find(column=>column.id===id)?.label||""]));
}
async function inspectPreviewModel(upload){
  const previous=modelPreviewInspection&&customOptions(modelMappingPrefix),base=modelEditorBase;
  const newFile=upload!==modelEditorUpload;
  modelEditorUpload=upload;
  const labels=previous?modelPreviewLabels(previous.mapping):{
    ...base.columns,description:base.description_headers?.[0],currency:base.currency_headers?.[0]
  };
  const owner=activeProfile,generation=modelEditorGeneration,sequence=++modelSampleSequence;
  setModelEditorBusy(true);
  try{
    const options=previous?{
      ...previous,sheet:newFile?0:previous.sheet
    }:{
      ...base
    };
    delete options.mapping;
    if(newFile){delete options.sheet;if(modelEditorId===null)options.header_row=1;}
    const result=await inspectRequest({
      ...upload,options,base,model_sample:true
    });
    if(owner!==activeProfile||generation!==modelEditorGeneration||sequence!==modelSampleSequence)return;
    if(previous?.header_row===null||(!previous&&modelEditorId!==null&&base.header_row==null))result.options.header_row="";
    if(previous||modelEditorId!==null){
      const unseen=[];
      result.options.mapping=Object.fromEntries(Object.entries(labels).filter(([,label])=>label).map(([field,label])=>{
        let column=[...result.columns,...unseen].find(column=>column.label===label&&column.usable!==false);
        if(!column){
          column={
            id:"unseen-"+unseen.length,label,unseen:true
          };unseen.push(column);
        }
        return [field,column.id];
      }));
      result.unseenColumns=unseen;
    }
    result.unseenColumns??=[];
    result.initialSheet=newFile?result.options.sheet:modelPreviewInspection?.initialSheet??result.options.sheet;
    modelPreviewInspection=result;
    modelEditorUpload=upload;
    renderColumnMapping(modelMappingPrefix,result);
    const filename=text('strong',upload.filename);
    I18n.applyResolvedText($("model-preview-status"),I18n.present('models.sample.selected',{filename:{text:upload.filename,node:filename}}));
    $("model-preview-mapping-panel").hidden=false;
    $("model-change-file").hidden=false;
    $("model-preview-dropzone").hidden=true;
    if(newFile)$("model-preview-mapping-title").focus();
    clearPreviewModelTest();
  }finally{
    if(owner===activeProfile&&generation===modelEditorGeneration&&sequence===modelSampleSequence)setModelEditorBusy(false);
  }
}
function readPreviewModel(model){
  validateMapping(modelMappingPrefix);
  if(modelEditorUpload)requireSampleMapping(modelMappingPrefix);
  if(!modelPreviewInspection)throw localError(undefined,"models.sample.upload");
  const {
    sheet,header_row,delimiter,amount_mode,decimal,date_format,mapping
  }
  =customOptions(modelMappingPrefix);
  const {
    description,currency,...labels
  }
  =modelPreviewLabels(mapping);
  const keepHeaders=(list,label)=>label?(list?.[0]===label?list:[label]):[];
  const selectedSheet=modelPreviewInspection.sheets.find(item=>item.id===sheet)?.name;
  const sheetNames=modelEditorBase.sheet_names||[];
  const result={
    ...model,columns:Object.fromEntries(Object.entries(labels).filter(([,label])=>label)),
    description_headers:keepHeaders(modelEditorBase.description_headers,description),currency_headers:keepHeaders(modelEditorBase.currency_headers,currency),
    sheet_names:sheetNames.length&&sheet===modelPreviewInspection.initialSheet?sheetNames:selectedSheet?[selectedSheet]:[],
    header_row:header_row||null,delimiter,amount_mode,decimal,date_format
  };
  if(modelEditorUpload)requireSampleMapping(modelMappingPrefix,[...result.description_headers,...result.currency_headers]);
  return result;
}
function modelConfigKey(model){
  const {
    id,name,format_version,...config
  }
  =model;
  return modelDefinitionKey({
    ...config,product_type:config.product_type||null
  });
}
function modelExportFilename(models){
  if(models.length!==1)return "pecunia_import_templates.json";
  const slug=String(models[0].name||"").normalize("NFKD").replace(/[\u0300-\u036f]/g,"").toLowerCase().replace(/[^a-z0-9]+/g,"-").replace(/^-+|-+$/g,"").slice(0,64).replace(/-+$/g,"");
  return "pecunia_template_"+(slug||"export")+".json";
}
function closeModelExchange(){
  modelExchangeGeneration++;
  modelExchange=null;
  $("model-exchange-dialog").close();
  $("model-json-file").value="";
  $("model-exchange-items").innerHTML="";
  $("import-models").focus();
}
function exchangeCurrent(owner){
  return modelExchange===owner&&owner.profile===activeProfile&&owner.generation===modelExchangeGeneration&&owner.baseline===modelDefinitionKey(activeSettingsModels());
}
function exchangeDetails(model){
  const pairs=[...Object.entries(model.columns).map(([field,value])=>[I18n.present('models.columns.'+field),value]),
    ...["description_headers","currency_headers","sheet_names","header_row","delimiter","amount_mode","decimal","date_format","product_type"].map(key=>{
    let value=model[key];if(Array.isArray(value))value=value.join("\n")||(key==="sheet_names"?I18n.present("models.exchange.all_sheets"):I18n.present("models.exchange.not_configured"));
      else if(value===null||value===undefined)value=key==="product_type"?I18n.present("models.options.all_product_types"):I18n.present("models.exchange.automatic");
      else if(key==="product_type")value=I18n.present("products.types."+value);
      else if(key==="delimiter")value=value==="\t"?I18n.present("models.delimiters.tab"):value==="auto"?I18n.present("models.exchange.automatic"):value;
      else if(["amount_mode","decimal","date_format"].includes(key))value=I18n.present('models.values.'+value);
      return [I18n.present('models.options.'+key),value];
  })];
  return '<div class="table-scroll custom-sample exchange-config"><table class="exchange-config-table"><tbody>'+pairs.map(([label,value])=>'<tr><th scope="row">'+I18n.markup(label)+'</th><td>'+I18n.markup(value)+'</td></tr>').join("")+'</tbody></table></div>';
}
function renderModelExchange(){
  const owner=modelExchange,exporting=owner.mode==="export";
  I18n.applyResolvedText($("model-exchange-title"),I18n.present(exporting?"models.exchange.export_title":"models.exchange.import_title"));
  I18n.applyResolvedText($("model-exchange-note"),I18n.present(exporting?"models.exchange.export_note":"models.exchange.import_note"));
  $("model-export-consent").hidden=!exporting;
  $("model-export-reviewed").checked=false;
  I18n.applyHTML($("apply-model-exchange"),actionMarkup(exporting?"download-2-line":"add-circle-line",I18n.present(exporting?"models.exchange.download":"models.exchange.add")));
  I18n.applyHTML($("model-exchange-items"),owner.models.map((model,index)=>'<section class="exchange-item"><label class="check-label"><input type="checkbox" data-exchange-select="'+index+'" checked><span>'+esc(model.name)+'</span></label>'+(!exporting?'<label><span>'+I18n.html("models.exchange.new_name")+'</span><input type="text" data-exchange-name="'+index+'" value="'+esc(model.name)+'"></label><p data-exchange-status="'+index+'" role="status"></p>':'')+'<details><summary>'+remixIcon("arrow-right-s-line")+'<span>'+I18n.html("models.exchange.show_configuration")+'</span></summary>'+exchangeDetails(model)+'</details></section>').join(""));
  clearError("model-exchange-error");
  updateExchangeChoices();
  $("model-exchange-dialog").showModal();
  $("cancel-model-exchange").focus();
}
function updateExchangeChoices(){
  const owner=modelExchange;
  if(!owner)return;
  for(const input of $("model-exchange-items").querySelectorAll('input'))input.disabled=!!owner.busy;
  $("model-export-reviewed").disabled=!!owner.busy;
  const rows=[...$("model-exchange-items").querySelectorAll('[data-exchange-select]')];
  let count=0,invalid=false;
  const names=new Set(activeSettingsModels().map(model=>model.name.normalize("NFC")));
  for(const input of rows){
    const index=Number(input.dataset.exchangeSelect),model=owner.models[index];
    if(input.checked)count++;
    if(owner.mode==="export")continue;
    const name=$("model-exchange-items").querySelector('[data-exchange-name="'+index+'"]').value;
    const collision=names.has(name.normalize("NFC")),bad=!nativeLength(name,true)||nativeLength(name,true)>80;
    const duplicate=activeSettingsModels().some(item=>modelConfigKey(item)===modelConfigKey(model))||owner.models.slice(0,index).some(item=>modelConfigKey(item)===modelConfigKey(model));
    I18n.applyResolvedText($("model-exchange-items").querySelector('[data-exchange-status="'+index+'"]'),collision?I18n.present("models.exchange.name_conflict"):bad?I18n.present("models.validation.name_length"):duplicate?I18n.present("models.exchange.duplicate"):I18n.present("models.editor.name_checked_on_save"));
    if(input.checked){
      invalid=invalid||collision||bad;
      names.add(name.normalize("NFC"));
    }
  }
  if(owner.mode==="import"&&activeSettingsModels().length+count>200)invalid=true;
  $("apply-model-exchange").disabled=owner.busy||!count||invalid||(owner.mode==="export"&&!$("model-export-reviewed").checked);
  if(owner.mode==="import"&&activeSettingsModels().length+count>200)showError(I18n.present("models.exchange.capacity"),"model-exchange-error");
  else clearError("model-exchange-error");
}
async function openModelExport(id=null){
  const models=activeSettingsModels().filter(model=>id===null||model.id===id);
  if(!models.length)return;
  modelExchange={
    mode:"export",models:JSON.parse(JSON.stringify(models)),profile:activeProfile,generation:++modelExchangeGeneration,baseline:modelDefinitionKey(activeSettingsModels()),busy:false
  };
  renderModelExchange();
}
async function loadModelJson(file){
  if(!file)return;
  if(file.size>(64)*1024*1024)throw localError(undefined,"models.exchange.file_limit");
  const generation=++modelExchangeGeneration,profile=activeProfile,baseline=modelDefinitionKey(activeSettingsModels());
  let result;
  try{
    const bytes=await file.arrayBuffer();
    let text;
    try{
      text=new TextDecoder("utf-8",{
        fatal:true,ignoreBOM:true
      }).decode(bytes);
    }catch{
      throw localError(undefined,"models.exchange.invalid_file");
    }
    if(generation!==modelExchangeGeneration||profile!==activeProfile)return;
    result=await importModelsRequest({
      text
    });
  }
  catch(error){
    if(generation!==modelExchangeGeneration||profile!==activeProfile)return;
    throw error;
  }
  if(generation!==modelExchangeGeneration||profile!==activeProfile||baseline!==modelDefinitionKey(activeSettingsModels()))return;
  const models=result.models;
  modelExchange={
    mode:"import",models,profile,generation,baseline,busy:false
  };
  renderModelExchange();
}
async function applyModelExchange(){
  const owner=modelExchange;
  if(!owner||owner.busy)return;
  if(!exchangeCurrent(owner))throw localError(undefined,"models.exchange.stale");
  const models=[...$("model-exchange-items").querySelectorAll('[data-exchange-select]')].filter(input=>input.checked).map(input=>{
    const index=Number(input.dataset.exchangeSelect),model=JSON.parse(JSON.stringify(owner.models[index]));
    if(owner.mode==="import")model.name=$("model-exchange-items").querySelector('[data-exchange-name="'+index+'"]').value;return model;
  });
  if(!models.length)return;
  if(owner.mode==="export"&&!$("model-export-reviewed").checked)return;
  if(owner.mode==="import"){
    if(activeSettingsModels().length+models.length>200)throw localError(undefined,"models.exchange.capacity");
    const names=[...activeSettingsModels(),...models].map(model=>model.name.normalize("NFC"));
    if(new Set(names).size!==names.length)throw localError(undefined,"models.exchange.name_conflict");
  }
  owner.busy=true;
  updateExchangeChoices();
  let successKey=null;
  try{
    const result=owner.mode==="import"?await validateModels([...activeSettingsModels(),...models]):await exportModels({
      models
    });
    if(!exchangeCurrent(owner))return;
    if(owner.mode==="export"&&!result.downloaded){
      const url=URL.createObjectURL(new Blob([result.text],{
        type:"application/json;charset=utf-8"
      })),link=document.createElement("a");
      link.href=url;
      link.download=modelExportFilename(models);
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    }else if(owner.mode==="import"){
      const previousCount=native.settings.import_models.length;
      settingsModels.push(...models.map(model=>({
        ...model,id:"new_model_"+(++newModelSequence)
      })));
      renderSettingsModels();
      const saved=await persistModelSettings();
      if(saved.committed&&saved.refreshed&&native.settings.import_models.length>previousCount)successKey="models.exchange.imported";
    }
    if(owner.mode==="export")successKey="models.exchange.download_started";
    closeModelExchange();
    if(successKey)toast(I18n.present(successKey),'success',{owner:null,key:'model-exchange'});
  }finally{
    owner.busy=false;
    if(modelExchange===owner)updateExchangeChoices();
  }
}
async function exchangeAction(action){
  const generation=modelExchangeGeneration,profile=activeProfile;
  try{
    await action();
  }catch(error){
    if(profile===activeProfile&&generation===modelExchangeGeneration)showError(error,$("model-exchange-dialog").open?"model-exchange-error":"global-error");
  }
}
async function applyModelEditor(){
  requireModel();
  const model=readModelEditor(),owner=activeProfile,generation=modelEditorGeneration;
  if(settingsModels.some(item=>item.id!==modelEditorId&&!pendingModelDeletes.has(item.id)&&item.name.normalize("NFC")===model.name.normalize("NFC")))throw fileError('model.name_conflict');
  setModelEditorBusy(true);
  try{
    const result=await validateModelRequest({
      model
    });
    if(result.matching&&result.matching.id!==modelEditorId)throw fileError('model.name_conflict');
    await validateModels([...activeSettingsModels().filter(item=>item.id!==modelEditorId),result.model]);
    if(owner!==activeProfile||generation!==modelEditorGeneration)return;
    const draft={
      ...result.model,id:modelEditorId||"new_model_"+(++newModelSequence)
    };
    if(modelEditorId===null)settingsModels.push(draft);
    else{
      const index=settingsModels.findIndex(item=>item.id===modelEditorId);
      if(index<0)throw localError(undefined,"models.editor.unavailable");
      if(modelDefinitionKey(settingsModels[index])!==modelDefinitionKey(draft))settingsModels[index]=draft;
    }
    renderSettingsModels();
    const outcome=await persistModelSettings();
    closeModelEditor();
    updateModelStatus();
    if(outcome?.committed&&outcome.refreshed)toast(I18n.present('models.saved'),'success',{key:'model-save'});
  }finally{
    if(owner===activeProfile&&generation===modelEditorGeneration)setModelEditorBusy(false);
  }
}
async function loadModelSample(file){
  {
    if(!file)return;
    return inspectPreviewModel(await sample(file));
  }
}
async function testEditorModel(){
  const upload=modelEditorUpload;
  if(!upload)throw localError(undefined,"models.sample.upload");
  const model=readModelEditor(true),owner=activeProfile,generation=modelEditorGeneration,sequence=++modelSampleSequence;
  setModelEditorBusy(true);
  clearPreviewModelTest();
  try{
    const result=await testModel({
      ...upload,model,...({
        model_sample:true,options:customOptions(modelMappingPrefix)
      })
    });
    if(owner!==activeProfile||generation!==modelEditorGeneration||sequence!==modelSampleSequence)return;
    I18n.applyResolvedText($("model-test-status"),I18n.present("models.test.result",{
      transactions:I18n.present("models.test.transactions_read",{
        count:result.count
      }),errors:I18n.present("models.test.rows_to_check",{
        count:result.error_count
      })
    }));
    I18n.applyHTML($("model-sample-head"),`<tr><th>${I18n.html("common.fields.date")}</th><th>${I18n.html("common.fields.description")}</th><th>${I18n.html("common.fields.amount")}</th><th>${I18n.html("common.fields.category")}</th></tr>`);
    I18n.applyHTML($("model-sample-body"),(result.rows.slice(0,5)).map(row=>'<tr><td>'+esc(fmtDate(row.date))+'</td><td><span class="custom-sample-text" title="'+esc(row.description)+'">'+esc(row.description)+'</span></td><td class="number">'+money(row.amount_minor)+'</td><td>'+esc(row.bank_category)+'</td></tr>').join(""));
    $("model-test-status").after($("model-sample-preview"));
    $("model-sample-preview").hidden=false;
    if(result.errors.length)showError(I18n.join(result.errors.map(error=>I18n.join([error.sheet?error.sheet+' · ':'',I18n.present('common.fields.row'),' ',error.row,': ',error.message])),'\n'),'model-editor-error');
  }finally{
    if(owner===activeProfile&&generation===modelEditorGeneration&&sequence===modelSampleSequence)setModelEditorBusy(false);
  }
}
function bindImportsEvents(){

      // The current mapping contract has one transaction date, not a separate value date.



  $('preview-body').addEventListener('change',event=>{
    if(!review)return;const target=event.target,source=Number(target.dataset.fileSelect||target.dataset.fileCategory||target.dataset.sourceRow),choice=review.choices.get(source);if(!choice)return;
        if(target.dataset.fileSelect)choice.selected=target.checked;
        if(target.dataset.fileCategory){if(target.value==='@auto')delete choice.individualCategory;else choice.individualCategory=target.value;renderPreview();}
        if(target.dataset.fileFlag)choice[target.dataset.fileFlag]=target.checked;
        if(target.dataset.fileSuggestion){
      const transfer=target.dataset.fileSuggestion==='transfer';
      choice.link_decided=true;
      choice[transfer?'link_transaction_id':'match_planned_id']=target.value||null;
      choice[transfer?'match_planned_id':'link_transaction_id']=null;
      choice.accept_differences=false;
      renderPreview();
    }
    updateSelection();
  });
  $('select-new').addEventListener('change',event=>{
    if(!review)return;for(const row of review.value.rows)if(row.selected&&row.selectable)review.choices.get(row.source_row).selected=event.target.checked;renderPreview();
  });
  $('model-editor-dialog').addEventListener('close',()=>{
    modelOwner=null;if(upload?.purpose==='model'){
      serial++;upload=null;
    }
  });
  const run=callback=>event=>{
    Promise.resolve().then(()=>callback(event)).catch(error=>{
      if(!['action.cancelled','view.superseded'].includes(error.code))notifyError(error);
    });
  };
  const batches=$('open-import-batches');
  if(batches){
    batches.hidden=false;
    batches.addEventListener('click',run(()=>openBatches()));
  }
  setupImportPicker();
  $("import-account").addEventListener("change",updateImportProduct);
  bindImportDropzone($("dropzone"),$("import-file"),file=>mappingAction(()=>loadFile(file)));
  $("import-create-product").addEventListener("click",showProductSettings);
  bindColumnResize($("custom-sample-head"));
  $("preview-previous").addEventListener("click",()=>{
    previewPage--;renderPreview();
  });
  $("preview-next").addEventListener("click",()=>{
    previewPage++;renderPreview();
  });
  // Description, Product and Category of the review are resized like the movements table's columns; the widths are
  // kept for the session and forgotten with the profile (clearImports), as in Movements.
  reviewResize=bindTableResize($('preview-body').closest('table'),{
    rows:()=>review?.value.rows||[],
    values:{
      date:row=>fmtDate(row.candidate.date),
      description:row=>[row.candidate.description,row.candidate.bank_category||''],
      product:()=>productsForConfig().find(item=>item.id===review.value.product_id)?.name||'',
      category:categoryLabel,
      kind:row=>I18n.present(row.candidate.kind==='income'?'transactions.kinds.income':'transactions.kinds.expense').text,
      amount:row=>money(signed(row.candidate))
    }
  });
  $("confirm-import").addEventListener("click",()=>guarded(commitImport));
  $('files-missing-currency').querySelector('input').addEventListener('change',event=>{
    if(review)review.confirm_missing_currency=event.target.checked;
  });
  $("cancel-preview").addEventListener("click",resetImport);
  $("import-another").addEventListener("click",resetImport);
  $("custom-amount-mode").addEventListener("change",()=>updateCustomAmountFields());
  $("custom-sheet").addEventListener("change",()=>mappingAction(()=>{
    return inspectCustom("",customOptions());
  }));
  $("custom-reinspect").addEventListener("click",()=>mappingAction(()=>inspectCustom("",customOptions())));
  $("custom-preview").addEventListener("click",()=>mappingAction(previewImport));
  $("save-custom-template").addEventListener("click",()=>mappingAction(saveCustomModel));
  $("custom-reset").addEventListener("click",resetImport);
  $("custom-template").addEventListener("change",()=>guarded(async()=>{
    renderImportModels();
  if(customUpload)await mappingAction(applyModel);
  }));
  for(const field of customFields)$("custom-map-"+field).addEventListener("change",()=>{updateCustomMappingChoices();updateAutoCategories();});
  for(const type of ['input','change'])$('custom-mapping-panel').addEventListener(type,event=>{
    if(event.target.matches('input,select')){clearMappingError('custom',event.target);invalidateReview();}
  },true);
  $('import-auto-categories').addEventListener('change',()=>invalidateReview());
  $('match-import-categories').addEventListener('click',()=>guarded(()=>openCategoryMatches()));
  $('match-import-transfers').addEventListener('click',()=>guarded(openTransferMatches));
  setupModelPicker();
  $("export-models").addEventListener("click",()=>openModelExport());
  $("import-models").addEventListener("click",()=>{
    $("model-json-file").value="";$("model-json-file").click();
  });
  $("model-json-file").addEventListener("change",()=>guarded(()=>loadModelJson($("model-json-file").files[0])));
  $("apply-model-exchange").addEventListener("click",()=>exchangeAction(applyModelExchange));
  $("model-export-reviewed").addEventListener("change",updateExchangeChoices);
  $("model-exchange-items").addEventListener("input",updateExchangeChoices);
  $("model-exchange-items").addEventListener("change",updateExchangeChoices);
  for(const id of ["close-model-exchange","cancel-model-exchange"])$(id).addEventListener("click",closeModelExchange);
  $("model-exchange-dialog").addEventListener("cancel",event=>{
    event.preventDefault();closeModelExchange();
  });
  $("new-model").addEventListener("click",()=>openModelEditor());
  for(const id of ["close-model-editor","cancel-model-editor"])$(id).addEventListener("click",closeModelEditor);
  $("model-editor-dialog").addEventListener("cancel",event=>handleDialogCancel(event,closeModelEditor));
  $("model-editor-form").addEventListener("submit",event=>{
    event.preventDefault();return modelEditorAction(applyModelEditor);
  });
  $("model-test").addEventListener("click",()=>modelEditorAction(testEditorModel));
  document.addEventListener("click",event=>{
    const exporting=event.target.closest("[data-export-model]");if(exporting)openModelExport(exporting.dataset.exportModel);
  const edit=event.target.closest("[data-edit-model]");if(edit?.dataset.editModel!==undefined)openModelEditor(edit.dataset.editModel);
  const remove=event.target.closest("[data-remove-model]");if(remove?.dataset.removeModel!==undefined)guarded(()=>removeSettingsModel(remove.dataset.removeModel));
  });
}
let broadcast = () => {
};
function initializeImports({
  saveModels, updateStatus, broadcastFile
}) {
  persistModelSettings = saveModels;
  updateModelStatus = updateStatus;
  broadcast = broadcastFile;
}
function captureFile() {
  return {
    ...capture(), serial
  };
}
function currentFile(owner, {
  revision = false, file = false
}
= {
}) {
  if (owner.generation !== generation || (file && owner.serial !== serial)) throw fileError('view.superseded');
  if (revision && owner.revision !== native?.revision) throw fileError('data.conflict');
}
function fileInspection(prefix) {
  return prefix === 'custom' ? customInspection : modelPreviewInspection;
}
function fileLabels(prefix) {
  const inspection = fileInspection(prefix);
  return Object.fromEntries(Object.entries(customOptions(prefix).mapping).map(([key,id]) => [key,[...(inspection?.columns || []),...(inspection?.unseenColumns || [])].find(column => column.id === id)?.label || '']));
}
function fileRenderInspection(prefix, result, filename) {
  if (prefix === 'custom') {
    customUpload = {
      filename, profile: activeProfile
    };
    renderCustomInspection(result);
    $('dropzone').hidden = true;
    $('custom-reset').hidden = false;
  } else {
    modelPreviewInspection = result;
    renderColumnMapping(prefix, result);
  }
}
function fileForgetInspection(prefix) {
  if (prefix === 'custom') customInspection = null;
  else modelPreviewInspection = null;
}
function fileWarning(prefix, message) {
  const node = $(prefix + '-warning');
  I18n.applyResolvedText(node,displayText(message));
  node.hidden = !node.textContent;
}
function fileReview(value) {
  preview = value;
  previewPage = 0;
}
function getPreviewPage() {
  return previewPage;
}
async function confirmFileImport(message,names=[]) {
  const answer=confirmDeletion(message, {
    title: I18n.present('common.confirm_title'), label: I18n.present('imports.commit.confirm'), danger: false
  });
  let details;
  if(names.length){
    details=text('details');details.id='import-category-confirmation';
    const summary=text('summary');I18n.applyHTML(summary,remixIcon('arrow-down-s-line'));
    summary.append(text('span',I18n.present('imports.categories.new_count',{count:names.length})));
    const scroll=text('div','','table-scroll custom-sample');
    scroll.tabIndex=0;scroll.setAttribute('role','region');I18n.applyAttribute(scroll,'aria-label','categories.title');
    const table=text('table'),head=text('thead'),header=text('tr'),column=text('th',I18n.present('common.fields.category'));
    column.scope='col';header.append(column);head.append(header);
    const body=text('tbody');
    for(const name of names){const row=text('tr');row.append(text('td',name));body.append(row);}
    table.append(head,body);scroll.append(table);details.append(summary,scroll);
    $('delete-confirm-message').after(details);
  }
  try{return await answer;}finally{details?.remove();}
}
function resetModelDrafts() {
  settingsModels = structuredClone(state.import_templates || []);
  pendingModelDeletes = new Set();
  settingsModelsBaseline = JSON.stringify(settingsModels);
  renderSettingsModels();
}
function clearImportView() {
  clearModelFileError();
  customUpload = null;
  customInspection = null;
  modelEditorUpload = null;
  modelPreviewInspection = null;
  modelEditorBase = null;
  modelExchange = null;
  modelExchangeGeneration++;
  modelEditorGeneration++;
  modelSampleSequence++;
  preview = null;
  for (const id of ['custom-sample-head','custom-sample-body','model-preview-sample-head','model-preview-sample-body','model-sample-head','model-sample-body','preview-body','preview-errors','preview-row-issues','preview-summary','import-done-text','upload-status','model-preview-status','model-test-status','model-exchange-items','preview-destination','custom-template','custom-sheet','model-preview-sheet']) $(id)?.replaceChildren();
  for (const prefix of ['custom','model-preview']) for (const key of customFields) $(prefix + '-map-' + key)?.replaceChildren();
  $('preview-panel').hidden = true;
  $('custom-mapping-panel').hidden = true;
  $('import-done').hidden = true;
  $('dropzone').hidden = false;
}
function clearImports() {
  batchSequence++;batchView=null;
  resetFile();
  $('import-auto-categories').checked=false;updateAutoCategories();
  setCustomBusy(false);
  modelOwner = null;
  $('files-missing-currency').querySelector('input').checked=false;
  reviewResize?.clear();
  clearImportView();
  settingsModels = [];
  settingsModelsBaseline = '[]';
}
function replaceImport(area, profile) {
  if(area==='import'&&profile===native?.profile.id)clearToast({key:'import-file'});
  if (area === 'import' && profile === native?.profile.id) {
    serial++;
    upload = null;
    invalidateReview('imports.file.replaced');
    setCustomBusy(false);
    $('custom-preview').disabled = true;
  }
}
function validateModelRequest(body) {
  return validateModel(body.model);
}
function importModelsRequest(body) {
  return importModels(body.text);
}
async function exportModels(body) {
  await download('/api/models/export', {
    models: body.models.map(model => nativeModel(model, {
      portable: true
    }))
  }, 'application/json');
  return {
    downloaded: true
  };
}
function nativeModel(value, {
  portable = false
}
= {
}) {
  const model = Object.fromEntries(MODEL_KEYS.map(key => [key, structuredClone(value[key])]));
  if (value.product_type) model.product_type = value.product_type;
  if (!portable && /^[0-9a-f]{32}$/.test(value.id || '')) model.id = value.id;
  return model;
}
// Spreadsheet column letters for a 1-based physical position: 1 → A, 26 → Z, 27 → AA, 28 → AB.
function columnLetter(position) {
  let letters = '';
  for (let rest = position; rest > 0; rest = Math.floor((rest - 1) / 26)) letters = String.fromCharCode(65 + (rest - 1) % 26) + letters;
  return letters;
}
function displayCell(value) {
  return value === null ? '' : typeof value === 'object' ? String(value.text ?? value.microseconds ?? '') : String(value);
}
function leaveModelContext() {
  modelExchangeGeneration++;
  if (modelExchange) closeModelExchange();
}
function bindModelEditorFields() {
  const zone = $('model-preview-dropzone'), change = $('model-change-file'), mapping = $('model-preview-mapping-panel');
  bindImportDropzone(zone, $('model-preview-file'), file => modelEditorAction(() => loadModelSample(file)));
  bindColumnResize($('model-preview-sample-head'));
  change.addEventListener('click', () => $('model-preview-file').click());
  $('model-preview-reinspect').addEventListener('click', () => modelEditorAction(() => inspectPreviewModel(modelEditorUpload)));
  $('model-preview-sheet').addEventListener('change', () => modelEditorAction(() => inspectPreviewModel(modelEditorUpload)));
  mapping.addEventListener('change', event => {
    if (!event.target.id.startsWith('model-preview-')) return;
    clearMappingError(modelMappingPrefix,event.target);
    if (event.target.id === 'model-preview-amount-mode') updateCustomAmountFields(modelMappingPrefix, modelPreviewInspection);
    if (event.target.id.startsWith('model-preview-map-')) updateCustomMappingChoices(modelMappingPrefix, modelPreviewInspection);
    clearPreviewModelTest();
  });
  resetPreviewModelForm();
}
export {
  hasPendingImport, displayCell, startModel, requireModel, activeSettingsModels, bindImportsEvents, bindModelEditorFields, clearImports, customUpload, initializeImports, leaveModelContext, nativeModel, pendingModelDeletes, preview, renderImportModels, renderSettingsModels, replaceImport, resetModelDrafts, settingsModels, settingsModelsBaseline, settingsModelsPayload, stateChanged, updateImportProduct
};
