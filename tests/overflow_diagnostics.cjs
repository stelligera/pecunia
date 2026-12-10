/* Failure-only diagnostics. Call only from synthetic browser workflows. */
'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),os=require('node:os');
const {spawnSync}=require('node:child_process');
const {artifactDirectory}=require('./gui_test_support.cjs');

async function assertNoDocumentOverflow(page,scenario){
 const size=await page.evaluate(()=>({clientWidth:document.documentElement.clientWidth,scrollWidth:document.documentElement.scrollWidth}));
 if(size.scrollWidth<=size.clientWidth+2)return;
 const output=artifactDirectory('overflow');
 const details=await page.evaluate(()=>{
  const box=element=>{
   const rect=element.getBoundingClientRect(),css=getComputedStyle(element);
   return {tag:element.tagName,id:element.id,classes:element.getAttribute('class'),rect:{x:rect.x,y:rect.y,left:rect.left,right:rect.right,top:rect.top,bottom:rect.bottom,width:rect.width,height:rect.height},
    clientWidth:element.clientWidth,scrollWidth:element.scrollWidth,css:Object.fromEntries(['display','position','width','minWidth','maxWidth','boxSizing','overflowX','overflowY','flex','flexShrink','flexWrap','gridTemplateColumns','whiteSpace','fontFamily','fontSize','paddingLeft','paddingRight','zoom'].map(key=>[key,css[key]]))};
  };
  const viewport=document.documentElement.clientWidth;
  const outside=[...document.querySelectorAll('body *')].filter(element=>{
   const rect=element.getBoundingClientRect();return rect.width&&rect.height&&(rect.right>viewport+2||rect.left< -2);
  });
  let probes=0;
  const offenders=outside.slice(0,100).map(element=>{
   const parents=[];let containedBy=null;
   for(let parent=element.parentElement;parent;parent=parent.parentElement){
    if(parents.length<8)parents.push(box(parent));
    const css=getComputedStyle(parent);
    if(!containedBy&&['auto','scroll','hidden','clip'].includes(css.overflowX)&&parent!==document.body&&parent!==document.documentElement)containedBy=box(parent);
   }
   const result={...box(element),containedBy,parents};
   // Diagnostic only: restore every style before the screenshot and still fail
   // the original assertion. Reduction distinguishes contributors from bystanders.
   if(!containedBy&&probes++<20&&element.style){
    const original=element.getAttribute('style');
    try{element.style.setProperty('display','none','important');result.documentScrollWidthWhenHidden=document.documentElement.scrollWidth;}
    finally{if(original===null)element.removeAttribute('style');else element.setAttribute('style',original);}
   }
   return result;
  });
  return {innerWidth,innerHeight,devicePixelRatio,visualViewport:visualViewport?{width:visualViewport.width,height:visualViewport.height,scale:visualViewport.scale}:null,
   root:box(document.documentElement),body:box(document.body),main:document.querySelector('main')?box(document.querySelector('main')):null,
   language:document.documentElement.lang,theme:document.documentElement.dataset.theme,fonts:{status:document.fonts.status,declared:[...document.fonts].map(face=>({family:face.family,status:face.status})),
    faceSetChecks:Object.fromEntries(['Arial','Segoe UI','Liberation Sans','DejaVu Sans','Georgia','Times New Roman'].map(font=>[font,document.fonts.check('12px "'+font+'"')])),note:'FontFaceSet.check does not prove that a physical system font is installed'},
   userAgent:navigator.userAgent,outsideCount:outside.length,offenders};
 });
 const report={scenario,initial:size,viewport:page.viewportSize(),platform:process.platform,osRelease:os.release(),node:process.version,chromium:page.context().browser()?.version(),details};
 if(process.platform==='linux'){
  const fonts=spawnSync('fc-list',['--format','%{family}\n'],{encoding:'utf8'});
  report.systemFonts=fonts.status===0?[...new Set(fonts.stdout.trim().split('\n'))].sort():{unavailable:true};
 }else if(process.platform==='win32'){
  try{report.systemFontFiles=fs.readdirSync(path.join(process.env.WINDIR||'C:\\Windows','Fonts'));}catch{report.systemFontFiles={unavailable:true};}
 }
 fs.writeFileSync(path.join(output,'layout.json'),JSON.stringify(report,null,2));
 try{await page.screenshot({path:path.join(output,'viewport.png'),fullPage:false,animations:'disabled'});}
 catch(error){report.screenshotError=String(error);fs.writeFileSync(path.join(output,'layout.json'),JSON.stringify(report,null,2));}
 assert.fail(`${scenario}: document overflow ${size.scrollWidth} > ${size.clientWidth} + 2; diagnostic artifacts: ${output}`);
}
module.exports={assertNoDocumentOverflow};
