import {I18n} from './i18n.js';

// Each view supplies domain keys; this module owns only presentation state and native table controls.
function bindTableSort(table,columns,onChange){
  let column=null,direction=1,source=null,ordered=null,locale=null;
  const buttons=[...table.querySelectorAll('[data-table-sort]')];
  function renderHeaders(){
    for(const button of buttons){
      const active=button.dataset.tableSort===column,header=button.closest('th');
      if(active)header.setAttribute('aria-sort',direction===1?'ascending':'descending');
      else header.removeAttribute('aria-sort');
      I18n.applyResolvedText(button.querySelector('.table-sort-action'),I18n.present(active&&direction===1?'common.sort.descending':'common.sort.ascending'));
      const indicator=button.querySelector('.table-sort-indicator');
      if(active)indicator.dataset.direction=direction===1?'ascending':'descending';
      else delete indicator.dataset.direction;
    }
  }
  for(const button of buttons)button.addEventListener('click',()=>{
    const next=button.dataset.tableSort;
    direction=column===next?-direction:1;
    column=next;source=null;
    renderHeaders();
    onChange();
  });
  function sort(rows){
    renderHeaders();
    if(column===null)return rows;
    // Page changes reuse the ordered copy; filters and authoritative rereads supply a new source array.
    if(source===rows&&locale===I18n.locale)return ordered;
    const definition=columns[column],collator=new Intl.Collator(I18n.locale);
    // Missing-value groups stay after applicable values in both directions. Never compare translated placeholders.
    const keyed=rows.map(row=>({row,value:definition.value(row),group:definition.group?.(row)||0}));
    keyed.sort((a,b)=>{
      if(a.group!==b.group)return a.group-b.group;
      const result=definition.text?collator.compare(a.value,b.value):a.value<b.value?-1:a.value>b.value?1:0;
      return result*direction;
    });
    // Native stable sorting retains the engine's date/id order for equal keys, including in descending order.
    ordered=keyed.map(entry=>entry.row);source=rows;locale=I18n.locale;
    return ordered;
  }
  function clear(){
    column=null;direction=1;source=null;ordered=null;locale=null;
    renderHeaders();
  }
  renderHeaders();
  return {sort,clear};
}
export {bindTableSort};
