'use strict';
// Supervisor fault injection only. This file is never part of ordinary GUI discovery.
const {test}=require('node:test');
test('Synthetic completed checkpoint',()=>{});
test('Synthetic owned child blocks after partial progress',async()=>{
  require('node:child_process').spawn(process.execPath,['-e','setInterval(()=>{},1000)'],{stdio:'ignore'});
  await new Promise(()=>{});
});
