/* Local UI translations. Catalogues are served by Pecunia, never by a CDN. */
// DOM presentation metadata only: it survives catalogue changes, never enters storage.
const textLanguages=new WeakMap(),attributeTranslations=new WeakMap();
let accessibleNameSerial=0;
const record=value=>value!==null&&typeof value==="object"&&!Array.isArray(value);
const exactly=(value,fields)=>record(value)&&Object.keys(value).sort().join()===[...fields].sort().join();
// Profile currencies follow docs/FINANCIAL-ENGINE.md. Amounts are typed and shown with the separators of the
// CURRENCY format, which Intl may give differently from plain numbers (fr-CH: 1 234,5 but 1 234.50 CHF; de-AT:
// 1 234,5 but € 1.234,50) and even per currency (en-CH: € 1,234.50 but CHF 1'234.50).
const PROFILE_CURRENCIES=["EUR","USD","GBP","CHF"];
// Decimal, group and minus symbols of one Intl format of -1234567.5, refused unless parseAmount is qualified for
// them: ASCII digits, groups of three, distinct one-character decimal, group and minus signs.
function separatorsOf(formatter,fail,what){
  const parts=formatter.formatToParts(-1234567.5);
  const values=type=>parts.filter(part=>part.type===type).map(part=>part.value);
  const [decimal]=values("decimal"),[minus]=values("minusSign"),groups=new Set(values("group")),[group]=groups;
  const single=symbol=>typeof symbol==="string"&&[...symbol].length===1&&!/[0-9]/.test(symbol);
  if(values("integer").join()!=="1,234,567"||groups.size!==1||![decimal,group,minus].every(single)||decimal===group)fail(what+" conventions");
  return Object.freeze({decimal,group,minus});
}
// Number, money and date conventions a registered locale must have, read from the browser's Intl and never typed
// per language. Only what parseAmount and fmtDate are qualified for passes (see separatorsOf; numeric Gregorian
// dates with day, month and four-digit year). Anything else (en-IN grouping, Arabic-Indic digits, another
// calendar) is refused here, before any editor uses it. Returns the money separators of each profile currency.
export function localeConventions(tag,Intl=globalThis.Intl){
  const fail=reason=>{
    throw TypeError("Unsupported locale "+tag+": "+reason);
  };
  // Intl falls back silently to another locale for an unknown tag (zz-ZZ): every service must really support it.
  // Limit: supportedLocalesOf answers for the LANGUAGE. A region without its own data (it-US, even the unassigned
  // en-ZZ) is "supported" and gets the language's conventions (resolvedOptions().locale is then "it" or "en").
  // Pecunia keeps no list of regions: the conventions are checked below, the registry author chooses the tag.
  for(const service of [Intl.NumberFormat,Intl.DateTimeFormat,Intl.PluralRules]){
    if(service.supportedLocalesOf([tag]).length!==1)fail("not supported by "+service.name);
  }
  const numbers=new Intl.NumberFormat(tag,{useGrouping:true});
  // The resolved locale may be the language alone (fi for fi-FI) when the region adds nothing; never another one.
  if(numbers.resolvedOptions().locale.split("-")[0]!==tag.split("-")[0])fail("resolved to another language");
  separatorsOf(numbers,fail,"number");
  const money=Object.fromEntries(PROFILE_CURRENCIES.map(currency=>[currency,
    separatorsOf(new Intl.NumberFormat(tag,{style:"currency",currency,useGrouping:true}),fail,currency+" money")]));
  const dates=new Intl.DateTimeFormat(tag,{day:"2-digit",month:"2-digit",year:"numeric",timeZone:"UTC"});
  const day=Object.fromEntries(dates.formatToParts(Date.UTC(2026,10,26)).filter(part=>part.type!=="literal").map(part=>[part.type,part.value]));
  if(dates.resolvedOptions().calendar!=="gregory"||!exactly(day,["day","month","year"])||day.day!=="26"||day.month!=="11"||day.year!=="2026")fail("date conventions");
  return Object.freeze({money:Object.freeze(money)});
}
// The language registry (web/locales/languages.json), checked with the same structural rules as
// pecunia/languages.py plus what only Intl can tell (localeConventions). A damaged registry or an unsupported
// locale stops the start: no language is guessed (the caller shows the emergency notice).
export function languageRegistry(data,Intl=globalThis.Intl){
  const fail=reason=>{
    throw TypeError("Invalid language registry: "+reason);
  };
  if(!exactly(data,["default","fallback","languages"])||!Array.isArray(data.languages)||!data.languages.length)fail("structure");
  const languages=data.languages.map(entry=>{
    if(!exactly(entry,["code","name","xlsx_date_format"]))fail("entry");
    const {code,name,xlsx_date_format:dateFormat}=entry;
    // A BCP 47 language-region tag in canonical case (it-IT, de-CH): the syntax of pecunia/languages.py; Intl also
    // refuses a deprecated tag that it would rewrite (en-UK is en-GB), so the identifier never changes silently.
    if(typeof code!=="string"||!/^[a-z]{2,3}-[A-Z]{2}$/.test(code)||Intl.getCanonicalLocales(code)[0]!==code)fail("code");
    if(typeof name!=="string"||!name||name!==name.trim()||/[\u0000-\u001f\u007f<>{}]/.test(name))fail("name of "+code);
    // Used by the engine's XLSX export only; checked here too so both readers accept the same registries.
    if(typeof dateFormat!=="string"||!/^(?=.*dd)(?=.*mm)(?=.*yyyy)(dd|mm|yyyy)([./-])(dd|mm|yyyy)\2(dd|mm|yyyy)$/.test(dateFormat))fail("xlsx_date_format of "+code);
    return Object.freeze({code,name,conventions:localeConventions(code,Intl)});
  });
  const codes=languages.map(language=>language.code);
  if(new Set(codes).size!==codes.length)fail("duplicate code");
  if(new Set(languages.map(language=>language.name)).size!==languages.length)fail("duplicate name");
  if(!codes.includes(data.default))fail("default");
  const fallback=data.fallback;
  if(!Array.isArray(fallback)||!fallback.length||!fallback.every(code=>codes.includes(code))||new Set(fallback).size!==fallback.length)fail("fallback");
  return Object.freeze({languages:Object.freeze(languages),default:data.default,fallback:Object.freeze([...fallback])});
}
export function createI18n({
  catalogs, languages: registryData, preference: saved='system', savePreference, catalogIssues=[], document=globalThis.document, navigator=globalThis.navigator, Intl=globalThis.Intl
}) {
  const registry=languageRegistry(registryData,Intl);
  const registered=registry.languages.map(language=>language.code);
  const preference=['system',...registered].includes(saved)?saved:'system';
  // The browser language (internal "system" preference): the same tag if registered; otherwise a registered
  // variant of the same language, preferring the default, then the fallback order, then the registry order (en-US
  // gets en-GB when only en-GB exists); otherwise the registry default. Never a per-language branch.
  function systemLanguage(){
    const preferences=Array.isArray(navigator?.languages)?navigator.languages:[navigator?.language];
    const preferred=[...new Set([registry.default,...registry.fallback,...registered])];
    for(const value of preferences){
      if(typeof value!=='string'||!value)continue;
      try{
        const [tag]=Intl.getCanonicalLocales(value);
        if(!tag)continue;
        if(registered.includes(tag))return tag;
        const variant=preferred.find(code=>code.split('-')[0]===tag.split('-')[0]);
        if(variant)return variant;
      }catch{ /* A malformed browser preference does not hide later valid preferences. */ }
    }
    return registry.default;
  }
  const language=preference==="system"?systemLanguage():preference;
  document?.documentElement?.setAttribute?.("data-i18n-pending","");
  const locale=language; // The tag also identifies the Intl locale.
  const conventions=registry.languages.find(entry=>entry.code===language).conventions;
  // Deterministic order of the languages tried for a text: the shown one, then the registered fallback order.
  const chain=[...new Set([language,...registry.fallback])];
  const forms=new Set(["zero","one","two","few","many","other"]),rules=new Map(),issues=new Map();
  const validText=value=>typeof value==="string"&&value.trim()!==""&&!/[<>]/.test(value)&&!/[\uD800-\uDFFF]/u.test(value)&&!/[{}]/.test(value.replace(/\{([a-zA-Z]\w*)\}/g,""));
  const names=text=>[...text.matchAll(/\{([a-zA-Z]\w*)\}/g)].map(match=>match[1]);
  // Placeholders of a whole entry: plural forms may omit {count}, so compare the union of their names.
  const entryNames=value=>new Set((record(value)?Object.values(value):[value]).filter(validText).flatMap(names));
  // Every supplied catalogue is a peer (the UI offers the registered languages, the checks cover all of them).
  const peers=[...new Set([...registered,...(record(catalogs)?Object.keys(catalogs):[])])];
  const usableCatalog=code=>record(catalogs?.[code])&&Object.keys(catalogs[code]).length>0;
  const usableEntry=value=>record(value)?validText(value.other):validText(value);
  // Placeholders a complete text of `key` must contain: every name any usable peer entry uses. A plural form
  // may omit {count} only. No language and no majority decides.
  const expected=new Map();
  function expectedNames(key){
    if(!expected.has(key)){
      const values=peers.filter(usableCatalog).map(code=>catalogs[code][key]).filter(value=>value!==undefined&&usableEntry(value));
      expected.set(key,new Set(values.flatMap(value=>[...entryNames(value)])));
    }
    return expected.get(key);
  }
  const missingNames=(key,text,plural)=>{
    const present=new Set(names(text));
    return [...expectedNames(key)].filter(name=>!present.has(name)&&!(plural&&name==="count"));
  };
  const usable=(params,name)=>Object.hasOwn(params,name)&&params[name]!==null&&params[name]!==undefined&&
    (["string","bigint","boolean"].includes(typeof params[name])||typeof params[name]==="number"&&Number.isFinite(params[name]));
  const pluralRule=code=>{
    if(!rules.has(code))rules.set(code,new Intl.PluralRules(code));
    return rules.get(code);
  };
  const entry=(code,key)=>record(catalogs?.[code])&&Object.hasOwn(catalogs[code],key)?catalogs[code][key]:undefined;
  function unavailable(){
    for(const code of chain){
      const value=entry(code,"settings.language_unavailable");
      if(validText(value)&&!names(value).length)return {text:value,language:code};
    }
    return {text:"Language not available.",language:"en"}; // Emergency text (English, like the start notice in app.js).

  }
  function notify(){
    const warning=document?.getElementById?.("localization-warning");
    if(!warning)return;
    // Every language is checked the same way; only issues of the displayed language raise the warning.
    warning.hidden=![...issues.values()].some(issue=>issue.language===language);
    if(!warning.hidden)applyResolvedText(warning,unavailable());
  }
  function report(code,key,reason){
    const id=JSON.stringify([code,key,reason]);
    if(issues.has(id))return;
    issues.set(id,{
      language:code,key,reason
    });
    notify();
  }
  function countValue(params){
    const value=params.count;
    return ["number","string","bigint"].includes(typeof value)&&String(value).trim()!==""?Number(value):NaN;
  }
  function render(code,key,params){
    const value=entry(code,key),count=countValue(params);
    let variants;
    if(record(value)){
      if(!Number.isFinite(count)){
        report(code,key,"missing_count");
        return null;
      }
      const category=pluralRule(code).select(count);
      if(!validText(value[category])&&!validText(value.other))report(code,key,"missing_form");
      variants=[category,...(category==="other"?[]:["other"])].map(form=>value[form]);
    }else variants=[value];
    for(const text of variants){
      if(!validText(text)){
        if(!record(value)||!validText(value.other))report(code,key,value===undefined?"missing_key":"invalid_translation");
        continue;
      }
      // Never show a text that silently drops a supplied value another catalogue displays (for example an
      // amount): fall back to a complete text, otherwise to the neutral unavailable message.
      if(missingNames(key,text,record(value)).some(name=>usable(params,name))){
        report(code,key,"placeholder_mismatch");
        continue;
      }
      if(names(text).some(name=>!usable(params,name))){
        report(code,key,"missing_parameter");
        continue;
      }
      return {text:text.replace(/\{([a-zA-Z]\w*)\}/g,(_match,name)=>String(params[name])),template:text};
    }
    return null;
  }
  // The text to display and the language it is written in (another UI language when it is a fallback).
  function resolve(key,params={
  }){
    if(!record(params)){
      report(language,key,"invalid_parameters");
      params={
      };
    }
    for(const code of chain){
      const text=render(code,key,params);
      if(text!==null)return {...text,language:code};
    }
    return unavailable();
  }
  function t(key,params){
    return resolve(key,params).text;
  }
  // True when a catalogue defines the key. Used only for keys built from known
  // domains (error codes, import fields), never to look up user data.
  function has(key){
    return registered.some(code=>entry(code,key)!==undefined);
  }
  function present(key,params={}){
    if(!record(params))return resolve(key,params);
    const plain=Object.fromEntries(Object.entries(params||{}).map(([name,value])=>[name,record(value)&&typeof value.text==='string'?value.text:value]));
    const shown=resolve(key,plain);
    if(!shown.template)return shown;
    const parts=[];let offset=0;
    for(const match of shown.template.matchAll(/\{([a-zA-Z]\w*)\}/g)){
      parts.push({text:shown.template.slice(offset,match.index),language:shown.language});
      const value=params[match[1]];
      if(record(value)&&typeof value.text==='string')parts.push(...(value.parts||[value]));
      else parts.push({text:String(value),language:null});
      offset=match.index+match[0].length;
    }
    parts.push({text:shown.template.slice(offset),language:shown.language});
    return {...shown,parts};
  }
  function applyResolvedText(element,shown,explicit=true){
    if(typeof shown==='string')shown={text:shown,language:null};
    element.textContent=shown.text;
    if(element.tagName==='OPTION'&&shown.parts){
      const languages=[...new Set(shown.parts.map(part=>part.language).filter(Boolean))];
      shown={text:shown.text,language:languages.length===1?languages[0]:shown.language};
    }
    if(shown.parts?.some(part=>part.node||part.language&&part.language!==shown.language)){
      element.replaceChildren(...shown.parts.map(part=>{
        if(part.node)return part.node; // A caller-owned DOM icon, never catalogue HTML.
        const node=element.ownerDocument.createElement('span');node.textContent=part.text;
        if(part.language)node.lang=part.language;return node;
      }));
    }
    textLanguages.set(element,shown.language);
    const inherited=element.parentElement?.closest?.('[lang]')?.getAttribute('lang')||language;
    if(shown.language&&(explicit||shown.language!==inherited))element.setAttribute('lang',shown.language);
    else element.removeAttribute?.('lang');
    if(attributeTranslations.has(element))updateAttributeLanguage(element);
  }
  // Text-only nodes keep their resolved language even below a mixed parent.
  function applyText(element,key,params){
    applyResolvedText(element,present(key,params),false);
  }
  function option(key,value,params){
    const shown=resolve(key,params),element=new Option(shown.text,value);
    if(shown.language)element.lang=shown.language;
    return element;
  }
  const escapeHTML=value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function markup(shown){
    if(!record(shown)||typeof shown.text!=='string')return escapeHTML(shown??'');
    return (shown.parts||[shown]).map(part=>part.language?'<span lang="'+escapeHTML(part.language)+'">'+escapeHTML(part.text)+'</span>':escapeHTML(part.text)).join('');
  }
  function html(key,params){return markup(present(key,params));}
  function join(values,separator=''){
    const parts=[];
    values.forEach((value,index)=>{
      if(index)parts.push({text:separator,language:null});
      if(record(value)&&typeof value.text==='string')parts.push(...(value.parts||[value]));
      else parts.push({text:String(value??''),language:null});
    });
    const languages=[...new Set(parts.map(part=>part.language).filter(Boolean))];
    return {text:parts.map(part=>part.text).join(''),language:languages.length===1?languages[0]:null,parts};
  }
  function optionHTML(key,value,params){
    const shown=present(key,params);
    return '<option value="'+escapeHTML(value)+'"'+(shown.language?' lang="'+shown.language+'"':'')+'>'+escapeHTML(shown.text)+'</option>';
  }
  function htmlAttribute(name,key,params){
    if(!['title','placeholder','aria-label','aria-valuetext'].includes(name))throw Error('Unsupported translated attribute');
    const shown=record(key)&&typeof key.text==='string'?key:present(key,params);
    const mixed=new Set((shown.parts||[]).map(part=>part.language).filter(Boolean)).size>1;
    const parts=name==='aria-label'&&mixed?' data-i18n-name-parts="'+escapeHTML(JSON.stringify(shown.parts.map(part=>({text:part.text,language:part.language}))))+'"':'';
    return name+'="'+escapeHTML(shown.text)+'" data-i18n-lang-'+name+'="'+escapeHTML(shown.language||language)+'"'+parts;
  }
  function applyHTML(element,markup){
    // Existing trusted markup keeps its ownership. Translated text/parameters are
    // escaped by html/htmlAttribute before they reach this native HTML sink.
    element.innerHTML=markup;
    for(const node of element.querySelectorAll('[data-i18n-lang-title],[data-i18n-lang-placeholder],[data-i18n-lang-aria-label],[data-i18n-lang-aria-valuetext]')){
      let presentation=attributeTranslations.get(node);
      if(!presentation){presentation={values:new Map(),primary:language,nameNode:null};attributeTranslations.set(node,presentation);}
      for(const name of ['title','placeholder','aria-label','aria-valuetext']){
        const actual=node.getAttribute('data-i18n-lang-'+name);
        if(actual){
          const shown={text:node.getAttribute(name),language:actual};
          if(name==='aria-label'&&node.hasAttribute('data-i18n-name-parts')){shown.parts=JSON.parse(node.getAttribute('data-i18n-name-parts'));node.removeAttribute('data-i18n-name-parts');}
          presentation.values.set(name,shown);node.removeAttribute('data-i18n-lang-'+name);
        }
      }
      updateAttributeLanguage(node);
    }
    if(attributeTranslations.has(element))updateAttributeLanguage(element);
    return markup;
  }
  function updateAttributeLanguage(element){
    const presentation=attributeTranslations.get(element),values=presentation.values;
    // Native value/placeholder/title inherit the element language. A differently
    // localised accessible name needs its own text node, never a fictional aria-lang.
    const shown=values.get('aria-valuetext')||
      (element.value?null:values.get('placeholder'))||values.get('title')||values.get('aria-label');
    const actual=shown?.language||presentation.primary;
    const contentLanguage=textLanguages.get(element);
    if(contentLanguage&&contentLanguage!==actual&&element.childNodes.length===1&&element.firstChild.nodeType===3){
      const span=element.ownerDocument.createElement('span');span.lang=contentLanguage;
      span.textContent=element.textContent;element.replaceChildren(span);
    }
    element.setAttribute('lang',actual);
    // Children translated independently must not inherit an attribute's language.
    for(const child of element.querySelectorAll?.('*')||[]){
      const childLanguage=textLanguages.get(child);if(childLanguage)child.setAttribute('lang',childLanguage);
    }
    const name=values.get('aria-label'),existing=element.getAttribute('aria-labelledby');
    if(name&&(name.language!==actual||new Set((name.parts||[]).map(part=>part.language).filter(Boolean)).size>1)&&(!existing||existing===presentation.nameNode?.id)){
      let label=presentation.nameNode;
      if(!label?.isConnected){
        label=element.ownerDocument.createElement('span');label.className='sr-only';
        label.id='translated-name-'+(++accessibleNameSerial);presentation.nameNode=label;
        if(element.matches('input,select,textarea'))element.after(label);else element.append(label);
      }
      applyResolvedText(label,name);
      element.setAttribute('aria-labelledby',label.id);
    }else if(presentation.nameNode){
      if(existing===presentation.nameNode.id)element.removeAttribute('aria-labelledby');
      presentation.nameNode.remove();presentation.nameNode=null;
    }
  }
  function applyAttributes(element,definitions){
    let presentation=attributeTranslations.get(element);
    if(!presentation){
      presentation={values:new Map(),primary:language,nameNode:null};
      attributeTranslations.set(element,presentation);
    }
    presentation.primary=language;
    for(const [name,definition]of Object.entries(definitions)){
      if(!['title','placeholder','aria-label','aria-valuetext','aria-description'].includes(name))throw Error('Unsupported translated attribute');
      const [key,params]=Array.isArray(definition)?definition:[definition];
      const shown=record(definition)&&typeof definition.text==='string'?definition:present(key,params);
      presentation.values.set(name,shown);element.setAttribute(name,shown.text);
    }
    if(presentation.values.has('placeholder')&&!presentation.listening){
      element.addEventListener('input',()=>updateAttributeLanguage(element));presentation.listening=true;
    }
    updateAttributeLanguage(element);
  }
  function applyAttribute(element,name,key,params){
    applyAttributes(element,{[name]:[key,params]});
  }
  function apply(root=document){
    for(const el of root.querySelectorAll('[data-i18n]'))applyText(el,el.dataset.i18n);
    const attributes=['placeholder','title','aria-label'];
    const elements=new Set(attributes.flatMap(name=>[...root.querySelectorAll('[data-i18n-'+name+']')]));
    for(const el of elements){
      const definitions={};
      for(const name of ['placeholder','title','aria-label']){
        const key=el.getAttribute('data-i18n-'+name);if(key)definitions[name]=key;
      }
      applyAttributes(el,definitions);
    }
    if(document.documentElement)document.documentElement.lang=language;
    if(root===document)document.documentElement?.removeAttribute?.('data-i18n-pending');
    notify();
  }
  function saveLanguage(value){
    if(value!=='system'&&!registered.includes(value))throw Error(t('settings.language_unavailable'));
    return savePreference({
      language:value
    });
  }
  for(const issue of catalogIssues){
    if(record(issue)&&registered.includes(issue.language)&&typeof issue.key==="string"&&typeof issue.reason==="string")report(issue.language,issue.key,issue.reason);
  }
  for(const code of peers){
    if(!usableCatalog(code))report(code,"","catalog_unavailable");
    else for(const [key,value] of Object.entries(catalogs[code])){
      if(record(value)){
        if(!validText(value.other))report(code,key,"missing_other");
        for(const [form,text] of Object.entries(value))if(!forms.has(form)||!validText(text))report(code,key,"invalid_translation");
      }else if(!validText(value))report(code,key,"invalid_translation");
    }
  }
  // Catalogues are peers and none is the source. An unusable catalogue is reported once above and does not stop
  // comparing the others. A missing key is reported for each language that lacks it; a text lacking a
  // placeholder used elsewhere (checked per plural form) is reported for every language holding the key.
  const comparable=peers.filter(usableCatalog);
  for(const key of new Set(comparable.flatMap(code=>Object.keys(catalogs[code])))){
    const holders=comparable.filter(code=>Object.hasOwn(catalogs[code],key));
    for(const code of comparable)if(!holders.includes(code))report(code,key,"missing_key");
    // Invalid entries are already reported above; compare only usable ones.
    const usable=holders.filter(code=>usableEntry(catalogs[code][key]));
    const incomplete=usable.some(code=>{
      const value=catalogs[code][key];
      return (record(value)?Object.values(value):[value]).filter(validText).some(text=>missingNames(key,text,record(value)).length);
    });
    if(incomplete)for(const code of usable)report(code,key,"placeholder_mismatch");
  }
  const diagnostics=()=>[...issues.values()].map(issue=>Object.freeze({
    ...issue
  }));
  return Object.freeze({
    preference,language,locale,conventions,languages:registry.languages,defaultLanguage:registry.default,t,has,present,markup,join,html,htmlAttribute,applyHTML,option,optionHTML,apply,applyText,applyResolvedText,applyAttribute,applyAttributes,saveLanguage,diagnostics
  });
}
export let I18n;
export const t=(key,values)=>I18n.t(key,values);
export function initializeI18n(options){
  I18n=createI18n(options);
  return I18n;
}
