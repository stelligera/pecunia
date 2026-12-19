/* Appearance preferences use the native preference service; no browser persistence or financial data. */
const {test,before}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
let createTheme;
before(async()=>{({createTheme}=await import('../web/theme.js'));});
function fixture({saved=null,dark=false,unreadable=false,unwritable=false,noMedia=false}={}){
  const values=new Map(saved===null?[]:[['theme',saved]]),mediaListeners=[];
  const media={matches:dark,addEventListener(type,listener){assert.equal(type,'change');mediaListeners.push(listener);}};
  const root={dataset:{},getAnimations(){return [];}};
  const api=createTheme({preference:unreadable?undefined:saved,root,media:noMedia?null:media,
    async savePreference(change){
      if(unwritable)throw Object.assign(Error('Synthetic preference failure'),{preferences:{theme:values.get('theme')||'system'}});
      values.set('theme',change.theme);return {theme:change.theme};
    }});
  const select={value:'',listeners:[],addEventListener(type,listener){assert.equal(type,'change');this.listeners.push(listener);},removeEventListener(type,listener){this.listeners=this.listeners.filter(item=>item!==listener);}};
  const notice={hidden:true,textContent:''};
  return {values,root,media,mediaListeners,select,notice,api,system(value){media.matches=value;for(const listener of mediaListeners)listener();}};
}

test('Missing and invalid preferences default to system without overwriting explicit choices',()=>{
  for(const saved of [null,'invalid','{"theme":"dark"}']){
    const f=fixture({saved,dark:true});assert.equal(f.root.dataset.theme,'dark');assert.equal(f.api.preference,'system');
    assert.equal(f.values.get('theme'),saved===null?undefined:saved);
  }
  for(const saved of ['light','dark','system'])assert.equal(fixture({saved,dark:true}).api.preference,saved);
});

test('Light, dark and system persist the chosen mode, not its resolved appearance',async()=>{
  const f=fixture();
  for(const mode of ['dark','light','system']){await f.api.set(mode);assert.equal(f.values.get('theme'),mode);assert.equal(f.api.preference,mode);}
  f.system(true);assert.equal(f.root.dataset.theme,'dark');assert.equal(f.values.get('theme'),'system');
  f.system(false);assert.equal(f.root.dataset.theme,'light');assert.equal(fixture({saved:'dark'}).root.dataset.theme,'dark');
});

test('Explicit modes ignore OS changes and invalid calls never write preferences',()=>{
  const f=fixture({saved:'dark'});f.system(false);assert.equal(f.root.dataset.theme,'dark');
  assert.throws(()=>f.api.set('invalid'),{name:'TypeError'});assert.equal(f.values.get('theme'),'dark');
});

test('Unavailable preference service preserves appearance and exposes the failure',async()=>{
  const f=fixture({unreadable:true,unwritable:true,dark:true});f.api.bind(f.select,f.notice,key=>key);
  assert.equal(f.root.dataset.theme,'dark');assert.equal(f.api.preference,'system');
  await assert.rejects(f.api.set('light'),/Synthetic preference failure/);assert.equal(f.api.preference,'system');
  f.select.value='light';f.select.listeners[0]();await new Promise(setImmediate);
  assert.equal(f.notice.hidden,false);assert.equal(f.notice.textContent,'Synthetic preference failure');assert.equal(f.select.value,'system');
  f.system(false);assert.equal(f.root.dataset.theme,'light');assert.equal(f.values.has('theme'),false);
});

test('Explicit initialization and repeated binding do not duplicate listeners',async()=>{
  const f=fixture();assert.equal(f.mediaListeners.length,1);
  f.api.bind(f.select,f.notice,key=>key);f.api.bind(f.select,f.notice,key=>key);assert.equal(f.select.listeners.length,1);
  f.select.value='dark';f.select.listeners[0]();await new Promise(setImmediate);assert.equal(f.root.dataset.theme,'dark');
});

test('Separate instances preserve their confirmed preferences; absent matchMedia defaults to light',async()=>{
  const first=fixture(),second=fixture({saved:'light'});await first.api.set('dark');
  assert.equal(first.root.dataset.theme,'dark');assert.equal(second.root.dataset.theme,'light');assert.equal(second.values.get('theme'),'light');
  assert.equal(fixture({saved:'system',noMedia:true}).root.dataset.theme,'light');
});

test('Definitive document has one native ES entrypoint and a locked initial view',()=>{
  const html=fs.readFileSync(path.join(__dirname,'../web/index.html'),'utf8');
  assert.deepEqual([...html.matchAll(/<script[^>]*>/g)].map(match=>match[0]),['<script type="module" src="/app.js">']);
  assert.match(html,/<body[^>]*class="definitive-locked"/);
  assert.doesNotMatch(html,/__TOKEN__|gui-preview\.js|engine-ui\.js/);
  // Real MIME, CSP, Host/Origin and closed-allowlist assertions remain in test_http_access.py.
});

function toggleFixture(){
  const listeners=new Set(),attributes=new Map(),icon=new Map();
  return {listeners,attributes,icon,hidden:true,title:'',querySelector(){return {setAttribute:(key,value)=>icon.set(key,value)};},setAttribute(key,value){attributes.set(key,value);},addEventListener(type,listener){assert.equal(type,'click');listeners.add(listener);},removeEventListener(type,listener){listeners.delete(listener);},click(){for(const listener of listeners)listener();}};
}

test('Bound appearance control follows the effective system theme and selects an explicit opposite',async()=>{
  const f=fixture({saved:'system',dark:true}),toggle=toggleFixture();f.api.bind(f.select,f.notice,key=>key,toggle);
  assert.equal(toggle.icon.get('href'),'/assets/moon-line.svg');
  assert.equal(toggle.attributes.get('aria-label'),'settings.appearance.switch_to_light');
  assert.equal(toggle.title,'settings.appearance.switch_to_light');
  assert.equal(toggle.hidden,false);
  f.system(false);assert.equal(toggle.icon.get('href'),'/assets/sun-line.svg');assert.equal(f.select.value,'system');toggle.click();await new Promise(setImmediate);
  assert.equal(f.api.preference,'dark');assert.equal(f.select.value,'dark');assert.equal(f.values.get('theme'),'dark');
  f.system(false);assert.equal(toggle.icon.get('href'),'/assets/moon-line.svg');toggle.click();await new Promise(setImmediate);assert.equal(f.select.value,'light');
});

test('Rebinding appearance controls removes old listeners and retains the current action',async()=>{
  const f=fixture(),first=toggleFixture(),second=toggleFixture(),translate=key=>key;
  f.api.bind(f.select,f.notice,translate,first);f.api.bind(f.select,f.notice,translate,first);assert.equal(first.listeners.size,1);assert.equal(f.select.listeners.length,1);
  f.api.bind(f.select,f.notice,translate,second);assert.equal(first.listeners.size,0);assert.equal(second.listeners.size,1);assert.equal(f.select.listeners.length,1);
  await f.api.set('dark');assert.equal(second.attributes.get('aria-label'),'settings.appearance.switch_to_light');assert.equal(f.select.value,'dark');
});
