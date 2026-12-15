import {I18n} from './i18n.js';
import {accountingModal,action,field,text,remixIcon,restoreFocus} from './ui.js';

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
function bindColumnResize(head,{maximum=Number.MAX_SAFE_INTEGER,minimum=()=>48,applyWidth=null,onChange=()=>{},openWidth=null,fit=null}={}){
  let drag=null,moved=false;
  const cells=()=>[...head.querySelectorAll("th")];
  const widths=()=>cells().map(cell=>cell.getBoundingClientRect().width);
  function resize(handle,start,delta){
    const index=handle.parentElement.cellIndex,next=start.slice();
    next[index]=Math.min(typeof maximum==='function'?maximum(index):maximum,Math.max(minimum(index),start[index]+delta));
    if(applyWidth){applyWidth(index,next[index],start);return;}
    cells().forEach((cell,i)=>{
      cell.style.width=next[i]+"px";
    });
    head.closest("table").style.width=next.reduce((sum,width)=>sum+width,0)+"px";
    onChange(next);
  }
  head.addEventListener("pointerdown",event=>{
    const handle=event.target.closest(".import-column-resize");
  if(!handle||event.button!==0||!event.isPrimary)return;
  event.stopPropagation();
  moved=false;
  drag={
      x:event.clientX,widths:widths(),handle,pointerId:event.pointerId
    };
  handle.setPointerCapture(event.pointerId);
  });
  head.addEventListener("pointermove",event=>{
    const handle=event.target.closest(".import-column-resize");
  if(drag&&handle?.hasPointerCapture(event.pointerId)){
      const delta=event.clientX-drag.x;
      if(delta!==0)moved=true;
      resize(handle,drag.widths,delta);
    }
  });
  head.addEventListener("pointercancel",()=>{moved=true;drag=null;});
  head.addEventListener("lostpointercapture",()=>{
    drag=null;
  });
  head.addEventListener("click",event=>{
    const handle=event.target.closest(".import-column-resize");
    if(!handle)return;
    event.stopPropagation();
    // Pointer capture produces a click after dragging too. Only an ordinary
    // click/tap or keyboard activation opens the alternative numeric control.
    if(event.detail!==0&&moved){moved=false;return;}
    moved=false;
    // showModal suspends a model editor with hidden. Measure while its table
    // still has a layout; hidden columns would otherwise all measure zero.
    const start=widths();
    if(openWidth){openWidth(handle,start,value=>resize(handle,start,value-start[handle.parentElement.cellIndex]),event);return;}
    if(openWidth===false)return;
    columnWidthDialog({
      start:start[handle.parentElement.cellIndex],
      apply:value=>{
        // A replaced preview must not receive an old dialog's layout changes.
        if(head.isConnected&&head.contains(handle))resize(handle,start,value-start[handle.parentElement.cellIndex]);
      }
    });
  });
  if(fit)head.addEventListener("dblclick",event=>{
    const handle=event.target.closest(".import-column-resize");
    if(handle){event.preventDefault();event.stopPropagation();fit(handle);}
  });
  head.addEventListener("keydown",event=>{
    const handle=event.target.closest(".import-column-resize");
  if(!handle||!["ArrowLeft","ArrowRight"].includes(event.key))return;
  event.preventDefault();event.stopPropagation();
  resize(handle,widths(),event.key==="ArrowLeft"?-16:16);
  });
  return {cancel:()=>{
    if(drag?.handle.hasPointerCapture(drag.pointerId))drag.handle.releasePointerCapture(drag.pointerId);
    drag=null;moved=false;
  }};
}

function columnWidthDialog({start,minimum=48,maximum=Number.MAX_SAFE_INTEGER,apply,fit=null,name=''}){
  return accountingModal(fit?'common.table.width_title':'imports.preview.column_width_title',
    fit?'common.table.context':'imports.dialog_context',(parent,dialog)=>{
    dialog.id=fit?'table-column-width-dialog':'import-column-width-dialog';
    // Table columns describe the column, the permitted range and data safety in three ordinary paragraphs.
    const paragraphs=fit?[['common.table.width_description',{name}],['common.table.width_range',{minimum,maximum}],['common.table.width_data',{}]]
      :[['imports.preview.column_width_description',{}]];
    const descriptions=paragraphs.map(([key,params],index)=>{
      const paragraph=text('p',I18n.present(key,params),'dialog-description');paragraph.id=dialog.id+'-description-'+index;return paragraph;
    });
    const form=text('form','','definitive-form'),width=document.createElement('input');
    Object.assign(width,{type:'number',name:'column_width',min:String(minimum),max:String(maximum),step:'1',required:true,autofocus:true,value:String(Math.round(start))});
    width.setAttribute('aria-describedby',descriptions.map(paragraph=>paragraph.id).join(' '));
    form.append(field('imports.preview.column_width',width));
    const footer=text('div','','dialog-footer');
    const cancel=action('common.actions.cancel','close-line',()=>dialog.close());
    const confirm=action('common.actions.confirm','checkbox-circle-line',()=>{},'primary');confirm.type='submit';
    footer.append(cancel);
    if(fit){
      const auto=action('common.table.fit','expand-width-line',()=>{fit();dialog.close();});
      auto.classList.add('table-column-fit');
      I18n.applyAttribute(auto,'aria-label','common.table.fit_content');footer.append(auto);
    }
    footer.append(confirm);form.append(footer);parent.append(...descriptions,form);
    form.addEventListener('submit',event=>{
      event.preventDefault();
      if(!form.reportValidity()||!Number.isSafeInteger(width.valueAsNumber))return;
      apply(width.valueAsNumber);dialog.close();
    });
  });
}

// Only these text columns are user-resizable. They share the width that the fixed columns leave in the table
// region; the weights are their default shares of that budget, restricted to the columns a table actually has.
const SHARED_WIDTH_WEIGHTS={description:40,category:35,product:25};
// Fixed sortable columns fit their complete filtered values, so dates, amounts, types and statuses never clip.
const CONTENT_COLUMNS=new Set(['date','amount','kind','status']);
// The sort indicator (16 CSS px) and its gap (6 CSS px) follow every sortable heading label.
const SORT_INDICATOR=22;
const pixels=value=>parseFloat(value)||0;

// The table always fills its region exactly: fixed columns take their required widths and Description, Category and
// Product share the rest. Resizing one of them moves width between them only, so the table never grows sideways.
function bindTableResize(table,{rows,values,fixed={},equal=[],shares=SHARED_WIDTH_WEIGHTS}){
  const head=table.tHead,headers=[...head.rows[0].cells],region=table.parentElement;
  const columns=headers.map((header,index)=>({header,index,key:header.querySelector('[data-table-sort]')?.dataset.tableSort}));
  const shared=columns.filter(column=>Object.hasOwn(SHARED_WIDTH_WEIGHTS,column.key)).map(column=>column.index);
  // Least recently adjusted first: viewport or column changes are absorbed in this order, Description by default.
  const equalShares=shared.every(index=>shares[columns[index].key]===shares[columns[shared[0]].key]);
  const initialOrder=[...shared].sort((a,b)=>shares[columns[b].key]-shares[columns[a].key]);
  let custom=null,recent=initialOrder.slice(),layout=null,dialog=null,metrics=null,source=null,signature='',preparedBody=null;
  const context=document.createElement('canvas').getContext('2d');
  function measure(value,style,tabular=false){
    const string=String(value).replace(/\s+/g,' ');
    context.font=style.font;
    let width=context.measureText(string).width;
    if(tabular){
      const digits=string.match(/[0-9]/g)||[],digitWidth=Math.max(...'0123456789'.split('').map(digit=>context.measureText(digit).width));
      width=Math.max(width,context.measureText(string.replace(/[0-9]/g,'')).width+digits.length*digitWidth);
    }
    return width+string.length*pixels(style.letterSpacing)+(string.match(/ /g)||[]).length*pixels(style.wordSpacing);
  }
  function styles(){
    function snapshot(element){
      const style=getComputedStyle(element);
      // Computed styles are live: retain values, never a row node that pagination will detach.
      return {font:style.font,letterSpacing:style.letterSpacing,wordSpacing:style.wordSpacing,
        inline:pixels(style.paddingLeft)+pixels(style.paddingRight)+pixels(style.borderLeftWidth)+pixels(style.borderRightWidth)};
    }
    return columns.map(({header,index})=>{
      const label=header.querySelector('.table-sort > span'),cell=table.tBodies[0]?.rows[0]?.cells[index];
      const sample=cell?.querySelector('span:not(.sr-only)')||cell||header;
      // Content width adds the cell padding and, for a badge, the badge's own padding and border. Centred content
      // gets the same indicator clearance that centres its heading label, so it is not flush with both edges.
      const cellStyle=snapshot(sample),centred=cell&&getComputedStyle(cell).textAlign==='center';
      const extra=(cell?snapshot(cell).inline:0)+(sample!==cell?cellStyle.inline:0)+(centred?SORT_INDICATOR:0);
      const sort=header.querySelector('.table-sort');
      return {heading:snapshot(label||header),header:snapshot(header),sort:sort?snapshot(sort).inline:0,cell:cellStyle,extra};
    });
  }
  function updateMetrics(){
    const data=rows(),appearance=styles();
    const next=appearance.map(style=>[style.heading.font,style.heading.letterSpacing,style.heading.wordSpacing,style.header.inline,style.sort,style.cell.font,style.cell.letterSpacing,style.cell.wordSpacing,style.extra]).flat().join('|')+'|'+I18n.locale;
    if(metrics&&source===data&&signature===next)return;
    metrics=columns.map(({header,index,key})=>{
      const style=appearance[index],label=header.querySelector('.table-sort > span');
      // One readable heading line: label, padding (which reserves the width button and divider when resizable) and indicator.
      let minimum=key?measure(label.textContent.toLocaleUpperCase(I18n.locale),style.heading)+style.header.inline+style.sort+SORT_INDICATOR
        :fixed[index]||measure(header.textContent.trim().toLocaleUpperCase(I18n.locale),style.heading)+style.header.inline;
      if(CONTENT_COLUMNS.has(key)&&values[key]){
        // Only fixed content columns scan the complete result, and only on data/font changes, never on a page-only render.
        const seen=new Set();
        for(const row of data){
          const value=values[key](row);
          if(seen.has(value))continue;
          seen.add(value);minimum=Math.max(minimum,measure(value,style.cell,key==='amount')+style.extra);
        }
      }
      return {minimum:Math.ceil(minimum+(fixed[index]?0:1)),style:style.cell};
    });
    source=data;signature=next;
  }
  // Columns without a key or a fixed width (Actions) fit the controls actually rendered, with balanced padding.
  function required({header,index,key}){
    if(key||fixed[index])return metrics[index].minimum;
    let width=metrics[index].minimum;
    for(const row of table.tBodies[0].rows){
      const content=row.cells.length===headers.length&&row.cells[index].firstElementChild;
      if(content){const cell=getComputedStyle(row.cells[index]);width=Math.max(width,Math.ceil(content.getBoundingClientRect().width+pixels(cell.paddingLeft)+pixels(cell.paddingRight)));}
    }
    return width;
  }
  const minimum=index=>metrics[index].minimum;
  function distribute(budget){
    // Weighted default shares; a share below a column's minimum is raised to it and the rest is shared again.
    const widths=new Map();let open=shared.slice(),remaining=budget;
    for(;;){
      const weight=open.reduce((sum,index)=>sum+shares[columns[index].key],0);
      const short=open.filter(index=>remaining*shares[columns[index].key]/weight<minimum(index));
      if(!short.length)break;
      for(const index of short){widths.set(index,minimum(index));remaining-=minimum(index);}
      open=open.filter(index=>!short.includes(index));
      if(!open.length)return widths;
    }
    const weight=open.reduce((sum,index)=>sum+shares[columns[index].key],0);
    let given=0;
    for(const index of open.slice(1)){const width=remaining*shares[columns[index].key]/weight;widths.set(index,width);given+=width;}
    widths.set(open[0],remaining-given);
    return widths;
  }
  function rebalance(budget){
    // Recomputed from the stored request on every render, so redistributed space never accumulates.
    const widths=new Map([...custom].map(([index,width])=>[index,Math.max(minimum(index),width)]));
    let difference=budget-[...widths.values()].reduce((sum,width)=>sum+width,0);
    for(const index of recent){
      if(!difference)break;
      const width=widths.get(index),next=Math.max(minimum(index),width+difference);
      widths.set(index,next);difference-=next-width;
    }
    return widths;
  }
  function render(){
    if(!region.clientWidth){dialog?.close();return;}
    // Managed-layout styles (for example amount padding) must apply before their widths are measured.
    table.classList.add('table-managed-widths');
    updateMetrics();
    const widths=columns.map(column=>column.header.hidden?0:required(column));
    // Each fixed pair shares its largest requirement. Later pairs are roomier than the previous pair,
    // using the existing cell padding as the gap rather than an arbitrary fixed column width.
    let previousPair=0;
    for(const group of equal){
      const members=columns.filter(column=>{
        if(column.header.hidden)return false;
        // The unlabelled selection column is not Actions and must retain its own fixed width.
        const key=column.key??(column.index===headers.length-1?'actions':null);
        return group.includes(key);
      });
      const gap=Math.max(0,...members.map(column=>pixels(getComputedStyle(column.header).paddingInlineStart)));
      const width=Math.max(previousPair?previousPair+gap:0,...members.map(column=>widths[column.index]));
      for(const column of members)widths[column.index]=width;
      previousPair=width;
    }
    const reserved=widths.reduce((sum,width,index)=>shared.includes(index)?sum:sum+width,0);
    // Below the shared minima only the table's own region scrolls; a resize gesture never adds to that width.
    // Equal defaults stay equal even at the compact minimum; manual widths still use individual minima.
    const sharedMinimum=equalShares?Math.max(...shared.map(minimum))*shared.length
      :shared.reduce((sum,index)=>sum+minimum(index),0);
    const budget=Math.max(region.clientWidth-reserved,sharedMinimum);
    for(const [index,width] of custom?rebalance(budget):distribute(budget))widths[index]=width;
    const total=widths.reduce((sum,width)=>sum+width,0);
    headers.forEach((header,index)=>{header.style.width=widths[index]+'px';});
    table.style.width=table.style.minWidth=total+'px';
    layout={budget,widths};
    prepareText();
  }
  function limits(index){
    if(!layout)render();
    const others=shared.filter(other=>other!==index).reduce((sum,other)=>sum+minimum(other),0);
    return {minimum:minimum(index),maximum:Math.max(minimum(index),(layout?.budget??0)-others)};
  }
  // Prefer the next adjustable column, then the others from nearest to farthest.
  function neighbours(index){
    const position=shared.indexOf(index);
    return [...shared.slice(position+1),...shared.slice(0,position).reverse()];
  }
  function apply(index,target,start=null){
    render();
    if(!layout)return;
    const bounds=limits(index);
    const widths=new Map(shared.map(column=>[column,Math.round(start?start[column]:layout.widths[column])]));
    const width=Math.min(bounds.maximum,Math.max(bounds.minimum,Math.round(target)));
    let change=width-widths.get(index);widths.set(index,width);
    const order=neighbours(index);
    if(change>0){
      for(const other of order){
        const taken=Math.min(change,widths.get(other)-minimum(other));
        widths.set(other,widths.get(other)-taken);change-=taken;
      }
    }else if(change<0)widths.set(order[0],widths.get(order[0])-change);
    custom=widths;recent=[...recent.filter(other=>other!==index),index];
    table.classList.add('table-custom-widths');render();
  }
  function fit(index){
    updateMetrics();
    let width=minimum(index);
    for(const row of rows()){
      const displayed=values[columns[index].key](row);
      for(const line of Array.isArray(displayed)?displayed:[displayed])width=Math.max(width,measure(line,metrics[index].style)+56);
    }
    // Fit is capped by the shared budget; apply() clamps it to the same range as every other input.
    apply(index,width);
  }
  function prepareText(){
    const body=table.tBodies[0];
    if(preparedBody!==body.firstElementChild){
      for(const row of body.rows){
        if(row.cells.length!==headers.length)continue;
        for(const {index,key} of columns){
          if(!key||key==='date'||key==='amount')continue;
          const cell=row.cells[index];
          cell.classList.add('table-text-cell');
          if(!cell.children.length){const span=text('span',cell.textContent);cell.replaceChildren(span);}
          // The fiscal deduction badge keeps its own intrinsic width and wraps rather than clipping its amount.
          for(const span of cell.querySelectorAll(':scope > span:not(.sr-only):not(.deduction-badge)')){
            span.classList.add('table-cell-text');
            if(span.matches('.description-text,.planned-description'))span.classList.add('table-cell-description');
          }
        }
      }
      preparedBody=body.firstElementChild;
    }
    // Test only rendered labels for clipping; no off-page nodes are created for measurement or disclosure.
    for(const span of body.querySelectorAll('.table-cell-text')){
      const clipped=span.scrollWidth>span.clientWidth+1||span.scrollHeight>span.clientHeight+1;
      if(clipped){
        span.tabIndex=0;span.setAttribute('role','button');
        I18n.applyAttribute(span,'aria-label','common.table.show_value',{value:span.textContent});
      }else{span.removeAttribute('tabindex');span.removeAttribute('role');span.removeAttribute('aria-label');}
    }
  }
  function openWidth(index,trigger){
    render();
    if(!layout)return;
    const bounds=limits(index);
    dialog=columnWidthDialog({start:layout.widths[index],...bounds,
      name:headers[index].querySelector('.table-sort > span').textContent,
      apply:width=>apply(index,width),fit:()=>fit(index)});
    const current=dialog;
    current.addEventListener('close',()=>{if(dialog===current)dialog=null;restoreFocus(()=>trigger);},{once:true});
  }
  for(const index of shared){
    const header=headers[index],params={name:header.querySelector('.table-sort > span').textContent};
    const button=document.createElement('button');button.type='button';button.className='table-column-width';I18n.applyHTML(button,remixIcon('arrow-right-up-box-line'));
    I18n.applyAttribute(button,'aria-label','common.table.resize_column',params);
    button.addEventListener('click',event=>{event.stopPropagation();openWidth(index,button);});
    let divider;
    if(shared.includes(index+1)){
      // A boundary between two adjustable columns can be dragged; it resizes this column against the next one.
      divider=document.createElement('button');divider.type='button';divider.className='import-column-resize';
      I18n.applyAttribute(divider,'aria-label','common.table.resize',params);
    }else{
      // The boundary with a fixed column does not move: it only offers double-click fit, like the width button's Fit.
      divider=text('span','','table-fit-divider');divider.setAttribute('aria-hidden','true');
      divider.addEventListener('dblclick',event=>{event.preventDefault();event.stopPropagation();fit(index);});
    }
    header.classList.add('table-resizable-heading');header.append(button,divider);
  }
  const interaction=bindColumnResize(head,{
    minimum:index=>limits(index).minimum,maximum:index=>limits(index).maximum,
    applyWidth:apply,openWidth:false,fit:handle=>fit(handle.parentElement.cellIndex)
  });
  function reveal(event){
    const target=event.target.closest('.table-cell-text[role=button]');
    if(!target||event.type==='keydown'&&!['Enter',' '].includes(event.key))return;
    event.preventDefault();event.stopPropagation();
    dialog=accountingModal('common.table.full_value','common.table.context',(parent,node)=>{
      parent.append(text('p',target.textContent,'table-full-value'),action('common.actions.close','close-line',()=>node.close()));
    });
    const current=dialog;
    current.addEventListener('close',()=>{if(dialog===current)dialog=null;restoreFocus(()=>target);},{once:true});
  }
  table.addEventListener('click',reveal);table.addEventListener('keydown',reveal);
  const observer=new ResizeObserver(render);observer.observe(region);
  for(const label of head.querySelectorAll('.table-sort > span:first-child'))observer.observe(label);
  document.fonts.ready.then(render);
  function clear(){
    interaction.cancel();dialog?.close();custom=null;recent=initialOrder.slice();layout=null;source=null;metrics=null;preparedBody=null;
    table.style.width='';table.style.minWidth='';table.classList.remove('table-custom-widths','table-managed-widths');
    headers.forEach(header=>{header.style.width='';});
  }
  return {clear,render};
}
export {bindTableSort,bindColumnResize,bindTableResize};
