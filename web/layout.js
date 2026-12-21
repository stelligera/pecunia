// Page layout that CSS cannot decide alone: the roomy-viewport state and the measured sticky geometry of the
// Dashboard controls and the Movements actions and table header (see docs/DESIGN.md, "Forms and tables").
// CSS in css/layout.css owns the arrangement; this module only measures and reports state through attributes and
// custom properties. It imports nothing, so any module may compose it without creating a cycle.
// The sidebar binding below also coordinates its saved UI preference, native popovers and breakpoint focus.

// The roomy-viewport contract. The pinned layouts need a usable viewport of at least 1000 x 800 CSS px, a main area
// of at least 650 px and pinned controls that take less than 40 % of the usable height. css/layout.css repeats the
// two viewport numbers in its @media conditions on purpose: the media query sees the viewport the browser reports
// (it also keeps the pinned layout out of print), these constants see it after any CSS zoom. Each side guards a case
// the other cannot see, so change both together and recheck their boundaries.
const ROOMY_MIN_VIEWPORT_WIDTH=1000,ROOMY_MIN_VIEWPORT_HEIGHT=800,ROOMY_MIN_MAIN_WIDTH=650,ROOMY_MAX_CONTROLS_SHARE=.4;

// CSS zoom of an element: its rendered width over its layout width (1 without zoom). Rendered sizes are divided by
// it to compare them with CSS pixels.
function zoomScale(element){
  return element.getBoundingClientRect().width/element.offsetWidth;
}

function bindViewportLayout(){
  const main=document.querySelector('main'),controls=document.querySelector('.dashboard-sticky-controls');
  const view=document.getElementById('view-transactions'),actions=view.querySelector('.transaction-sticky-actions');
  const panel=view.querySelector('.table-panel'),region=panel.querySelector('.table-scroll'),table=region.querySelector('table');
  const reserve=document.querySelector('.dashboard-sticky-reserve');
  const actionReference=view.querySelector('.page-header > div');
  // The flow reference does not compact or stick. A frozen natural action height keeps the threshold stable
  // while CSS compacts the pinned controls. IntersectionObserver reports pinning; it never drives scrolling.
  function stickyState(container,reference,buttons,inset=()=>0){
    let observer=null,margin=null,naturalHeight=0;
    const enabled=()=>container.getClientRects().length&&getComputedStyle(container).position==='sticky';
    return ()=>{
      if(!enabled()){
        observer?.disconnect();observer=null;margin=null;
        container.removeAttribute('data-stuck');return;
      }
      if(buttons&&!container.hasAttribute('data-stuck'))naturalHeight=buttons.getBoundingClientRect().height;
      const next=Math.round((naturalHeight+inset())*100)/100;
      if(margin===next)return;
      margin=next;observer?.disconnect();
      observer=new IntersectionObserver(([entry])=>{
        const stuck=enabled()&&entry.boundingClientRect.bottom<=entry.rootBounds.top;
        if(stuck!==container.hasAttribute('data-stuck')){
          container.toggleAttribute('data-stuck',stuck);update();
        }
      },{rootMargin:`${-margin}px 0px 0px 0px`,threshold:0});
      observer.observe(reference);
    };
  }
  const dashboardState=stickyState(controls,document.getElementById('dashboard-greeting').parentElement,controls.querySelector('.header-actions'));
  const transactionState=stickyState(actions,view.querySelector('.transaction-sticky-anchor'),null);
  // The header reaches its inset after the actions pin. Reuse their stable flow anchor with that extra distance.
  const headerState=stickyState(table.tHead,view.querySelector('.transaction-sticky-anchor'),null,()=>{
    const anchor=view.querySelector('.transaction-sticky-anchor').getBoundingClientRect();
    return parseFloat(getComputedStyle(table.tHead).top)*zoomScale(main)-(table.getBoundingClientRect().top-anchor.bottom);
  });
  function measureTransactions(scale){
    if(!actions.hasAttribute('data-stuck')){
      const height=actions.getBoundingClientRect().height/scale;
      view.style.setProperty('--transaction-actions-natural-height',height+'px');
      view.style.setProperty('--transaction-actions-leading',Math.max(0,actionReference.getBoundingClientRect().height/scale-height)+'px');
    }
    // Measure the actual table, also when overflow is visible. The same test releases BOTH overflow ancestors
    // on fit and restores the original local horizontal scrollport as soon as the table no longer fits.
    const fits=Math.ceil(table.getBoundingClientRect().width/scale)<=region.clientWidth;
    panel.toggleAttribute('data-table-fits',fits);
    const height=actions.getBoundingClientRect().height/scale;
    document.documentElement.style.setProperty('--transaction-sticky-clearance',height+'px');
    document.documentElement.style.setProperty('--transaction-focus-clearance',(height+(fits?table.tHead.getBoundingClientRect().height/scale:0)+18)+'px');
  }
  function measureDashboard(scale){
    if(controls.getClientRects().length&&!controls.hasAttribute('data-stuck')){
      // Preserve the original flow height. Compaction must not move cards or change the scroll threshold.
      reserve.style.height='0px';
      reserve.style.height=controls.getBoundingClientRect().height/scale+'px';
    }
    // CSS pins the controls only when main is wide enough (a container query). The clearance is the page's scroll
    // padding, which that query cannot reach, so it is 0 whenever the controls are not pinned.
    const pinned=getComputedStyle(controls).position==='sticky';
    const leading=pinned?controls.querySelector('.header-actions').offsetTop:0;
    document.documentElement.style.setProperty('--dashboard-sticky-inset',-leading+'px');
    document.documentElement.style.setProperty('--dashboard-sticky-clearance',(pinned?controls.getBoundingClientRect().height/scale-leading+18:0)+'px');
  }
  // Observe dimensions, not scroll position. CSS zoom can reduce usable space without changing media queries.
  const update=()=>{
    if(!main.offsetWidth){
      // The shell is hidden (locked or no profile open): nothing to measure. The sticky states still run, so they
      // disconnect their observers and drop data-stuck instead of keeping them until the shell returns.
      main.removeAttribute('data-roomy-viewport');
      dashboardState();transactionState();headerState();return;
    }
    const scale=zoomScale(main),viewportHeight=innerHeight/scale;
    const visibleControls=view.hidden?controls:actions;
    main.toggleAttribute('data-roomy-viewport',main.clientWidth>=ROOMY_MIN_MAIN_WIDTH&&innerWidth/scale>=ROOMY_MIN_VIEWPORT_WIDTH
      &&viewportHeight>=ROOMY_MIN_VIEWPORT_HEIGHT&&visibleControls.getBoundingClientRect().height/scale<viewportHeight*ROOMY_MAX_CONTROLS_SHARE);
    if(!view.hidden)measureTransactions(scale);
    measureDashboard(scale);
    dashboardState();transactionState();headerState();
  };
  const observer=new ResizeObserver(update);
  for(const element of [main,controls,controls.querySelector('.header-actions'),actions,region,table,table.tHead])observer.observe(element);
  // The viewport height decides the roomy state but does not resize main when the content is taller than the window.
  window.addEventListener('resize',update);
  update();
}

// CSS owns widths and breakpoints. Only the desktop choice is saved; narrow navigation keeps its normal layout.
function bindSidebar({collapsed=false,savePreference,translate,reportError}){
  const shell=document.querySelector('.app-shell'),toggle=document.getElementById('sidebar-toggle');
  const sidebar=shell.querySelector('.sidebar'),info=document.getElementById('sidebar-info');
  const details=document.getElementById('sidebar-details'),tooltip=document.getElementById('sidebar-tooltip');
  const error=document.getElementById('sidebar-error'),desktop=matchMedia('(width > 800px)');
  let preference=collapsed===true,tooltipOwner=null,changingTooltip=false,changingDetails=false;
  const hideTooltip=()=>{
    const changing=changingTooltip;changingTooltip=true;
    try{
      tooltipOwner?.removeAttribute('aria-describedby');
      if(tooltip.matches(':popover-open'))tooltip.hidePopover();
      tooltipOwner?.style.removeProperty('anchor-name');tooltipOwner=null;
    }finally{changingTooltip=changing;}
  };
  // Escape restores focus to the footer invoker inside the native close operation. Do not open a tooltip there.
  details.addEventListener('beforetoggle',()=>{changingDetails=true;hideTooltip();});
  details.addEventListener('toggle',()=>{changingDetails=false;});
  function render(){
    const compact=desktop.matches&&preference;
    hideTooltip();
    // Move focus before hiding a control at the responsive boundary. Footer links themselves remain in the DOM.
    if(!desktop.matches&&[toggle,info].includes(document.activeElement))sidebar.querySelector('.brand').focus();
    if(!compact&&document.activeElement===info)toggle.focus();
    info.hidden=!compact;
    if(compact&&details.contains(document.activeElement))info.focus();
    if(details.matches(':popover-open'))details.hidePopover();
    details.toggleAttribute('popover',compact);
    if(compact)details.setAttribute('popover','auto');
    shell.toggleAttribute('data-sidebar-collapsed',compact);
    toggle.hidden=!desktop.matches;
    toggle.setAttribute('aria-expanded',String(!compact));
    const key=preference?'app.sidebar.expand':'app.sidebar.collapse';
    toggle.dataset.i18nAriaLabel=key;
    translate(toggle,key);
    // Setting the same href again makes the browser fetch the icon again, even after Pecunia has stopped (a resize
    // or colour change on the goodbye screen still calls render). Change it only when the icon really changes.
    const icon=toggle.querySelector('use'),href=preference?'/assets/arrow-right-s-line.svg':'/assets/arrow-left-s-line.svg';
    if(icon.getAttribute('href')!==href)icon.setAttribute('href',href);
  }
  toggle.addEventListener('click',async()=>{
    if(toggle.getAttribute('aria-busy')==='true')return;
    hideTooltip();error.hidden=true;toggle.setAttribute('aria-busy','true');
    try{
      const saved=await savePreference({sidebar_collapsed:!preference});
      preference=saved.sidebar_collapsed===true;render();
    }catch(failure){
      // Reconciliation may confirm a write whose response was lost. Keep the error visible in either case.
      if(typeof failure.preferences?.sidebar_collapsed==='boolean')preference=failure.preferences.sidebar_collapsed;
      render();reportError(error,failure);error.hidden=false;
    }finally{toggle.removeAttribute('aria-busy');}
  });
  // Reuse native top-layer popovers and the hover/focus/Escape behaviour of the password-rules help.
  // CSS anchors place the tooltip outside the sidebar's short-window scrollport without measuring widths.
  const controls=[toggle,info,...sidebar.querySelectorAll('.nav-item')];
  function showTooltip(control){
    if(control.hidden||control.matches('.nav-item')&&!shell.hasAttribute('data-sidebar-collapsed'))return;
    // Both hiding and showing a native popover can synchronously restore focus and re-enter this handler.
    if(changingTooltip||changingDetails||details.matches(':popover-open')||tooltipOwner===control)return;
    changingTooltip=true;
    try{
      hideTooltip();tooltipOwner=control;control.style.setProperty('anchor-name','--sidebar-tooltip-owner');
      const label=control.querySelector('[data-i18n]');
      tooltip.textContent=(control.getAttribute('aria-label')||label?.textContent||control.textContent).trim().replace(/\s+/g,' ');
      tooltip.lang=document.documentElement.lang;
      control.setAttribute('aria-describedby',tooltip.id);
      tooltip.showPopover();
    }finally{changingTooltip=false;}
  }
  const leave=event=>{
    if(tooltipOwner?.contains(event.relatedTarget)||tooltip.contains(event.relatedTarget)||tooltipOwner?.matches(':focus-visible'))return;
    hideTooltip();
  };
  for(const control of controls){
    control.dataset.tooltip=tooltip.id;
    control.addEventListener('mouseenter',()=>showTooltip(control));
    control.addEventListener('mouseleave',leave);
    control.addEventListener('focus',()=>{if(control.matches(':focus-visible'))showTooltip(control);});
    control.addEventListener('blur',hideTooltip);
    control.addEventListener('click',hideTooltip);
  }
  tooltip.addEventListener('mouseleave',leave);
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&tooltip.matches(':popover-open')){
      hideTooltip();event.preventDefault();event.stopPropagation();
    }
  },true);
  sidebar.addEventListener('scroll',hideTooltip,{passive:true});
  desktop.addEventListener('change',render);
  render();
}

export {
  bindViewportLayout, bindSidebar
};
