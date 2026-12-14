import {errorMessage,displayText,
  $, actionMarkup, esc, fmtDate, money, monthNames, productFor, productSupports, productTypeBadge, productTypeLabel, productsForConfig, remixIcon, setView, showError, text, toast
}
from './ui.js';
import {
  I18n, t
}
from './i18n.js';
import {
  UNGROUPED_SCOPE, accountReport, activeProfile, annual, dashboardPeriod, native, refresh, state, summary
}
from './state.js';
import {
  message, generation
}
from './api.js';
import {
  renderForecastStatus
}
from './plans.js';
import {showCategoryMovements} from './transactions.js';
let categoriesExpanded=false,categoryCount=0;
let categorySnapshot=null;
function query(overrides={
}){
  const today=new Date(),asOf=native?.as_of_date||`${today.getFullYear()}-${String(today.getMonth()+1).padStart(2,'0')}-${String(today.getDate()).padStart(2,'0')}`;
  const year=Number($('dashboard-year')?.value)||Number(asOf.slice(0,4)),period=$('dashboard-month')?.value||'';
  const values=dashboardPeriod(year,period,asOf,Boolean($('include-planned')?.checked));
  const group=$('dashboard-group')?.value;
  if(group)values.group_id=group;
  Object.assign(values,overrides);
  for(const k of Object.keys(values))if(values[k]===null||values[k]==='')delete values[k];
  return new URLSearchParams(Object.entries(values).map(([k,v])=>[k,String(v)])).toString();
}
function dashboardProducts(){
  const group=$('dashboard-group')?.value;
  // mapState already preserves the configured group, ungrouped and product order.
  return productsForConfig().filter(product=>!group||(group===UNGROUPED_SCOPE?product.group_id===null:product.group_id===group));
}
function renderBalances(){
  I18n.applyHTML($("account-balances"),dashboardProducts().map(p=>(state.balances||[]).find(b=>b.product_id===p.id)).filter(Boolean).map(b=>`<article class="balance-card"><div class="balance-card-heading"><h2>${esc(b.account)}</h2>${state.capabilities?.balance_reconciliation?`<button type="button" class="secondary small button-with-icon" data-check-balance="${esc(productFor(b.account)?.id||"")}" ${I18n.htmlAttribute("aria-label","dashboard.balance_check.for_product",{product:b.account})}>${remixIcon("file-search-line")}${I18n.html("dashboard.balance_check.title")}</button>`:""}</div><div class="balance-value">${b.balance_minor===null?"-":money(b.balance_minor)}</div><p>${state.forecast?.enabled?I18n.html("dashboard.products.projected_balance",{date:(fmtDate(b.as_of))}):b.last_import_at?I18n.html("dashboard.products.last_import",{date:(new Intl.DateTimeFormat(I18n.locale,{dateStyle:"short",timeStyle:"short"}).format(new Date(b.last_import_at)))}):I18n.html("dashboard.products.no_imports")}</p></article>`).join(""));
}
function renderDashboard(){
  const period=$("dashboard-month").value;
  const groupId=$("dashboard-group").value;
  const groupProducts=new Set(dashboardProducts().map(p=>p.id));
  const rows=(state.dashboard_rows||state.rows).filter(r=>(!groupId||groupProducts.has(r.product_id))&&r.date.startsWith(String(state.report.year))&&(period==="all"||r.date.startsWith(period)));
  I18n.applyResolvedText($("dashboard-scope-note"),I18n.present("dashboard.scope.note"));
  const s=summary();
  renderForecastStatus();
  $("deduction-summary").hidden=state.global_deduction_minor<=0;
  I18n.applyHTML($("deduction-summary"),`<div><strong>${I18n.html("dashboard.deductions.title")}</strong><span class="deduction-summary-context">${I18n.html("dashboard.deductions.amount_all_products",{period:(native.month===null?I18n.present("dashboard.goal.annual"):I18n.present("dashboard.goal.monthly"))})}</span></div><strong class="deduction-summary-value">${money(state.global_deduction_minor)}</strong><button type="button" class="button-with-icon secondary small" id="show-deduction-movements">${remixIcon("file-search-line")}${I18n.html("dashboard.deductions.view")}</button>`);
  // The snapshot includes all actual movements, independent of dashboard filters.
  const noProducts=productsForConfig().length===0,intro=$("dashboard-empty");
  intro.hidden=!noProducts&&state.rows.length>0;
  $("view-dashboard").querySelector('.page-header [data-go="import"]').hidden=noProducts;
  $("dashboard-new-movement").hidden=noProducts;
  I18n.applyResolvedText(intro.querySelector('h2'),I18n.present(noProducts?'dashboard.intro.products_title':'dashboard.intro.transactions_title'));
  const copy=intro.querySelector('p');
  if(noProducts)I18n.applyResolvedText(copy,I18n.present('dashboard.intro.products_description'));
  else copy.replaceChildren(text('span',I18n.present('dashboard.intro.transactions_description')),document.createElement('br'),text('span',I18n.present('dashboard.intro.edit_after_import')));
  // Rendered text is owned here, including when the UI language changes.
  for(const node of intro.querySelectorAll('[data-i18n]'))node.removeAttribute('data-i18n');
  const button=intro.querySelector('button');
  I18n.applyHTML(button,actionMarkup(noProducts?'add-circle-line':'upload-2-line',I18n.present(noProducts?'dashboard.intro.create_product':'imports.title')));
  intro.querySelector('.empty-symbol use').setAttribute('href',noProducts?'/assets/bank-card-line.svg':'/assets/upload-2-line.svg');
  if(noProducts){button.removeAttribute('data-go');button.dataset.dashboardProducts='';}
  else{delete button.dataset.dashboardProducts;button.dataset.go='import';}
  I18n.applyHTML($("metrics"),[
    [I18n.present("dashboard.metrics.income"),s.income,"income","arrow-left-down-line",I18n.present("dashboard.categories.income_count",{
    count:(rows.filter(r=>r.kind==="income").length)
  })],
    [I18n.present("dashboard.metrics.net_expenses"),s.expenses,"expense","arrow-right-up-line",I18n.present("dashboard.categories.expense_count",{
    count:(rows.filter(r=>r.kind==="expense").length)
  })],
    [I18n.present("dashboard.metrics.net_change"),s.net,"primary-metric","wallet-3-line",s.net>0?I18n.present("dashboard.balance.income_exceeds_expenses"):s.net<0?I18n.present("dashboard.balance.expenses_exceed_income"):I18n.present("dashboard.balance.balanced")]
  ].map(([label,value,cls,icon,caption])=>`<article class="metric ${cls=== "primary-metric"?`${cls}${value<0?" budget-danger negative-balance":""}`:""}"><div class="metric-label">${I18n.markup(label)}<span class="metric-icon">${remixIcon(icon)}</span></div><div class="metric-value ${cls=== "primary-metric"?"":cls}">${rows.length?money(value):"-"}</div><div class="metric-caption">${rows.length?I18n.markup(caption):I18n.html("dashboard.recent.empty")}</div></article>`).join(""));
  // Keep the accepted report and category identities, including the null bucket.
  categorySnapshot=native;
  const sorted=native.category_report[native.include_planned?'scenario':'actual'].categories
    .filter(category=>category.expense_count).slice().sort((a,b)=>b.expense_minor-a.expense_minor);
  const max=Math.max(1,...sorted.map(category=>Math.abs(category.expense_minor)));
  const description=$("categories-panel").querySelector('.panel-heading p');
  description.dataset.i18n=native.include_planned?'dashboard.categories.actual_only':'dashboard.categories.description';
  I18n.applyResolvedText(description,I18n.present(description.dataset.i18n));
  I18n.applyHTML($("category-chart"),sorted.length?sorted.map(category=>`<div class="category-row"><div class="category-meta"><a class="category-navigation" href="#transactions" data-category-id="${esc(category.category_id||'')}">${category.category_id===null?I18n.html("categories.uncategorised"):esc(category.category_name)}</a><span>${money(category.expense_minor)}</span></div><div class="bar-track"><div class="bar-fill" data-width="${Math.abs(category.expense_minor)/max*100}"></div></div></div>`).join(""):`<div class="chart-empty">${I18n.html("dashboard.categories.no_expenses")}</div>`);
  $("category-chart").querySelectorAll("[data-width]").forEach(e=>e.style.width=e.dataset.width+"%");
  $("category-chart").classList.toggle("dashboard-chart-empty",!sorted.length);
  categoryCount=sorted.length;
  updateCategoryExpansion();
  // Bars show positive net expenses; the numeric details retain the signed values.

  const year=String(state.report.year);
  I18n.applyResolvedText($("trend-caption"),I18n.present("dashboard.chart.description_with_scope",{
    scope:(year)
  }));
  const monthly=(state.group_reports?.[groupId]||state.report).months;
  const peak=Math.max(1,...monthly.flatMap(m=>[Math.abs(m.income),Math.abs(m.expenses),Math.abs(m.fiscal_deduction_minor||0)]));
  $("month-chart").classList.toggle("dashboard-chart-empty",!monthly.some(m=>m.count>0));
  $("month-chart").previousElementSibling.hidden=!monthly.some(m=>m.count>0);
  I18n.applyHTML($("month-chart"),!monthly.some(m=>m.count>0)?'<div class="chart-empty">'+I18n.html('dashboard.chart.year_empty')+'</div>':monthly.map((m,i)=>{
    const month=monthNames[i],series=[
      {label:I18n.present('dashboard.metrics.income'),value:m.income,cls:''},
      {label:I18n.present('dashboard.metrics.net_expenses'),value:m.expenses,cls:'out'},
      {label:I18n.present('dashboard.deductions.title'),value:m.fiscal_deduction_minor||0,cls:'deduction'}
    ];
    const bars=series.map(bar=>{
      const name=I18n.join([month,': ',bar.label,' ',money(bar.value)]);
      const nameId='chart-name-'+i+'-'+(bar.cls||'income');
      return '<span class="chart-bar-hit" tabindex="0" role="img" aria-label="'+esc(name.text)+'" aria-labelledby="'+nameId+'">'+
        '<span class="sr-only" id="'+nameId+'">'+I18n.markup(name)+'</span>'+
        '<span class="month-bar '+bar.cls+'" data-height="'+Math.max(0,bar.value)/peak*130+'"></span>'+
        '<span class="chart-tooltip" aria-hidden="true">'+I18n.markup(month)+'<br>'+I18n.markup(bar.label)+': '+money(bar.value)+'</span></span>';
    }).join('');
    return '<div class="month-column '+(Number(period.slice(5))===i+1?'selected':'')+'"><div class="month-bars">'+bars+'</div><span class="month-label">'+I18n.markup({text:month.text.slice(0,3),language:month.language})+'</span></div>';
  }).join(''));
  $("month-chart").querySelectorAll("[data-height]").forEach(e=>e.style.height=e.dataset.height+"px");
  const goals=dashboardProducts().filter(p=>p.savings_enabled);
  if(goals.length>1)renderGoalCarousel(goals,period);
  else {
    I18n.applyHTML($("savings-panels"),goals.length?'<article id="savings-panel" class="panel savings-panel" aria-live="polite"></article>':`<p class="muted small-text">${I18n.html("dashboard.goal.none_enabled")}</p>`);
    goals.forEach((product,index)=>{
      const panel=index===0?$("savings-panel"):document.createElement("article");
      if(index){
        panel.className="panel savings-panel";$("savings-panels").append(panel);
      }
      renderSavings(goalSummary(product,period),product,panel);
    });
  }
  renderAnnual();
  const unclassified=rows.filter(r=>!r.category&&r.kind!=="transfer").length;
  $("review-notice").hidden=!unclassified;
  I18n.applyHTML($("review-notice"),`<strong>${I18n.html("dashboard.categories.uncategorised_count",{count:(unclassified)})}</strong> ${I18n.html("dashboard.categories.assign_hint")}`);
  const recent=rows.filter(r=>!r.is_planned).sort((a,b)=>b.date.localeCompare(a.date)).slice(0,5);
  I18n.applyHTML($("recent-list"),recent.length?recent.map(r=>`<button class="recent-row" data-edit="${esc(r.id)}"><span class="recent-icon">${remixIcon(r.kind==="transfer"?"exchange-line":r.amount_minor>0?"arrow-left-down-line":"arrow-right-up-line")}</span><span class="recent-text"><span class="recent-title">${esc(r.description)}</span><span class="recent-sub">${fmtDate(r.date)} · ${I18n.markup(r.category||I18n.present("categories.uncategorised"))} · ${esc(r.account)}</span></span><span class="recent-amount ${r.amount_minor>0?"income":""}">${money(r.amount_minor)}</span></button>`).join(""):`<p class="muted small-text">${I18n.html("dashboard.metrics.empty")}</p>`);
}
function updateCategoryExpansion(){
  const expanded=categoriesExpanded&&categoryCount>3;
  $("categories-panel").classList.toggle("expanded",expanded);
  $("toggle-categories").hidden=categoryCount<=3;
  $("toggle-categories").setAttribute("aria-expanded",String(expanded));
  I18n.applyHTML($("toggle-categories"),actionMarkup("arrow-right-s-line",expanded?I18n.present("dashboard.categories.show_fewer"):I18n.present("dashboard.categories.show_all_count",{
    count:(categoryCount)
  })));
}
function statusLabel(s){
  return {
    no_data:I18n.present("dashboard.chart.no_data"),not_applicable:I18n.present("dashboard.goal.not_applicable"),no_income:I18n.present("dashboard.balance.no_income"),over_budget:I18n.present("dashboard.goal.over_budget"),on_track:s.current?I18n.present("dashboard.goal.on_track_so_far"):I18n.present("dashboard.goal.on_track")
  }
  [s.status];
}
function savingsPeriodNote(s){
  if(state.forecast?.enabled)return I18n.present("dashboard.period.projected",{
    date:(fmtDate(state.forecast.as_of))
  });
  if(!s.month)return state.report.year===Number(state.report.as_of.slice(0,4))?I18n.present("dashboard.period.current_year"):I18n.present("dashboard.period.year_final");
  return s.future?I18n.present("dashboard.period.future_month"):s.current?I18n.present("dashboard.period.current_month"):I18n.present("dashboard.period.month_final");
}
function goalSummary(product,period){
  const report=accountReport(product.name);
  return period==="all"?report.total:report.months.find(m=>m.month===period);
}
function renderGoalCarousel(goals,period){
  const host=$("savings-panels"),previous=$("savings-panel");
  const saved=previous?.dataset.profile===activeProfile?previous.dataset.goal:null;
  let index=Math.max(0,goals.findIndex(goal=>goal.id===saved)),gesture=null,clearTransition=null;
  I18n.applyHTML(host,'<article id="savings-panel" class="panel savings-panel"><div class="goal-slide-viewport"><div class="goal-slide" aria-live="polite"></div></div><div class="goal-pagination"></div></article>');
  const panel=$("savings-panel"),slide=panel.querySelector(".goal-slide"),viewport=slide.parentElement;
  const navigation=panel.querySelector(".goal-pagination");
  panel.dataset.profile=activeProfile;
  const dots=goals.map((product,position)=>{
    const button=document.createElement("button");
    button.type="button";
    I18n.applyAttribute(button,"aria-label","dashboard.goal.show_for_product",{
      name:product.name
    });
    button.addEventListener("click",()=>show(position));
    navigation.append(button);
    return button;
  });
  function show(position){
    const next=Math.max(0,Math.min(position,goals.length-1));
    if(next===index&&panel.dataset.goal)return;
    clearTransition?.();
    const direction=Math.sign(next-index);
    const outgoing=direction&&!matchMedia("(prefers-reduced-motion: reduce)").matches?slide.cloneNode(true):null;
    index=next;
    const product=goals[index];
    panel.dataset.goal=product.id;
    renderSavings(goalSummary(product,period),product,panel,slide);
    dots.forEach((dot,i)=>dot.setAttribute("aria-pressed",String(i===index)));
    if(outgoing){
      outgoing.className="goal-slide-outgoing";
      outgoing.removeAttribute("aria-live");
      outgoing.setAttribute("aria-hidden","true");
      viewport.append(outgoing);
      const options={
        duration:230,easing:"ease-out"
      };
      const leave=outgoing.animate([{
        transform:"translateX(0)"
      },{
        transform:`translateX(${-100*direction}%)`
      }],options);
      const enter=slide.animate([{
        transform:`translateX(${100*direction}%)`
      },{
        transform:"translateX(0)"
      }],options);
      clearTransition=()=>{
        leave.cancel();
        enter.cancel();
        outgoing.remove();
        clearTransition=null;
      };
      enter.onfinish=clearTransition;
    }
  }
  viewport.addEventListener("pointerdown",event=>{
    if(!event.isPrimary||event.button!==0||event.target.closest("button, a, input, select, textarea, label, summary, [tabindex], [role='button'], [role='link'], [contenteditable]"))return;
    gesture={
      id:event.pointerId,x:event.clientX,y:event.clientY
    };
    viewport.setPointerCapture(event.pointerId);
    viewport.dataset.dragging="";
  });
  viewport.addEventListener("lostpointercapture",event=>{
    if(gesture?.id===event.pointerId)gesture=null;
    delete viewport.dataset.dragging;
  });
  viewport.addEventListener("pointerup",event=>{
    if(gesture?.id!==event.pointerId)return;
    const dx=event.clientX-gesture.x,dy=event.clientY-gesture.y;
    gesture=null;
    delete viewport.dataset.dragging;
    if(Math.abs(dx)>45&&Math.abs(dx)>Math.abs(dy))show(index-Math.sign(dx));
  });
  show(index);
}
function renderSavings(s,product=null,panel=$("savings-panel"),content=panel){
  const settings=product||state.config;
  const pct=settings.savings_target_bps/100;
  const fixed=settings.savings_target_mode==="fixed";
  const goal=fixed?I18n.present("dashboard.goal.per_month",{
    amount:(money(settings.savings_target_minor))
  }):`${pct.toLocaleString(I18n.locale)}%`;
  const available=s.savings_target!==null&&s.savings_target!==undefined;
  const bad=s.status==="over_budget";
  panel.classList.toggle("budget-danger",bad);
  const impossible=fixed&&s.count&&s.income<s.savings_target;
  const title=!s.count?I18n.html("dashboard.budget.add_transactions"):impossible?I18n.html("dashboard.goal.income_insufficient"):!available?I18n.html("dashboard.budget.add_income"):bad?I18n.html("dashboard.budget.exceeded"):I18n.html("dashboard.goal.on_track_message");
  const note=!s.count?I18n.html("dashboard.categories.none_for_product",{
    product:product?.name||I18n.present("products.types.checking")
  }):impossible?I18n.html("dashboard.goal.income_short_by",{
    amount:(money(s.savings_target-s.income))
  }):!available?I18n.html("dashboard.balance.no_income_hint"):bad?I18n.html("dashboard.budget.exceeded_by",{
    amount:(money(-s.remaining_budget))
  }):I18n.html("dashboard.budget.can_still_spend",{
    amount:(money(s.remaining_budget))
  });
  I18n.applyHTML(content,`<div class="panel-heading"><div><span class="eyebrow heading-with-icon"></span><h2>${title}</h2><p>${note}</p></div><span class="budget-status ${bad?"bad":!available?"neutral":""}">${I18n.markup(statusLabel(s))}</span></div><div class="budget-figures"><div><span>${I18n.html("dashboard.goal.target")}</span><strong>${available?money(s.savings_target):"-"}</strong></div><div><span>${I18n.html("dashboard.budget.title")}</span><strong>${available?money(s.spending_budget):"-"}</strong></div><div><span>${I18n.html("dashboard.metrics.net_expenses")}</span><strong>${s.count?money(s.expenses):"-"}</strong></div><div><span>${bad?I18n.html("dashboard.budget.amount_over"):I18n.html("dashboard.budget.remaining")}</span><strong class="${bad?"danger-text":"income"}">${available?money(Math.abs(s.remaining_budget)):"-"}</strong></div></div><div class="budget-meter" role="img" ${I18n.htmlAttribute("aria-label","dashboard.budget.used")}><div class="budget-meter-fill"></div></div><p class="small-text muted budget-footnote">${I18n.markup(savingsPeriodNote(s))}</p>`);
  const icon=text('span');I18n.applyHTML(icon,remixIcon('hand-coin-line'));
  const fallbackProduct=I18n.present('products.types.checking');
  const productHeading=product?.name?product.name.toLocaleUpperCase(I18n.locale):{text:fallbackProduct.text.toLocaleUpperCase(I18n.locale),language:fallbackProduct.language};
  I18n.applyResolvedText(content.querySelector('.eyebrow'),I18n.present('dashboard.goal.heading',{
    icon:{text:'',node:icon.firstElementChild},product:productHeading,goal
  }));
  content.querySelector(".budget-meter-fill").style.width=available&&s.spending_budget>0?`${Math.max(0,Math.min(100,s.expenses/s.spending_budget*100))}%`:available&&bad?"100%":"0%";
}
function renderAnnualChoices(previous){
  const select=$("annual-account");
  const available=dashboardProducts();
  const chosen=productFor(previous)?.id;
  select.replaceChildren(...available.map(product=>new Option(product.name,product.id)));
  select.classList.add("definitive-annual-select");
  const badges=CSS.supports("appearance","base-select")&&CSS.supports("selector(select::picker(select))");
  const groupNames=new Map((state.config.product_groups||[]).map(g=>[g.id,g.name]));
  const groupBadge=name=>`<span class="product-type-badge annual-group">${I18n.markup(name)}</span>`;
  for(const option of select.options){
    const product=productFor(option.value);
    if(!product)continue;
    const group=groupNames.get(product.group_id)||I18n.present("products.groups.ungrouped");
    if(badges)I18n.applyHTML(option,`${groupBadge(group)} ${productTypeBadge(product.type)} <span class="annual-name">${esc(product.name)}</span>`);
    else I18n.applyResolvedText(option,I18n.join([group,productTypeLabel(product.type,true),product.name]," · "));
  }
  if(available.some(product=>product.id===chosen))select.value=chosen;
  if(badges){
    const button=document.createElement("button");
    button.type="button";
    button.append(document.createElement("selectedcontent"));
    select.prepend(button);
    const label=select.closest("label");
    label.querySelector(".annual-width-reference")?.remove();
    const reference=document.createElement("span");
    reference.className="annual-width-reference";
    reference.setAttribute("aria-hidden","true");
    for(const option of select.options){
      const row=document.createElement("span");
      row.append(...Array.from(option.childNodes,node=>node.cloneNode(true)));
      reference.append(row);
    }
    label.append(reference);
  }
}
function renderAnnual(){
  const available=dashboardProducts().length>0,panel=$('annual-table').closest('.annual-panel');
  $('annual-account').closest('label').hidden=!available;
  $('annual-table').parentElement.hidden=!available;
  panel.querySelector(':scope > .small-text').hidden=!available;
  $('annual-description').hidden=!available;
  let empty=$('annual-empty');
  if(!empty){empty=text('p','','small-text muted');empty.id='annual-empty';$('annual-table').parentElement.before(empty);}
  I18n.applyResolvedText(empty,I18n.present('dashboard.annual.no_products'));empty.hidden=available;
  if(!available){I18n.applyResolvedText($('annual-title'),I18n.present('dashboard.annual.title'));$('annual-table').replaceChildren();return;}
  const scope=$("annual-account").value;
  {
    if(!scope){
      $("annual-table").replaceChildren();
      return;
    }
    return annual(scope).then(report=>{
      if($('annual-account').value===scope&&dashboardProducts().some(p=>p.id===scope))drawAnnualReport(report,scope);
    }).catch(error=>{
      if(state.report&&error.code!=="view.superseded")showError(error);
    });
  }
}
function drawAnnualReport(report,scope){
  const values=[...report.months,report.total];
  I18n.applyResolvedText($("annual-title"),I18n.present("dashboard.annual.title_with_scope",{
    scope:(report.year)
  }));
  I18n.applyResolvedText($("annual-description"),I18n.present("dashboard.metrics.description_with_scope",{
    scope:productFor(scope)?.name||scope
  }));
  const rows=[
    {
    label:I18n.present("dashboard.metrics.income"),key:"income"
  },
    ...(productSupports(scope,"tracks_recharges")?[{
    label:I18n.present("dashboard.annual.transfers_received"),key:"recharge_income",sub:true
  }]:[]),
    {
    label:I18n.present("dashboard.metrics.net_expenses"),key:"expenses",strong:true
  },
    {
    label:I18n.present("dashboard.metrics.net_change"),key:"net",strong:true
  },
    {
    label:I18n.present("dashboard.deductions.title"),key:"fiscal_deduction_minor"
  },
    ...(report.savings_applicable?[
    {
    label:I18n.present("dashboard.goal.target"),key:"savings_target"
  },
    {
    label:I18n.present("dashboard.budget.title"),key:"spending_budget"
  },
    {
    label:I18n.present("dashboard.annual.savings_rate"),key:"savings_rate",percent:true
  },
    {
    label:I18n.present("dashboard.budget.remaining_after_savings"),key:"remaining_budget",highlight:true
  },
    {
    label:I18n.present("dashboard.goal.label"),status:true
  }
    ]:[])
  ];
  I18n.applyHTML($("annual-table"),`<thead><tr><th>${I18n.html("dashboard.annual.your_year")}</th>${report.months.map((m,i)=>`<th class="number ${m.current?"current-month":""}">${I18n.markup({text:monthNames[i].text.slice(0,3),language:monthNames[i].language})}${m.current?" *":""}</th>`).join("")}<th class="number annual-total">${I18n.html("dashboard.filters.year")}</th></tr></thead><tbody>${rows.map(r=>`<tr class="${r.strong?"strong-row":""} ${r.highlight?"margin-row":""}"><th scope="row" class="${r.sub?"sub-row":""}">${I18n.markup(r.label)}</th>${values.map((s,i)=>{
    let val=s.count?(r.account?s.account_expenses[r.account]??0:s[r.key]):null;
    let content=r.status?(s.count?I18n.markup(statusLabel(s)):"-"):(val===null||val===undefined||(report.target_mode!=="fixed"&&s.income<=0&&["savings_target","spending_budget","remaining_budget"].includes(r.key))?"-":r.percent?new Intl.NumberFormat(I18n.locale,{maximumFractionDigits:1}).format(val)+"%":money(val));
    const bad=(r.highlight||r.status||r.key==="savings_rate")&&s.status==="over_budget";
    return `<td class="number ${i===12?"annual-total":""} ${bad?"over-budget":""} ${r.status?"status-cell":""}">${content}</td>`;
  }).join("")}</tr>`).join("")}</tbody>`);
}
function clearDashboard(){
  categorySnapshot=null;
  categoriesExpanded=false;
  categoryCount=0;
}
function bindDashboardEvents(){
  $("category-chart").addEventListener('click',event=>{
    const link=event.target.closest('[data-category-id]');
    if(!link)return;
    event.preventDefault();
    // A detached chart must never carry filters into a newer profile or report.
    if(categorySnapshot!==native)return;
    showCategoryMovements(link.dataset.categoryId,categorySnapshot);
  });
  $("dashboard-empty").addEventListener('click',event=>{
    if(!event.target.closest('[data-dashboard-products]'))return;
    setView('settings');
    const products=$("settings-products-panel");
    products.scrollIntoView({block:'start',behavior:'instant'});
    products.querySelector('button:not(:disabled)')?.focus({preventScroll:true});
  });
  $("annual-account").addEventListener("change",renderAnnual);
  $("toggle-categories").addEventListener("click",()=>{
    categoriesExpanded=!categoriesExpanded;updateCategoryExpansion();
  });
  document.addEventListener('keydown',event=>{
    if(event.key!=='Escape')return;for(const bar of document.querySelectorAll('.chart-bar-hit:hover,.chart-bar-hit:focus-visible'))bar.dataset.tooltipDismissed='';
  });
  document.addEventListener('mouseout',event=>{
    const bar=event.target.closest?.('.chart-bar-hit');if(bar&&!bar.contains(event.relatedTarget)&&bar!==document.activeElement)delete bar.dataset.tooltipDismissed;
  });
  document.addEventListener('focusout',event=>{
    const bar=event.target.closest?.('.chart-bar-hit');if(bar&&!bar.matches(':hover'))delete bar.dataset.tooltipDismissed;
  });
  for(const id of ['dashboard-year','dashboard-month','dashboard-group','include-planned'])$(id).addEventListener('change',()=>{
    const context=generation;
    refresh().catch(error=>{
      if(error.code!=='view.superseded'&&context===generation)toast(errorMessage(error,true),'info',{persistent:true});
    });
  });
}
export {
  clearDashboard, bindDashboardEvents, query, renderAnnualChoices, renderBalances, renderDashboard
};
