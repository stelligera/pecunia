import {
  I18n, t
}
from './i18n.js';
const storageKey='pecunia.instance';
const sessionStorageKey='pecunia.session';
let sessionReference=null;
const credential=s=>typeof s==='string'&&/^[0-9a-f]{64}$/.test(s);
let instance='';
// The saved preferences come from the bootstrap; nothing can save them before it (no default language here).
let sessionId='',generation=0,stopped=false,boot=null,preferences={
  theme:'system',language:null
},preferencesBusy=false;
// Stops the user asks for; their accepted reply may still arrive after this page has stopped (see rpc).
const USER_STOP_ROUTES=new Set(['/api/app/exit','/api/public/updates/install']);
// The operational interface (docs/ARCHITECTURE.md): the engine lets one page at a time act, the page whose claim
// request it keeps open. Its identifier lives only in this page's memory, never in storage, so a duplicated tab never
// has it.
let interfaceId='',leavingPage=false,listeningForUnload=false;
const interfaceHold=new AbortController();
let onSessionLost=()=>{
},onStopped=()=>{
},onAdmission=()=>{
};
// Error codes are stable identifiers sent by the engine or raised by this
// frontend. Their message lives at errors.<code>; the codes below deliberately
// share another code's message. An unknown code gets the generic message, so
// a new engine code can never show a raw identifier or an unrelated text.
const sharedErrorKeys={
  'request.invalid':'errors.data.invalid',
  'session.required':'errors.session.unavailable','session.stale':'errors.session.unavailable','session.expired':'errors.session.unavailable',
  'profile.damaged':'errors.profile.unavailable','profile.incompatible':'errors.profile.unavailable',
  'password.policy':'profiles.password.requirements'
};
function errorKey(code){
  const key=Object.hasOwn(sharedErrorKeys,code)?sharedErrorKeys[code]:'errors.'+code;
  return I18n.has(key)?key:'errors.engine.failed';
}
function errorText(code){
  return t(errorKey(code));
}
function message(error){
  if(['view.superseded','action.cancelled'].includes(error?.code))return '';
  // A local validation error names its own message; its code only classifies it.
  if(error?.messageKey)return t(error.messageKey,error.messageParams);
  return error?.code?errorText(error.code):t('errors.engine.failed');
}
function fail(code='engine.failed'){
  const e=new Error(errorText(code));
  e.code=code;
  return e;
}
async function rpc(path,body,{
  publicCall=false,png=null,binary=false,file=null,filename=null,rawJson=null,download=null,sid=sessionId
}
={
}){
  if(stopped)throw fail('view.superseded');
  const started=Date.now(),captured=generation,headers={
    'X-Pecunia-Token':instance
  };
  if(!publicCall&&sid)headers['X-Pecunia-Session']=sid;
  if(interfaceId)headers['X-Pecunia-Interface']=interfaceId;
  const options={
    headers,cache:'no-store',credentials:'omit',redirect:'error'
  };
  if(body!==undefined||png||file||rawJson!==null){
    options.method='POST';
    headers['Content-Type']=file?'application/octet-stream':png?'image/png':'application/json';
    options.body=file||png||(rawJson!==null?rawJson:JSON.stringify(body));
    if(filename)headers['X-Pecunia-File-Name']=encodeURIComponent(filename).replace(/[!'()*]/g,char=>'%'+char.charCodeAt(0).toString(16).toUpperCase());
  }
  let response;
  try{
    response=await fetch(path,options);
  }catch{
    throw fail(stopped?'view.superseded':'engine.uncertain');
  }
  // A stopped page never publishes a late result. The one exception is the acceptance of a stop the user asked for
  // (exit, or closing for the installer): the engine may end this page's interface before that reply is read, and the
  // reply only turns the terminal screen into the confirmed goodbye.
  const stopAccepted=response.ok&&USER_STOP_ROUTES.has(path);
  if(stopped&&!stopAccepted)throw fail('view.superseded');
  if(body===undefined&&!png&&!file&&rawJson===null&&!publicCall&&(captured!==generation||sid!==sessionId))throw fail('view.superseded');
  if(download&&response.ok){
    if(response.headers.get('Content-Type')!==download)throw fail('files.invalid_download');
    const disposition=response.headers.get('Content-Disposition')||'',match=/^attachment; filename\*=UTF-8''([^\r\n]+)$/.exec(disposition);
    let name;
    try{
      name=match&&decodeURIComponent(match[1]);
    }catch{
      throw fail('files.invalid_download');
    }
    if(!name||/[<>:"/\\|?*\x00-\x1f]/.test(name)||['.','..'].includes(name))throw fail('files.invalid_download');
    let blob;
    try{
      blob=await response.blob();
    }catch{
      throw fail('engine.uncertain');
    }
    const length=response.headers.get('Content-Length');
    if(!length||!/^\d+$/.test(length)||BigInt(length)!==BigInt(blob.size))throw fail('files.invalid_download');
    if(stopped||captured!==generation||(!publicCall&&sid!==sessionId))throw fail('view.superseded');
    if(path==='/api/backups/download'&&sid===sessionId)notifyAdmission(started);
    return {
      blob,name,warnings:response.headers.get('X-Pecunia-Warnings')
    };
  }
  const payload=binary&&response.ok?(response.status===204?null:await response.blob()):await response.json().catch(()=>{
    throw fail(body!==undefined||png||file||rawJson!==null?'engine.uncertain':'engine.failed');
  });
  // Public replies can also carry profile access: check again after reading the body.
  if(stopped&&!stopAccepted)throw fail('view.superseded');
  if(!response.ok&&!(payload?.access||payload?.result||payload?.reference||payload?.outcome)){
    const code=payload?.error?.code;
    if(code?.startsWith('session.')&&sid===sessionId&&captured===generation){
      onSessionLost();
    }
    if(code==='instance.stopping'||code==='interface.required'){
      onStopped();
    }
    const error=fail(response.status>=500&&code!=='instance.stopping'?'engine.uncertain':code);
    error.params=payload?.error?.params;
    // The input the engine refused, when the API names one (an import setting the file cannot decide).
    error.field=payload?.error?.field??null;
    throw error;
  }
  if(body!==undefined||png||file||rawJson!==null){
    if(captured===generation&&sid===sessionId&&['/api/profile/rename','/api/profile/protect','/api/profile/password','/api/profile/lock-minutes','/api/profile/avatar','/api/backups/settings','/api/backups/download','/api/profile/maintenance'].includes(path))notifyAdmission(started);
  }
  return payload;
}
async function bootstrap(){
  const result=await rpc('/api/public/bootstrap',undefined,{
    publicCall:true
  });
  if(stopped)throw fail('view.superseded');
  boot=result;
  preferences=result.preferences;
  return result;
}
async function savePreferences(change){
  if(preferencesBusy)throw fail('data.conflict');
  preferencesBusy=true;
  try{
    const result=await rpc('/api/public/preferences',{
      ...change
    },{
      publicCall:true
    });
    if(stopped)throw fail('view.superseded');
    preferences=result.preferences;
    return preferences;
  }catch(error){
    if(stopped)throw error;
      // A lost reply is not evidence that the write failed. Re-read, never retry it.

    try{
      await bootstrap();
      error.preferences=preferences;
      if(preferences.language!==I18n.preference)location.reload();
    }catch{
      onStopped();
    }
    throw error;
  }finally{
    preferencesBusy=false;
  }
}
// Ask the engine for the operational interface. True: this page holds it until it is unloaded. False: another page
// holds it; nothing is taken from that page and nothing is retried here.
async function claimInterface(){
  // Registered here, not when the module is imported: importing a module never acts on the page.
  if(!listeningForUnload){
    listeningForUnload=true;
    addEventListener('pagehide',()=>{
      // Closing the held connection gives the interface back at once, so a reload can claim it again.
      leavingPage=true;
      interfaceHold.abort();
    });
    addEventListener('pageshow',event=>{
      // A page restored from the browser's back-forward cache no longer holds the interface: load it again.
      if(event.persisted)location.reload();
    });
  }
  let response;
  try{
    response=await fetch('/api/public/interface',{
      method:'POST',headers:{'X-Pecunia-Token':instance,'Content-Type':'application/json'},body:'{}',
      cache:'no-store',credentials:'omit',redirect:'error',signal:interfaceHold.signal
    });
  }catch{
    throw fail('engine.uncertain');
  }
  const identifier=response.headers.get('X-Pecunia-Interface');
  if(!response.ok||!credential(identifier)){
    const code=(await response.json().catch(()=>null))?.error?.code;
    if(code==='interface.busy')return false;
    if(code==='instance.stopping')onStopped();
    throw fail(code||'engine.failed');
  }
  interfaceId=identifier;
  holdInterface(response.body.getReader());
  return true;
}
// The answer has no body: it ends only when its connection closes. Unloading this page closes it on purpose; any
// other end (Pecunia stopped, the connection lost) leaves this page without the interface, so it stops like a page
// whose engine stopped.
async function holdInterface(reader){
  try{
    while(!(await reader.read()).done);
  }catch{
    // A read error is an end of the connection too; what follows is the same for every end.
  }
  if(leavingPage)return;
  interfaceId='';
  onStopped();
}
function initializeTransport(callbacks) {
  ({
    onSessionLost, onStopped, onAdmission
  }
  = callbacks);
}
function notifyAdmission(at) {
  onAdmission(at);
}
function setSession(value) {
  if(value!==sessionId)forgetSessionReference();
  sessionId = value;
}
function forgetSessionReference(){
  sessionReference=null;
  try{sessionStorage.removeItem(sessionStorageKey);}catch{ /* Revocation in memory/server remains authoritative. */ }
}
function readSessionReference(){
  try{
    const raw=sessionStorage.getItem(sessionStorageKey);
    if(raw===null)return null;
    if(raw.length>1024)throw Error();
    const value=JSON.parse(raw);
    if(!value||Array.isArray(value)||Object.keys(value).sort().join(',')!=='activity,instance,profile,route,session'
      ||value.instance!==instance||!credential(value.session)||!/^[0-9a-f]{32}$/.test(value.profile)
      ||typeof value.profile!=='string'||typeof value.route!=='string'||value.route.length>32
      ||!Number.isSafeInteger(value.activity)||value.activity<=0||value.activity>Date.now())throw Error();
    return value;
  }catch{forgetSessionReference();return null;}
}
function rememberSession(profile,activity){
  if(!credential(sessionId)||!credential(instance)||!profile||!Number.isSafeInteger(activity)||activity<=0)return;
  sessionReference={instance,session:sessionId,profile,activity,route:sessionReference?.route||'dashboard'};
  try{sessionStorage.setItem(sessionStorageKey,JSON.stringify(sessionReference));}catch{ /* Keep the admitted page usable in memory only. */ }
}
function rememberRoute(route){
  if(!sessionReference||sessionReference.session!==sessionId)return;
  sessionReference={...sessionReference,route};
  try{sessionStorage.setItem(sessionStorageKey,JSON.stringify(sessionReference));}catch{ /* No persistent fallback. */ }
}
function revokeAuthority() {
  forgetSessionReference();
  generation++;
  sessionId = '';
}
function stopAuthority() {
  forgetSessionReference();
  stopped = true;
}
function hasInstance() {
  return Boolean(instance && boot);
}
async function admitInstance() {
  const fragment = location.hash;
  const match = /^#c=([0-9a-f]{64})$/.exec(fragment);
  if (fragment.startsWith('#c=')) history.replaceState(null, '', location.pathname + location.search);
  try {
    if (match) {
      const response = await fetch('/api/public/handshake', {
        method: 'POST', headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          code: match[1]
        }), credentials: 'omit', redirect: 'error', cache: 'no-store'
      });
      const value = await response.json();
      if (!response.ok || !credential(value.token)) throw Error();
      instance = value.token;
      try {
        sessionStorage.setItem(storageKey, instance);
      }
      catch { /* This page stays admitted; reloading requires a fresh launch link. */
      }
    } else {
      try {
        instance = sessionStorage.getItem(storageKey) || '';
      } catch { /* Storage can be denied. */
      }
      if (!credential(instance)) throw Error();
    }
    await bootstrap();
  } catch {
    instance = '';
    forgetSessionReference();
    boot = null;
  }
  return boot;
}
export {
  admitInstance, boot, bootstrap, claimInterface, credential, errorKey, errorText, fail, generation, hasInstance, initializeTransport, message, notifyAdmission, readSessionReference, rememberRoute, rememberSession, revokeAuthority, rpc, savePreferences, sessionId, setSession, stopAuthority, stopped
};
