'use strict';
// Real header interaction over isolated engine data. Expected orders use native fields, never table text.
const assert=require('node:assert/strict');
const {test,before,after}=require('node:test');
const {readFileSync,writeFileSync}=require('node:fs');
const {join,resolve}=require('node:path');
const {execFileSync}=require('node:child_process');
const {chromium,expect}=require('playwright/test');
const {visit,ready,assertClean,overflow}=require('./gui_preview/runtime.cjs');
let browser;
before(async()=>{browser=await chromium.launch();});
after(async()=>{await browser?.close();});
const catalogs=Object.fromEntries(['it-IT','en-GB'].map(language=>[language,JSON.parse(readFileSync('web/locales/'+language+'.json','utf8'))]));
const table=(page,body)=>page.locator('table:has(#'+body+')');
const header=(page,body,key)=>table(page,body).locator('[data-table-sort="'+key+'"]');
const ids=(page,body)=>page.locator('#'+body+' tr').evaluateAll((nodes,body)=>nodes.flatMap(node=>{
 const action=node.querySelector(body==='transactions-body'?'[data-edit]':'[data-plan-edit],[data-plan-unlink]');
 return action?[action.dataset.edit||action.dataset.planEdit||action.dataset.planUnlink]:[];
}),body);
async function seed(page){
 await page.evaluate(async()=>{
  const {native,refresh}=await import('/state.js'),{rpc}=await import('/api.js');
  let revision=native.revision;
  const products=native.settings.product_layout.groups.flatMap(group=>group.products).concat(native.settings.product_layout.ungrouped_products);
  const categories=native.settings.categories;
  const dates=['2027-01-03','2025-12-31','2026-02-01','2026-11-09'];
  const names=['Zeta','Éclair','Alpha','alfa','Èdera','Beta'];
  const amounts=[-10000,9,-101,1000,-2,9999999999999];
  for(let index=0;index<108;index++){
   const amount=amounts[index%amounts.length],kind=amount<0?'expense':'income';
   const body={expected_revision:revision++,product_id:products[index%products.length].id,kind,amount_minor:amount,date:dates[index%dates.length],description:'Sort '+names[index%names.length],category_id:index%3?categories[index%categories.length].id:null,note:''};
   await rpc('/api/transactions/save',body);
   delete body.note;body.expected_revision=revision++;body.operation='create';
   await rpc('/api/plans/save',body);
  }
  await rpc('/api/plans/save',{expected_revision:revision++,operation:'create_transfer',from_product_id:products[0].id,to_product_id:products[1].id,amount_minor:123,out_date:'2026-01-01',in_date:'2026-01-02',out_description:'Sort transfer out',in_description:'Sort transfer in'});
  await refresh();
 });
}
const snapshot=page=>page.evaluate(async()=>structuredClone((await import('/state.js')).native));
function expected(snapshot,body,key,descending,language){
 const catalog=catalogs[language],compareText=new Intl.Collator(language).compare;
 const products=new Map(snapshot.settings.product_layout.groups.flatMap(group=>group.products).concat(snapshot.settings.product_layout.ungrouped_products).map(product=>[product.id,product.name]));
 const categories=new Map(snapshot.settings.categories.map(category=>[category.id,category.name]));
 const rows=(body==='transactions-body'?snapshot.movements:snapshot.plans).slice();
 const rank=row=>key==='category'?(row.kind==='transfer'?2:row.category_id===null?1:0):0;
 const value=row=>({date:row.date,description:row.description,category:categories.get(row.category_id)||'',product:products.get(row.product_id),amount:BigInt(row.amount_minor),kind:catalog[row.kind==='expense'&&row.amount_minor>0?'transactions.editor.refund':'transactions.kinds.'+row.kind],status:catalog['plans.status.'+row.status]})[key];
 // Explicit engine tie order, independent of the order supplied to the comparator under test.
 const nativeOrder=(a,b)=>a.date<b.date?-1:a.date>b.date?1:a.id<b.id?-1:a.id>b.id?1:0;
 return rows.sort((a,b)=>{
  if(rank(a)!==rank(b))return rank(a)-rank(b);
  const av=value(a),bv=value(b),result=['date','amount'].includes(key)?(av<bv?-1:av>bv?1:0):compareText(av,bv);
  return result*(descending?-1:1)||nativeOrder(a,b)*(body==='transactions-body'?-1:1);
 }).map(row=>row.id);
}
async function allPages(page){
 const result=[];
 // Every explicit header change starts at page one. Collect real identities until the last page.
 while(true){
  result.push(...await ids(page,'transactions-body'));
  if(await page.locator('#next-page').isDisabled())break;
  await page.locator('#next-page').click();
 }
 assert.equal(new Set(result).size,result.length,'No duplicate across pages');
 return result;
}
async function activate(page,body,key,direction,method='click'){
 const button=header(page,body,key);
 if(method==='click')await button.click();
 else {await button.focus();await page.keyboard.press(method);await expect(button).toBeFocused();}
 await expect(button.locator('..')).toHaveAttribute('aria-sort',direction);
 await expect(table(page,body).locator('th[aria-sort]')).toHaveCount(1);
 const indicator=button.locator('.table-sort-indicator');
 await expect(indicator).toHaveAttribute('data-direction',direction);
 assert.ok((await indicator.evaluate(node=>getComputedStyle(node).maskImage)).includes('/assets/arrow-'+(direction==='ascending'?'up':'down')+'-s-line.svg'),'Official Remix asset used for the active direction');
}
async function indicatorContrast(indicator){
 const image=(await indicator.screenshot()).toString('base64'),decoder=await indicator.page().context().newPage();
 try{
  return await decoder.evaluate(async image=>{
   const bitmap=await createImageBitmap(new Blob([Uint8Array.from(atob(image),value=>value.charCodeAt(0))],{type:'image/png'}));
   const canvas=new OffscreenCanvas(bitmap.width,bitmap.height),context=canvas.getContext('2d');context.drawImage(bitmap,0,0);
   const pixels=context.getImageData(0,0,bitmap.width,bitmap.height).data,counts=new Map();
   for(let index=0;index<pixels.length;index+=4){const rgb=[...pixels.slice(index,index+3)].join(',');counts.set(rgb,(counts.get(rgb)||0)+1);}
   const luminance=rgb=>rgb.map(value=>{value/=255;return value<=0.04045?value/12.92:((value+0.055)/1.055)**2.4;}).reduce((total,value,index)=>total+value*[0.2126,0.7152,0.0722][index],0);
   const background=luminance([...counts].sort((a,b)=>b[1]-a[1])[0][0].split(',').map(Number));
   return Math.max(...[...counts.keys()].map(rgb=>{const ink=luminance(rgb.split(',').map(Number));return (Math.max(ink,background)+0.05)/(Math.min(ink,background)+0.05);}));
  },image);
 }finally{await decoder.close();}
}

for(const language of ['it-IT','en-GB'])test('Both tables sort native dates, signed amounts and locale text across the full result '+language,async()=>{
 const v=await visit(browser,{scenario:'plain',language,theme:language==='it-IT'?'light':'dark'}),{page,runtime,observed}=v;
 try{
  await seed(page);
  const original=await snapshot(page),oracle=await runtime.control('ORACLE','oracle');
  assert.ok(original.movements.length>100&&original.plans.length>100);
  await page.locator('[data-view=transactions]').click();
  const defaultMovements=original.movements.map(row=>row.id),defaultPlans=original.plans.map(row=>row.id);
  assert.deepEqual(await allPages(page),defaultMovements,'Initial movement order is unchanged');
  assert.equal(await header(page,'transactions-body','date').count(),1,'Date heading exposes a native sorting button');
  for(const key of ['date','amount','description','category','product','kind']){
   await activate(page,'transactions-body',key,'ascending',key==='date'?'Enter':'click');
   await expect(page.locator('#previous-page')).toBeDisabled();
   assert.deepEqual(await allPages(page),expected(original,'transactions-body',key,false,language),key+' ascending across pages');
   await activate(page,'transactions-body',key,'descending',key==='date'?'Space':'click');
   await expect(page.locator('#previous-page')).toBeDisabled();
   assert.deepEqual(await allPages(page),expected(original,'transactions-body',key,true,language),key+' descending across pages');
  }
  await page.locator('[data-view=dashboard]').click();
  assert.deepEqual(await ids(page,'planned-body'),defaultPlans,'Initial planned order is unchanged; existing table is unpaginated');
  for(const key of ['date','amount','description','product','status']){
   for(const [direction,descending] of [['ascending',false],['descending',true]]){
    await activate(page,'planned-body',key,direction,key==='date'?(descending?'Space':'Enter'):'click');
    assert.deepEqual(await ids(page,'planned-body'),expected(original,'planned-body',key,descending,language),key+' '+direction);
   }
  }
  assert.deepEqual(await snapshot(page),original,'Presentation never mutates snapshot data');
  assert.deepEqual(await runtime.control('ORACLE','oracle'),oracle,'Sorting performs no financial write');
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Sort survives filters, paging and edits while selections and filtered exports keep their native identities',async()=>{
 const v=await visit(browser,{scenario:'plain',language:'it-IT'}),{page,runtime,observed}=v;
 try{
  await seed(page);await page.locator('[data-view=transactions]').click();
  const before=await snapshot(page);
  await activate(page,'transactions-body','amount','ascending');
  const summary=await page.locator('#filtered-summary').textContent();
  await page.locator('#toggle-bulk').click();
  const selected=(await ids(page,'transactions-body'))[0];
  await page.locator('[data-bulk-id="'+selected+'"]').check();
  await activate(page,'transactions-body','description','ascending');
  await expect(page.locator('#bulk-selection-count')).toContainText('1');
  const preview=page.waitForRequest(request=>new URL(request.url()).pathname==='/api/transactions/delete/preview');
  await page.locator('#bulk-preview').click();
  assert.deepEqual((await preview).postDataJSON().ids,[selected],'Bulk preview keeps the exact selected identity after sorting');
  const dialog=page.locator('dialog[open]:visible');
  await expect(dialog).toContainText(before.movements.find(row=>row.id===selected).description);
  await page.keyboard.press('Escape');
  assert.deepEqual(await snapshot(page),before,'Preview and cancellation write nothing');
  await page.locator('#filter-search').fill('Sort');
  await expect(page.locator('#bulk-selection-count')).toContainText('0');
  await expect(page.locator('#filtered-summary')).toContainText('108');
  const filtered={...before,movements:before.movements.filter(row=>row.description.startsWith('Sort'))};
  assert.deepEqual(await allPages(page),expected(filtered,'transactions-body','description',false,'it-IT'));
  // The downloaded workbook keeps the engine's descending date/id order, independent of display sorting.
  const exported=page.waitForRequest(request=>new URL(request.url()).pathname==='/api/export');
  await page.locator('#export').click();await page.locator('[name=export_scope]').selectOption('filtered');
  const downloaded=page.waitForEvent('download');await page.locator('dialog[open] .primary').click();
  const request=await exported;
  assert.deepEqual(request.postDataJSON().ids,filtered.movements.map(row=>row.id));
  const file=join(runtime.directory,'..','sorted-filter.xlsx');await (await downloaded).saveAs(file);
  const book=JSON.parse(execFileSync(resolve('.venv/Scripts/python.exe'),['-B','-E','-s','-m','tests.gui_file_fixtures','read-xlsx',file],{input:'{}',encoding:'utf8',windowsHide:true}));
  assert.deepEqual(book.rows.slice(1).map(row=>row[6]),filtered.movements.map(row=>row.description),'Workbook native ordering and complete filtered membership');
  assert.deepEqual(book.rows.slice(1).map(row=>row[0].slice(0,10)),filtered.movements.map(row=>row.date),'Workbook stores native dates');
  assert.deepEqual(book.rows.slice(1).map(row=>Math.round(row[7]*100)),filtered.movements.map(row=>row.amount_minor),'Workbook recovers every exact signed minor-unit amount');
  assert.deepEqual(await snapshot(page),before,'Export and sorting never change native amounts or totals');
  await page.locator('#filter-from').fill('2200-01-01');
  const calls=observed.calls.filter(call=>call.path==='/api/export').length;
  await page.locator('#export').click();await expect(page.locator('dialog[open]')).toHaveCount(0);
  await expect(page.locator('#filter-from')).toBeFocused();await expect(page.locator('#filter-from')).toHaveAttribute('aria-invalid','true');
  assert.equal(observed.calls.filter(call=>call.path==='/api/export').length,calls,'Invalid-date export guard survives sorting');
  await page.locator('#reset-filters').click();
  assert.equal(await page.locator('#filtered-summary').textContent(),summary,'Whole-filter totals unchanged');
  assert.deepEqual(await allPages(page),expected(before,'transactions-body','description',false,'it-IT'));
  await activate(page,'transactions-body','date','ascending');
  const edited=(await ids(page,'transactions-body'))[0];
  await page.locator('[data-edit="'+edited+'"]').click();
  await page.locator('#edit-description').fill('Edited sort row');
  await page.locator('#edit-form [type=submit]').click();await expect(page.locator('#edit-dialog')).not.toBeVisible();
  await expect(header(page,'transactions-body','date').locator('..')).toHaveAttribute('aria-sort','ascending');
  const afterEdit=await snapshot(page);
  await expect(page.locator('#bulk-selection-count'),'Reread retains the existing selection-clearing rule').toContainText('0');
  assert.deepEqual(await allPages(page),expected(afterEdit,'transactions-body','date',false,'it-IT'));
  assert.equal(afterEdit.movements.find(row=>row.id===edited).description,'Edited sort row');
  assert.deepEqual(afterEdit.movements,before.movements.map(row=>row.id===edited?{...row,description:'Edited sort row'}:row),'Editing after sorting changes only the intended movement description');
  assert.deepEqual(afterEdit.balances,before.balances,'Sorting and description edits preserve balances');
  await page.locator('[data-view=dashboard]').click();
  await activate(page,'planned-body','amount','ascending');
  const plan=(await ids(page,'planned-body'))[0];await page.locator('[data-plan-edit="'+plan+'"]').click();
  await page.locator('#planned-description').fill('Edited planned sort row');
  await page.locator('#planned-form [type=submit]').click();await expect(page.locator('#planned-dialog')).not.toBeVisible();
  await expect(header(page,'planned-body','amount').locator('..')).toHaveAttribute('aria-sort','ascending');
  const afterPlanEdit=await snapshot(page);
  assert.deepEqual(await ids(page,'planned-body'),expected(afterPlanEdit,'planned-body','amount',false,'it-IT'));
  assert.deepEqual(afterPlanEdit.plans,afterEdit.plans.map(row=>row.id===plan?{...row,description:'Edited planned sort row'}:row),'Editing after sorting changes only the intended plan description');
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('A pending search sorts its complete new result, and profile teardown clears both sorts and selection',async()=>{
 const v=await visit(browser,{scenario:'plain',language:'it-IT'}),{page,observed}=v;
 try{
  await seed(page);
  const original=await snapshot(page);
  await activate(page,'planned-body','amount','ascending');
  await page.locator('[data-view=transactions]').click();await activate(page,'transactions-body','amount','ascending');
  await page.locator('#toggle-bulk').click();await page.locator('#bulk-select-page').check();
  // Dispatch input and the real native button click in one task to exercise the existing debounced search guard.
  // The other tests use pointer and keyboard events for the actual sorting acceptance requirements.
  await page.evaluate(()=>{
   const search=document.querySelector('#filter-search');search.value='Sort Alpha';search.dispatchEvent(new Event('input',{bubbles:true}));
   document.querySelector('#transactions-body').closest('table').querySelector('[data-table-sort=description]').click();
  });
  await expect(page.locator('#filtered-summary')).toContainText('18');
  await expect(page.locator('#bulk-selection-count')).toContainText('0');
  const filtered={...original,movements:original.movements.filter(row=>row.description==='Sort Alpha')};
  assert.deepEqual(await allPages(page),expected(filtered,'transactions-body','description',false,'it-IT'));
  await page.locator('#definitive-profile-trigger').click();
  await page.locator('#definitive-profile-menu').getByRole('button',{name:'Cambia profilo',exact:true}).click();
  await expect(page.locator('.definitive-access')).toBeVisible();
  await expect(page.locator('#transactions-body')).toBeEmpty();await expect(page.locator('#planned-body')).toBeEmpty();
  await expect(table(page,'transactions-body').locator('[aria-sort]')).toHaveCount(0);
  await expect(table(page,'planned-body').locator('[aria-sort]')).toHaveCount(0);
  await page.locator('.definitive-access button.primary').click();await ready(page);
  await page.locator('[data-view=transactions]').click();await expect(page.locator('#filter-search')).toHaveValue('');
  assert.deepEqual(await allPages(page),original.movements.map(row=>row.id));
  await page.locator('[data-view=dashboard]').click();assert.deepEqual(await ids(page,'planned-body'),original.plans.map(row=>row.id));
  await page.locator('[data-view=settings]').click();
  await page.locator('#definitive-profile').getByRole('button',{name:'Nuovo profilo',exact:true}).click();
  await page.locator('dialog[open] input[name=name]').fill('Sorting isolated profile');
  await page.locator('dialog[open] select[name=currency]').selectOption('EUR');
  await page.locator('dialog[open] button.primary').click();await ready(page,'Sorting isolated profile');
  await expect(table(page,'transactions-body').locator('[aria-sort]')).toHaveCount(0);
  await expect(table(page,'planned-body').locator('[aria-sort]')).toHaveCount(0);
  assert.deepEqual((await snapshot(page)).movements,[]);assert.deepEqual((await snapshot(page)).plans,[]);
  await assertClean(page,observed);
 }finally{await v.close();}
});

test('Sorting headers retain keyboard focus and contained narrow layouts in both languages and themes',async()=>{
 for(const language of ['it-IT','en-GB'])for(const theme of ['light','dark']){
  const v=await visit(browser,{scenario:'plain',language,theme,width:320,height:900}),{page,runtime,observed}=v;
  try{
   const appearance=[];
   for(const [body,view,key] of [['planned-body','dashboard','date'],['transactions-body','transactions','date']]){
    await page.locator('[data-view='+view+']').click();
    const button=header(page,body,key);
    await button.focus();await page.keyboard.press('Shift+Tab');await page.keyboard.press('Tab');await expect(button).toBeFocused();
    await page.keyboard.press('Enter');await expect(button.locator('..')).toHaveAttribute('aria-sort','ascending');
    await expect(button).toBeFocused();
    assert.equal(await button.evaluate(node=>getComputedStyle(node).outlineStyle),'solid');
    const ascendingContrast=await indicatorContrast(button.locator('.table-sort-indicator'));
    assert.ok(ascendingContrast>=3,'Ascending icon contrast reaches 3:1 '+language+'/'+theme+': '+ascendingContrast);
    await page.keyboard.press('Space');await expect(button.locator('..')).toHaveAttribute('aria-sort','descending');
    await expect(button).toBeFocused();
    const descendingContrast=await indicatorContrast(button.locator('.table-sort-indicator'));
    assert.ok(descendingContrast>=3,'Descending icon contrast reaches 3:1 '+language+'/'+theme+': '+descendingContrast);
    await expect(button.locator('.table-sort-indicator')).toHaveAttribute('aria-hidden','true');
    await expect(button).toHaveAccessibleName(catalogs[language][body==='planned-body'?'plans.fields.planned_date':'common.fields.date']+' '+catalogs[language]['common.sort.ascending']);
    const counts=await table(page,body).locator('th').evaluateAll(nodes=>nodes.map(node=>node.querySelectorAll('[data-table-sort]').length));
    assert.deepEqual(counts,body==='planned-body'?[1,1,1,1,1,0]:[0,1,1,1,1,1,1,0],'Only meaningful headings sort');
    await overflow(page);
    await button.locator('..').screenshot({path:join(runtime.directory,'..',body+'-'+language+'-'+theme+'.png')});
    await page.emulateMedia({forcedColors:'active'});
    const forcedColorContrast=await indicatorContrast(button.locator('.table-sort-indicator'));
    assert.ok(forcedColorContrast>=3,'Direction remains visible with forced colours '+language+'/'+theme+': '+forcedColorContrast);
    await page.emulateMedia({forcedColors:'none'});
    appearance.push({body,language,theme,ascendingContrast,descendingContrast,forcedColorContrast,width:320});
   }
   writeFileSync(join(runtime.directory,'..','sort-appearance.json'),JSON.stringify(appearance,null,2)+'\n');
   await assertClean(page,observed);
  }finally{await v.close();}
 }
});
