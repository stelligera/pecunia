import {
  $, download, field, fileDialog, footer, operation, pending, showProblem, text
}
from './ui.js';
import {
  I18n, t
}
from './i18n.js';
import {
  capture, currentViewOwner, native, rows
}
from './state.js';
import {
  getFiltered
}
from './transactions.js';
const XLSX='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
function openExport(){
  // An incomplete, impossible or out-of-range date filter is not applied to the list, so "filtered" would export
  // more movements than the filters show. Nothing opens until both date filters are valid or empty; reportValidity
  // gives the shared field reason and focus through the global invalid handler.
  const invalidDate=['filter-from','filter-to'].map(id=>$(id)).find(control=>!control.validity.valid);
  if(invalidDate){
    invalidDate.reportValidity();
    return;
  }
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
function bindExportsEvents(){
  $('export').addEventListener('click',openExport);
}
export {
  bindExportsEvents
};
