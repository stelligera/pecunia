// About Pecunia and software updates: the two application dialogs of the profile menu.
// The engine decides everything about releases (pecunia/updates.py): this module shows its status, sends the
// user's explicit choices and never builds a URL, a file name or a path itself. Release notes are untrusted
// network text and are shown with textContent only.
import {I18n} from './i18n.js';
import {boot, bootstrap, rpc} from './api.js';
import {alertAt, action, displayText, fmtDate, modal, operation, remixIcon, saveDownload, text, toast} from './ui.js';

let checking=null,automaticRequested=false,cachedLicences=null,leaveForUpdate=async()=>false,finishForUpdate=()=>{};
const POLL_MS=500;

function initializeAbout({beforeLeaving,afterLeaving}){
  leaveForUpdate=beforeLeaving;finishForUpdate=afterLeaving;
}
function versionLabel(status){
  const about=boot?.about||{},version=status?.version||boot?.app_version||'';
  const portable=(status?.distribution||about.distribution)==='portable';
  return I18n.present(portable?'about.version_portable':'about.version',{version});
}
function section(parent,key){
  const block=text('section','','about-section');
  block.append(text('h3',I18n.present(key)));
  parent.append(block);return block;
}
function externalLink(href,key,icon){
  // Same native pattern as the sidebar's licence link: a new browsing context without opener or referrer.
  const link=text('a','','button-with-icon secondary about-link');
  link.href=href;link.target='_blank';link.rel='noopener noreferrer';
  I18n.applyHTML(link,remixIcon(icon));link.append(text('span',I18n.present(key)));
  return link;
}
function closeFooter(parent,dialog){
  const footer=text('div','','dialog-footer');
  footer.append(action('common.actions.close','close-line',()=>dialog.close(),'primary'));
  parent.append(footer);
}
function identityLogos(identity){
  for(const theme of ['light','dark']){
    const logo=text('img','','brand-logo brand-logo-'+theme);
    Object.assign(logo,{src:'/assets/logo-'+theme+'.svg',width:64,height:64,alt:''});identity.append(logo);
  }
}

// About

function openAbout(){
  modal('about.title',null,(parent,dialog)=>{
    dialog.classList.add('about-dialog');
    dialog.querySelector('.dialog-header > div').classList.add('sr-only');
    const identity=text('div','','about-identity');
    identityLogos(identity);
    const names=text('div','','about-names');
    names.append(text('p','Pecunia','about-wordmark'),text('p',versionLabel(null),'about-version'),
      text('p','© 2026 Flactarus','about-copyright'));
    const website=text('a','stelligera.eu');
    Object.assign(website,{href:boot.about.website_url,target:'_blank',rel:'noopener noreferrer'});
    const siteGroup=text('span','','about-site');siteGroup.append('\u00a0· ',website);
    names.querySelector('.about-copyright').append(siteGroup);
    const origin=text('p','','about-origin');
    const flag=text('img','','about-flag');Object.assign(flag,{src:'/assets/eu-flag.svg',width:24,height:16,alt:''});
    origin.append(flag,text('span',I18n.present('about.made_in_eu')));
    names.append(origin);identity.append(names);parent.append(identity);
    parent.append(text('hr','','about-separator'));
    const licence=section(parent,'about.licence.title');
    licence.querySelector('h3').append(text('span','GNU GPLv3+','about-licence-badge'));
    licence.append(text('p',I18n.present('about.licence.terms')),text('p',I18n.present('about.licence.warranty'),'muted'));
    const error=alertAt(licence);
    const buttons=text('div','','about-actions');
    buttons.append(action('about.licence.open','file-list-3-line',()=>openLicences(true,error)),
      action('about.licence.third_party','file-list-3-line',()=>openLicences(false,error)));
    licence.append(buttons);
    parent.append(text('hr','','about-separator'));
    const support=section(parent,'about.support.title');
    support.append(text('p',I18n.present('about.support.text')));
    const donation=boot?.about?.donation_url;
    // Without a link confirmed by the maintainer there is no button: never a placeholder address.
    if(typeof donation==='string'&&donation.startsWith('https://')){
      const row=text('div','','about-actions');row.append(externalLink(donation,'about.support.donate','hand-coin-line'));support.append(row);
    }
    support.append(text('p',I18n.present('about.support.optional'),'muted'));
    closeFooter(parent,dialog);
  },{context:'about.dialog_context'});
}
async function licenceDocuments(){
  if(!cachedLicences)cachedLicences=(await rpc('/api/public/licences',undefined,{publicCall:true})).documents;
  return cachedLicences;
}
async function openLicences(own,showError){
  if(operation.busy)return;
  let documents;
  try{
    showError('');documents=await licenceDocuments();
  }catch(error){
    showError(error);return;
  }
  modal(own?'about.licence.open':'about.licence.third_party',null,(parent,dialog)=>{
    dialog.classList.add('licence-dialog');
    const chosen=documents.filter(document=>own===(document.id==='pecunia'));
    const list=text('div','','licence-list');
    for(const document of chosen){
      // The texts are the original English notices: marked as English for assistive technologies.
      const body=text('pre',document.text,'licence-text');body.lang='en';body.tabIndex=0;
      if(own){
        body.setAttribute('aria-label',document.title);parent.append(body);continue;
      }
      // Native details/summary keep their keyboard and expanded state; the chevron only replaces the marker.
      const details=text('details','','licence-entry'),summary=text('summary');
      I18n.applyHTML(summary,remixIcon('arrow-right-s-line'));summary.append(text('span',document.title));
      summary.lang='en';details.append(summary,body);list.append(details);
    }
    if(!own)parent.append(list);
    closeFooter(parent,dialog);
  },{size:'medium',context:'about.dialog_context'});
}

// Updates

function check(automatic){
  // One request at a time from this tab; the engine also joins concurrent checks from other tabs.
  if(!checking)checking=rpc('/api/public/updates/check',{automatic},{publicCall:true})
    .then(result=>result.updates).finally(()=>{checking=null;});
  return checking;
}
// Called once per tab after the first profile view is shown: the engine decides whether today's attempt is due.
async function automaticUpdateCheck(){
  if(automaticRequested||!boot?.about?.update_check_automatic)return;
  automaticRequested=true;
  try{
    const status=await check(true);
    if(status.performed&&status.check?.status==='available'){
      toast(I18n.present('updates.notification',{version:status.check.version}),'info');
    }
  }catch{
    // An automatic check never interrupts the user: its failures are shown only in the dialog, on request.
  }
}
function publicationDate(value){
  if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(value)||value.startsWith('0000-'))return '';
  const instant=new Date(value);
  // Date can roll impossible days into the next month: require the original instant to round-trip exactly.
  if(!Number.isFinite(instant.getTime())||instant.toISOString()!==value.slice(0,-1)+'.000Z')return '';
  return fmtDate(value.slice(0,10));
}
function openUpdates(){
  let current=null,timer=null,delivered=null,closed=false;
  modal('updates.title',null,(parent,dialog)=>{
    dialog.classList.add('updates-dialog');
    const identity=text('div','','about-identity updates-identity');identityLogos(identity);
    const names=text('div','','about-names');
    // Labels in the first column, values in the second: the two versions line up whatever their length.
    const versions=text('dl','','updates-versions');
    const version=text('dd',boot?.app_version||I18n.present('updates.version.unavailable'),'updates-version');
    const latest=text('dd','','updates-latest-version');
    const latestValue=text('span',I18n.present('updates.version.unavailable'));
    const publication=text('span','','updates-publication-date');latest.append(latestValue,publication);
    versions.append(text('dt',I18n.present('updates.version.current')),version,
      text('dt',I18n.present('updates.version.latest')),latest);
    names.append(text('p','Pecunia','about-wordmark'),versions);identity.append(names);
    const status=text('div','','updates-status');status.setAttribute('role','status');status.setAttribute('aria-live','polite');
    const details=text('div','','updates-details');
    const error=alertAt(details);
    const preference=text('div','','updates-preference');
    const box=Object.assign(document.createElement('input'),{type:'checkbox',id:'updates-automatic'});
    box.checked=boot?.about?.update_check_automatic===true;
    const label=text('label','','check-label definitive-choice');label.htmlFor=box.id;
    label.append(box,text('span',I18n.present('updates.automatic.label')));
    const hint=text('p',I18n.present('updates.automatic.description'),'notice info');hint.id='updates-automatic-hint';
    box.setAttribute('aria-describedby',hint.id);
    preference.append(label,hint);
    parent.append(identity,status,details,preference);
    closeFooter(parent,dialog);
    box.addEventListener('change',async()=>{
      const wanted=box.checked;box.disabled=true;error('');
      try{
        const result=await rpc('/api/public/updates/preference',{automatic:wanted},{publicCall:true});
        boot.about.update_check_automatic=result.about.update_check_automatic;
      }catch(problem){
        error(problem);
        // A lost answer does not prove that nothing was saved: show what the engine now holds.
        await bootstrap().catch(()=>{});
      }finally{
        if(box.isConnected){box.checked=boot?.about?.update_check_automatic===true;box.disabled=false;}
      }
    });
    dialog.addEventListener('close',()=>{closed=true;clearTimeout(timer);});
    const render=next=>{
      if(closed||!next)return;
      clearTimeout(timer);timer=null;
      current=next;
      I18n.applyResolvedText(version,next.version||boot?.app_version||I18n.present('updates.version.unavailable'));
      status.replaceChildren();details.querySelectorAll(':scope > :not([role=alert])').forEach(node=>node.remove());
      const state=next.check?.status,job=next.download;
      // Current/failed checks carry no latest version: never derive one from the running version.
      let latestText=I18n.present('updates.version.unavailable');
      if(next.checking&&!job)latestText=I18n.present('updates.status.checking');
      else if(state==='available'&&next.check.version)latestText=next.check.version;
      else if(state==='current')latestText=I18n.present('updates.status.current');
      else if(state==='failed')latestText=I18n.present('updates.version.unverifiable');
      I18n.applyResolvedText(latestValue,latestText);
      const published=state==='available'&&next.check.version&&!(next.checking&&!job)?publicationDate(next.check.published_at):'';
      publication.textContent=published?' ('+published+')':'';
      if(next.checking&&!job){
        const bar=text('progress','','updates-activity');I18n.applyAttribute(bar,'aria-label','updates.status.checking');
        // The latest version already reads "Checking for updates…": the headline is announced, not shown twice.
        status.append(bar,text('p',I18n.present('updates.status.checking'),'updates-headline sr-only'));
        timer=setTimeout(poll,POLL_MS);return;
      }
      if(state==='current'){
        status.append(text('p',I18n.present('updates.status.current'),'updates-headline sr-only'));return;
      }
      if(state!=='available'){
        status.append(text('p',I18n.present('updates.status.failed'),'updates-headline sr-only'));
        if(next.check?.error_code){
          const failure=text('p',displayText({code:next.check.error_code}),state==='not_configured'?'muted':'notice danger');
          if(state!=='not_configured')failure.setAttribute('role','alert');status.append(failure);
        }
        if(state!=='not_configured'){
          const row=text('div','','about-actions');row.append(action('updates.retry','refresh-line',()=>manual()));details.append(row);
        }
        return;
      }
      status.append(text('p',I18n.present('updates.status.available'),'updates-headline sr-only'));
      const changelog=text('section','','updates-changelog');
      changelog.append(text('h3',I18n.present('updates.changelog.title')));
      if(next.check.notes){
        const notes=text('pre',next.check.notes,'release-notes');notes.lang='en';notes.tabIndex=0;
        notes.setAttribute('aria-label',I18n.present('updates.changelog.title').text);changelog.append(notes);
      }else changelog.append(text('p',I18n.present('updates.changelog.empty'),'muted'));
      if(/^https:\/\/github\.com\//.test(next.check.changelog_url||''))changelog.append(externalLink(next.check.changelog_url,'updates.changelog.full','arrow-right-up-line'));
      details.append(changelog);
      renderAction(next,job);
    };
    const renderAction=(next,job)=>{
      const block=text('div','','updates-action');details.append(block);
      if(!['portable','installed'].includes(next.distribution)){
        block.append(text('p',I18n.present('updates.unsupported_copy'),'notice info'));return;
      }
      const portable=next.distribution==='portable',offer=next.check.offer_id;
      // The engine never hands an installation for all users to an installer: the user runs it from the release page.
      if(!portable&&next.installation==='all-users'){
        block.append(text('p',I18n.present('updates.installed.shared'),'notice info'));return;
      }
      if(job?.state==='downloading'){
        const bar=text('progress','','updates-progress');bar.max=job.total;bar.value=job.received;
        I18n.applyAttribute(bar,'aria-label','updates.download.progress_label');
        const megabytes=value=>new Intl.NumberFormat(I18n.locale,{maximumFractionDigits:1}).format(value/1048576);
        block.append(bar,text('p',I18n.present('updates.download.progress',{received:megabytes(job.received),total:megabytes(job.total)}),'small-text muted'),
          action('updates.download.cancel','close-line',()=>send('/api/public/updates/cancel',offer)));
        timer=setTimeout(poll,POLL_MS);return;
      }
      if(job?.state==='failed')block.append(text('p',displayText({code:job.error_code}),'notice danger'));
      if(portable){
        block.append(text('p',I18n.present('updates.portable.instructions'),'notice info'));
        if(job?.state==='verified'){
          block.append(text('p',I18n.present('updates.download.verified'),'notice success'));
          block.append(action('updates.portable.download','download-2-line',()=>deliver(offer),'primary'));
          if(delivered!==offer){delivered=offer;deliver(offer);}
        }else block.append(action('updates.portable.download','download-2-line',()=>send('/api/public/updates/download',offer),'primary'));
        return;
      }
      if(job?.state==='verified'){
        block.append(text('p',I18n.present('updates.installed.consent'),'notice warning'),
          action('updates.installed.confirm','checkbox-circle-line',()=>install(offer),'primary'));
      }else block.append(action('updates.installed.update','download-2-line',()=>send('/api/public/updates/download',offer),'primary'));
    };
    const poll=async()=>{
      if(closed)return;
      try{render((await rpc('/api/public/updates',undefined,{publicCall:true})).updates);}catch(problem){error(problem);}
    };
    const send=async(path,offer)=>{
      if(operation.busy)return;
      error('');
      try{render((await rpc(path,{offer_id:offer},{publicCall:true})).updates);}catch(problem){error(problem);await poll();}
    };
    const deliver=async offer=>{
      error('');
      try{await saveDownload(await rpc('/api/public/updates/deliver',{offer_id:offer},{publicCall:true,download:'application/zip'}));}
      catch(problem){error(problem);}
    };
    const install=async offer=>{
      if(operation.busy||!await leaveForUpdate())return;
      operation.busy=true;error('');
      try{
        await rpc('/api/public/updates/install',{offer_id:offer,consent:true},{publicCall:true});
        finishForUpdate();
      }catch(problem){
        error(problem);await poll();
      }finally{operation.busy=false;}
    };
    const manual=async()=>{
      error('');
      render({...(current||{}),distribution:current?.distribution||boot?.about?.distribution,checking:true,download:null});
      try{render(await check(false));}catch(problem){error(problem);await poll();}
    };
    manual();
  },{context:'about.dialog_context'});
}
export {automaticUpdateCheck, initializeAbout, openAbout, openUpdates};
