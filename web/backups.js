import {
  I18n, t
}
from './i18n.js';
import {
  setDialogFocusReturn, concealPassword, errorMessage, displayText, action, check, download, field, fileDialog, fileError, footer, form, input, modal, notifyError, operation, pending, showProblem, text, toast
}
from './ui.js';
import {
  errorKey, errorText, fail, generation, message, rpc, sessionId
}
from './api.js';
import {
  native, refresh
}
from './state.js';
let restore=null,restoreEpoch=0,onProfilesChanged=async()=>{
},onLoseSession=async()=>{
};
const restoreDialogs=new Set();
// Confirmed automatic-backup failures whose own message tells the user what to change.
const specificAutoBackupFailures=new Set(['backup.collision','backup.destination_too_long']);
let offeredGeneration=-1;
function openMaintenance(){
  const owner=generation,sid=sessionId,profile=native?.profile.id;
  if(!sid||!profile)return;
  const current=()=>owner===generation&&sid===sessionId&&profile===native?.profile.id;
  const trigger=document.activeElement;
  const restoreFocus=()=>{
    if(!current())return;
    const original=trigger?.isConnected&&trigger!==document.body&&trigger.getClientRects().length?trigger:null;
    const backup=document.getElementById('profile-backup-download');
    (original||(backup?.getClientRects().length?backup:document.getElementById('definitive-profile-trigger')))?.focus();
  };
  let busy=false;
  const dialog=modal('backups.maintenance.title','backups.maintenance.description',(parent,dialog)=>{
    const status=text('p','','notice danger');status.hidden=true;status.setAttribute('role','alert');
    const cancel=action('backups.maintenance.later','close-line',()=>dialog.close());
    const apply=action('backups.maintenance.run','refresh-line',async()=>{
      if(busy||!current())return;
      busy=true;pending(dialog,true);status.hidden=true;
      I18n.applyResolvedText(status,I18n.present('backups.maintenance.running'));status.className='notice info';status.hidden=false;
      try{
        const response=await rpc('/api/profile/maintenance',{consent:true});
        if(!current())return;
        const result=response.result;
        const problemKey=result.outcome==='rejected'?'backups.maintenance.rejected':
          result.outcome==='postcondition_failed'?'backups.maintenance.verification_failed':'backups.maintenance.unverified';
        // A rejected maintenance did not run: an error. The other problems leave the outcome to be checked: a warning.
        const problemType=result.outcome==='rejected'?'error':'warning';
        if(!result.session_available){
          const losing=onLoseSession(),accessGeneration=generation;
          await losing;
          // Only the new access context may receive this catalogue-only outcome.
          // A later login/revocation must not receive the old operation's reply.
          if(generation===accessGeneration&&!sessionId)toast(I18n.present(problemKey),problemType,{persistent:true});
          return;
        }
        await refresh();
        if(!current())return;
        if(!['completed','not_needed'].includes(result.outcome)){
          I18n.applyResolvedText(status,I18n.present(problemKey));status.className='notice '+(problemType==='error'?'danger':'warning');return;
        }
        dialog.close();
        const completed=result.outcome==='completed';
        const completedDialog=modal(completed?'backups.maintenance.completed':'backups.maintenance.not_needed',null,(body,done)=>{
          // The outcome is a message box of its own type: success when maintenance ran, information when nothing had
          // to be done. It describes the dialog, as the plain description did.
          const outcome=text('p',I18n.present(completed?'backups.maintenance.success':'backups.maintenance.no_action'),'notice '+(completed?'success':'info'));
          outcome.id='maintenance-outcome-'+crypto.randomUUID();done.setAttribute('aria-describedby',outcome.id);
          const row=text('div','','dialog-footer');row.append(action('common.actions.close','close-line',()=>done.close(),'primary'));body.append(outcome,row);
        });
        setDialogFocusReturn(completedDialog,restoreFocus);
      }catch(problem){
        if(!current())return;
        // Never repeat an uncertain write. Reopening normally revalidates the profile.
        I18n.applyResolvedText(status,I18n.present('backups.maintenance.unverified'));status.className='notice warning';
        apply.disabled=true;
      }finally{
        busy=false;if(dialog.isConnected){pending(dialog,false);apply.disabled=true;}
      }
    },'primary');
    const row=text('div','','dialog-footer');row.append(cancel,apply);parent.append(status,row);
    // No form or implicit submit: Enter activates only the explicitly focused
    // native button. Initial focus stays on Later, so it cannot start a write.
  });
  setDialogFocusReturn(dialog,restoreFocus);
  dialog.querySelector('.dialog-footer .secondary').focus();
}
function offerMaintenance(){
  const sid=sessionId,owner=generation;
  if(!sid||offeredGeneration===owner||native?.journal_status!=='present')return;
  offeredGeneration=owner;
  const show=()=>{
    if(owner!==generation||sid!==sessionId||native?.journal_status!=='present')return;
    const active=document.querySelector('dialog[open]');
    if(active){active.addEventListener('close',()=>setTimeout(show,0),{once:true});return;}
    openMaintenance();
  };
  setTimeout(show,0); // Defer until access/recovery dialogs have finished their current task.
}
function maintenanceNotice(parent){
  const box=text('section');box.id='maintenance-backup-status';parent.append(box);
  refreshMaintenanceNotice(box); // The profile panel has not been attached yet.
}
function refreshMaintenanceNotice(box=document.getElementById('maintenance-backup-status')){
  if(!box)return;
  box.replaceChildren();box.hidden=native?.journal_status==='absent';
  if(box.hidden)return;
  box.append(text('p',I18n.present(native?.journal_status==='present'?'backups.maintenance.description':'backups.maintenance.unverified'),'notice warning'));
  if(native?.journal_status==='present')box.append(action('backups.maintenance.run','refresh-line',openMaintenance,'secondary small'));
}
function backupMessage(result){
  const {status,error_code,warnings}=result.backup;
  const keys={
    completed:'backups.automatic.status.completed',not_due:'backups.automatic.status.not_due',disabled:'backups.automatic.status.disabled',failed:'backups.automatic.status.failed',failed_unrecorded:'backups.automatic.status.unconfirmed',unconfirmed:'backups.automatic.status.unconfirmed',published_unrecorded:'backups.automatic.status.unrecorded'
  };
  const remaining=new Set(warnings),parts=[];
  // Retention messages assert that a new backup completed. Never use them for
  // an uncertain or unrecorded publication, even if a warning carries that code.
  if(status==='completed'&&(remaining.has('backup.retention_unconfirmed')||remaining.has('backup.retention_incomplete'))){
    const code=remaining.has('backup.retention_unconfirmed')?'backup.retention_unconfirmed':'backup.retention_incomplete';
    parts.push(I18n.present(errorKey(code)));
    remaining.delete('backup.retention_incomplete');remaining.delete('backup.retention_unconfirmed');
  }else if(status==='failed'&&specificAutoBackupFailures.has(error_code))parts.push(I18n.present(errorKey(error_code)));
  else parts.push(I18n.present(keys[status]||'backups.automatic.status.unconfirmed'));
  if(remaining.size)parts.push(I18n.present('backups.automatic.status.warnings'));
  if(!result.session_available)parts.push(I18n.present('errors.session.unavailable'));
  return I18n.join(parts,' ');
}
function backupNoticeType(result){
  const {status,warnings}=result.backup;
  // A failed backup is an error; an unconfirmed outcome is not a failure and needs attention: a warning, like the
  // other uncertain and unrecorded outcomes below.
  if(['failed','failed_unrecorded'].includes(status))return 'error';
  if(!result.session_available)return 'warning';
  if(status==='completed'&&!warnings.length)return 'success';
  return ['disabled','not_due'].includes(status)&&!warnings.length?'info':'warning';
}
function automaticDialog(){
  const saved=native.backup_settings;
  modal('backups.automatic.title','backups.automatic.description',(parent,dialog)=>{
    let enabled,frequency,copies,folder;form(parent,dialog,f=>{
      const last=saved.last_success_at?new Intl.DateTimeFormat(I18n.locale,{
        dateStyle:'medium',timeStyle:'short'
      }).format(new Date(saved.last_success_at)):null;
      f.append(text('p',last?I18n.present('backups.automatic.last_success',{
        date:last
      }):I18n.present('backups.automatic.no_success'),last?'small-text muted':'notice info'));
      // Only confirmed failed attempts persist last_error_code. Retention warnings
      // belong to the current run result and are not retained by the engine.
      if(saved.last_error_code)f.append(text('p',specificAutoBackupFailures.has(saved.last_error_code)?displayText({code:saved.last_error_code}):I18n.present('backups.automatic.status.failed'),'notice warning'));
      enabled=input('checkbox','automatic',false);
      enabled.checked=saved.auto_enabled;
      frequency=document.createElement('select');
      frequency.name='frequency';
      for(const v of ['daily','weekly','monthly'])frequency.add(I18n.option('backups.automatic.frequencies.'+v,v));
      frequency.value=saved.frequency;
      copies=input('number','copies');Object.assign(copies,{
        min:'1',max:'30',value:String(saved.copies)
      });folder=input('text','folder',false);folder.value=saved.folder||'';
      const options=text('div','','definitive-form definitive-backup-options'),schedule=text('div','','form-grid');
      const explanation=text('p','','small-text muted backup-default-folder'),resolved=I18n.present('backups.automatic.default_folder'),copy=resolved.text;
      explanation.lang=resolved.language;
      // Style only the existing localised path example; never interpret translated HTML.
      const path=copy.match(/%LOCALAPPDATA%\\Pecunia\\backups\\\[[^\]]+\]\\/);
      if(path){
        explanation.append(document.createTextNode(copy.slice(0,path.index)),text('code',path[0]),document.createTextNode(copy.slice(path.index+path[0].length)));
      }else explanation.textContent=copy;
      schedule.append(field('backups.automatic.frequency',frequency),field('backups.automatic.copies',copies));
      options.append(schedule,field('backups.automatic.folder',folder),explanation);
      const advice=text('p',I18n.present('backups.automatic.other_device'),'notice warning');
      const update=()=>{options.hidden=!enabled.checked;advice.hidden=!enabled.checked;};
      enabled.addEventListener('change',update);update();f.append(field('backups.automatic.title',enabled),advice,options);
    },async()=>{
      const result=await rpc('/api/backups/settings',{
        auto_enabled:enabled.checked,frequency:frequency.value,copies:Number(copies.value),folder:folder.value||null
      });if(!result.session_available){
        await onLoseSession();throw fail('engine.completed_no_session');
      }
      await onProfilesChanged();
    });
  },{
    size:'medium'
  });
}
function openBackup(){
  const owner=generation,sid=sessionId;
  fileDialog('backups.create.title','backups.create.description',(parent,dialog)=>{
    parent.append(text('p',I18n.present(native.profile.protected?'backups.create.password_kept':'backups.create.unencrypted_warning'),'notice warning'));
        const status=text('p','','notice danger');status.hidden=true;status.setAttribute('role','alert');parent.append(status);
        footer(parent,dialog,'backups.create.title',async()=>{
      if(operation.filesBusy)return;operation.filesBusy=true;pending(dialog,true);
          try{
        const result=await download('/api/backups/download',{
        },'application/octet-stream');
        if(owner===generation&&sid===sessionId&&result.warnings&&result.warnings!=='[]')toast(I18n.present('backups.automatic.status.warnings'),'warning',{persistent:true});
        dialog.close();
      }
          catch(problem){
        showProblem(dialog,status,problem);
      }
          finally{
        operation.filesBusy=false;if(dialog.isConnected)pending(dialog,false);
      }
    },'download-2-line');
  });
}
function openRestore(){
  const owner={
    generation:generation,epoch:++restoreEpoch
  };
  const currentRestore=()=>{
    if(owner.generation!==generation||owner.epoch!==restoreEpoch)throw fileError('view.superseded');
  };
  let version=0;
  restore=null;
  const restoreDialog=fileDialog('backups.restore.title','backups.restore.intro',(parent,dialog)=>{
    const input=Object.assign(document.createElement('input'),{
      type:'file',accept:'.pecunia',name:'backup_file'
    }),details=text('section','','definitive-form');details.hidden=true;
        const name=Object.assign(document.createElement('input'),{
      type:'text',name:'restore_name'
    }),password=Object.assign(document.createElement('input'),{
      type:'password',name:'restore_password',autocomplete:'current-password'
    });
        const identity=text('div','','notice info'),passwordLabel=field('backups.restore.password',password),consent=check('backups.restore.consent','restore_consent');
        details.append(identity,field('profiles.name',name),passwordLabel,text('p',I18n.present('backups.restore.metadata_only'),'notice warning'),text('p',I18n.present('backups.restore.automatic_off'),'notice info'),consent.label);
        const status=text('p','','notice danger');status.hidden=true;status.setAttribute('role','alert');parent.append(field('backups.restore.action',input),details,status);
        const submit=footer(parent,dialog,'backups.restore.title',async()=>{
      if(operation.filesBusy||!restore||!consent.input.checked||!name.value)return;currentRestore();operation.filesBusy=true;pending(dialog,true);const saved=restore;
          try{
        const result=await rpc('/api/public/backups/restore',{
          upload_id:saved.upload_id,name:name.value,password:saved.inspection.protected?password.value:null
        },{
          publicCall:true
        });concealPassword(password,true);currentRestore();
            if(!result.upload_available)restore=null;
            if(result.outcome==='completed'){
          await onProfilesChanged();toast(I18n.present('backups.restore.done'),'success');if(dialog.isConnected)dialog.close();
        }
            else {
          await onProfilesChanged();I18n.applyResolvedText(status,result.outcome==='unconfirmed'?I18n.present('errors.engine.uncertain'):displayText({
            code:result.error_code
          }));status.hidden=false;
        }
      }catch(problem){
        // A newer library or restore dialog owns the screen: this late failure must not touch it.
        if(owner.generation!==generation||owner.epoch!==restoreEpoch)return;
        restore=null;
        if(problem.code==='view.superseded')return;
        // The restore may have completed: reread the profile list once and never resend the restore.
        await onProfilesChanged().catch(readProblem=>{
          if(readProblem.code!=='view.superseded')notifyError(readProblem);
        });
        if(dialog.isConnected){
          I18n.applyResolvedText(status,errorMessage(problem,true));
          status.hidden=false;
        }else notifyError(problem);
      }
          finally{
        operation.filesBusy=false;concealPassword(password,true);if(dialog.isConnected){
          pending(dialog,false);update();
        }
      }
    });
        const update=()=>submit.disabled=operation.filesBusy||!restore||!consent.input.checked||!name.value;
        submit.disabled=true;
        consent.input.addEventListener('change',update);
        name.addEventListener('input',update);
        input.addEventListener('change',async()=>{
      const file=input.files[0];if(!file)return;const attempt=++version;restore=null;consent.input.checked=false;concealPassword(password,true);details.hidden=true;status.hidden=true;update();
          try{
        if(file.size>8*1024**3)throw fileError('files.backup_limit');const result=await rpc('/api/public/backups/inspect',undefined,{
          publicCall:true,file
        });currentRestore();if(attempt!==version||!dialog.isConnected)return;
            restore=result;
            broadcast('restore');
            identity.replaceChildren(text('p',result.inspection.name),text('p',I18n.join([result.inspection.currency_code,I18n.present(result.inspection.protected?'profiles.protection.protected':'profiles.protection.unprotected')],' · ')));
            name.value=result.inspection.suggested_name;
            passwordLabel.hidden=!result.inspection.protected;
            details.hidden=false;
      }catch(problem){
        if(dialog.isConnected&&attempt===version){
          I18n.applyResolvedText(status,errorMessage(problem,true));status.hidden=false;
        }
      }
          finally{
        input.value='';update();
      }
    });
        dialog.addEventListener('close',()=>{
      version++;if(owner.epoch===restoreEpoch)restore=null;concealPassword(password,true);
    });
  },'medium');
  // Restore-slot replacement must close this area's live dialogs, including
  // those opened before another tab inspected a newer archive.
  restoreDialogs.add(restoreDialog);
  restoreDialog.addEventListener('close',()=>restoreDialogs.delete(restoreDialog));
}
let broadcast = () => {
};
function initializeBackups({
  profilesChanged, loseSession, broadcastFile
}) {
  onProfilesChanged = profilesChanged;
  onLoseSession = loseSession;
  broadcast = broadcastFile;
}
function clearBackups() {
  restoreEpoch++;
  restore = null;
  for (const dialog of [...restoreDialogs]) dialog.close();
}
function replaceRestore(area) {
  if (area === 'restore') clearBackups();
}
export {
  maintenanceNotice, offerMaintenance, refreshMaintenanceNotice,
  automaticDialog, backupNoticeType, backupMessage, clearBackups, initializeBackups, openBackup, openRestore, replaceRestore
};
