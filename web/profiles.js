import {
  closeDialogsImmediately, restoreFocus, passwordControl, concealPassword,errorMessage,displayText,localError,
  notifyError,
  $, action, alertAt, confirmContextLoss, confirmDeletion, field, form, input, modal, operation, remixIcon, setView, showNotice, text, toast
}
from './ui.js';
import {
  I18n
}
from './i18n.js';
import {
  Theme
}
from './theme.js';
import {
  automaticDialog, backupNoticeType, backupMessage, maintenanceNotice, offerMaintenance, openBackup, openRestore, refreshMaintenanceNotice, replaceRestore
}
from './backups.js';
import {
  boot, bootstrap, credential, fail, generation, hasInstance, message, readSessionReference, rememberSession, revokeAuthority, rpc, sessionId, setSession, stopAuthority, stopped
}
from './api.js';
import {
  clearState, native, refresh, setActiveProfile
}
from './state.js';
import {
  hasPendingSettings, renderSettings
}
from './settings.js';
import {
  hasPendingImport, replaceImport
}
from './imports.js';
import {
  automaticUpdateCheck, initializeAbout, openAbout, openUpdates
}
from './about.js';
let accessPage=null,channel=null,nonce='',lastAdmission=0,lastAdmissionMono=0,lastActivitySent=0,activityBusy=false,presenceTimer=null,lockTimer=null,selectedId=null;
const urls=new Set(),pendingSessionRequests=new Set();
let avatarUrl='',onClear=()=>{
};
function setAdmission(at){
  lastAdmission=at;
  lastAdmissionMono=performance.now()-Math.max(0,Date.now()-at);
  if(native?.profile&&sessionId)rememberSession(native.profile.id,lastAdmission);
}
function elapsed(){
  return Math.max(Date.now()-lastAdmission,performance.now()-lastAdmissionMono);
}
function revokeUrls(){
  for(const url of urls)URL.revokeObjectURL(url);
  urls.clear();
  avatarUrl='';
}
function clearView({render=!stopped}={}){
  pendingSessionRequests.clear();
  document.title='Pecunia';
  revokeAuthority();
  clearState();
  clearTimeout(lockTimer);
  closeLockWarning();
  revokeUrls();
  closeDialogsImmediately();
  // Discard the access form's native interaction state along with its values.
  // Clearing a submitted required password alone leaves :user-invalid visible
  // while the new session's asynchronous reads are still in progress.
  accessPage?.querySelector('form')?.reset();
  for(const field of document.querySelectorAll('input,textarea')){
    if(field.type!=='checkbox'&&field.type!=='radio')field.value='';
    else field.checked=false;
  }
  onClear({render});
  $('definitive-profile')?.remove();
  $('definitive-profile-trigger')?.replaceChildren();
  document.body.classList.add('definitive-locked');
}
async function loadAvatar(profile){
  if(!profile?.has_avatar)return '';
  const context=generation;
  const blob=await rpc('/api/public/avatar?profile_id='+profile.id,undefined,{
    publicCall:true,binary:true
  });
  if(context!==generation||!blob)return '';
  const url=URL.createObjectURL(blob);
  urls.add(url);
  return url;
}
function setAvatar(button,record,url=''){
  button.replaceChildren();
  if(url){
    button.append(Object.assign(document.createElement('img'),{
      src:url,alt:''
    }));
  }else{
    const segmenter=new Intl.Segmenter(I18n.locale,{
      granularity:'grapheme'
    });
    const chars=record.name.trim().split(/\s+/u).slice(0,3).map(w=>segmenter.segment(w)[Symbol.iterator]().next().value?.segment||'');
    button.dataset.initialCount=String(chars.length||1);
    button.textContent=chars.join('').toLocaleUpperCase(I18n.locale)||'?';
  }
  if(button.classList.contains('avatar-editable')){
    const camera=text('span','','avatar-camera');camera.setAttribute('aria-hidden','true');
    I18n.applyHTML(camera,remixIcon('camera-line'));button.append(camera);
  }
}

let avatarEditor=null,avatarDecodeVersion=0;
async function avatarPng(file,isCurrent=()=>true){
  const decode=++avatarDecodeVersion,context=generation;
  avatarEditor?.close();
  if(!['image/png','image/jpeg'].includes(file.type)||file.size>2*1024*1024)throw fail('profile.avatar_invalid');
  let image;
  try{image=await createImageBitmap(file,{imageOrientation:'from-image'});}
  catch{throw fail('profile.avatar_invalid');}
  try{
    if(image.width>2048||image.height>2048||image.width<1||image.height<1)throw fail('profile.avatar_invalid');
    if(decode!==avatarDecodeVersion||context!==generation||!isCurrent())throw fail('action.cancelled');
    return await new Promise((resolve,reject)=>{
      let accepted=false,settled=false,zoom=1,x=0,y=0,pointer=null;
      const edge=240,base=Math.max(edge/image.width,edge/image.height);
      const current=()=>decode===avatarDecodeVersion&&context===generation&&isCurrent();
      const dialog=modal('profiles.avatar.editor_title','profiles.avatar.editor_help',(parent,dialog)=>{
        const canvas=document.createElement('canvas');canvas.width=edge;canvas.height=edge;
        canvas.className='avatar-crop';canvas.tabIndex=0;canvas.setAttribute('role','img');I18n.applyAttribute(canvas,'aria-label','profiles.avatar.crop_position');
        const slider=input('range','avatar_zoom');slider.min='1';slider.max='4';slider.step='0.01';slider.value='1';
        const zoomValue=text('span','','avatar-crop-zoom-value');zoomValue.setAttribute('aria-hidden','true');
        const zoomFormat=new Intl.NumberFormat(I18n.locale,{style:'percent',maximumFractionDigits:0});
        const updateZoomValue=()=>{const value=zoomFormat.format(zoom);zoomValue.textContent=value;slider.setAttribute('aria-valuetext',value);};
        const zoomField=field('profiles.avatar.zoom',slider);zoomField.append(zoomValue);
        const clamp=()=>{x=Math.max(-(image.width*base*zoom-edge)/2,Math.min((image.width*base*zoom-edge)/2,x));y=Math.max(-(image.height*base*zoom-edge)/2,Math.min((image.height*base*zoom-edge)/2,y));};
        const draw=()=>{clamp();const ctx=canvas.getContext('2d');ctx.clearRect(0,0,edge,edge);ctx.drawImage(image,(edge-image.width*base*zoom)/2+x,(edge-image.height*base*zoom)/2+y,image.width*base*zoom,image.height*base*zoom);};
        slider.addEventListener('input',()=>{zoom=Number(slider.value);draw();updateZoomValue();});
        const move=(dx,dy)=>{x+=dx;y+=dy;draw();};
        canvas.addEventListener('keydown',event=>{const delta={ArrowLeft:[-5,0],ArrowRight:[5,0],ArrowUp:[0,-5],ArrowDown:[0,5]}[event.key];if(delta){event.preventDefault();move(...delta);}});
        // Single-click alternatives use exactly the keyboard's existing 5px steps.
        const moves=text('div','','avatar-crop-moves');moves.setAttribute('role','group');I18n.applyAttribute(moves,'aria-label','profiles.avatar.crop_position');
        for(const [direction,key,dx,dy] of [['up','profiles.avatar.move_up',0,-5],['left','profiles.avatar.move_left',-5,0],['right','profiles.avatar.move_right',5,0],['down','profiles.avatar.move_down',0,5]]){
          const button=action(key,direction==='left'?'arrow-left-s-line':'arrow-right-s-line',()=>move(dx,dy),'secondary small');
          button.dataset.cropMove=direction;moves.append(button);
        }
        canvas.addEventListener('pointerdown',event=>{if(pointer)return;pointer={id:event.pointerId,x:event.clientX,y:event.clientY};canvas.setPointerCapture(event.pointerId);});
        canvas.addEventListener('pointermove',event=>{if(pointer?.id!==event.pointerId)return;const scale=edge/canvas.getBoundingClientRect().width;x+=(event.clientX-pointer.x)*scale;y+=(event.clientY-pointer.y)*scale;pointer.x=event.clientX;pointer.y=event.clientY;draw();});
        for(const event of ['pointerup','pointercancel','lostpointercapture'])canvas.addEventListener(event,()=>{pointer=null;});
        const reset=action('profiles.avatar.reset','refresh-line',()=>{zoom=1;x=0;y=0;slider.value='1';draw();updateZoomValue();canvas.focus();},'secondary small');
        reset.classList.add('avatar-crop-reset');
        const apply=action('profiles.avatar.apply','checkbox-circle-line',async()=>{
          if(accepted||!current())return;accepted=true;apply.disabled=true;
          try{
            // Source pixels per crop edge determine the output size: never upscale.
            const size=Math.max(1,Math.min(512,Math.floor(edge/(base*zoom))));
            const output=document.createElement('canvas');output.width=size;output.height=size;
            const scale=size/edge;
            output.getContext('2d').drawImage(image,((edge-image.width*base*zoom)/2+x)*scale,((edge-image.height*base*zoom)/2+y)*scale,image.width*base*zoom*scale,image.height*base*zoom*scale);
            const png=await new Promise(done=>output.toBlob(done,'image/png'));
            if(!current()||!dialog.open)throw fail('action.cancelled');if(!png||png.size>2*1024*1024)throw fail('profile.avatar_invalid');
            settled=true;resolve(png);dialog.close();
          }catch(error){settled=true;reject(error);dialog.close();}
        },'primary');
        const cancel=action('common.actions.cancel','close-line',()=>dialog.close(),'secondary');
        const footer=text('div','','dialog-footer');footer.append(cancel,apply);
        parent.append(canvas,moves,zoomField,reset,footer);draw();updateZoomValue();
      });
      avatarEditor=dialog;
      dialog.addEventListener('close',()=>{if(avatarEditor===dialog)avatarEditor=null;if(!settled)reject(fail('action.cancelled'));});
      dialog.querySelector('canvas').focus();
    });
  }finally{image.close();}
}
async function reconcileUncertain(e,{creating=false}={}){
  if(stopped)return true;
  // Creation only: a refused copy of a creation that already committed (a POST resent by the
  // browser after a lost reply) is indistinguishable from a real clash with an existing profile.
  // Neither case is proof of identity, so the list is reread and nothing is opened by name.
  const nameTaken=creating&&e.code==='profile.name_conflict';
  if(!nameTaken&&!['engine.uncertain','storage.io','internal'].includes(e.code))return false;
  // The outcome asks the user to check the list before repeating the operation, like the editors' uncertain
  // outcomes: an alert, inserted together with its text so assistive technologies announce it once.
  const notice=message=>{
    const paragraph=text('p',message,'notice warning');
    paragraph.setAttribute('role','alert');
    accessPage.append(paragraph);
  };
  clearView();
  try{
    await bootstrap();
    access(true);
    notice(nameTaken?I18n.present('errors.profile.name_conflict_create'):errorMessage(e,true));
  }catch{
    if(stopped)return true;
    runtimeStopped();
    if(nameTaken)notice(I18n.present('errors.profile.name_conflict_create_unverified'));
  }
  return true;
}
function notifyInvalidation(previous){
  channel?.postMessage({
    kind:'invalidate',sender:nonce,previous
  });
}
async function adopt(accessValue,previous,started=Date.now(),{
  invalidate=true
}
={
}){
  if(stopped)throw fail('view.superseded');
  if(!accessValue?.session){
    clearView();
    await bootstrap();
    access(true);
    throw fail(accessValue?.error_code||'engine.created_not_open');
  }
  clearView();
  setSession(accessValue.session.session_id);
  const sid=sessionId,context=generation;
  setAdmission(started);
  if(invalidate)notifyInvalidation(previous);
  await bootstrap();
  if(sid!==sessionId||context!==generation)throw fail('view.superseded');
  setActiveProfile(accessValue.session.profile_id);
  await refresh();
  if(sid!==sessionId||context!==generation)throw fail('view.superseded');
  accessPage?.remove();
  accessPage=null;
  document.body.classList.remove('definitive-locked');
  renderSettings(true);
  await profileSettings();
  if(sid!==sessionId||context!==generation)throw fail('view.superseded');
  setView('dashboard');
  if(accessValue.backup_due===null)toast(I18n.present('backups.automatic.due_unknown'),'warning',{persistent:true});
  else if(accessValue.warnings?.length)toast(I18n.present('profiles.access.opened_with_warnings'),'warning',{persistent:true});
  if(accessValue.backup_due===true){
    const note=text('p',I18n.present('backups.automatic.running'),'notice info');
    $('global-error').after(note);
    try{
      const result=await rpc('/api/backups/auto/run',{
      });
      if(!result.session_available){
        clearView();
        access(true);
      }else await refresh();
      const type=backupNoticeType(result),value=backupMessage(result);
      // Important outcomes use the existing persistent region, including the
      // access form after session loss. Do not duplicate them in a timed toast.
      if(type==='error'||type==='warning')showNotice(value,'global-error',type,{lasting:true});
      else toast(value,type,{key:'automatic-backup',owner:null});
    }
      catch(e){
      if(sessionId)notifyError(e);
    }finally{
      note.remove();
    }
  }
}
async function openProfile(record,password){
  const previous=sessionId,started=Date.now();
  const result=await rpc('/api/public/open',{
    profile_id:record.id,password
  },{
    publicCall:true
  });
  await adopt(result.access,previous,started);
  offerMaintenance();
}
function recovery(name,password){
  let secret=password;
  modal('profiles.recovery.title','profiles.recovery.note',(parent,dialog)=>{
    dialog.classList.add('recovery-dialog');
    const include=input('checkbox','include_password',false);parent.append(field('profiles.recovery.include_password',include));
      const sheet=text('section','','recovery-sheet'),value=text('span','','recovery-password-value recovery-value');
      // One voluntary keyboard stop makes the static sheet reachable without
      // moving focus or announcing its optional content when consent changes.
      const sheetTitle=text('h3',I18n.present('profiles.recovery.sheet_title'));
      sheetTitle.id='recovery-sheet-'+crypto.randomUUID();
      sheet.tabIndex=0;sheet.setAttribute('aria-labelledby',sheetTitle.id);
      const line=(key,content)=>{
        const row=text('p','','recovery-line');
        row.append(text('span',I18n.present(key),'recovery-label'),content);
        return row;
      };
      sheet.append(sheetTitle,
        line('profiles.recovery.profile_label',text('span',name,'recovery-value')),
        line('profiles.recovery.password_label',value));parent.append(sheet);
      include.addEventListener('change',()=>value.textContent=include.checked?secret:'');
      // Back closes only this sheet, with the same condition as the close button and Escape: the dialog it was opened
      // from comes back with its focus, and the close listeners below clear the password.
      const commands=text('div','','dialog-footer recovery-screen-only');
      commands.append(action('common.actions.back','arrow-left-s-line',()=>{if(!operation.busy)dialog.close();}),action('profiles.recovery.print','file-list-3-line',()=>{
      document.documentElement.classList.add('printing-recovery');try{
        window.print();
      }finally{
        document.documentElement.classList.remove('printing-recovery');
      }
    },'primary'));parent.append(commands);
      const clearRecovery=()=>{
        secret='';value.replaceChildren();
      };
      // close is queued by the browser. beforetoggle runs inside close(), so
      // revocation and ordinary closure never wait for an event or animation
      // to remove this instance's secret. A late close is harmless and local.
      dialog.addEventListener('beforetoggle',event=>{
        if(event.newState==='closed')clearRecovery();
      });
      dialog.addEventListener('close',clearRecovery);
  });
}
// The interface checks the same password rules as the engine, which remains authoritative.
  // Emoji are refused in passwords: Unicode property Emoji=Yes (Unicode 17.0) except the
  // ASCII keycap bases 0-9 # *, plus VS16 U+FE0F and keycap U+20E3. Frozen ranges, not \p{Emoji}: the browser's
  // Unicode version may differ from the engine's. The list matches PASSWORD_EMOJI_RANGES in pecunia/storage.py.
  // tests/test_gui_visual_accessibility.cjs checks that both equal \p{Emoji} of the qualified Node. Frozen on purpose:
  // a Node, browser or Unicode update never changes it by itself; a change needs the review described in storage.py.
  const PASSWORD_EMOJI_RANGES=[
    [0x00A9,0x00A9],[0x00AE,0x00AE],[0x203C,0x203C],[0x2049,0x2049],[0x2122,0x2122],[0x2139,0x2139],
    [0x2194,0x2199],[0x21A9,0x21AA],[0x231A,0x231B],[0x2328,0x2328],[0x23CF,0x23CF],[0x23E9,0x23F3],
    [0x23F8,0x23FA],[0x24C2,0x24C2],[0x25AA,0x25AB],[0x25B6,0x25B6],[0x25C0,0x25C0],[0x25FB,0x25FE],
    [0x2600,0x2604],[0x260E,0x260E],[0x2611,0x2611],[0x2614,0x2615],[0x2618,0x2618],[0x261D,0x261D],
    [0x2620,0x2620],[0x2622,0x2623],[0x2626,0x2626],[0x262A,0x262A],[0x262E,0x262F],[0x2638,0x263A],
    [0x2640,0x2640],[0x2642,0x2642],[0x2648,0x2653],[0x265F,0x2660],[0x2663,0x2663],[0x2665,0x2666],
    [0x2668,0x2668],[0x267B,0x267B],[0x267E,0x267F],[0x2692,0x2697],[0x2699,0x2699],[0x269B,0x269C],
    [0x26A0,0x26A1],[0x26A7,0x26A7],[0x26AA,0x26AB],[0x26B0,0x26B1],[0x26BD,0x26BE],[0x26C4,0x26C5],
    [0x26C8,0x26C8],[0x26CE,0x26CF],[0x26D1,0x26D1],[0x26D3,0x26D4],[0x26E9,0x26EA],[0x26F0,0x26F5],
    [0x26F7,0x26FA],[0x26FD,0x26FD],[0x2702,0x2702],[0x2705,0x2705],[0x2708,0x270D],[0x270F,0x270F],
    [0x2712,0x2712],[0x2714,0x2714],[0x2716,0x2716],[0x271D,0x271D],[0x2721,0x2721],[0x2728,0x2728],
    [0x2733,0x2734],[0x2744,0x2744],[0x2747,0x2747],[0x274C,0x274C],[0x274E,0x274E],[0x2753,0x2755],
    [0x2757,0x2757],[0x2763,0x2764],[0x2795,0x2797],[0x27A1,0x27A1],[0x27B0,0x27B0],[0x27BF,0x27BF],
    [0x2934,0x2935],[0x2B05,0x2B07],[0x2B1B,0x2B1C],[0x2B50,0x2B50],[0x2B55,0x2B55],[0x3030,0x3030],
    [0x303D,0x303D],[0x3297,0x3297],[0x3299,0x3299],[0x1F004,0x1F004],[0x1F0CF,0x1F0CF],[0x1F170,0x1F171],
    [0x1F17E,0x1F17F],[0x1F18E,0x1F18E],[0x1F191,0x1F19A],[0x1F1E6,0x1F1FF],[0x1F201,0x1F202],[0x1F21A,0x1F21A],
    [0x1F22F,0x1F22F],[0x1F232,0x1F23A],[0x1F250,0x1F251],[0x1F300,0x1F321],[0x1F324,0x1F393],[0x1F396,0x1F397],
    [0x1F399,0x1F39B],[0x1F39E,0x1F3F0],[0x1F3F3,0x1F3F5],[0x1F3F7,0x1F4FD],[0x1F4FF,0x1F53D],[0x1F549,0x1F54E],
    [0x1F550,0x1F567],[0x1F56F,0x1F570],[0x1F573,0x1F57A],[0x1F587,0x1F587],[0x1F58A,0x1F58D],[0x1F590,0x1F590],
    [0x1F595,0x1F596],[0x1F5A4,0x1F5A5],[0x1F5A8,0x1F5A8],[0x1F5B1,0x1F5B2],[0x1F5BC,0x1F5BC],[0x1F5C2,0x1F5C4],
    [0x1F5D1,0x1F5D3],[0x1F5DC,0x1F5DE],[0x1F5E1,0x1F5E1],[0x1F5E3,0x1F5E3],[0x1F5E8,0x1F5E8],[0x1F5EF,0x1F5EF],
    [0x1F5F3,0x1F5F3],[0x1F5FA,0x1F64F],[0x1F680,0x1F6C5],[0x1F6CB,0x1F6D2],[0x1F6D5,0x1F6D8],[0x1F6DC,0x1F6E5],
    [0x1F6E9,0x1F6E9],[0x1F6EB,0x1F6EC],[0x1F6F0,0x1F6F0],[0x1F6F3,0x1F6FC],[0x1F7E0,0x1F7EB],[0x1F7F0,0x1F7F0],
    [0x1F90C,0x1F93A],[0x1F93C,0x1F945],[0x1F947,0x1F9FF],[0x1FA70,0x1FA7C],[0x1FA80,0x1FA8A],[0x1FA8E,0x1FAC6],
    [0x1FAC8,0x1FAC8],[0x1FACD,0x1FADC],[0x1FADF,0x1FAEA],[0x1FAEF,0x1FAF8],
  ];
  const PASSWORD_EMOJI_COMPONENTS=[0xFE0F,0x20E3];
  function isPasswordEmoji(character) {
    const codePoint=character.codePointAt(0);
    return PASSWORD_EMOJI_COMPONENTS.includes(codePoint)||PASSWORD_EMOJI_RANGES.some(([first,last])=>codePoint>=first&&codePoint<=last);
  }
  // Password validation uses NFC, then 8-64 Unicode code points; no White_Space,
  // no control (Cc) and no format (Cf) characters except ZWNJ/ZWJ; no lone surrogates; no emoji (see above).
  // No character classes required. The checks run in the same order as the engine (storage.check_password), so a
  // password that breaks several rules gets the same first reason: length after NFC first, then each character in
  // text order (lone surrogate, white space, control, format, emoji). Returns a message key, or null if valid.
  function passwordProblem(value) {
    const characters=[...value.normalize("NFC")];   // code points: a lone surrogate is one element, as in Python
    if(characters.length<8||characters.length>64)return "profiles.password.length";
    for(const ch of characters){
      if(!ch.isWellFormed())return "profiles.password.invalid_characters";   // lone surrogate: not a character
      if(/\p{White_Space}/u.test(ch))return "profiles.password.no_spaces";
      if(/\p{Cc}/u.test(ch))return "profiles.password.invalid_characters";
      if(/\p{Cf}/u.test(ch)&&ch!=="\u200C"&&ch!=="\u200D")return "profiles.password.invalid_characters";   // ZWNJ, ZWJ allowed
      if(isPasswordEmoji(ch))return "profiles.password.no_emoji";
    }
    return null;
  }
  // Informative only: never blocks, never requires classes.
  function passwordStrength(value) {
    const nfc=value.normalize("NFC"),length=[...nfc].length;
    if(!length)return null;
    const kinds=[/\p{Ll}/u,/\p{Lu}/u,/\p{N}/u,/[^\p{L}\p{N}]/u].filter(re=>re.test(nfc)).length;
    return length>=16||length>=12&&kinds>=3?"strong":length>=12||kinds>=3?"good":length>=8?"fair":"weak";
  }
  let passwordSequence=0;
  function passwordFields(form, info=null) {
    const id="definitive-password-"+(++passwordSequence);
    const password=input("password","password"),confirmation=input("password","confirmation");
    password.autocomplete=confirmation.autocomplete="new-password";
    const group=text('div','','password-group'),labels=text('div','','password-label');
    password.id=id;
    const label=text('label',I18n.present('profiles.password.label'));label.htmlFor=id;
    // Official Remix Icon 4.6.0 asset, reused through native references to local SVG assets.
    const help=action('profiles.password.requirements_label','information-fill',()=>rules.togglePopover(),'icon-button password-help');
    I18n.applyHTML(help,remixIcon('information-fill'));I18n.applyAttribute(help,'aria-label','profiles.password.requirements_label');
    const rules=text('p',I18n.present('profiles.password.requirements'),'password-rules-tooltip');rules.id=id+'-rules';
    rules.setAttribute('popover','auto');rules.setAttribute('role','tooltip');
    help.setAttribute('aria-controls',rules.id);help.setAttribute('aria-expanded','false');
    help.setAttribute('aria-describedby',rules.id);
    const positionRules=()=>{
      const rect=help.getBoundingClientRect(),scale=rect.width/help.offsetWidth;
      // Fixed positioning uses layout units; rectangles include any CSS zoom.
      const bounds={left:rect.left/scale,top:rect.top/scale,bottom:rect.bottom/scale,width:rect.width/scale};
      const viewportWidth=innerWidth/scale,viewportHeight=innerHeight/scale;
      const left=Math.max(12,Math.min(bounds.left+bounds.width/2-rules.offsetWidth/2,viewportWidth-rules.offsetWidth-12));
      const above=bounds.top>=rules.offsetHeight+18;
      rules.dataset.placement=above?'above':'below';
      rules.style.left=left+'px';
      rules.style.top=Math.max(12,Math.min(above?bounds.top-rules.offsetHeight-6:bounds.bottom+6,viewportHeight-rules.offsetHeight-12))+'px';
      rules.style.setProperty('--arrow-left',Math.max(8,Math.min(bounds.left+bounds.width/2-left,rules.offsetWidth-8))+'px');
    };
    const showRules=()=>{if(!rules.matches(':popover-open'))rules.showPopover();positionRules();};
    const hideRules=()=>{if(rules.matches(':popover-open'))rules.hidePopover();};
    rules.addEventListener('toggle',()=>{
      help.setAttribute('aria-expanded',String(rules.matches(':popover-open')));
      if(rules.matches(':popover-open'))positionRules();
    });
    help.addEventListener('mouseenter',showRules);
    const leave=event=>{
      if(!help.matches(':focus-visible')&&!help.contains(event.relatedTarget)&&!rules.contains(event.relatedTarget))hideRules();
    };
    help.addEventListener('mouseleave',leave);
    rules.addEventListener('mouseleave',leave);
    help.addEventListener('focus',()=>{if(help.matches(':focus-visible'))showRules();});
    help.addEventListener('blur',hideRules);
    help.addEventListener('keydown',event=>{
      if(event.key==='Escape'&&rules.matches(':popover-open')){event.preventDefault();event.stopPropagation();hideRules();}
    });
    labels.append(label,help);group.append(labels,passwordControl(password),rules);
    const strength=text('div','','password-strength');strength.id=id+'-strength';
    strength.setAttribute('role','meter');I18n.applyAttribute(strength,'aria-label','profiles.password.strength.label');
    strength.setAttribute('aria-valuemin','0');strength.setAttribute('aria-valuemax','4');
    for(let i=0;i<4;i++)strength.append(text('span'));
    const feedback=text('p','','small-text danger-text password-feedback');feedback.id=id+'-error';feedback.hidden=true;
    feedback.setAttribute('role','alert');feedback.setAttribute('aria-atomic','true');
    const described=[rules.id,strength.id,feedback.id];
    password.setAttribute('aria-describedby',described.join(' '));
    confirmation.setAttribute('aria-describedby',feedback.id);
    form.append(group,field('profiles.password.confirmation',confirmation,undefined,{allowReveal:false}),feedback,strength);
    form.append(text('p',I18n.present(info?'profiles.protect.summary':'profiles.password.keep_safe'),info?'notice info':'small-text muted'));
    const clear=()=>{
      password.removeAttribute('aria-invalid');confirmation.removeAttribute('aria-invalid');
      feedback.textContent='';feedback.hidden=true;
    };
    const showProblem=(control,key)=>{
      control.setAttribute('aria-invalid','true');
      const value=I18n.present(key);
      if(feedback.textContent!==value.text)I18n.applyResolvedText(feedback,value);
      feedback.hidden=false;
    };
    const update=()=>{
      const level=passwordStrength(password.value),score=level?['weak','fair','good','strong'].indexOf(level)+1:0;
      strength.dataset.level=String(score);strength.setAttribute('aria-valuenow',String(score));
      const problem=password.value?passwordProblem(password.value):null;
      strength.dataset.invalid=String(Boolean(problem));
      I18n.applyAttribute(strength,'aria-valuetext',problem||(level?'profiles.password.strength.'+level:'profiles.password.strength.empty'));
      password.removeAttribute('aria-invalid');confirmation.removeAttribute('aria-invalid');
      if(confirmation.value&&password.value.normalize('NFC')!==confirmation.value.normalize('NFC'))showProblem(confirmation,'profiles.password.mismatch');
      else if(!feedback.hidden)clear();
    };
    password.addEventListener('input',update);confirmation.addEventListener('input',update);update();
    const invalid=(control,key)=>{
      clear();showProblem(control,key);control.focus();throw localError(undefined,key);
    };
    const validate=()=>{
      const problem=passwordProblem(password.value);
      if(problem)invalid(password,problem);
      if(password.value.normalize('NFC')!==confirmation.value.normalize('NFC'))invalid(confirmation,'profiles.password.mismatch');
      clear();
    };
    validate.reset=()=>{concealPassword(password);concealPassword(confirmation);clear();update();hideRules();};
    // The caller places this command. Only a valid, confirmed password is passed to the caller.
    validate.recovery=action("profiles.recovery.create","file-list-3-line",()=>{
      const usable=!passwordProblem(password.value)&&password.value.normalize("NFC")===confirmation.value.normalize("NFC");
      const name=form.closest("form")?.querySelector('input[name="name"]')?.value.trim()||native?.profile.name||"";
      recovery(name,usable?password.value.normalize("NFC"):"");
    },info?"secondary recovery-create":"secondary small");
    return validate;
  }

function createForm(parent,dialog=null){
  parent.append(text('p',I18n.present('profiles.create.description'),'muted definitive-onboarding-copy'));
  let png=null,avatarVersion=0,avatarObjectUrl='';
  const releaseAvatar=()=>{
    if(avatarObjectUrl){URL.revokeObjectURL(avatarObjectUrl);urls.delete(avatarObjectUrl);avatarObjectUrl='';}
  };
  if(dialog)dialog.addEventListener('close',()=>{avatarVersion++;png=null;releaseAvatar();});
  const f=text('form','','definitive-form'),error=alertAt(f),name=input('text','name');
  // The native validator counts NFC code points, not UTF-16 code units.
  const avatar=text('button','','definitive-avatar avatar-editable');
  avatar.type='button';
  I18n.applyAttribute(avatar,'aria-label','profiles.avatar.choose');
  const file=input('file','avatar',false);
  file.hidden=true;
  file.accept='image/png,image/jpeg';
  const remove=action('profiles.avatar.remove','delete-bin-line',()=>{
    avatarVersion++;png=null;releaseAvatar();setAvatar(avatar,{
      name:name.value
    });remove.hidden=true;avatar.focus();
  },'secondary small');
  remove.hidden=true;
  avatar.addEventListener('click',()=>file.click());
  name.addEventListener('input',()=>{
    if(!png)setAvatar(avatar,{
      name:name.value
    });
  });
  setAvatar(avatar,{
    name:''
  });
  file.addEventListener('change',async()=>{
    const version=++avatarVersion;try{
      const chosen=file.files[0];
      if(!chosen)return;
      const decoded=await avatarPng(chosen,()=>version===avatarVersion&&file.isConnected&&(!dialog||dialog.open));
      if(version!==avatarVersion||!file.isConnected)return;
      png=decoded;
      releaseAvatar();
      const url=URL.createObjectURL(png);
      avatarObjectUrl=url;
      urls.add(url);
      setAvatar(avatar,{
        name:name.value
      },url);remove.hidden=false;
    }catch(e){
      if(version===avatarVersion&&file.isConnected&&e.code!=="action.cancelled")error(errorMessage(e,true));
    }
  });
  const currency=document.createElement('select');
  currency.name='currency';
  for(const code of ['EUR','USD','GBP','CHF'])currency.add(I18n.option('currencies.'+code.toLowerCase(),code));
  currency.value='EUR';
  const protect=input('checkbox','protect',false),optional=text('div','','definitive-form definitive-onboarding-passwords');
  const validate=passwordFields(optional,true);
  const password=optional.querySelector('input[name=password]'),confirmation=optional.querySelector('input[name=confirmation]');
  const toggle=()=>{
    optional.hidden=!protect.checked;validate.recovery.hidden=!protect.checked;
    for(const p of [password,confirmation]){
      p.disabled=!protect.checked;
      if(p.disabled)p.value='';
    }
    validate.reset();
  };
  protect.addEventListener('change',toggle);
  toggle();
  const submit=action('profiles.create.submit','add-circle-line',()=>{
  },'primary');
  submit.type='submit';
  f.append(avatar,file,remove,field('profiles.name',name),field('profiles.create.currency',currency),field('profiles.create.protect_option',protect),optional,validate.recovery,submit);
  parent.append(f);
  f.addEventListener('submit',async event=>{
    event.preventDefault();if(operation.busy)return;
    if(protect.checked){
      try{validate();}
      catch{ return; }
    }
    operation.busy=true;submit.disabled=true;const previous=sessionId,started=Date.now(),submittedAvatar=png;
      try{
      if(sessionId&&(hasPendingSettings()||hasPendingImport())&&!await confirmContextLoss())throw fail('action.cancelled');const value=await rpc('/api/public/profiles/create',{
        name:name.value,currency_code:currency.value,password:protect.checked?password.value:null
      },{
        publicCall:true
      });concealPassword(password,true);concealPassword(confirmation,true);
        if(!value.access?.opened){
        await bootstrap();clearView();access(true);throw fail(value.access?.created?'engine.created_not_open':value.access?.error_code);
      }
      await adopt(value.access,previous,started);
        if(submittedAvatar&&sessionId){
        const result=await rpc('/api/profile/avatar',undefined,{
          png:submittedAvatar
        });if(!result.session_available)throw fail('engine.completed_no_session');await bootstrap();await refresh();await profileSettings();
      }
      if(dialog?.isConnected)dialog.close();
    }catch(e){
      if(!await reconcileUncertain(e,{creating:true})){
        if(f.isConnected)error(errorMessage(e,true));else notifyError(e);
      }
    }
      finally{
      operation.busy=false;submit.disabled=false;concealPassword(password,true);concealPassword(confirmation,true);validate.reset();png=null;file.value='';
    }
  });
}
function newProfile(){
  modal('profiles.create.title','profiles.create.description',(parent,dialog)=>createForm(parent,dialog),{
    onboarding:true
  });
}
function access(forceChooser=false){
  if(stopped)return;
  accessPage?.remove();
  accessPage=text('section','','profile-page profile-onboarding definitive-access');
  document.body.classList.add('definitive-locked');
  const profiles=boot?.profiles||[],create=!profiles.length,header=text('header','','profile-page-header'),title=text('h1',I18n.present(create?'profiles.create.title':'profiles.access.title'));
  document.title='Pecunia - '+title.textContent;
  header.append(text('p',I18n.present(create?'profiles.create.dialog_context':'profiles.access.dialog_context'),'eyebrow dialog-context'),title);
  accessPage.append(header);
  document.body.append(accessPage);
  if(create){
    createForm(accessPage);
    return;
  }
  const f=text('form','','definitive-form'),error=alertAt(f),chooser=document.createElement('select');
  chooser.name='profile';
  for(const profile of profiles)chooser.add(profile.name?new Option(profile.name,profile.id):I18n.option('profiles.protected_unavailable',profile.id));
  if(profiles.some(p=>p.id===selectedId))chooser.value=selectedId;
  const selected=()=>profiles.find(p=>p.id===chooser.value),avatar=text('div','','definitive-avatar'),password=input('password','unlock');
  password.autocomplete='current-password';
  const passwordLabel=field('profiles.password.label',password),problem=text('div','','definitive-profile-problem'),submit=action('profiles.access.open','lock-line',()=>{
  },'primary');
  submit.type='submit';
  const update=async()=>{
    const p=selected();
    concealPassword(password,true);
    passwordLabel.hidden=!p.protected;
    password.disabled=!p.protected;
    problem.replaceChildren();
    setAvatar(avatar,p);
    error('');
    const unavailable=['missing','unavailable','damaged','incompatible'].includes(p.status);
    submit.disabled=unavailable;
    if(unavailable){
      const code='profile.'+(p.status==='missing'?'unavailable':p.status);
      problem.append(text('p',displayText({code}),'notice warning'));
      if(['missing','unavailable'].includes(p.status))problem.append(action('profiles.reference.remove','delete-bin-line',()=>forget(p),'secondary small'));
    }
    const id=p.id,context=generation;
    try{
      const url=await loadAvatar(p);
      if(context===generation&&f.isConnected&&selected()?.id===id)setAvatar(avatar,p,url);
    }catch(e){
      if(context!==generation||!f.isConnected||selected()?.id!==id||stopped||e.code==='view.superseded')return;
      error(errorMessage(e,true));
    }
  };
  chooser.addEventListener('change',update);
  const openingError=f.querySelector('[role=alert]');openingError.id='profile-open-error';
  password.setAttribute('aria-describedby',openingError.id);
  f.append(avatar,profiles.length>1||forceChooser?field('profiles.profile',chooser):text('strong',selected().name),passwordLabel,openingError,problem,submit);
  accessPage.append(f);
  update();
  f.addEventListener('submit',async event=>{
    event.preventDefault();if(operation.busy||submit.disabled)return;operation.busy=true;submit.disabled=true;
      try{
      await openProfile(selected(),selected().protected?password.value:null);
    }catch(e){
      if(!await reconcileUncertain(e)){
        if(f.isConnected)error(errorMessage(e,true));else notifyError(e);
      }
    }finally{
      concealPassword(password,true);operation.busy=false;if(submit.isConnected)submit.disabled=false;
    }
  });
  const tools=text('div','','profile-onboarding-management'),actions=text('div','','definitive-access-actions');
  actions.append(action('profiles.create.title','add-circle-line',newProfile),action('backups.restore.action','upload-2-line',()=>openRestore()));
  tools.append(text('p',I18n.present('profiles.access.description'),'muted'),actions);
  accessPage.append(tools);
}
function forget(profile){
  modal('profiles.reference.remove','profiles.reference.remove_description',(parent,dialog)=>{
    form(parent,dialog,f=>f.append(text('p',I18n.present('profiles.reference.remove_description',{
      name:profile.name
    }),'notice warning')),async()=>{
      const value=await rpc('/api/public/profiles/forget',{
        profile_id:profile.id
      },{
        publicCall:true
      });await bootstrap();access(true);if(!value.reference.removed)throw fail(value.reference.error_code);
    },'profiles.reference.remove','delete-bin-line',true);
  });
}
async function refreshProfile(){
  await bootstrap();
  await refresh();
  await profileSettings();
}
async function sensitive(path,body){
  if((hasPendingSettings()||hasPendingImport())&&!await confirmContextLoss())throw fail('action.cancelled');
  const previous=sessionId,started=Date.now(),value=await rpc(path,body),result=value.result;
  if(!result||result.outcome!=='completed'){
    notifyInvalidation(previous);
    clearView();
    await bootstrap();
    access(true);
    throw fail(result?.error_code||'engine.uncertain');
  }
  if(path==='/api/profile/delete'){
    notifyInvalidation(previous);
    clearView();
    await bootstrap();
    access(true);
    return;
  }
  if(!result.session){
    notifyInvalidation(previous);
    clearView();
    await bootstrap();
    access(true);
    throw fail('engine.completed_no_session');
  }
  await adopt({
    session:result.session
  },previous,started);
}
async function profileSettings(){
  if(!native)return;
  const context=generation,profile=native.profile;
  if(!profile.has_avatar&&avatarUrl){
    URL.revokeObjectURL(avatarUrl);urls.delete(avatarUrl);avatarUrl='';
  }
  let panel=$('definitive-profile');
  if(!panel){
    panel=text('article','','panel settings-panel');
    panel.id='definitive-profile';
    $('settings-products-panel').before(panel);
  }
  panel.replaceChildren();
  const heading=text('div','','panel-heading'),title=text('h2','','heading-with-icon');
  I18n.applyHTML(title,remixIcon('user-settings-line'));
  title.append(text('span',I18n.present('profiles.profile')));
  const copy=text('div');
  copy.append(title,text('p',I18n.present('profiles.settings_description')));
  const actions=text('div','','badge-panel-actions');
  actions.append(action('profiles.switch','exchange-line',()=>switchProfile(),'secondary small'),action('profiles.create.title','add-circle-line',newProfile,'secondary small'),action('backups.restore.action','upload-2-line',()=>openRestore(),'secondary small'));
  heading.append(copy,actions);
  const layout=text('div','','settings-section-row definitive-profile-layout'),details=text('div','','definitive-profile-identity'),avatar=text('button','','definitive-avatar profile-settings-avatar avatar-editable');
  avatar.type='button';
  I18n.applyAttribute(avatar,"title",'profiles.avatar.choose');
  avatar.setAttribute('aria-label',avatar.title);
  setAvatar(avatar,profile,avatarUrl);
  const file=input('file','avatar',false);
  file.hidden=true;
  file.accept='image/png,image/jpeg';
  // Admission renders this panel while busy. Check the live flag on use rather
  // than freezing that transient value into newly created controls.
  avatar.addEventListener('click',()=>{if(!operation.busy)file.click();});
  const info=text('div'),badge=text('span',I18n.present(profile.protected?'profiles.protection.protected':'profiles.protection.unprotected'),'status-badge');
  badge.dataset.status=profile.protected?'verified':'error';
  const protection=text('p','','profile-protection-summary');
  protection.append(text('span',profile.currency_code+' ·'),badge);
  const backupEnabled=native.backup_settings.auto_enabled;
  const backupStatus=text('p',I18n.present(backupEnabled?'backups.automatic.enabled':'backups.automatic.disabled'),'small-text '+(backupEnabled?'income':'danger-text'));
  info.append(text('strong',profile.name,'definitive-profile-name'),protection,backupStatus);
  const status=alertAt(info);
  let avatarVersion=0;
  async function avatarSave(png,remove=false){
    if(operation.busy)return;
    operation.busy=true;avatar.disabled=true;file.disabled=true;
    try{
      const result=await rpc('/api/profile/avatar',remove?{
        remove:true
      }:undefined,{
        png
      });
      if(!result.session_available){
        clearView();
        access(true);
        throw fail('engine.completed_no_session');
      }
      await refreshProfile();
    }catch(e){
      if(!await reconcileUncertain(e))status(errorMessage(e,true));
    }finally{
      operation.busy=false;
      file.value='';
      if(context===generation){
        for(const control of panel.querySelectorAll('.profile-settings-avatar,input[type=file],[data-profile-avatar-remove]'))control.disabled=false;
        if(panel.getClientRects().length)restoreFocus(()=>panel.querySelector('.profile-settings-avatar'));
      }
    }
  }
  file.addEventListener('change',async()=>{
    if(operation.busy){file.value='';return;}
    const chosen=file.files[0];if(!chosen)return;const version=++avatarVersion;try{
      const png=await avatarPng(chosen,()=>version===avatarVersion&&context===generation&&file.isConnected&&panel.getClientRects().length>0);
      if(version===avatarVersion&&context===generation&&file.isConnected)await avatarSave(png);
    }catch(e){
      if(version===avatarVersion&&context===generation&&file.isConnected&&e.code!=="action.cancelled")status(errorMessage(e,true));
    }
  });
  if(profile.has_avatar){
    let removalPending=false;
    const remove=action('profiles.avatar.remove','delete-bin-line',async()=>{
      if(operation.busy||removalPending||remove.disabled)return;
      removalPending=true;
      try{
        const confirmed=await confirmDeletion(I18n.present('profiles.avatar.remove_description'),{
          title:I18n.present('profiles.avatar.remove'),label:I18n.present('profiles.avatar.remove'),danger:true
        });
        if(!confirmed||operation.busy||context!==generation||!panel.isConnected||native?.profile.id!==profile.id)return;
        remove.disabled=true;avatarVersion++;await avatarSave(null,true);
      }finally{
        removalPending=false;
        if(context===generation&&remove.isConnected)remove.disabled=operation.busy;
      }
    },'secondary small danger-action');
    remove.dataset.profileAvatarRemove='';info.append(remove);
  }
  details.append(avatar,file,info);
  const tools=text('div','','header-actions');
  tools.append(action('profiles.rename.title','edit-line',()=>modal('profiles.rename.title','profiles.rename.description',(parent,dialog)=>{
    let name;form(parent,dialog,f=>{
      name=input('text','name');name.value=profile.name;f.append(field('profiles.name',name));
    },async()=>{
      await rpc('/api/profile/rename',{
        new_name:name.value
      });await refreshProfile();
    });
  }),'secondary small'));
  if(profile.protected){
    const lock=action('profiles.lock.title','lock-line',()=>lockDialog(profile),'secondary small');
    lock.id='profile-lock-settings';tools.append(lock);
  }
  tools.append(action(profile.protected?'profiles.password.change_title':'profiles.protect.title','lock-line',()=>passwordDialog(profile),'secondary small'));
  const backup=action('backups.create.title','download-2-line',()=>openBackup(),'secondary small');
  backup.id='profile-backup-download';
  maintenanceNotice(tools);
  tools.append(backup);
  tools.append(action('backups.automatic.title','calendar-schedule-line',automaticDialog,'secondary small'));
  tools.append(action('profiles.delete.title','delete-bin-line',()=>deleteDialog(profile),'secondary small danger-action'));
  layout.append(details,tools);
  panel.append(heading,layout);
  if(profile.has_avatar){
    const url=await loadAvatar(profile);
    if(context!==generation)return;
    if(avatarUrl){
      URL.revokeObjectURL(avatarUrl);
      urls.delete(avatarUrl);
    }
    avatarUrl=url;
    setAvatar(avatar,profile,url);
    setAvatar($('definitive-profile-trigger'),profile,url);
  }
    else setAvatar($('definitive-profile-trigger'),profile);
  $('definitive-profile-trigger').title=profile.name;
  $('definitive-profile-trigger').setAttribute('aria-label',profile.name);
}
function lockDialog(profile){
  const context=generation,revision=native.revision;
  const dialog=modal('profiles.lock.title','profiles.lock.description',(parent,dialog)=>{
    let lock;
    form(parent,dialog,f=>{
      lock=input('number','lock_minutes');
      lock.min='5';lock.max='240';lock.step='1';
      lock.value=String(native.lock_minutes);
      lock.setAttribute('aria-describedby',dialog.getAttribute('aria-describedby'));
      f.append(field('profiles.lock.after',lock));
    },async()=>{
      if(context!==generation||native?.profile.id!==profile.id)throw fail('view.superseded');
      // valueAsNumber follows the native input's numeric semantics, including an
      // equivalent integer representation such as 1.5e2. Never truncate or clamp.
      const minutes=lock.valueAsNumber;
      if(!lock.validity.valid||!Number.isInteger(minutes)||minutes<5||minutes>240){
        lock.setAttribute('aria-invalid','true');lock.focus();
        throw localError(undefined,'validation.field_invalid');
      }
      const result=await rpc('/api/profile/lock-minutes',{
        lock_minutes:minutes,expected_revision:revision
      });
      if(!result.session_available){clearView();access(true);throw fail('engine.completed_no_session');}
      await refreshProfile();
    });
  });
  // Refresh replaces the trigger; return focus to its current instance after saving.
  dialog.addEventListener('close',()=>{
    if(context===generation)restoreFocus(()=>document.getElementById('profile-lock-settings'));
  });
}
function passwordDialog(profile){
  modal(profile.protected?'profiles.password.change_title':'profiles.protect.title',profile.protected?'profiles.password.change_description':'profiles.protect.description',(parent,dialog)=>{
    let old,password,validate;
    if(profile.protected)parent.append(text('p',I18n.present('profiles.password.old_backups'),'notice warning'));
    const controls=form(parent,dialog,f=>{
      if(profile.protected){
        old=input('password','old');old.autocomplete='current-password';f.append(field('profiles.password.current',old));
      }
      if(!profile.protected)f.append(text('p',I18n.present('profiles.password.old_backups'),'notice warning'));
      validate=passwordFields(f);password=f.querySelector('input[name=password]');
      if(profile.protected){
        f.classList.add('password-change-form');
        const safetyTip=f.querySelector(':scope > .small-text.muted');
        safetyTip.className='notice info';
        validate.recovery.classList.add('recovery-create');
      }
      f.append(validate.recovery);
    },async()=>{
      validate();
      await sensitive(profile.protected?'/api/profile/password':'/api/profile/protect',profile.protected?{
        current_password:old.value,new_password:password.value
      }:{
        new_password:password.value
      });
    },'profiles.password.confirm_change','checkbox-circle-line',true);
    if(profile.protected)controls.button.classList.remove('danger-action');
  });
}
function deleteDialog(profile){
  modal('profiles.delete.title','profiles.delete.description',(parent,dialog)=>{
    let name,password,consent;const controls=form(parent,dialog,f=>{
      f.append(text('p',I18n.present('profiles.delete.note',{
        name:profile.name
      }),'notice danger'));name=input('text','confirmation');consent=input('checkbox','consent');
      f.append(field('profiles.name',name));if(profile.protected){
        password=input('password','password');password.autocomplete='current-password';f.append(field('profiles.password.label',password));
      }
      f.append(field('transactions.delete.consent',consent));
    },async()=>{
      await sensitive('/api/profile/delete',{
        password:profile.protected?password.value:null,confirmation_name:name.value,consent:consent.checked
      });
    },'profiles.delete.title','delete-bin-line',true);
    controls.button.disabled=true;consent.addEventListener('change',()=>controls.button.disabled=!consent.checked);
  });
}
async function switchProfile(){
  if(operation.busy)return;
  if((hasPendingSettings()||hasPendingImport())&&!await confirmContextLoss())return;
  const previous=sessionId;
  if(previous)await rpc('/api/session/close',{
  });
  notifyInvalidation(previous);
  clearView();
  await bootstrap();
  access(true);
}
// Only a confirmed exit or its existing stop broadcast sets this transient intent.
// A late failed read after shutdown must not overwrite that acknowledged outcome.
let confirmedUserExit=false;
function showStopped(voluntary=false){
  confirmedUserExit=confirmedUserExit||voluntary;
  const title=I18n.present(confirmedUserExit?'app.exit.goodbye_title':'app.stopped');
  document.title='Pecunia - '+title.text;document.querySelector('title').lang=title.language;
  accessPage?.remove();
  accessPage=text('section','','profile-page profile-onboarding definitive-access definitive-stopped');
  accessPage.append(text('h1',title));
  if(confirmedUserExit)accessPage.append(text('p',I18n.present('app.exit.goodbye_text')));
  accessPage.append(text('p',I18n.present('app.open_from_launch_link'),'notice info'));
  document.body.append(accessPage);
}
function exitPecunia(){
  modal('app.exit.title',null,(parent,dialog)=>{
    form(parent,dialog,f=>{
      const warning=text('p',I18n.present('app.exit.note'),'notice warning');
      warning.id=dialog.getAttribute('aria-labelledby')+'-warning';dialog.setAttribute('aria-describedby',warning.id);f.append(warning);
    },async()=>{
      await rpc('/api/app/exit',{
      }, {
        publicCall:true
      });stoppedByUser();
    },'app.exit.title','close-line',true);
  });
}
// After the engine accepted a stop requested by the user (exit, or closing for the update installer): end this tab
// and tell the other tabs, exactly as the exit command always did.
function stoppedByUser(){
  finishStop(true);
  // Stop already revokes authority and clears state in every receiving tab; ordinary invalidation would reread.
  channel?.postMessage({kind:'stop',sender:nonce});
}
function finishStop(voluntary=false){
  if(stopped){
    if(voluntary&&!confirmedUserExit)showStopped(true);
    return;
  }
  // Mark terminal intent before closing dialogs or cancelling work, so their continuations cannot restart access.
  stopAuthority();
  Theme?.unbind();
  clearView({render:false});
  clearInterval(presenceTimer);
  showStopped(voluntary);
}
function header(){
  const avatar=text('button','·','definitive-avatar');
  avatar.id='definitive-profile-trigger';
  avatar.type='button';
  const menu=text('div','','definitive-profile-menu'),theme=text('div','','definitive-profile-menu definitive-theme');
  menu.id='definitive-profile-menu';
  theme.id='definitive-theme-menu';
  const trigger=text('button','','icon-button');
  trigger.type='button';
  I18n.applyAttribute(trigger,"title",'settings.appearance.theme');
  trigger.setAttribute('aria-label',trigger.title);
  I18n.applyHTML(trigger,remixIcon('sun-line'));
  const panels=[[trigger,theme],[avatar,menu]];
  let opened=null;
  function show(button=null){
    opened=button;
    for(const [control,panel] of panels){
      panel.hidden=button!==control;
      control.setAttribute('aria-expanded',String(!panel.hidden));
    }
  }
  for(const [button,panel] of panels){
    button.setAttribute('aria-controls',panel.id);
    button.addEventListener('click',()=>show(opened===button?null:button));
  }
  show();
  const modes=[];
  for(const mode of ['system','light','dark']){
    const button=action('settings.appearance.'+mode,'checkbox-circle-line',async()=>{
      try{
        await Theme.set(mode);show();trigger.focus();
      }catch(e){
        notifyError(e);
      }
    },'button-with-icon');
    theme.append(button);
    modes.push({
      mode,button
    });
  }
  const update=()=>{
    if(stopped)return;
    trigger.querySelector('use').setAttribute('href',document.documentElement.dataset.theme==='dark'?'/assets/moon-line.svg':'/assets/sun-line.svg');
    for(const {
      mode,button
    }
    of modes)button.setAttribute('aria-pressed',String(mode===Theme.preference));
  };
  update();
  new MutationObserver(update).observe(document.documentElement,{
    attributes:true,attributeFilter:['data-theme','data-theme-preference']
  });
  menu.append(action('profiles.switch','exchange-line',async()=>{
    show();try{
      await switchProfile();
    }catch(e){
      notifyError(e);
    }
  }),action('common.actions.edit','edit-line',()=>{
    show();setView('settings');$('definitive-profile')?.scrollIntoView({
      block:'start'
    });
  }),text('hr','','definitive-menu-separator'),action('updates.menu','refresh-line',()=>{
    // The menu item is hidden by show(): the dialog must remember the avatar as the control to return to.
    show();avatar.focus();openUpdates();
  }),action('about.menu','information-fill',()=>{
    show();avatar.focus();openAbout();
  }),action('app.exit.title','close-line',()=>{
    show();exitPecunia();
  }));
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&opened){
      const old=opened;show();old.focus();
    }
  });
  for(const event of ['click','focusin'])document.addEventListener(event,e=>{
    if(opened&&!panels.some(([b,p])=>b.contains(e.target)||p.contains(e.target)))show();
  });
  document.querySelector('.topline-controls').append(trigger,theme,avatar,menu);
}
// The native manager decides expiry using its monotonic clock. The client keeps
// the existing conservative admission-start estimate and also checks monotonic
// elapsed time: a delayed reply, clock rollback or suspended tab grants no grace.
const LOCK_WARNING_MS=60000;
let lockWarning=null;
function closeLockWarning(){
  const warning=lockWarning;
  lockWarning=null;
  if(warning?.dialog?.open)warning.dialog.close();
}
function warningCurrent(warning){
  return lockWarning===warning&&warning.session===sessionId&&warning.generation===generation
    &&warning.profile===native?.profile.id&&!stopped;
}
function lockRemaining(){
  return native.lock_minutes*60000-elapsed();
}
async function lockNow(warning){
  checkInactivity();
  if(!warningCurrent(warning))return;
  const sid=sessionId;
  // Revoke this view first. A late close reply must never affect a new session.
  clearView();notifyInvalidation(sid);access(true);
  const cleared=generation;
  try{await rpc('/api/session/close',{}, {sid});}
  catch(error){
    if(generation===cleared&&!sessionId&&!error.code?.startsWith('session.'))notifyError(error);
  }
}
async function continueSession(warning,event){
  if(!event.isTrusted||!warningCurrent(warning)||warning.continuing)return;
  checkInactivity();
  if(!warningCurrent(warning))return;
  warning.continuing=true;warning.button.disabled=true;
  warning.dialog.setAttribute('aria-busy','true');
  const started=Date.now(),sid=sessionId;
  try{
    // Same authenticated native activity endpoint; no retry or premature local
    // admission. Keep the original deadline running while both replies arrive.
    await rpc('/api/session/activity',{}, {sid});
    if(!warningCurrent(warning))return;
    const checked=await rpc('/api/state?year='+native.year,undefined,{sid});
    if(checked.state.profile.id!==warning.profile)throw fail('session.stale');
    if(!warningCurrent(warning))return;
    checkInactivity();
    if(!warningCurrent(warning))return;
    setAdmission(started);lastActivitySent=started;
    closeLockWarning();scheduleLock();
    channel?.postMessage({kind:'activity',sender:nonce,sid,at:started});
  }catch(error){
    if(warningCurrent(warning)){
      clearView();access(true);notifyError(error);
    }
  }
}
function showLockWarning(){
  const warning={session:sessionId,generation,profile:native.profile.id,dialog:null,continuing:false};
  lockWarning=warning;
  warning.dialog=modal('profiles.lock.warning_title','profiles.lock.warning_description',(parent,dialog)=>{
    dialog.id='session-lock-warning';dialog.setAttribute('role','alertdialog');
    I18n.applyText(dialog.querySelector('.dialog-context'),'profiles.profile');
    // The dialog announces its stable description once. The visible timer is
    // deliberately not a live region that interrupts the user every second.
    warning.remaining=text('p','','notice warning');
    warning.remaining.setAttribute('role','timer');warning.remaining.setAttribute('aria-live','off');
    // Hide only the visual updates. The static warning and native deadline remain.
    const countdown=text('label','','check-label');
    const showCountdown=document.createElement('input');
    showCountdown.type='checkbox';showCountdown.checked=true;showCountdown.id='session-show-countdown';
    const countdownLabel=text('span','');
    I18n.applyText(countdownLabel,'profiles.lock.show_countdown');
    showCountdown.addEventListener('change',()=>{warning.remaining.hidden=!showCountdown.checked;});
    countdown.append(showCountdown,countdownLabel);
    const buttons=text('div','','dialog-footer');
    const lock=action('profiles.lock.now','lock-line',()=>lockNow(warning));
    lock.id='session-lock-now';
    warning.button=action('profiles.lock.continue','checkbox-circle-line',event=>continueSession(warning,event),'primary');
    warning.button.id='session-continue';
    buttons.append(lock,warning.button);parent.append(warning.remaining,countdown,buttons);
  },{dismissible:false});
  warning.dialog.addEventListener('close',()=>{
    if(lockWarning===warning){lockWarning=null;checkInactivity();}
  });
  warning.button.focus();
}
function scheduleLock(){
  clearTimeout(lockTimer);
  if(!native?.profile.protected||!sessionId){closeLockWarning();return;}
  const remaining=lockRemaining();
  if(lockWarning){
    // Another tab or a previously admitted user operation may legitimately move
    // the native deadline. Merely rendering this warning never does so.
    if(remaining>LOCK_WARNING_MS){closeLockWarning();}
    else I18n.applyText(lockWarning.remaining,'profiles.lock.warning_remaining',{count:Math.max(0,Math.ceil(remaining/1000))});
  }
  lockTimer=setTimeout(checkInactivity,Math.max(0,lockWarning?Math.min(1000,remaining):remaining-LOCK_WARNING_MS));
}
function checkInactivity(){
  if(!sessionId||!native?.profile.protected)return;
  const remaining=lockRemaining();
  if(remaining<=0){
    clearView();access(true);
  }else{
    if(remaining<=LOCK_WARNING_MS&&!lockWarning)showLockWarning();
    scheduleLock();
  }
}
async function activity(event){
  if(!event.isTrusted||!sessionId||stopped)return;
  const previousWarning=lockWarning;
  checkInactivity();
  if(lockWarning){
    if(!previousWarning){event.preventDefault();event.stopPropagation();}
    return;
  }
  if(!sessionId||activityBusy||Date.now()-lastActivitySent<60000)return;
  activityBusy=true;
  const sid=sessionId,context=generation,started=Date.now();
  lastActivitySent=started;
  try{
    await rpc('/api/session/activity',{
    });
    if(sid===sessionId&&context===generation){
      setAdmission(started);
      scheduleLock();
      channel?.postMessage({
        kind:'activity',sender:nonce,sid,at:started
      });
    }
  }
    catch(e){
    if(sid===sessionId&&context===generation)notifyError(e);
  }finally{
    activityBusy=false;
  }
}
function answerSessionRequest(sender){
  checkInactivity();
  if(native?.profile&&sessionId&&credential(sessionId))channel?.postMessage({
    kind:'session',sender:nonce,target:sender,sid:sessionId,at:lastAdmission
  });
}
async function recoverSession(){
  const stored=readSessionReference(),context=generation;
  const route=location.hash.slice(1)||stored?.route||'dashboard';
  // Storage is only a candidate. The existing passive read must authorize it before unlock.
  if(typeof BroadcastChannel!=='function')return stored?resume(stored,route,context):false;
  channel?.close();
  channel=new BroadcastChannel('pecunia.runtime');
  let answer=null;
  channel.onmessage=event=>{
    const m=event.data;
    if(!m||m.sender===nonce)return;
    if(m.kind==='stop'){finishStop(true);return;}
    if(stopped)return;
    if(m.kind==='request'&&sessionId&&credential(sessionId)){
      // A simultaneous opener may ask before our first state read finishes.
      // Defer this same reply until native authorization, never share a provisional token.
      if(native?.profile)answerSessionRequest(m.sender);
      else if(pendingSessionRequests.size<32)pendingSessionRequests.add(m.sender);
    }
      else if(m.kind==='session'&&m.target===nonce&&credential(m.sid))answer?.(m);
    else if(m.kind==='invalidate'&&(!m.previous||m.previous===sessionId)){
      clearView();
      bootstrap().then(()=>access(true)).catch(runtimeStopped);
    }
      else if(m.kind==='files-replaced'){
      replaceImport(m.area,m.profile);
      replaceRestore(m.area);
    }
      else if(m.kind==='activity'&&m.sid===sessionId&&Number.isFinite(m.at)&&m.at<=Date.now()&&m.at>lastAdmission){
      setAdmission(m.at);
      scheduleLock();
    }
  };
  if(stored)return resume(stored,route,context);
  const m=await new Promise(resolve=>{
    const timeout=setTimeout(()=>{
      answer=null;resolve(null);
    },350);answer=value=>{
      clearTimeout(timeout);answer=null;resolve(value);
    };channel.postMessage({
      kind:'request',sender:nonce
    });
  });
  if(context!==generation||!m||!Number.isFinite(m.at)||m.at>Date.now())return false;
  return resume({session:m.sid,activity:m.at,profile:null},route,context);
}
async function resume(reference,route,context){
  if(context!==generation)return false;
  setSession(reference.session);
  setAdmission(reference.activity);
  try{
    await refresh(reference.profile);
    if(context!==generation||sessionId!==reference.session)return false;
    checkInactivity();
    if(!sessionId)return false;
    setActiveProfile(native.profile.id);
    renderSettings(true);
    await profileSettings();
    if(context!==generation||sessionId!==reference.session)return false;
    accessPage?.remove();
    document.body.classList.remove('definitive-locked');
    setView(route);
    return true;
  }catch{
    if(context===generation&&sessionId===reference.session)clearView();
    return false;
  }
}
async function startupAccess(){
  const entries=boot.profiles;
  if(entries.length===1&&entries[0].status==='available'&&entries[0].protected===false){
    const context=generation,started=Date.now();
    try{
      const result=await rpc('/api/public/open',{
        profile_id:entries[0].id,password:null,only_if_idle:true
      },{
        publicCall:true
      });
      if(context!==generation||stopped)return;
      if(result.access){
        await adopt(result.access,null,started,{
          invalidate:false
        });
        offerMaintenance();
        return;
      }
        // Another tab may have won the atomic admission. Recover its token, never reopen it.

      if(await recoverSession())return;
    }catch(error){
      if(context!==generation||stopped)return;
      access(false);
      accessPage.append(text('p',errorMessage(error,true),'notice warning'));
      return;
    }
  }
  access(false);
}
function initializeProfiles({
  clearViews
}) {
  onClear = clearViews;
  nonce = crypto.randomUUID();
  initializeAbout({
    // Closing for the installer loses unconfirmed work like the exit command, so it asks the same question first.
    beforeLeaving: async () => !(hasPendingSettings() || hasPendingImport()) || await confirmContextLoss(),
    afterLeaving: stoppedByUser
  });
}
function broadcastFiles(area) {
  channel?.postMessage({
    kind: 'files-replaced', sender: nonce, area, profile: native?.profile.id
  });
}
function stateLoaded() {
  automaticUpdateCheck();
  selectedId = native.profile.id;
  rememberSession(native.profile.id,lastAdmission);
  const waiting=[...pendingSessionRequests];pendingSessionRequests.clear();
  for(const sender of waiting)answerSessionRequest(sender);
  refreshMaintenanceNotice();
  scheduleLock();
}
function admitted(at) {
  setAdmission(at);
  scheduleLock();
}
function sessionLost() {
  if(stopped)return;
  clearView();
  access(true);
}
function runtimeStopped() {
  finishStop();
}
async function loseSession() {
  clearView();
  const context=generation;
  await bootstrap();
  if(context!==generation||sessionId)return;
  access(true);
}
async function profilesChanged() {
  await bootstrap();
  if (sessionId) await refreshProfile();
  else access(true);
}
async function startProfiles() {
  header();
  $('toggle-bulk').hidden = false;
  if (!hasInstance()) {
    finishStop();
    return;
  }
  presenceTimer = setInterval(() => {
    if (!stopped) rpc('/api/presence', {
    }, {
      publicCall: true
    }).catch(runtimeStopped);
  }, 60000);
  for (const event of ['pointerdown','keydown','wheel']) document.addEventListener(event, activity, {
    capture: true, passive: false
  });
  document.addEventListener('visibilitychange', () => {
    checkInactivity();
    if (document.visibilityState === 'visible' && sessionId) refresh().then(profileSettings).catch(sessionLost);
  });
  addEventListener('pageshow', checkInactivity);
  addEventListener('focus', checkInactivity);
  if (!await recoverSession()) await startupAccess();
}
export {
  passwordProblem, admitted, broadcastFiles, initializeProfiles, loseSession, profilesChanged, reconcileUncertain, runtimeStopped, sessionLost, startProfiles, stateLoaded
};
