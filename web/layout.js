// Page layout that CSS cannot decide alone: the roomy-viewport state and the measured sticky geometry of the
// Dashboard controls and the Movements actions and table header (see docs/DESIGN.md, "Forms and tables").
// CSS in css/layout.css owns the arrangement; this module only measures and reports state through attributes and
// custom properties. It imports nothing, so any module may compose it without creating a cycle.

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

export {
  bindViewportLayout
};
