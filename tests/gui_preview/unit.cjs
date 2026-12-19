/* Static DTOs and fetch boundary for ES unit tests. Never served by the runtime. */
'use strict';
const fs = require('node:fs');

async function load() {
  globalThis.document = {getElementById: () => null, querySelectorAll: () => []};
  const modules = {};
  for (const name of ['i18n','api','state','ui','transactions','plans','settings','imports']) modules[name] = await import('../../web/' + name + '.js');
  const languages = JSON.parse(fs.readFileSync('web/locales/languages.json', 'utf8'));
  modules.i18n.initializeI18n({catalogs: Object.fromEntries(languages.languages.map(({code}) => [code, JSON.parse(fs.readFileSync('web/locales/' + code + '.json', 'utf8'))])), languages, preference: 'en-GB', document, savePreference: async value => value});
  modules.ui.initializeUI({navigate: () => {}, uncertain: async () => false, sessionUnavailable: async () => {}});
  modules.ui.setMonetaryContext({currency_code: 'USD', minor_digits: 2, scale: 100, max_amount_minor: 10_000_000_000_000});
  return modules;
}

async function fixture(override = null) {
  const modules = await load(), calls = [], reads = [];
  const flows = {income_minor:0,expense_minor:0,ordinary_net_minor:0,transfer_in_minor:0,transfer_out_minor:0,deduction_minor:0,total_in_minor:0,total_out_minor:0,total_net_minor:0};
  const snapshot = {global_deduction_minor:0,revision:7,currency_code:'USD',year:2026,month:null,as_of_date:'2026-11-28',include_planned:false,
    profile:{id:'profile'},settings:{product_layout:{groups:[],ungrouped_products:[
      {id:'a',name:'Account',type:'checking',opening_date:null,opening_balance_minor:null,savings_mode:'none',savings_bps:0,savings_fixed_minor:0},
      {id:'b',name:'Cash',type:'cash',savings_mode:'none'}, {id:'c',name:'Third',type:'wallet',savings_mode:'none'}],ungrouped_position:0},
      categories:[{id:'cat',name:'Category'}],rules:[],import_models:[{id:'model',columns:{amount:'Native'}}]},
    movements:[],plans:[],savings_reports:[],balances:{as_of_date:'2026-11-28',product_balances:[]},
    annual_report:{months:Array.from({length:12},(_,i)=>({month:i+1,actual:flows,scenario:flows})),year_actual:flows,year_scenario:flows}};
  let refreshes = 0;
  globalThis.fetch = async (url, options) => {
    const {pathname:path,searchParams} = new URL(url,'http://fixture.invalid');
    const body = options.body ? JSON.parse(options.body) : undefined;
    let value;
    if (path === '/api/public/bootstrap') value = {profiles:[],preferences:{theme:'system',language:'en-GB'}};
    else if (path === '/api/state') {
      snapshot.year = Number(searchParams.get('year'));
      snapshot.month = searchParams.has('month') ? Number(searchParams.get('month')) : null;
      snapshot.include_planned = searchParams.get('include_planned') === 'true';
      for (const scope of ['group_id','product_id','product_type']) snapshot[scope] = searchParams.get(scope);
      value = {state:snapshot};
    }
    else if (path.endsWith('/save') || path === '/api/plans/match') {
      calls.push({path,body}); value = {outcome:'completed',revision:8,session_available:true};
    } else {
      reads.push({path,body});
      if (override) {
        try { value = await override(path, body); }
        catch (error) { return {ok:false,status:409,json:async()=>({error:{code:error.code}})}; }
      } else value = path === '/api/settings/preview'
        ? {preview:{revision:7,opening_changes:[],removed_products:[],removed_categories:[],can_save:true}}
        : {revision:7,planned:{id:'plan',product_id:'a'},candidates:[{id:'native-candidate',product_id:'a',amount_minor:-999,date:'2026-01-01'}]};
    }
    return {ok:true,status:200,json:async()=>value};
  };
  modules.api.revokeAuthority(); modules.api.setSession('synthetic-unit-session');
  modules.api.initializeTransport({onSessionLost:()=>{},onStopped:()=>{},onAdmission:()=>{}});
  modules.state.clearState();
  modules.state.initializeState({onRefresh:()=>{refreshes++;},onLoaded:()=>{},onLost:()=>{},onNotice:()=>{},
    queryState:()=>new URLSearchParams({year:snapshot.as_of_date.slice(0,4)}).toString()});
  await modules.api.bootstrap(); await modules.state.refresh(); refreshes = 0;
  return {...modules,snapshot,calls,reads,get refreshes(){return refreshes;}};
}
module.exports = {load,fixture};
