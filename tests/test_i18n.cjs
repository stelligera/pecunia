/* Translation runtime checks: no browser, network or personal data. */
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
// The real registry: the product languages. Tests may pass a synthetic one.
const registry=JSON.parse(fs.readFileSync(path.join(root,'web/locales/languages.json'),'utf8'));
const catalogs=Object.fromEntries(registry.languages.map(({code})=>[code,JSON.parse(fs.readFileSync(path.join(root,'web/locales',code+'.json'),'utf8'))]));
(async()=>{
const {createI18n}=await import('../web/i18n.js');
// Builds a runtime on a copy of the catalogues; `messages` replaces them for one test.
function start(saved,{blocked=false,messages:customMessages,languages=registry,ruleLanguage,browserLanguage='it-IT',browserLanguages=undefined}={}){
  const writes=[];
  const label={dataset:{i18n:'settings.interface.language'},textContent:'',attrs:{},setAttribute(name,value){this.attrs[name]=value;}};
  const input={childNodes:[],addEventListener(){},attrs:{'data-i18n-placeholder':'settings.interface.language'},getAttribute(name){return this.attrs[name];},setAttribute(name,value){this.attrs[name]=value;}};
  const warning={hidden:true,textContent:'',attrs:{},setAttribute(name,value){this.attrs[name]=value;},removeAttribute(name){delete this.attrs[name];}};
  const document={documentElement:{},getElementById(id){return id==='localization-warning'?warning:null;},querySelectorAll(selector){return selector==='[data-i18n]'?[label]:selector==='[data-i18n-placeholder]'?[input]:[];}};
  const messages=structuredClone(customMessages||catalogs);
  // ruleLanguage: the plural rules of another language for en-GB (the other Intl services stay native).
  class Rules{static supportedLocalesOf(locales){return Intl.PluralRules.supportedLocalesOf(locales);}constructor(language){return new Intl.PluralRules(language==='en-GB'?ruleLanguage:language);}}
  const nativeIntl=ruleLanguage?{getCanonicalLocales:Intl.getCanonicalLocales,NumberFormat:Intl.NumberFormat,DateTimeFormat:Intl.DateTimeFormat,PluralRules:Rules}:Intl;
  const i18n=createI18n({catalogs:messages,languages,preference:blocked?undefined:saved,document,navigator:{language:browserLanguage,languages:browserLanguages},Intl:nativeIntl,
    savePreference(change){if(blocked)throw Error('Synthetic preference failure');writes.push(['language',change.language]);return change;}});
  return {i18n,document,label,input,warning,writes};
}
const both=(key,it,en)=>{const messages=structuredClone(catalogs);messages['it-IT'][key]=it;messages['en-GB'][key]=en;return messages;};
const issuesOf=(engine,key)=>engine.diagnostics().filter(issue=>issue.key===key);

for(const [browserLanguage,language]of [['it-IT','it-IT'],['it-CH','it-IT'],['en-US','en-GB'],['en-GB','en-GB'],['es-ES',registry.default],['fr-FR',registry.default],['de-DE',registry.default],['ja-JP',registry.default],['invalid!',registry.default],['italian',registry.default],['it_fake',registry.default],['',registry.default],[null,registry.default]]){
 const f=start(null,{browserLanguage,browserLanguages:undefined});assert.equal(f.i18n.language,language,String(browserLanguage));assert.equal(f.i18n.preference,'system');assert.deepEqual(f.writes,[]);
}
assert.equal(start('system',{browserLanguage:'es-ES',browserLanguages:['es-ES','it-IT']}).i18n.language,'it-IT');
assert.equal(start(null,{browserLanguage:null,browserLanguages:['it-CH','en-US']}).i18n.language,'it-IT');
assert.equal(start(null,{browserLanguage:'IT-ch'}).i18n.language,'it-IT');
assert.equal(start(null,{browserLanguage:42}).i18n.language,registry.default);
assert.equal(start('system',{browserLanguage:'en-GB',browserLanguages:[]}).i18n.language,registry.default);
assert.equal(start('system',{browserLanguages:['broken_tag','fr-FR','it-CH']}).i18n.language,'it-IT');
for(const language of ['it-IT','en-GB']){const f=start(language,{browserLanguage:'es-ES'});assert.equal(f.i18n.preference,language);assert.equal(f.i18n.language,language);f.i18n.saveLanguage('it-IT');assert.deepEqual(f.writes,[['language','it-IT']]);f.i18n.saveLanguage('system');assert.deepEqual(f.writes.at(-1),['language','system']);}

// The shipped catalogues are complete peers: no diagnostics in either language.
for(const language of ['it-IT','en-GB'])assert.deepEqual(start(language).i18n.diagnostics(),[],language);

const english=start('en-GB');
assert.equal(english.i18n.language,'en-GB');
assert.equal(english.i18n.locale,'en-GB');
assert.equal(english.i18n.t('missing.key'),'Language not available.');
assert(english.i18n.diagnostics().some(issue=>issue.key==='missing.key'&&issue.reason==='missing_key'));
assert.equal(english.i18n.t('models.test.transactions_read',{count:1}),'1 transaction read');
assert.equal(english.i18n.t('models.test.transactions_read',{count:0}),'0 transactions read');
assert.equal(english.i18n.t('models.test.transactions_read',{count:10}),'10 transactions read');
english.i18n.apply();
assert.equal(english.label.textContent,'Language');
assert.equal(english.input.attrs.placeholder,'Language');
assert.equal(english.document.documentElement.lang,'en-GB');
english.i18n.saveLanguage('it-IT');
assert.deepEqual(english.writes,[['language','it-IT']]);
assert.throws(()=>english.i18n.saveLanguage('../../other'),/Language not available/);
// No reverse translation: the runtime only translates keys, never displayed text.
assert.equal('message' in english.i18n,false);
assert.equal(english.i18n.has('errors.data.conflict'),true);
assert.equal(english.i18n.has('Scegli un file CSV o XLSX non superiore a 15 MiB.'),false);
assert.equal(english.i18n.has('data.conflict'),false);

// User data is inserted verbatim, even when it looks like a key, markup or a placeholder.
for(const language of ['it-IT','en-GB']){
 const engine=start(language).i18n;
 const prefix=language==='it-IT'?'Hai selezionato ':'You selected ';
 for(const filename of ['{name}<demo>.csv','errors.data.conflict','common.actions.save','Scegli un file CSV o XLSX non superiore a 15 MiB.','{count}','<b>x</b>']){
  assert(engine.t('imports.file.ready',{filename}).startsWith(prefix+filename+'.'),language+' '+filename);
 }
 assert.equal(engine.t('dashboard.greeting_with_name',{name:'Unicode <test> {name}'}),(language==='it-IT'?'Ciao, ':'Hello, ')+'Unicode <test> {name}');
 assert.deepEqual(engine.diagnostics(),[]);
}

// Two keys with the same Italian text keep distinct meanings: each is looked up by key, never by text.
{
 const first='imports.file.ready',second='models.sample.selected';
 assert.equal(catalogs['it-IT'][first],catalogs['it-IT'][second]);
 assert.notEqual(catalogs['en-GB'][first],catalogs['en-GB'][second]);
 const english=start('en-GB').i18n;
 assert.equal(english.t(first,{filename:'a.csv'}),'You selected a.csv. Check the columns and values shown below.');
 assert.equal(english.t(second,{filename:'a.csv'}),'You selected a.csv. Check the suggested columns and values below.');
 const messages=structuredClone(catalogs);messages['it-IT'][second]='Esempio scelto: {filename}.';
 const italian=start('it-IT',{messages}).i18n;
 assert.equal(italian.t(first,{filename:'a.csv'}),'Hai selezionato a.csv. Controlla le colonne e i valori proposti qui sotto.');
 assert.equal(italian.t(second,{filename:'a.csv'}),'Esempio scelto: a.csv.');
}

// Singular/plural wording must remain grammatical in the affected dialogs.
for(const language of ['it-IT','en-GB']){
 const engine=start(language).i18n;
 for(const key of ['transactions.bulk.selected_count','plans.suggestions.unique_count','plans.suggestions.ambiguous_count']){
  for(const count of [0,1,2]){
   const text=engine.t(key,{count});
   assert(text.includes(String(count)));
   if(language==='it-IT')assert(text.includes(count===1?'movimento':'movimenti'),text);
   else assert(new RegExp('\\b'+(count===1?'transaction':'transactions')+'\\b').test(text),text);
   assert(!text.includes('1 movimenti'),text);
  }
 }
 assert.equal(engine.diagnostics().length,0);
}
for(const language of ['it-IT','en-GB']){
 const engine=start(language).i18n;
 for(const currency of ['EUR','USD','GBP','CHF']){
  for(const key of ['transactions.editor.amount_with_currency','products.opening.balance_before_day','products.goal.monthly_amount','imports.mapping.currency_profile_only']){
   assert(engine.t(key,{currency}).includes(currency),language+' '+key+' '+currency);
  }
 }
 assert.equal(engine.t('plans.match.results_range',{first:1,last:1,count:1}),language==='it-IT'?'1-1 di 1 risultato':'1-1 of 1 result');
 assert.equal(engine.t('plans.match.results_range',{first:1,last:2,count:2}),language==='it-IT'?'1-2 di 2 risultati':'1-2 of 2 results');
 assert(engine.t('plans.match.choice',{index:2,date:'02/01/2026',amount:'30 USD',description:'Synthetic'}).includes('30 USD'));
 assert.equal(engine.diagnostics().length,0);
}
const italian=start('unsupported');
assert.equal(italian.i18n.language,'it-IT');
assert.equal(italian.i18n.t('models.test.transactions_read',{count:1}),'1 movimento letto');
assert.equal(italian.i18n.t('models.test.transactions_read',{count:2}),'2 movimenti letti');
assert.equal(italian.i18n.t('models.test.transactions_read',{count:1000000}),'1000000 movimenti letti');
assert.equal(italian.i18n.t('models.test.transactions_read',{p0:2}),'Lingua non disponibile.');
const blocked=start('en-GB',{blocked:true});
assert.equal(blocked.i18n.language,'it-IT');
assert.throws(()=>blocked.i18n.saveLanguage('en-GB'),/Synthetic preference failure/);

// Symmetry: whichever catalogue is broken, the other one supplies the text and
// only the broken language raises the visible warning.
const probe='probe.text';
for(const [broken,healthy] of [['it-IT','en-GB'],['en-GB','it-IT']]){
 const texts={'it-IT':'Testo {name}','en-GB':'Text {name}'};
 for(const invalid of [undefined,'',null,false,42,[],{}, {one:'one'}, {other:null}, {other:''},'Wrong {nameé}','Broken {token','<b>Markup</b>','bad\ud800']){
  const messages=structuredClone(catalogs);messages[healthy][probe]=texts[healthy];
  if(invalid!==undefined)messages[broken][probe]=invalid;
  for(const shown of ['it-IT','en-GB']){
   const f=start(shown,{messages});f.i18n.apply();
   assert.equal(f.i18n.t(probe,{name:'X'}),texts[healthy].replace('{name}','X'),broken+' '+JSON.stringify(invalid));
   assert(issuesOf(f.i18n,probe).some(issue=>issue.language===broken),broken+' '+JSON.stringify(invalid));
   assert.equal(f.warning.hidden,shown!==broken,shown+' '+broken+' '+JSON.stringify(invalid));
  }
 }
 // A catalogue that failed to load warns only when it is the displayed one.
 const missing=start(healthy,{messages:{[healthy]:catalogs[healthy]}});missing.i18n.apply();
 assert.equal(missing.warning.hidden,true);
 assert.equal(missing.i18n.t('common.actions.save'),catalogs[healthy]['common.actions.save']);
 const shownBroken=start(broken,{messages:{[healthy]:catalogs[healthy]}});shownBroken.i18n.apply();
 assert.equal(shownBroken.warning.hidden,false);
 assert.equal(shownBroken.i18n.t('common.actions.save'),catalogs[healthy]['common.actions.save']);
}
// Placeholder sets are compared in both directions and reported for both languages.
for(const [it,en] of [['Testo {name}','Text {other}'],['Testo','Text {name}'],['Testo {name}','Text']]){
 const engine=start('en-GB',{messages:both(probe,it,en)}).i18n;
 assert.deepEqual(issuesOf(engine,probe).filter(issue=>issue.reason==='placeholder_mismatch').map(issue=>issue.language).sort(),['en-GB','it-IT']);
}
// Plural forms may omit {count}: only the union of names must match.
assert.deepEqual(issuesOf(start('en-GB',{messages:both(probe,{one:'Un elemento',other:'{count} elementi'},{one:'One item',other:'{count} items'})}).i18n,probe),[]);

const pluralKey='probe.plural';
{
 const messages=both(pluralKey,{one:'IT one {count}',other:'IT other {count}'},{one:'EN one {count}'});
 const engine=start('en-GB',{messages}).i18n;
 assert.equal(engine.t(pluralKey,{count:1}),'EN one 1');assert.equal(engine.t(pluralKey,{count:2}),'IT other 2');
 assert.equal(engine.t(pluralKey,{}),'Language not available.');
 assert.equal(engine.t(pluralKey,{count:null}),'Language not available.');
 assert.equal(engine.t(pluralKey,{count:NaN}),'Language not available.');
 assert.equal(engine.t(pluralKey,{count:undefined}),'Language not available.');
 messages['en-GB'][pluralKey]={one:'valid {count}',other:'wrong {renamed}'};
 const params=start('en-GB',{messages}).i18n;
 assert.equal(params.t(pluralKey,{count:2}),'IT other 2');
 const named=start('en-GB',{messages:both(probe,'Ciao, {name}','Hello, {name}')}).i18n;
 assert.equal(named.t(probe,{}),'Language not available.');
 assert.equal(named.t(probe,{name:null}),'Language not available.');
 assert.equal(named.t(probe,{name:{}}),'Language not available.');
 assert.equal(named.t(probe,{name:'{count}<demo>'}),'Hello, {count}<demo>');
}
const matrix={'it-IT':[[0,'other'],[1,'one'],[2,'other'],[1.5,'other'],[1000000,'many']],'en-GB':[[0,'other'],[1,'one'],[2,'other'],[1.5,'other']],pl:[[0,'many'],[1,'one'],[2,'few'],[5,'many'],[22,'few'],[1.5,'other']],ar:[[0,'zero'],[1,'one'],[2,'two'],[3,'few'],[11,'many'],[100,'other'],[1.5,'other']],ja:[[0,'other'],[1,'other'],[2,'other'],[1.5,'other']]};
for(const [language,cases] of Object.entries(matrix)){
 const categories=new Intl.PluralRules(language).resolvedOptions().pluralCategories;
 const messages=both(pluralKey,{one:'IT one {count}',other:'IT other {count}'},Object.fromEntries(categories.map(category=>[category,category+' {count}'])));
 const engine=start('en-GB',{messages,ruleLanguage:language}).i18n;
 for(const [count,category] of cases)assert.equal(engine.t(pluralKey,{count}),category+' '+count);
 assert(!engine.diagnostics().some(issue=>issue.key===pluralKey));
}
{
 const messages=both(pluralKey,{one:'IT one {count}',other:'IT other {count}'},{one:'EN one {count}'});
 const fallback=start('en-GB',{messages,ruleLanguage:'ja'}).i18n;
 assert.equal(fallback.t(pluralKey,{count:1}),'IT one 1');
 messages['en-GB'][pluralKey]={other:'EN other {count}'};
 const otherOnly=start('en-GB',{messages,ruleLanguage:'ar'}).i18n;
 assert.equal(otherOnly.t(pluralKey,{count:0}),'EN other 0');
 assert(!otherOnly.diagnostics().some(issue=>issue.key===pluralKey));
}
// Every supplied catalogue is a peer, whatever their number and order; no majority decides.
{
 const peers=()=>({
  'it-IT':{'probe.ok':'IT {name}','probe.drop':'IT {name}','settings.language_unavailable':'Lingua non disponibile.'},
  'en-GB':{'probe.ok':'EN {name}','probe.drop':'EN {name}','settings.language_unavailable':'Language not available.'},
  de:{'probe.ok':'DE {name}','probe.drop':'DE','probe.third_only':'DE','settings.language_unavailable':'Sprache nicht verfügbar.'}
 });
 const sorted=engine=>engine.diagnostics().map(issue=>JSON.stringify([issue.language,issue.key,issue.reason])).sort();
 const three=start('en-GB',{messages:peers()}).i18n;
 assert.deepEqual(issuesOf(three,'probe.third_only').map(issue=>[issue.language,issue.reason]).sort(),[['en-GB','missing_key'],['it-IT','missing_key']]);
 assert.deepEqual(issuesOf(three,'probe.drop').map(issue=>[issue.language,issue.reason]).sort(),[['de','placeholder_mismatch'],['en-GB','placeholder_mismatch'],['it-IT','placeholder_mismatch']]);
 assert.deepEqual(issuesOf(three,'probe.ok'),[]);
 // Two complete peers do not outvote the third: all holders are reported, and the complete texts still render.
 assert.equal(three.t('probe.drop',{name:'X'}),'EN X');
 const reversed=Object.fromEntries(Object.entries(peers()).reverse().map(([language,catalog])=>[language,Object.fromEntries(Object.entries(catalog).reverse())]));
 for(const shown of ['it-IT','en-GB'])assert.deepEqual(sorted(start(shown,{messages:reversed}).i18n),sorted(start(shown,{messages:peers()}).i18n),'order invariance '+shown);
 // A missing or malformed catalogue is reported once and does not stop comparing the others.
 for(const damaged of [undefined,null,[],'catalogue',{}]){
  const messages=peers();messages['en-GB']=damaged;
  const name=String(JSON.stringify(damaged));
  const engine=start('it-IT',{messages}).i18n;
  const issues=engine.diagnostics().filter(issue=>issue.language==='en-GB');
  assert.deepEqual(issues.map(issue=>[issue.key,issue.reason]),[['','catalog_unavailable']],name);
  assert.deepEqual(issuesOf(engine,'probe.third_only').map(issue=>issue.language),['it-IT'],name);
  assert.deepEqual(issuesOf(engine,'probe.drop').map(issue=>issue.language).sort(),['de','it-IT'],name);
 }
}
// A text that drops a supplied value shown by another catalogue is never rendered blindly.
{
 const balance='probe.balance';
 for(const [shown,messages,expected] of [
  ['en-GB',both(balance,'Saldo residuo: {amount}','Remaining balance'),'Saldo residuo: 10,00'],
  ['it-IT',both(balance,'Saldo residuo','Remaining balance: {amount}'),'Remaining balance: 10,00']
 ]){
  const f=start(shown,{messages});
  assert.equal(f.i18n.t(balance,{amount:'10,00'}),expected);
  assert(issuesOf(f.i18n,balance).some(issue=>issue.language===shown&&issue.reason==='placeholder_mismatch'));
  assert.equal(f.warning.hidden,false,'the displayed language is incomplete');
  const complete=start(shown);complete.i18n.apply();
  assert.equal(complete.label.attrs.lang,undefined,'a text in the displayed language needs no lang');
 }
 // A fallback text in the DOM declares its own language.
 const statics=both('probe.static','Testo italiano','');
 const staticRun=start('en-GB',{messages:statics});staticRun.label.dataset.i18n='probe.static';staticRun.i18n.apply();
 assert.equal(staticRun.label.textContent,'Testo italiano');
 assert.equal(staticRun.label.attrs.lang,'it-IT');
 // No complete alternative: the neutral unavailable message, never a partial text.
 for(const shown of ['it-IT','en-GB']){
  const engine=start(shown,{messages:both(balance,'Saldo {amount}','Balance {total}')}).i18n;
  assert.equal(engine.t(balance,{amount:'1',total:'2'}),shown==='it-IT'?'Lingua non disponibile.':'Language not available.');
 }
 // Per plural form: the union of forms is equal in both languages, yet the English singular drops {product}.
 const plural='probe.plural_product';
 const messages=both(plural,{one:'Un movimento in {product}',other:'{count} movimenti in {product}'},{one:'One movement',other:'{count} movements in {product}'});
 const engine=start('en-GB',{messages}).i18n;
 // As for an invalid form, the complete `other` form of the same language is used first.
 assert.equal(engine.t(plural,{count:1,product:'Conto'}),'1 movements in Conto');
 assert.equal(engine.t(plural,{count:2,product:'Conto'}),'2 movements in Conto');
 messages['en-GB'][plural]={one:'One movement',other:'{count} movements'};
 const otherLanguage=start('en-GB',{messages}).i18n;
 assert.equal(otherLanguage.t(plural,{count:1,product:'Conto'}),'Un movimento in Conto');
 assert.equal(otherLanguage.t(plural,{count:2,product:'Conto'}),'2 movimenti in Conto');
 assert.deepEqual(issuesOf(engine,plural).filter(issue=>issue.reason==='placeholder_mismatch').map(issue=>issue.language).sort(),['en-GB','it-IT']);
 // Omitting {count} in a plural form stays legitimate.
 const counted=start('en-GB',{messages:both(plural,{one:'Un elemento in {product}',other:'{count} elementi in {product}'},{one:'One item in {product}',other:'{count} items in {product}'})}).i18n;
 assert.equal(counted.t(plural,{count:1,product:'Conto'}),'One item in Conto');
 assert.deepEqual(issuesOf(counted,plural),[]);
}
// The registry is the only list of languages, identified by BCP 47 language-region tags.
// Synthetic registered languages (the texts are synthetic, not translations) show that nothing else limits the
// runtime to IT and EN, and that two variants of one language are two languages.
{
 const {languageRegistry,localeConventions}=await import('../web/i18n.js');
 const entry=(code,name,xlsx_date_format='dd/mm/yyyy')=>({code,name,xlsx_date_format});
 const names={'it-IT':'Italiano','en-GB':'English','es-ES':'Español','de-DE':'Deutsch','fr-FR':'Français','fi-FI':'Suomi'};
 const all=Object.keys(names);
 const sixLanguages=(order=all)=>({default:'it-IT',fallback:['en-GB','it-IT'],languages:order.map(code=>entry(code,names[code]))});
 const short=code=>code.slice(0,2).toUpperCase();
 const synthetic=code=>({'probe.only_it':code==='it-IT'?'IT only':undefined,'probe.text':short(code)+' text {name}',
  'probe.count':{one:short(code)+' one {count}',other:short(code)+' other {count}'},
  'settings.interface.language':short(code)+' language','settings.language_unavailable':short(code)+' unavailable'});
 const sixCatalogs=()=>Object.fromEntries(all.map(code=>[code,Object.fromEntries(Object.entries(synthetic(code)).filter(([,value])=>value!==undefined))]));
 // The product registry: its order and names drive the selector (checked generically: no fixed language list).
 const product=start(registry.default).i18n;
 assert.deepEqual(product.languages.map(language=>[language.code,language.name]),registry.languages.map(language=>[language.code,language.name]));
 for(const old of ['it','en','es-ES','fi-FI','IT-it'])if(!registry.languages.some(language=>language.code===old)){
  assert.equal(start(old).i18n.preference,'system','an unregistered or old short saved language is never selectable: '+old);
  assert.throws(()=>product.saveLanguage(old),error=>error.message===product.t('settings.language_unavailable'));
 }
 // Every registered language is shown with its own locale and texts; the fallback order is explicit.
 for(const code of all){
  const f=start(code,{languages:sixLanguages(),messages:sixCatalogs(),browserLanguage:'ja-JP'});
  assert.equal(f.i18n.language,code);assert.equal(f.i18n.locale,code,'the tag is the locale');
  assert.equal(f.i18n.t('probe.text',{name:'X'}),short(code)+' text X');
  assert.equal(f.i18n.t('probe.count',{count:1}),short(code)+' one 1');
  // A key only IT has: every other language falls back along [shown, en-GB, it-IT], never to another catalogue.
  assert.equal(f.i18n.t('probe.only_it'),'IT only');
  f.i18n.saveLanguage(code);assert.deepEqual(f.writes,[['language',code]]);
  assert.deepEqual(f.i18n.diagnostics().filter(issue=>issue.key!=='probe.only_it'),[],code);
  assert.deepEqual(f.i18n.diagnostics().map(issue=>issue.language).sort(),['de-DE','en-GB','es-ES','fi-FI','fr-FR'],'only the missing key, for each language without it');
 }
 // Fallback: a text missing in es-ES and en-GB comes from it-IT; the order of the registry entries and of the
 // catalogue objects changes nothing (no dependence on object order).
 for(const order of [all,[...all].reverse(),['es-ES','it-IT','fr-FR','fi-FI','en-GB','de-DE']]){
  const messages=sixCatalogs();delete messages['es-ES']['probe.text'];
  assert.equal(start('es-ES',{languages:sixLanguages(order),messages}).i18n.t('probe.text',{name:'X'}),'EN text X','first fallback '+order.join());
  delete messages['en-GB']['probe.text'];
  const shuffled=Object.fromEntries(Object.entries(messages).reverse());
  const f=start('es-ES',{languages:sixLanguages(order),messages:shuffled});
  assert.equal(f.i18n.t('probe.text',{name:'X'}),'IT text X',order.join());
   const segment={textContent:'',setAttribute(name,value){this[name]=value;},removeAttribute(name){delete this[name];}};
   f.i18n.applyText(segment,'probe.text',{name:'X'});
   assert.equal(segment.textContent,'IT text X');
   assert.equal(segment.lang,'it-IT','second available fallback retains its actual language');
  assert.deepEqual(f.i18n.languages.map(language=>language.code),order,'selector order is the registry order');
  const label=f.label;label.dataset.i18n='probe.text';f.i18n.apply();
  assert.equal(label.attrs.lang,undefined,'apply() on a text without parameters: the neutral message, no language');
 }
 {
  const messages=sixCatalogs();delete messages['fi-FI']['settings.interface.language'];
  const f=start('fi-FI',{languages:sixLanguages(),messages});
  const label=f.label;label.removeAttribute=name=>{delete label.attrs[name];};
  f.i18n.apply();
  assert.equal(label.textContent,'EN language');assert.equal(label.attrs.lang,'en-GB','a fallback text keeps its language tag');
  assert.equal(f.document.documentElement.lang,'fi-FI');
  const complete=start('fi-FI',{languages:sixLanguages(),messages:sixCatalogs()});
  complete.label.attrs.lang='en-GB';complete.label.removeAttribute=name=>{delete complete.label.attrs[name];};
  complete.i18n.apply();
  assert.equal(complete.label.textContent,'FI language');assert.equal(complete.label.attrs.lang,undefined,'no stale lang after re-applying');
 }
 // System language (internal preference only): the exact tag; else a registered variant of the same language,
 // preferring the default, then fallback/registry order; otherwise the registry default.
 const browser=(browserLanguage,languages=sixLanguages())=>start(null,{languages,messages:sixCatalogs(),browserLanguage}).i18n.language;
 assert.equal(browser('fi-FI'),'fi-FI');assert.equal(browser('de-AT'),'de-DE');assert.equal(browser('FI'),'fi-FI');
 assert.equal(browser('pt-PT'),registry.default);assert.equal(browser('en-US'),'en-GB');assert.equal(browser('it-CH'),'it-IT');
 const english={default:'it-IT',fallback:['en-GB','it-IT'],languages:[entry('it-IT','Italiano'),entry('en-US','English (US)','mm/dd/yyyy'),entry('en-GB','English (UK)')]};
 const variants={'it-IT':sixCatalogs()['it-IT'],'en-GB':sixCatalogs()['en-GB'],'en-US':sixCatalogs()['en-GB']};
 const pick=browserLanguage=>start(null,{languages:english,messages:variants,browserLanguage}).i18n.language;
 assert.equal(pick('en-US'),'en-US','an exact tag wins');assert.equal(pick('en-GB'),'en-GB');
 assert.equal(pick('en-AU'),'en-GB','same language: the fallback order decides, not the registry order');
 assert.equal(pick('en'),'en-GB');
 assert.equal(start('en-US',{languages:english,messages:variants,browserLanguage:'en-GB'}).i18n.language,'en-US','an explicit preference wins');
 assert.equal(start(null,{browserLanguage:'de-DE'}).i18n.language,registry.default,'a language the product does not register');
 // Removing a language from the registry: its catalogue is still compared as a peer, but it is not offered,
 // selectable or used for has().
 {
  const five=sixLanguages(all.filter(code=>code!=='fr-FR')),messages=sixCatalogs();messages['fr-FR']['probe.fr_only']='FR';
  const f=start('it-IT',{languages:five,messages});
  assert.deepEqual(f.i18n.languages.map(language=>language.code),all.filter(code=>code!=='fr-FR'));
  assert.throws(()=>f.i18n.saveLanguage('fr-FR'));assert.equal(f.i18n.has('probe.fr_only'),false);
 }
 // A damaged catalogue among six is reported once and does not stop the checks of the others.
 {
  const messages=sixCatalogs();messages['es-ES']=null;messages['fr-FR']['probe.text']='FR text';
  const f=start('de-DE',{languages:sixLanguages(),messages});
  assert.deepEqual(f.i18n.diagnostics().filter(issue=>issue.language==='es-ES').map(issue=>issue.reason),['catalog_unavailable']);
  assert.deepEqual(issuesOf(f.i18n,'probe.text').map(issue=>issue.language).sort(),['de-DE','en-GB','fi-FI','fr-FR','it-IT']);
  assert.equal(f.i18n.t('probe.text',{name:'X'}),'DE text X');
 }
 // Plural rules use the registered tag of each language.
 {
  const seen=[];
  class Rules{static supportedLocalesOf(locales){return Intl.PluralRules.supportedLocalesOf(locales);}constructor(locale){seen.push(locale);return new Intl.PluralRules(locale);}}
  const f=createI18n({catalogs:sixCatalogs(),languages:sixLanguages(),preference:'fr-FR',document:{documentElement:{},getElementById:()=>null,querySelectorAll:()=>[]},
   navigator:{},Intl:{getCanonicalLocales:Intl.getCanonicalLocales,NumberFormat:Intl.NumberFormat,DateTimeFormat:Intl.DateTimeFormat,PluralRules:Rules},savePreference:async value=>value});
  f.t('probe.count',{count:2});assert.deepEqual(seen,['fr-FR']);
 }
 // The registry is validated with the same structural rules as pecunia/languages.py, plus the real Intl support
 // and the conventions of each tag; a damaged registry or an unsupported locale stops the start.
 const valid=sixLanguages();
 assert.deepEqual(languageRegistry(valid).languages.map(language=>language.code),all);
 assert.deepEqual(languageRegistry(english).languages.map(language=>language.code),['it-IT','en-US','en-GB'],'two variants of one language');
 const italianMoney={decimal:',',group:'.',minus:'-'};
 assert.deepEqual(JSON.parse(JSON.stringify(localeConventions('it-IT'))),{money:{EUR:italianMoney,USD:italianMoney,GBP:italianMoney,CHF:italianMoney}});
 const damaged=[
  undefined,null,[],{},{...valid,extra:1},{...valid,languages:[]},{...valid,languages:'it-IT'},
  {...valid,languages:[...valid.languages,entry('it-IT','Italiano (bis)')]},
  {...valid,languages:[...valid.languages,entry('it-CH','Italiano')]},
  {...valid,languages:[{...entry('it-IT','Italiano'),flag:'x'}]},{...valid,languages:[{code:'it-IT',name:'Italiano'}]},
  {...valid,languages:[{code:'it-IT',locale:'it-IT',name:'Italiano',xlsx_date_format:'dd/mm/yyyy'}]},
  ...['it','IT-IT','it-it','it_IT','i-IT','it-ITA','it-Latn-IT','it-IT-u-nu-arab','../it-IT','it-IT.json','https://x/it-IT','it-IT ','',42,null]
    .map(code=>({...valid,languages:[entry(code,'Italiano')]})),
  // Deprecated tags in the right syntax: Intl canonicalises them to another tag (iw-IL is he-IL, en-UK is en-GB,
  // fr-FX is fr-FR). A region alias keeps the language, so only the canonical-form check refuses it.
  ...['iw-IL','en-UK','fr-FX'].map(code=>({...valid,languages:[...valid.languages,entry(code,'Synthetic '+code)]})),
  {...valid,languages:[entry('it-IT','')]},{...valid,languages:[entry('it-IT',' Italiano')]},
  {...valid,languages:[entry('it-IT','<b>Italiano</b>')]},{...valid,languages:[entry('it-IT',42)]},
  ...['dd/mm/yy','d/m/yyyy','dd/mm/yyyy hh:mm','dd/mm-yyyy','mm/mm/yyyy','dd mmm yyyy','',null].map(format=>({...valid,languages:[entry('it-IT','Italiano',format)]})),
  {...valid,default:'it'},{...valid,default:undefined},{...valid,fallback:[]},{...valid,fallback:['pt-PT']},
  {...valid,fallback:['en-GB','en-GB']},{...valid,fallback:'en-GB'},{...valid,fallback:['en']},
  // Syntactically valid tags that this runtime cannot really support with qualified conventions.
  ...['zz-ZZ','en-IN','ar-EG','th-TH'].map(code=>({...valid,languages:[...valid.languages,entry(code,'Synthetic '+code)]}))
 ];
 for(const registry of damaged){
  assert.throws(()=>languageRegistry(registry),TypeError,JSON.stringify(registry)?.slice(0,80));
  if(registry!==undefined)assert.throws(()=>start('it-IT',{languages:registry}),TypeError); // undefined = start()'s default
 }
}

// Dynamic text uses the same resolution as data-i18n, including named values.
{
 const messages=structuredClone(catalogs),key='transactions.delete.to_delete_count';
 delete messages['it-IT'][key];
 const fallback=start('it-IT',{messages}).i18n,complete=start('it-IT').i18n,english=start('en-GB').i18n;
 const node={textContent:'',attrs:{},setAttribute(name,value){this.attrs[name]=value;},removeAttribute(name){delete this.attrs[name];}};
 fallback.applyText(node,key,{count:3});
 assert.equal(node.textContent,catalogs['en-GB'][key].replace('{count}','3'));
 assert.equal(node.attrs.lang,'en-GB');
 complete.applyText(node,key,{count:4});
 assert.equal(node.attrs.lang,undefined,'reused node loses fallback language');
 assert.equal(node.textContent,catalogs['it-IT'][key].replace('{count}','4'));
 fallback.applyText(node,key,{count:5});
 english.applyText(node,key,{count:6});
 assert.equal(node.attrs.lang,undefined,'page-language text does not retain stale lang');
 assert.equal(english.t(key,{count:6}),node.textContent,'t still returns the same string');
 const greeting='dashboard.greeting_with_name',user='<b>synthetic</b> {count}';
 fallback.applyText(node,greeting,{name:user});
 assert.equal(node.textContent,catalogs['it-IT'][greeting].replace('{name}',user),'user text stays literal');
}

console.log('Language registry: BCP 47 tags, six synthetic languages, variants, order, deterministic fallback, browser language, lang, plurals, unsupported locales and damaged registry PASS.');
console.log('Localisation: invalid values, peer catalogues, parameters, fallback and synthetic it/en/pl/ar/ja plurals PASS.');
console.log('Translations: languages, fallback, plurals, parameters, attributes, user data and local preference PASS.');

})().catch(error=>{console.error(error);process.exitCode=1;});
