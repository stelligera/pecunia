'use strict';
// Native Node test stream, persisted synchronously so an external Job termination cannot erase earlier events.
const fs=require('node:fs'),path=require('node:path');
const {run}=require('node:test'),{tap}=require('node:test/reporters');
const {describeFailure}=require('./gui_preview/cleanup.cjs');
const directory=process.argv[2],selection=JSON.parse(fs.readFileSync(path.join(directory,'selection.json'),'utf8'));
const events=fs.openSync(path.join(directory,'events.jsonl'),'wx');
const output=fs.openSync(path.join(directory,'stdout.log'),'wx');
const errors=fs.openSync(path.join(directory,'stderr.log'),'wx');
process.stderr.write=chunk=>{fs.writeSync(errors,chunk);return true;};
const controller=new AbortController();let aborted=false,completed=0,failed=0,summary=null;
const append=value=>fs.writeSync(events,JSON.stringify(value)+'\n');
const timer=setInterval(()=>{
  if(!aborted&&fs.existsSync(path.join(directory,'stop'))){
    aborted=true;append({type:'supervisor:abort',at:Date.now()});controller.abort();
  }
},100);
const stream=run({files:selection.files,concurrency:1,timeout:selection.test_ms,signal:controller.signal,
 ...(selection.pattern?{testNamePatterns:[selection.pattern]}:{})});
stream.on('data',event=>{
  const data=event.data||{};
  const isCase=['test:pass','test:fail'].includes(event.type)&&data.details?.type==='test'&&
    !selection.files.some(file=>data.name===file||data.name===path.basename(file));
  if(isCase&&!data.skip&&!data.todo){completed++;if(event.type==='test:fail')failed++;}
  if(event.type==='test:summary')summary={success:data.success,counts:data.counts};
  append({type:event.type,at:Date.now(),name:data.name,nesting:data.nesting,skip:data.skip,todo:data.todo,
    file:data.file,line:data.line,is_case:isCase,summary:event.type==='test:summary'?summary:undefined});
  if(data.details?.error)append({type:'runner:error',at:Date.now(),name:data.name,error:describeFailure(data.details.error)});
});
stream.compose(tap).on('data',chunk=>fs.writeSync(output,chunk));
stream.on('end',()=>{
  clearInterval(timer);
  const status=aborted?'ABORTED':failed||summary?.success===false?'FAIL':completed?'PASS':'NOT-RUN';
  append({type:'runner:complete',at:Date.now(),status,completed,failed,summary});
  process.exitCode=status==='PASS'?0:status==='NOT-RUN'?3:1;
});
