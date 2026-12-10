/* Manual preview of the final frontend, backed by a fresh synthetic engine.
 * No fake HTTP server and no test/legacy assets are exposed to the browser.
 */
'use strict';
const {join}=require('node:path');
const {start,artifactDirectory}=require('./gui_preview/runtime.cjs');

async function main(){
  // Languages come from the registry (web/locales/languages.json), never from a second list.
  const registry=JSON.parse(require('node:fs').readFileSync(join(__dirname,'../web/locales/languages.json'),'utf8'));
  const codes=registry.languages.map(entry=>entry.code);
  const [scenario='plain',language=registry.default,...extra]=process.argv.slice(2);
  if(extra.length||!['plain','empty','protected','multiple','products'].includes(scenario)||!codes.includes(language)){
    throw Error('Usage: node tests/gui_preview_server.cjs [plain|empty|protected|multiple|products] ['+codes.join('|')+']');
  }
  const directory=join(artifactDirectory('manual-preview'),'private');
  const runtime=await start({scenario,language,directory});
  let stopping;
  const stop=()=>{stopping??=runtime.stop();return stopping;};
  for(const signal of ['SIGINT','SIGTERM'])process.once(signal,()=>{stop().catch(error=>{console.error(error.message);process.exitCode=1;});});
  // A local, single-use launch link, printed only to the developer's terminal.
  // Never copy it into evidence or publish the synthetic private directory.
  process.stdout.write(runtime.url+'\n');
}
if(require.main===module)main().catch(error=>{console.error(error.message);process.exitCode=1;});
