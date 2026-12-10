"use strict";
const assert=require('node:assert/strict');
const {test}=require('node:test');
let nativeModel,displayCell,files;
require('node:test').before(async()=>{files=(await require('./gui_preview/unit.cjs').load()).imports;({nativeModel,displayCell}=files);});
const model=()=>({id:'a'.repeat(32),format_version:1,name:'Synthetic',columns:{date:' Date ',amount:'Amount'},description_headers:['Description',' Other '],currency_headers:['Currency'],sheet_names:[' Sheet '],header_row:1,amount_mode:'signed',delimiter:';',decimal:'dot',date_format:'ymd',product_type:'checking'});
const plain=value=>JSON.parse(JSON.stringify(value));

test('Native model shape preserves exact options without GUI-only or portable identities',()=>{
 const value=model(),native=plain(nativeModel(value));
 assert.equal(native.id,value.id);
 assert.equal(native.format_version,undefined);
 assert.deepEqual(native.columns,value.columns);
 assert.deepEqual(native.sheet_names,value.sheet_names);
 assert.deepEqual(native.description_headers,value.description_headers);
 const portable=plain(nativeModel(value,{portable:true}));assert.equal(portable.id,undefined);assert.equal(portable.format_version,undefined);delete native.id;assert.deepEqual(portable,native);
});
test('Unsaved IDs are not native IDs and outbound extraction does not mutate drafts',()=>{
 const value=model();
 value.id='new_model_1';
 const saved=structuredClone(value),native=nativeModel(value);
 assert.equal(native.id,undefined);
 native.columns.amount='Different';
 assert.deepEqual(value,saved);
});
test('Inspection display preserves OOXML numeric text and untrusted literal strings',()=>{
 for(const [value,want] of [[null,''],[{type:'number',text:'123.45'},'123.45'],[{type:'datetime',text:'2026-11-28'},'2026-11-28'],['<img src=x onerror=alert(1)>','<img src=x onerror=alert(1)>'],[' Header ',' Header ']])assert.equal(displayCell(value),want);
});
test('Model owner binds original generation and revision instead of rebasing',async()=>{
 const f=await require('./gui_preview/unit.cjs').fixture(),subject=files;
 assert.throws(()=>subject.requireModel(),{code:'data.conflict'});
 subject.startModel();
 subject.requireModel();
 f.snapshot.revision=8;
 assert.throws(()=>subject.requireModel(),{code:'data.conflict'});
 f.snapshot.revision=7;
 f.api.revokeAuthority();
 assert.throws(()=>subject.requireModel(),{code:'view.superseded'});
});
