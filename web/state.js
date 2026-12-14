import {
  I18n, t
}
from './i18n.js';
import {
  boot, errorText, fail, generation, message, notifyAdmission, rpc, sessionId
}
from './api.js';
const UNGROUPED_SCOPE='ungrouped'; // Reserved read scope; real group IDs are 32 lowercase hexadecimal characters.
let native=null,state={
  config:{
    categories:[],accounts:[],products:[],rules:[]
  },rows:[],planned:[],profiles:[],report:null
},activeProfile='',readSequence=0,annualSequence=0,refreshSequence=0,mutationPending=false,confirmedRead=null;
let onRefresh=()=>{
},onLoaded=()=>{
},onLost=()=>{
},onNotice=()=>{
},queryState=()=>'';
function dashboardYears(snapshot){
  const years=new Set([snapshot.as_of_date.slice(0,4),...snapshot.movements.map(row=>row.date.slice(0,4))]);
  if(snapshot.include_planned){
    for(const plan of snapshot.plans){
      if(plan.status==='pending'&&plan.date>=snapshot.as_of_date)years.add(plan.date.slice(0,4));
    }
  }
  return [...years].sort().reverse();
}
function dashboardPeriod(year,period,asOf,includePlanned){
  let month=null;
  if(period!=='all'){
    if(period?.startsWith(year+'-'))month=Number(period.slice(5));
    else if(String(year)===asOf.slice(0,4))month=Number(asOf.slice(5,7));
  }
  const end=`${year}-${String(month||12).padStart(2,'0')}-${new Date(Date.UTC(year,month||12,0)).getUTCDate()}`;
  return {year,month,include_planned:includePlanned&&end>=asOf,
    horizon_date:includePlanned&&end>=asOf?end:null};
}
async function readState(expectedProfile=null){
  const version=++readSequence,context=generation,sid=sessionId;
  annualSequence++;
  try{
    const parameters=new URLSearchParams(queryState()),selectedGroup=parameters.get('group_id');
    let result;
    try{result=await rpc('/api/state?'+parameters,undefined,{sid});}
    catch(error){
      if(error.code!=='data.invalid'||!selectedGroup||selectedGroup===UNGROUPED_SCOPE)throw error;
      if(context!==generation||sid!==sessionId||version!==readSequence)throw fail('view.superseded');
      // A group may have been deleted in another settings view. Read once without
      // that filter, then accept the reset only if the authoritative group is absent.
      parameters.delete('group_id');
      result=await rpc('/api/state?'+parameters,undefined,{sid});
      if(result.state.settings.product_layout.groups.some(group=>group.id===selectedGroup))throw error;
    }
    if(selectedGroup===UNGROUPED_SCOPE&&!result.state.settings.product_layout.ungrouped_products.length){
      if(context!==generation||sid!==sessionId||version!==readSequence)throw fail('view.superseded');
      // Only a successful authoritative snapshot proves this scope has disappeared.
      parameters.delete('group_id');
      result=await rpc('/api/state?'+parameters,undefined,{sid});
    }
    if(context!==generation||sid!==sessionId||version!==readSequence)throw fail('view.superseded');
    // A cached credential is not proof of profile ownership. Check before publishing any snapshot.
    if(expectedProfile!==null&&result.state.profile.id!==expectedProfile)throw fail('session.stale');
    // Reconcile once, before publishing any report. A requested year is not evidence that the year has data.
    const snapshot=result.state,currentYear=Number(snapshot.as_of_date.slice(0,4));
    let year=snapshot.year;
    if(native===null||!dashboardYears(snapshot).includes(String(year)))year=currentYear;
    const period=native===null?'':snapshot.month===null?'all':`${snapshot.year}-${String(snapshot.month).padStart(2,'0')}`;
    const effective=dashboardPeriod(year,period,snapshot.as_of_date,snapshot.include_planned);
    if(snapshot.year!==effective.year||snapshot.month!==effective.month||snapshot.include_planned!==effective.include_planned){
      parameters.set('year',effective.year);
      parameters.set('include_planned',effective.include_planned);
      if(effective.month===null)parameters.delete('month');else parameters.set('month',effective.month);
      if(effective.horizon_date===null)parameters.delete('horizon_date');else parameters.set('horizon_date',effective.horizon_date);
      result=await rpc('/api/state?'+parameters,undefined,{sid});
      if(context!==generation||sid!==sessionId||version!==readSequence)throw fail('view.superseded');
      if(result.state.profile.id!==snapshot.profile.id)throw fail('session.stale');
      if(!dashboardYears(result.state).includes(String(result.state.year))||result.state.year!==effective.year||
        result.state.month!==effective.month||result.state.include_planned!==effective.include_planned)throw fail('data.conflict');
    }
    const mapped=mapState(result.state,boot.profiles,t);
    native=result.state;
    setActiveProfile(native.profile.id);
    onLoaded();
    confirmedRead=null;
    return mapped;
  }catch(error){
    if(confirmedRead===context&&context===generation&&sid===sessionId){
      onNotice(I18n.present('errors.engine.completed_refresh'),'warning',{persistent:true,key:'engine.completed_refresh'});
      // This notice is the one report of the outcome. Essential notices are never deduplicated,
      // so callers must not show it again: `reported` tells them it is already on screen.
      const confirmed=fail('engine.completed_refresh');
      confirmed.reported=true;
      throw confirmed;
    }
    throw error;
  }
}
function summary(){
  const key=native.include_planned?'scenario':'actual';
  const f=native.month===null?native.annual_report['year_'+key]:native.annual_report.months.find(m=>m.month===native.month)[key];
  return flows(f);
}
function categories(withLanguage=false){
  const v=native.category_report[native.include_planned?'scenario':'actual'];
  return v.categories.filter(c=>c.expense_count).map(c=>{
    const row=[c.category_name||t('categories.uncategorised'),c.expense_minor];
    if(withLanguage)row.push(!c.category_name); // Preserve null provenance, never infer from displayed text.
    return row;
  });
}
async function annual(scope){
  const version=++annualSequence,context=generation,sid=sessionId;
  const products=[...native.settings.product_layout.groups.flatMap(g=>g.products),...native.settings.product_layout.ungrouped_products];
  const p=products.find(p=>p.name===scope||p.id===scope);
  const overrides={
    month:null,group_id:null,product_id:null,product_type:null
  };
  if(p)overrides.product_id=p.id;
  else if(scope?.startsWith('group:'))overrides.group_id=scope.slice(6);
  else if(scope?.startsWith('type:'))overrides.product_type=scope.slice(5);
  const value=await rpc('/api/state?'+queryState(overrides),undefined,{
    sid
  });
  if(context!==generation||sid!==sessionId||version!==annualSequence)throw fail('view.superseded');
  if(value.state.revision!==native.revision)throw fail('data.conflict');
  return report(value.state,p||null);
}
async function mutate(path,body){
  if(mutationPending)throw fail('engine.pending_write');
  const context=generation,sid=sessionId;
  mutationPending=true;
  try{
    const result=await rpc(path,body,{
      sid
    });
    if(context!==generation||sid!==sessionId)throw fail('view.superseded');
    if(result?.outcome!=='completed')throw fail('engine.uncertain');
    notifyAdmission(Date.now());
    if(!result.session_available){
      await onLost();
      onNotice(I18n.present('errors.engine.completed_no_session'),'warning');
      throw fail('view.superseded');
    }
    confirmedRead=context;
    if(result.error){
      await refresh();
      throw fail('engine.completed_refresh');
    }
    return result;
  }catch(error){
    if(context!==generation||sid!==sessionId)throw fail('view.superseded');
    if(['data.conflict','engine.uncertain'].includes(error.code)){
        // Never retry a write or rebase an open draft. A read reconciles the authoritative state.

      let reread=true;
      try{
        await refresh();
      }catch(readError){
        reread=false;
        if(readError.code!=='view.superseded')onNotice(readError,'error',{owner:null,key:'state-read'});
      }
      // Here a conflict is always the server's refusal of a write that was really sent (the local
      // revision check runs before mutate). Over a persistent connection the browser may resend a
      // POST whose reply was lost, so the refused copy can follow a committed first copy. The
      // conflict alone never proves the change was not saved; the code stays data.conflict so
      // callers keep their conflict handling, only the message changes.
      if(error.code==='data.conflict')error.messageKey=reread?'errors.data.conflict_write':'errors.data.conflict_write_unread';
    }
    throw error;
  }finally{
    mutationPending=false;
  }
}
function failure(code){
  const error=new Error(['action.cancelled','view.superseded'].includes(code)?'':errorText(code));
  error.code=code;
  return error;
}
function products(snapshot=native){
  const layout=snapshot.settings.product_layout;
  return [...layout.groups.flatMap(g=>g.products),...layout.ungrouped_products];
}
function product(value,snapshot=native){
  const found=products(snapshot).find(p=>p.id===value||p.name===value);
  if(!found)throw failure('data.invalid');
  return found;
}
function category(value,snapshot=native){
  if(value===null||value==='')return null;
  const found=snapshot.settings.categories.find(c=>c.id===value||c.name===value);
  if(!found)throw failure('data.invalid');
  return found.id;
}
function minor(value,{
  positive=false
}
={
}){
  if(!Number.isSafeInteger(value)||value===0||(positive&&value<0)||value>10_000_000_000_000||value< -10_000_000_000_000)throw failure('data.invalid');
  return value;
}
function revision(body){
  const value=body?.expected_revision??body?.settings_revision;
  if(!Number.isSafeInteger(value)||value<0)throw failure('data.invalid');
  if(value!==native?.revision)throw failure('data.conflict');
  return value;
}
function capture(rev=native?.revision){
  return {
    generation:generation,revision:rev,profile:native?.profile.id
  };
}
function assertCurrent(owner){
  if(owner.generation!==generation||owner.profile!==native?.profile.id)throw failure('view.superseded');
  if(owner.revision!==native?.revision)throw failure('data.conflict');
}
async function read(path,body,owner=capture()){
  try{
    const value=await rpc(path,body);
    assertCurrent(owner);
    const returnedRevision=value?.revision??value?.preview?.revision??value?.preview?.effects?.revision;
    if(returnedRevision!==owner.revision)throw failure('data.conflict');
    return value;
  }catch(error){
        // A rejected preview is also a conflict: reread without rebasing the open editor.

    if(error.code==='data.conflict'&&owner.generation===generation&&owner.profile===native?.profile.id)await refresh();
    throw error;
  }
}
async function write(path,body){
  revision(body);
  return mutate(path,body);
}
function present(row,snapshot=native){
  return {
    ...row,account:products(snapshot).find(p=>p.id===row.product_id)?.name||'',category:snapshot.settings.categories.find(c=>c.id===row.category_id)?.name||'',raw_description:row.description||'',note:row.note||''
  };
}
function ordinaryPayload(body,planned=false){
  const amount=minor(body.input_amount_minor,{
    positive:true
  });
  if(body.refund===true)throw failure('engine.unsupported_refund');
  if(!['income','expense'].includes(body.kind))throw failure('data.invalid');
  const payload={
    expected_revision:revision(body),product_id:product(body.account).id,kind:body.kind,amount_minor:body.kind==='expense'?-amount:amount,date:body.date,description:body.description,category_id:category(body.category)
  };
  if(planned){
    payload.operation=body.id?'update':'create';
    if(body.id)payload.planned_id=body.id;
  }
      else {
    payload.transaction_id=body.id||null;
    payload.note=body.note||'';
    payload.deduction_minor=body.fiscal_deduction_enabled===true?minor(body.fiscal_deduction_minor,{
      positive:true
    }):null;
    if(body.drop_plan_match!==undefined){
      if(typeof body.drop_plan_match!=='boolean')throw failure('data.invalid');
      payload.drop_plan_match=body.drop_plan_match;
    }
  }
  return payload;
}
function flows(value,product=false){
  return {
    income:product?value.total_in_minor:value.income_minor,
      expenses:product?value.total_out_minor:value.expense_minor,
      net:product?value.total_net_minor:value.ordinary_net_minor,
      transfer_income:value.transfer_in_minor,transfer_expenses:value.transfer_out_minor,
      fiscal_deduction_minor:value.deduction_minor,recharge_income:value.transfer_in_minor
  };
}
function period(value){
  return {
    ...flows(value.flows,true),count:value.activity_count,status:value.status,
      savings_target:value.target_minor,spending_budget:value.spending_budget_minor,
      remaining_budget:value.remaining_budget_minor,savings_rate:value.savings_rate
  };
}
const variant=s=>s.include_planned?"scenario":"actual";
function monthKey(s,month){
  return `${s.year}-${String(month).padStart(2,"0")}`;
}
function report(s,product=null){
  const goal=s.savings_reports.find(r=>r.product_id===product?.id),which=variant(s);
  const products=[...s.settings.product_layout.groups.flatMap(g=>g.products),...s.settings.product_layout.ungrouped_products];
  const groupProducts=s.group_id===UNGROUPED_SCOPE?s.settings.product_layout.ungrouped_products:
    s.settings.product_layout.groups.find(g=>g.id===s.group_id)?.products;
  const allowed=new Set(products.filter(p=>(!product||p.id===product.id)&&(!s.product_id||p.id===s.product_id)&&(!s.product_type||p.type===s.product_type)&&(!s.group_id||groupProducts?.some(v=>v.id===p.id))).map(p=>p.id));
  const rows=s.movements.filter(r=>allowed.has(r.product_id));
  const dates=s.include_planned?[...rows,...s.plans.filter(r=>r.status==="pending"&&r.date>=s.as_of_date&&allowed.has(r.product_id))]:rows;
  const count=month=>dates.filter(r=>r.date.startsWith(month||String(s.year))).length;
  const months=s.annual_report.months.map((m,i)=>({
    ...flows(m[which],Boolean(product)),count:count(monthKey(s,m.month)),
      ...(goal?period(goal.months[i][which]):{
    }),month:monthKey(s,m.month),current:monthKey(s,m.month)===s.as_of_date.slice(0,7),future:monthKey(s,m.month)>s.as_of_date.slice(0,7)
  }));
  const total={
    ...flows(s.annual_report['year_'+which],Boolean(product)),count:count(),...(goal?period(goal['year_'+which]):{
    })
  };
  return {
    calculation_version:1,year:s.year,as_of:s.as_of_date,months,total,savings_applicable:Boolean(goal),
      target_mode:goal?.goal.mode,target_bps:goal?.goal.bps,fixed_target_minor:goal?.goal.fixed_minor
  };
}
function mapState(s,profiles,t){
  if(!s||!Number.isSafeInteger(s.revision)||!['EUR','USD','GBP','CHF'].includes(s.currency_code))throw failure('currency.invalid_response');
  if(!Number.isSafeInteger(s.global_deduction_minor)||s.global_deduction_minor<0)throw failure('currency.invalid_response');
  const layout=s.settings.product_layout,products=[];
  const add=(p,group)=>products.push({
    ...p,group_id:group,opening_balance_minor:p.opening_balance_minor,
      savings_enabled:p.savings_mode!=='none',savings_target_mode:p.savings_mode,savings_target_bps:p.savings_bps,savings_target_minor:p.savings_fixed_minor
  });
  for(let position=0;position<=layout.groups.length;position++){
    if(position===layout.ungrouped_position)layout.ungrouped_products.forEach(p=>add(p,null));
    layout.groups[position]?.products.forEach(p=>add(p,layout.groups[position].id));
  }
  const byProduct=new Map(products.map(p=>[p.id,p])),categories=new Map(s.settings.categories.map(c=>[c.id,c.name]));
  const row=r=>({
    ...r,account:byProduct.get(r.product_id)?.name||'',category:categories.get(r.category_id)||'',
      raw_description:r.description,note:r.note||'',fiscal_deduction_enabled:(r.deduction_minor||0)>0,fiscal_deduction_minor:r.deduction_minor||0,
      paired_id:r.transfer_peer_id||(r.transfer_id?s.plans.find(p=>p.transfer_id===r.transfer_id&&p.id!==r.id)?.id:undefined),transfer_pair_id:r.transfer_peer_id,transaction_id:r.matched_transaction_id
  });
  const out={
    native:s,global_deduction_minor:s.global_deduction_minor,data_revision:s.revision,settings_revision:s.revision,profiles,profile_id:s.profile.id,money:{
      currency_code:s.currency_code,minor_digits:2,scale:100,max_amount_minor:10_000_000_000_000
    },
      product_types:Object.fromEntries(['checking','prepaid_card','cash','wallet'].map(type=>[type,{
      label:t('products.types.'+type),tone:{
        checking:'green',prepaid_card:'clay',cash:'blue',wallet:'violet'
      }
      [type],supports_deductions:true,tracks_recharges:type==='prepaid_card'
    }])),
      config:{
      products,accounts:products.map(p=>p.name),categories:s.settings.categories.map(c=>c.name),
        product_groups:layout.groups.map(g=>({
        id:g.id,name:g.name
      })),product_ungrouped_position:layout.ungrouped_position,
        rules:s.settings.rules.map(r=>({
        id:r.id,contains:r.pattern,category:categories.get(r.category_id)||'',kind:''
      }))
    },
      rows:s.movements.map(row),planned:s.plans.map(row),openings:products.filter(p=>p.opening_date!==null).map(p=>({
      product_id:p.id,start_date:p.opening_date,amount_minor:p.opening_balance_minor
    })),
      import_templates:s.settings.import_models,report:report(s),account_reports:Object.fromEntries(products.filter(p=>p.savings_enabled).map(p=>[p.name,{
      ...report(s,p),savings_applicable:true
    }])),
      balances:(s.include_planned?s.projected_balances.product_balances:s.balances.product_balances).map(b=>({
      product_id:b.product_id,account:byProduct.get(b.product_id)?.name||'',balance_minor:s.include_planned?b.projected_balance_minor:b.balance_minor,as_of:s.include_planned?s.projected_balances.horizon_date:s.balances.as_of_date,last_import_at:(s.last_imports||[]).find(v=>v.product_id===b.product_id)?.last_import_at
    })),
      forecast:{
      enabled:s.include_planned,as_of:s.projected_balances?.horizon_date||s.as_of_date,today:s.as_of_date,suppressed:[],ambiguous:[]
    },
      capabilities:{
      unsigned_manual_amounts:true,planning:true,product_settings:true,settings_import_models:true,model_only_import:true,import_template_exchange:true,settings_openings:true,bulk_deletion:true,
        profile_management:true,profile_ordering:false,backup_management:false,profile_backup:false,all_profile_backup:false,database_import:false,atomic_transfers:true,fiscal_deductions:true
    }
  };
  if(s.include_planned)out.dashboard_rows=[...out.rows,...out.planned.filter(r=>r.status==='pending').map(r=>({
    ...r,is_planned:true
  }))];
  return out;
}
function initializeState(callbacks) {
  ({
    onRefresh, onLoaded, onLost, onNotice, queryState
  }
  = callbacks);
}
function setActiveProfile(id) {
  activeProfile = id;
}

function rows() {
  return state.rows;
}

function hasLinkedPlan(id) {
  return state.planned?.some(plan => plan.transaction_id === id);
}
function currentViewOwner(owner) {
  if (owner.generation !== generation) throw failure('view.superseded');
}
async function refresh(expectedProfile=null) {
  const version = ++refreshSequence;
  const next = await readState(expectedProfile);
  if (version !== refreshSequence) return;
  if (next.report?.calculation_version !== 1 || !Array.isArray(next.config?.products)) {
    throw failure('currency.invalid_response');
  }
  state = next;
  await onRefresh(next);
}
function clearState() {
  refreshSequence++;
  readSequence++;
  annualSequence++;
  confirmedRead = null;
  native = null;
  activeProfile = '';
  state = {
    config: {
      categories: [], products: [], accounts: [], rules: []
    }, rows: [], planned: [], profiles: [], report: null
  };
}
function accountReport(account) {
  const layout = native.settings.product_layout;
  const product = [...layout.groups.flatMap(group => group.products), ...layout.ungrouped_products].find(product => product.name === account);
  return product ? report(native, product) : null;
}
function compareNames(a, b) {
  return new Intl.Collator(I18n.locale).compare(a, b);
}
export {
  dashboardYears, dashboardPeriod,
  UNGROUPED_SCOPE,
  accountReport, activeProfile, annual, assertCurrent, capture, categories, category, clearState, compareNames, currentViewOwner, failure, flows, hasLinkedPlan, initializeState, mapState, minor, mutate, native, ordinaryPayload, period, present, product, products, read, refresh, revision, rows, setActiveProfile, state, summary, write
};
