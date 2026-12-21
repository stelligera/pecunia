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
// Without a minimum of its own, a column is at least 48 px and never narrower than its heading's padding, which keeps
// the room of the width button and divider: a smaller request could not be honoured and would shift the table width.
const paddedMinimum=head=>index=>{
  const style=getComputedStyle(head.querySelectorAll("th")[index]);
  return Math.max(48,Math.ceil(parseFloat(style.paddingInlineStart)+parseFloat(style.paddingInlineEnd)));
};
const pixels=value=>parseFloat(value)||0;
// All table size callbacks share one native observer. A table and its region can resize together; run their
// callback once per delivery, while keeping each table's existing measurement and cleanup responsibilities.
const tableSizeCallbacks=new WeakMap();
let tableSizeObserver=null;
function observeTableSize(element,callback){
  tableSizeCallbacks.set(element,callback);
  tableSizeObserver??=new ResizeObserver(entries=>{
    const callbacks=new Set(entries.map(entry=>tableSizeCallbacks.get(entry.target)));
    for(const update of callbacks)update?.();
  });
  tableSizeObserver.observe(element);
}
// Text widths for fitting a column, measured on a canvas with the text's own computed font and spacing, so values that
// are not on the page (the movements table's other pages) are measured like those that are. The canvas is made on
// first use, not when the module loads.
let measureContext=null;
function textStyle(element){
  const style=getComputedStyle(element);
  // Computed styles are live: retain values, never a row node that pagination will detach.
  return {font:style.font,letterSpacing:style.letterSpacing,wordSpacing:style.wordSpacing,textTransform:style.textTransform,
    inline:pixels(style.paddingLeft)+pixels(style.paddingRight)+pixels(style.borderLeftWidth)+pixels(style.borderRightWidth)};
}
function textWidth(value,style,tabular=false){
  let string=String(value).replace(/\s+/g,' ');
  if(style.textTransform==='uppercase')string=string.toLocaleUpperCase(I18n.locale);
  measureContext??=document.createElement('canvas').getContext('2d');
  measureContext.font=style.font;
  let width=measureContext.measureText(string).width;
  if(tabular){
    const digits=string.match(/[0-9]/g)||[],digitWidth=Math.max(...'0123456789'.split('').map(digit=>measureContext.measureText(digit).width));
    width=Math.max(width,measureContext.measureText(string.replace(/[0-9]/g,'')).width+digits.length*digitWidth);
  }
  return width+string.length*pixels(style.letterSpacing)+(string.match(/ /g)||[]).length*pixels(style.wordSpacing);
}
// A source sample shows every row it has, so its column fits the text in its own cells: the heading and the sample
// values, each with its cell's padding (the heading's padding keeps the room of the width button and divider). One
// pixel more, as for the movements table's minima, so rounding never brings back the ellipsis.
function renderedContentWidth(head,index){
  const table=head.closest('table');
  let width=0;
  for(const row of [...table.tHead.rows,...table.tBodies[0].rows]){
    const cell=row.cells[index],content=cell?.querySelector(':scope > span');
    if(content)width=Math.max(width,textWidth(content.textContent,textStyle(content))+textStyle(content).inline+textStyle(cell).inline);
  }
  return Math.ceil(width)+1;
}
// One interaction for every resizable table: the width button opens the width dialog, the divider is dragged or moved
// with the arrow keys, and a double click on it fits the column. A single click on the divider does nothing.
// A table that manages its own layout (movements) passes applyWidth, fit and openWidth; a source sample uses the
// defaults below, which set the column widths directly.
function bindColumnResize(head,{maximum=Number.MAX_SAFE_INTEGER,minimum=paddedMinimum(head),applyWidth=null,onChange=()=>{},openWidth=null,fit=null,reserveScrollbar=false}={}){
  let drag=null;
  if(reserveScrollbar){
    const table=head.closest('table'),region=table.parentElement;
    let pendingFrame=0;
    const updateScrollbar=()=>{
      if(pendingFrame)return;
      // Changing the cap can resize the observed region. Write outside observer delivery to avoid feedback errors;
      // hidden dialogs keep their last value until they have a real layout again.
      pendingFrame=requestAnimationFrame(()=>{
        pendingFrame=0;
        if(!region.clientWidth)return;
        const style=getComputedStyle(region);
        // offset/client dimensions and computed borders are all unscaled CSS units, also under CSS zoom.
        const height=Math.max(0,region.offsetHeight-region.clientHeight-pixels(style.borderTopWidth)-pixels(style.borderBottomWidth));
        const value=height+'px';
        if(region.style.getPropertyValue('--sample-scrollbar-height')!==value)region.style.setProperty('--sample-scrollbar-height',value);
      });
    };
    observeTableSize(region,updateScrollbar);observeTableSize(table,updateScrollbar);
  }
  const cells=()=>[...head.querySelectorAll("th")];
  const widths=()=>cells().map(cell=>cell.getBoundingClientRect().width);
  function resize(index,start,width){
    const next=start.slice();
    next[index]=Math.min(typeof maximum==='function'?maximum(index):maximum,Math.max(minimum(index),width));
    if(applyWidth){applyWidth(index,next[index],start);return;}
    cells().forEach((cell,i)=>{
      cell.style.width=next[i]+"px";
    });
    // Once the user sizes a column every column keeps exactly its width: the style sheet then ends each row with an
    // empty generated cell without a width, which alone takes the space left in the box (see tables.css).
    head.closest("table").classList.add("table-user-widths");
    onChange(next);
  }
  fit??=index=>resize(index,widths(),renderedContentWidth(head,index));
  openWidth??=(index,trigger)=>{
    // showModal suspends a model editor with hidden: measure while its table still has a layout, and apply both the
    // typed width and Fit to these widths (hidden columns would otherwise all measure zero).
    const start=widths(),set=width=>{if(trigger.isConnected)resize(index,start,width);};
    const dialog=columnWidthDialog({start:start[index],minimum:minimum(index),maximum:typeof maximum==='function'?maximum(index):maximum,
      name:trigger.parentElement.querySelector(':scope > span').textContent,apply:set,fit:()=>set(renderedContentWidth(head,index))});
    dialog.addEventListener('close',()=>restoreFocus(()=>trigger),{once:true});
  };
  head.addEventListener("pointerdown",event=>{
    const handle=event.target.closest(".import-column-resize");
    if(!handle||event.button!==0||!event.isPrimary)return;
    event.stopPropagation();
    drag={x:event.clientX,widths:widths(),index:handle.parentElement.cellIndex,handle,pointerId:event.pointerId};
    handle.setPointerCapture(event.pointerId);
  });
  head.addEventListener("pointermove",event=>{
    if(drag?.handle.hasPointerCapture(event.pointerId)&&event.clientX!==drag.x)resize(drag.index,drag.widths,drag.widths[drag.index]+event.clientX-drag.x);
  });
  head.addEventListener("pointercancel",()=>{drag=null;});
  head.addEventListener("lostpointercapture",()=>{drag=null;});
  head.addEventListener("click",event=>{
    const button=event.target.closest(".table-column-width");
    if(!button)return;
    event.stopPropagation();
    openWidth(button.parentElement.cellIndex,button);
  });
  head.addEventListener("dblclick",event=>{
    const divider=event.target.closest(".import-column-resize,.table-fit-divider");
    if(!divider)return;
    event.preventDefault();event.stopPropagation();
    fit(divider.parentElement.cellIndex);
  });
  head.addEventListener("keydown",event=>{
    const handle=event.target.closest(".import-column-resize");
    if(!handle||!["ArrowLeft","ArrowRight"].includes(event.key))return;
    event.preventDefault();event.stopPropagation();
    const index=handle.parentElement.cellIndex,start=widths();
    resize(index,start,start[index]+(event.key==="ArrowLeft"?-16:16));
  });
  return {cancel:()=>{
    if(drag?.handle.hasPointerCapture(drag.pointerId))drag.handle.releasePointerCapture(drag.pointerId);
    drag=null;
  }};
}

// The one width dialog of every resizable table: the column's name, the accepted range (only a minimum when the table
// sets no maximum), a number field, Fit and Confirm.
function columnWidthDialog({start,minimum=48,maximum=Number.MAX_SAFE_INTEGER,apply,fit,name}){
  return accountingModal('common.table.width_title','common.table.context',(parent,dialog)=>{
    dialog.id='table-column-width-dialog';
    const range=maximum<Number.MAX_SAFE_INTEGER?['common.table.width_range',{minimum,maximum}]:['common.table.width_minimum',{minimum}];
    const paragraphs=[['common.table.width_description',{name}],range];
    const descriptions=paragraphs.map(([key,params],index)=>{
      const paragraph=text('p',I18n.present(key,params),'dialog-description');paragraph.id=dialog.id+'-description-'+index;return paragraph;
    });
    const form=text('form','','definitive-form'),width=document.createElement('input');
    Object.assign(width,{type:'number',name:'column_width',min:String(minimum),max:String(maximum),step:'1',required:true,autofocus:true,value:String(Math.round(start))});
    width.setAttribute('aria-describedby',descriptions.map(paragraph=>paragraph.id).join(' '));
    form.append(field('imports.preview.column_width',width));
    const footer=text('div','','dialog-footer');
    const cancel=action('common.actions.cancel','close-line',()=>dialog.close());
    const auto=action('common.table.fit','expand-width-line',()=>{fit();dialog.close();});
    auto.classList.add('table-column-fit');
    I18n.applyAttribute(auto,'aria-label','common.table.fit_content');
    const confirm=action('common.actions.confirm','checkbox-circle-line',()=>{},'primary');confirm.type='submit';
    footer.append(cancel,auto,confirm);form.append(footer);parent.append(...descriptions,form);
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

// A heading's label: the sort button's text, or in a table without sorting the heading's own text span.
const headingLabel=header=>header.querySelector('.table-sort > span:first-child, :scope > .table-heading-label');
// The table always fills its region exactly: fixed columns take their required widths and Description, Category and
// Product share the rest. Resizing one of them moves width between them only, so the table never grows sideways.
// A column's key comes from its sort button or, in a table without sorting (the import review), from the heading's
// data-table-column; only a sortable heading reserves room for the sort indicator.
function bindTableResize(table,{rows,values,fixed={},equal=[],shares=SHARED_WIDTH_WEIGHTS}){
  const head=table.tHead,headers=[...head.rows[0].cells],region=table.parentElement;
  const columns=headers.map((header,index)=>{
    const sort=header.querySelector('[data-table-sort]');
    return {header,index,key:sort?.dataset.tableSort??header.dataset.tableColumn,sortable:Boolean(sort)};
  });
  const shared=columns.filter(column=>Object.hasOwn(SHARED_WIDTH_WEIGHTS,column.key)).map(column=>column.index);
  // Least recently adjusted first: viewport or column changes are absorbed in this order, Description by default.
  const equalShares=shared.every(index=>shares[columns[index].key]===shares[columns[shared[0]].key]);
  const initialOrder=[...shared].sort((a,b)=>shares[columns[b].key]-shares[columns[a].key]);
  let custom=null,recent=initialOrder.slice(),layout=null,dialog=null,metrics=null,source=null,signature='',preparedBody=null;
  function styles(){
    return columns.map(({header,index})=>{
      const label=headingLabel(header),cell=table.tBodies[0]?.rows[0]?.cells[index];
      // A column of lists (the review's categories) is measured on its list, whose padding keeps the arrow's room.
      const sample=cell?.querySelector('span:not(.sr-only),select')||cell||header;
      // Content width adds the cell padding and, for a badge, the badge's own padding and border. Centred content
      // gets the same indicator clearance that centres its heading label, so it is not flush with both edges.
      const cellStyle=textStyle(sample),centred=cell&&getComputedStyle(cell).textAlign==='center';
      const extra=(cell?textStyle(cell).inline:0)+(sample!==cell?cellStyle.inline:0)+(centred?SORT_INDICATOR:0);
      const sort=header.querySelector('.table-sort');
      return {heading:textStyle(label||header),header:textStyle(header),sort:sort?textStyle(sort).inline:0,cell:cellStyle,extra};
    });
  }
  function updateMetrics(){
    const data=rows(),appearance=styles();
    const next=appearance.map(style=>[style.heading.font,style.heading.letterSpacing,style.heading.wordSpacing,style.heading.textTransform,style.header.inline,style.sort,style.cell.font,style.cell.letterSpacing,style.cell.wordSpacing,style.extra]).flat().join('|')+'|'+I18n.locale;
    if(metrics&&source===data&&signature===next)return;
    metrics=columns.map(({header,index,key,sortable})=>{
      const style=appearance[index],label=headingLabel(header);
      // One readable heading line: label, padding (which reserves the width button and divider when resizable) and indicator.
      // The heading style's text-transform gives the capitals that are measured.
      let minimum=key?textWidth(label.textContent,style.heading)+style.header.inline+style.sort+(sortable?SORT_INDICATOR:0)
        :fixed[index]||textWidth(header.textContent.trim(),style.heading)+style.header.inline;
      if(CONTENT_COLUMNS.has(key)&&values[key]){
        // Only fixed content columns scan the complete result, and only on data/font changes, never on a page-only render.
        const seen=new Set();
        for(const row of data){
          const value=values[key](row);
          if(seen.has(value))continue;
          seen.add(value);minimum=Math.max(minimum,textWidth(value,style.cell,key==='amount')+style.extra);
        }
      }
      return {minimum:Math.ceil(minimum+(fixed[index]?0:1)),style:style.cell,extra:style.extra};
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
      // 56 px of cell room, or more when the column's control needs it (a list's padding and arrow).
      for(const line of Array.isArray(displayed)?displayed:[displayed])width=Math.max(width,textWidth(line,metrics[index].style)+Math.max(56,metrics[index].extra));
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
          // The fiscal deduction and planned badges keep their own intrinsic width and wrap rather than clip.
          for(const span of cell.querySelectorAll(':scope > span:not(.sr-only):not(.deduction-badge):not(.planned-row-badge)')){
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
      name:headingLabel(headers[index]).textContent,
      apply:width=>apply(index,width),fit:()=>fit(index)});
    const current=dialog;
    current.addEventListener('close',()=>{if(dialog===current)dialog=null;restoreFocus(()=>trigger);},{once:true});
  }
  for(const index of shared){
    const header=headers[index],params={name:headingLabel(header).textContent};
    const button=document.createElement('button');button.type='button';button.className='table-column-width';I18n.applyHTML(button,remixIcon('arrow-right-up-box-line'));
    I18n.applyAttribute(button,'aria-label','common.table.resize_column',params);
    let divider;
    if(shared.includes(index+1)){
      // A boundary between two adjustable columns can be dragged; it resizes this column against the next one.
      divider=document.createElement('button');divider.type='button';divider.className='import-column-resize';
      I18n.applyAttribute(divider,'aria-label','common.table.resize',params);
    }else{
      // The boundary with a fixed column does not move: it only offers double-click fit, like the width button's Fit.
      divider=text('span','','table-fit-divider');divider.setAttribute('aria-hidden','true');
    }
    header.classList.add('table-resizable-heading');header.append(button,divider);
  }
  const interaction=bindColumnResize(head,{
    minimum:index=>limits(index).minimum,maximum:index=>limits(index).maximum,
    applyWidth:apply,openWidth,fit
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
  observeTableSize(region,render);
  for(const header of headers)if(headingLabel(header))observeTableSize(headingLabel(header),render);
  document.fonts.ready.then(render);
  function clear(){
    interaction.cancel();dialog?.close();custom=null;recent=initialOrder.slice();layout=null;source=null;metrics=null;preparedBody=null;
    table.style.width='';table.style.minWidth='';table.classList.remove('table-custom-widths','table-managed-widths');
    headers.forEach(header=>{header.style.width='';});
  }
  return {clear,render};
}
export {bindTableSort,bindColumnResize,bindTableResize};
