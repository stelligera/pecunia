/* Device-local appearance; no financial state. Initialization is explicit. */
export function createTheme({
  preference:initial='system',savePreference,root=document.documentElement,media=globalThis.matchMedia?.('(prefers-color-scheme: dark)')||null
}) {
  const modes=["light","dark","system"];
  let preference=modes.includes(initial)?initial:"system",storageAvailable=true,binding=null;
  function writeText(element,property,value){
    const shown=value&&typeof value==='object'?value:{text:value};
    if(property==='textContent'||property==='title')element[property]=shown.text;
    else element.setAttribute(property,shown.text);
    if(shown.language)element.setAttribute('lang',shown.language);
    else element.removeAttribute?.('lang');
  }
  function render() {
    const theme=preference === "system" ? (media?.matches ? "dark" : "light") : preference;
    if(root.dataset.theme!==theme){
      root.dataset.theme=theme;
      // A global palette must change as one frame: interpolated foregrounds and surfaces can lose contrast.
      // Finish only native colour transitions; dialog motion and later hover/focus transitions keep their timing.
      for(const animation of root.getAnimations({subtree:true})){
        if(animation instanceof CSSTransition&&/(color|fill|stroke)$/.test(animation.transitionProperty))animation.finish();
      }
    }
    root.dataset.themePreference = preference;
    if (binding) {
      binding.select.value = preference;
      binding.notice.hidden = storageAvailable;
      writeText(binding.notice,"textContent",storageAvailable?"":binding.translate("settings.appearance.not_stored"));
      if (binding.toggle) {
        const dark = root.dataset.theme === "dark";
        const action = binding.translate(dark ? "settings.appearance.switch_to_light" : "settings.appearance.switch_to_dark");
        binding.toggle.querySelector("use").setAttribute("href", dark ? "/assets/moon-line.svg" : "/assets/sun-line.svg");
        writeText(binding.toggle,"aria-label",action);
        writeText(binding.toggle,"title",action);
        binding.toggle.hidden = false;
      }
    }
  }
  render();
  function set(value) {
    if (!modes.includes(value)) throw new TypeError("Unsupported appearance preference");
    return savePreference({
      theme:value
    }).then(saved=>{
      preference=saved.theme;render();
    });
  }
  const systemChanged = () => {
    if (preference === "system") render();
  };
  if (media?.addEventListener) media.addEventListener("change", systemChanged);
  else if (media?.addListener) media.addListener(systemChanged);
  function bind(select, notice, translate, toggle = null, translateError=error=>error.message) {
    if (binding?.select === select && binding.toggle === toggle) return;
    if (binding) {
      binding.select.removeEventListener("change", binding.listener);
      binding.toggle?.removeEventListener("click", binding.toggleListener);
    }
    const report=error=>{
      if(binding?.select!==select)return;
      if(modes.includes(error.preferences?.theme))preference=error.preferences.theme;
      render();
      writeText(notice,"textContent",translateError(error));
      notice.hidden=false;
    };
    const listener = () => {
      const saved=set(select.value);
      saved?.catch(report);
    };
    const toggleListener = () => {
      const saved=set(root.dataset.theme === "dark" ? "light" : "dark");
      saved?.catch(report);
    };
    binding = {
      select, notice, translate, listener, toggle, toggleListener
    };
    select.addEventListener("change", listener);
    toggle?.addEventListener("click", toggleListener);
    render();
  }
  // The terminal document still follows System, but its operational controls no longer need rendering or input.
  function unbind() {
    binding?.select.removeEventListener("change",binding.listener);
    binding?.toggle?.removeEventListener("click",binding.toggleListener);
    binding=null;
  }
  return Object.freeze({
    set, bind, unbind, get preference() {
      return preference;
    }
  });
}
export let Theme;
export function initializeTheme(options){
  Theme=createTheme(options);
  return Theme;
}
