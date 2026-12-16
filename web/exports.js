import {
  $, download, field, fileDialog, footer, operation, pending, showProblem, text, modal, fmtDate, formatMinor, localError
}
from './ui.js';
import {
  I18n, t
}
from './i18n.js';
import {
  assertCurrent, capture, currentViewOwner, failure, native, read, rows
}
from './state.js';
import {
  getFiltered
}
from './transactions.js';
const XLSX='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
function validDocumentDates(){
  const invalidDate=['filter-from','filter-to'].map(id=>$(id)).find(control=>!control.validity.valid);
  if(invalidDate){invalidDate.reportValidity();return false;}
  return true;
}
function openExport(){
  // An incomplete, impossible or out-of-range date filter is not applied to the list, so "filtered" would export
  // more movements than the filters show. Nothing opens until both date filters are valid or empty; reportValidity
  // gives the shared field reason and focus through the global invalid handler.
  if(!validDocumentDates())return;
  const owner=capture(),snapshot=native,all=rows().map(row=>row.id),filtered=getFiltered().map(row=>row.id);
  fileDialog('exports.title','exports.description',(parent,dialog)=>{
    const select=document.createElement('select');select.name='export_scope';select.add(I18n.option('exports.scope.all','all',{
      count:all.length
    }));select.add(I18n.option('exports.scope.filtered','filtered',{
      count:filtered.length
    }));parent.append(field('common.actions.show',select),text('p',I18n.present('exports.unencrypted_warning'),'notice warning'));
        const status=text('p','','notice danger');status.hidden=true;status.setAttribute('role','alert');parent.append(status);
        footer(parent,dialog,'exports.title',async()=>{
      if(operation.filesBusy)return;operation.filesBusy=true;pending(dialog,true);
          try{
        currentViewOwner(owner,{
          revision:true
        });await download('/api/export',{
          ids:select.value==='all'?all:filtered,expected_revision:snapshot.revision,language:I18n.language
        },XLSX);dialog.close();
      }
          catch(problem){
        // An export only reads: a lost reply or a refused request size means no file and no change, never an
        // uncertain write to check in the profile list.
        const undelivered=['engine.uncertain','request.too_large'].includes(problem?.code);
        showProblem(dialog,status,undelivered?{code:'export.not_delivered'}:problem);
      }
          finally{
        operation.filesBusy=false;if(dialog.isConnected)pending(dialog,false);
      }
    },'download-2-line');
  });
}
function printFilters(){
  const values=[];
  const add=(key,value)=>values.push({key,value});
  if($('filter-search').value)add('transactions.filters.search_label',$('filter-search').value);
  for(const [id,key] of [['filter-account','common.fields.product'],['filter-category','common.fields.category'],['filter-kind','common.fields.type']]){
    const select=$(id);if(select.value)add(key,select.selectedOptions[0].textContent);
  }
  for(const [id,key] of [['filter-from','common.period.from'],['filter-to','common.period.to']]){
    if($(id).value)add(key,fmtDate($(id).value));
  }
  if($('filter-deduction').checked)add('transactions.filters.deductions_only','');
  if($('filter-unclassified').checked)add('transactions.filters.uncategorised_only','');
  return values;
}
function movementPrintDocument(data,scope,filters){
  const sheet=text('section','','movement-print-document');
  sheet.lang=I18n.language;
  const table=document.createElement('table');
  const headings=['date','product','kind','category','description','amount','deduction'];
  const head=table.createTHead(),header=head.insertRow();
  for(const key of headings){const cell=text('th',I18n.present('exports.xlsx.headers.'+key));cell.scope='col';header.append(cell);}
  const body=table.createTBody();
  for(const row of data.rows){
    const line=body.insertRow(),cell=value=>{const node=text('td',value);line.append(node);return node;};
    cell(fmtDate(row.date));
    const product=cell(row.product_name);
    product.append(text('small',I18n.present('products.types.'+row.product_type)));
    if(row.group_name!==null)product.append(text('small',row.group_name));
    cell(I18n.present('exports.xlsx.kinds.'+row.kind));
    cell(row.category_name??'');
    const description=cell(row.description);
    if(row.note)description.append(text('p',row.note,'movement-print-note'));
    cell(formatMinor(row.amount_minor)).className='movement-print-number';
    cell(row.deduction_minor===null?'':formatMinor(row.deduction_minor)).className='movement-print-number';
  }
  if(!data.rows.length){const cell=body.insertRow().insertCell();cell.colSpan=headings.length;cell.append(text('p',I18n.present('exports.print.empty')));}
  sheet.append(table);return sheet;
}
function openPrint(){
  if(!validDocumentDates())return;
  const owner=capture(),all=rows().map(row=>row.id),filtered=getFiltered().map(row=>row.id),filters=printFilters(),language=I18n.language;
  modal('exports.print.title','exports.print.description',(parent,dialog)=>{
    dialog.classList.add('movements-print-dialog');
    const select=document.createElement('select');select.name='print_scope';
    select.add(I18n.option('exports.scope.all','all',{count:all.length}));
    select.add(I18n.option('exports.scope.filtered','filtered',{count:filtered.length}));
    parent.append(field('common.actions.show',select),text('p',I18n.present('exports.print.warning'),'notice warning'));
    parent.append(text('p',I18n.present('exports.print.actual_only')),text('p',I18n.present('exports.print.order')));
    const status=text('p','','notice danger');status.hidden=true;status.setAttribute('role','alert');parent.append(status);
    const clear=()=>{document.documentElement.classList.remove('printing-movements');dialog.querySelector('.movement-print-document')?.remove();};
    // Profile teardown closes dialogs synchronously. Do not retain a prepared document while a new profile opens.
    dialog.addEventListener('beforetoggle',event=>{if(event.newState==='closed')clear();});
    const printButton=footer(parent,dialog,'exports.print.title',async()=>{
      if(operation.filesBusy)return;operation.filesBusy=true;pending(dialog,true);
      try{
        assertCurrent(owner);
        const scope=select.value;
        const data=await read('/api/transactions/print',{ids:scope==='all'?all:filtered,expected_revision:owner.revision},owner);
        await document.fonts.ready;
        assertCurrent(owner);
        if(!dialog.isConnected||!dialog.open||I18n.language!==language)throw failure('view.superseded');
        parent.append(movementPrintDocument(data,scope,filters));
        document.documentElement.classList.add('printing-movements');
        // Native print() blocks until its dialog closes, including cancellation. Never persist a print copy.
        window.print();
      }catch(problem){
        const undelivered=['engine.uncertain','request.too_large'].includes(problem?.code);
        showProblem(dialog,status,undelivered?localError(undefined,'exports.print.not_prepared'):problem);
      }finally{
        clear();operation.filesBusy=false;
        if(dialog.isConnected){pending(dialog,false);if(dialog.open)printButton.focus();}
      }
    },'printer-line');
  },{context:'transactions.dialog_context'});
}
function bindExportsEvents(){
  $('export').addEventListener('click',openExport);
  $('print-movements').addEventListener('click',openPrint);
}
export {
  bindExportsEvents
};
