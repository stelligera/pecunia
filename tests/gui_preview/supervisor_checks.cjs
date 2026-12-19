'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict');
const path=require('node:path'),{spawnSync}=require('node:child_process');
test('Windows supervisor preserves partial evidence and collects only its owned Job',()=>{
 const child=spawnSync(path.resolve('.venv/Scripts/python.exe'),['-B','-E','-s','-m','unittest','tests.test_gui_supervisor','-v'],
  {encoding:'utf8',timeout:15000,windowsHide:true});
 process.stdout.write(child.stdout||'');process.stderr.write(child.stderr||'');
 assert.equal(child.error,undefined);assert.equal(child.status,0);
});
