import {localError,
  $, bindUiEvents, clearSharedView, esc, fillProductSelect, fillSelect, initializeUI, monetary, monthNames, productFor, productGroupLabel, setMonetaryContext, text, toast, updatePageTitle
}
from './ui.js';
import {
  I18n, initializeI18n, languageRegistry, t
}
from './i18n.js';
import {
  UNGROUPED_SCOPE, activeProfile, initializeState, state
}
from './state.js';
import {
  admitInstance, initializeTransport, savePreferences
}
from './api.js';
import {
  admitted, broadcastFiles, initializeProfiles, loseSession, profilesChanged, reconcileUncertain, runtimeStopped, sessionLost, startProfiles, stateLoaded
}
from './profiles.js';
import {
  bindDashboardEvents, query, renderAnnualChoices, renderBalances, renderDashboard
}
from './dashboard.js';
import {
  bindExportsEvents
}
from './exports.js';
import {
  bindImportsEvents, bindModelEditorFields, clearImports, initializeImports, leaveModelContext, renderImportModels, stateChanged, updateImportProduct
}
from './imports.js';
import {
  bindPlansEvents, clearPlans, renderPlans
}
from './plans.js';
import {
  bindSettingsEvents, clearSettings, persistSettings, renderSettings, updateSettingsStatus
}
from './settings.js';
import {
  bindTransactionsEvents, clearBulkSelection, clearTransactions, renderTransactions
}
from './transactions.js';
import {
  clearBackups, initializeBackups
}
from './backups.js';
import {
  initializeTheme
}
from './theme.js';
function renderState(next){
  clearBulkSelection(false);
  setMonetaryContext(next.money);
  I18n.applyResolvedText($("import-currency-note"),I18n.present("imports.currency_context",{
    currency:monetary.currency_code
  }));
  if($("include-planned").checked&&!state.capabilities?.planning){
    $("include-planned").checked=false;
    throw localError(undefined,"plans.restart_required");
  }
  const profileName=state.profiles.find(p=>p.id===activeProfile)?.name;
  I18n.applyResolvedText($("profile-heading"),I18n.present("app.heading_with_year",{
    year:next.report.year
  }));
  I18n.applyResolvedText($("dashboard-greeting"),profileName?I18n.present("dashboard.greeting_with_name",{
    name:(profileName)
  }):I18n.present("dashboard.greeting"));
  renderImportModels();
  $("nav-count").textContent=state.rows.length;
  fillSelect("filter-account",state.config.accounts,I18n.present("dashboard.filters.all_products"));
  fillSelect("filter-category",state.config.categories,I18n.present("dashboard.filters.all_categories"));
  fillProductSelect("import-account");
  updateImportProduct();
  fillSelect("edit-account",state.config.accounts);
  fillSelect("edit-category",state.config.categories,I18n.present("categories.uncategorised"));
  const annualChoice=$("annual-account").value;
  const groupChoice=next.native.group_id??"";
  const hasUngrouped=state.config.products.some(product=>product.group_id===null);
  I18n.applyHTML($("dashboard-group"),I18n.optionHTML("dashboard.scope.all_groups","")+(state.config.product_groups||[]).map(g=>`<option value="${esc(g.id)}">${esc(g.name)}</option>`).join("")+
    (hasUngrouped?I18n.optionHTML("products.groups.ungrouped",UNGROUPED_SCOPE):""));
  $("dashboard-group").value=groupChoice;
  renderAnnualChoices(annualChoice);
  const today=new Date(), currentYear=String(today.getFullYear());
  const years=[...new Set([currentYear,String(state.report.year),...state.rows.map(r=>r.date.slice(0,4)),...(state.planned||[]).map(r=>r.date.slice(0,4)),...Array.from({
    length:5
  },(_,i)=>String(today.getFullYear()+i+1))])].sort().reverse();
  I18n.applyHTML($("dashboard-year"),years.map(y=>`<option value="${y}">${y}</option>`).join(""));
  $("dashboard-year").value=String(state.report.year);
  const old=$("dashboard-month").value, year=$("dashboard-year").value;
  const months=monthNames.map((name,i)=>({
    key:`${year}-${String(i+1).padStart(2,"0")}`,name
  }));
  $("dashboard-month").replaceChildren(I18n.option('dashboard.filters.full_year','all'),...months.map(month=>{
    const option=new Option(month.name.text,month.key);option.lang=month.name.language;return option;
  }));
  $("dashboard-month").value=old&&[...$("dashboard-month").options].some(o=>o.value===old)?old:(year===currentYear?`${year}-${String(today.getMonth()+1).padStart(2,"0")}`:"all");
  renderDashboard();
  renderTransactions();
  renderBalances();
  renderPlans();
  updatePageTitle();
}
function navigate(name, previous) {
  if (name !== previous) leaveModelContext();
  if (name !== 'transactions') clearBulkSelection();
  if (name === 'settings') renderSettings();
  updateSettingsStatus();
  if (name === 'transactions') renderTransactions();
}
function clearViews() {
  clearTransactions();
  clearPlans();
  clearSettings();
  clearImports();
  clearBackups();
  clearSharedView();
}
const localResource = path => fetch(path, {
  cache: 'no-store', credentials: 'omit', redirect: 'error'
});
async function start() {
  // The language registry is the only list of languages (also before admission). Without it no language is
  // known: the start stops and the English emergency notice below is shown.
  const registryResponse = await localResource('/locales/languages.json');
  if (!registryResponse.ok) throw Error('language_registry_unavailable');
  // Validated here (structure and real Intl support of every locale) before any catalogue is fetched; the raw
  // data is what initializeI18n validates again.
  const registryData = await registryResponse.json(), languages = languageRegistry(registryData);
  const catalogs = {
  }, catalogIssues = [];
  for (const {code} of languages.languages) {
    try {
      const response = await localResource('/locales/' + code + '.json');
      if (!response.ok) throw Error('catalog_unavailable');
      catalogs[code] = await response.json();
    } catch {
      catalogIssues.push({
        language: code, key: '', reason: 'catalog_unavailable'
      });
    }
  }
  // Until the saved preference is known the browser's language is shown, as without a saved choice.
  initializeI18n({
    catalogs, languages: registryData, preference: 'system', savePreference: savePreferences, catalogIssues
  });
  initializeTransport({
    onSessionLost: sessionLost, onStopped: runtimeStopped, onAdmission: admitted
  });
  const bootstrap = await admitInstance();
  $('app-version').textContent = typeof bootstrap?.app_version === 'string' ? ' · ' + bootstrap.app_version : '';
  initializeI18n({
    catalogs, languages: registryData, preference: bootstrap?.preferences.language || 'system', savePreference: savePreferences, catalogIssues
  });
  initializeTheme({
    preference: bootstrap?.preferences.theme || 'system', savePreference: savePreferences
  });
  I18n.apply();
  initializeUI({
    navigate, uncertain: reconcileUncertain, sessionUnavailable: loseSession
  });
  initializeProfiles({
    clearViews
  });
  initializeState({
    onRefresh: renderState, onLoaded: () => {
      stateChanged(); stateLoaded();
    }, onLost: loseSession, onNotice: toast, queryState: query
  });
  initializeImports({
    saveModels: extra => persistSettings('models',extra), updateStatus: updateSettingsStatus, broadcastFile: broadcastFiles
  });
  initializeBackups({
    profilesChanged, loseSession, broadcastFile: broadcastFiles
  });
  bindUiEvents();
  bindSettingsEvents();
  bindDashboardEvents();
  bindTransactionsEvents();
  bindPlansEvents();
  bindImportsEvents();
  bindExportsEvents();
  bindModelEditorFields();
  await startProfiles();
}
// The static startup notice of index.html stays until the start ends with a state on screen: the application, an
// access or stopped page, or the emergency notice below. It is removed only then, never on a timer, so a start that
// keeps waiting still shows it; once removed it cannot reappear when a later lock empties the page.
const removeStartupNotice = () => $('startup-notice')?.remove();
start().then(removeStartupNotice, () => {
  document.body.classList.add('definitive-locked');
  // Without catalogues no language is known: the English emergency text is
  // marked as English so assistive technologies read it correctly.
  const translated = I18n?.has('app.open_from_launch_link');
  const notice = text('p', translated ? I18n.present('app.open_from_launch_link') : 'Open Pecunia from the application’s launch link to continue.', 'notice danger');
  if (!translated) notice.lang = 'en';
  notice.setAttribute('role', 'alert'); document.body.append(notice);
  removeStartupNotice();
});
