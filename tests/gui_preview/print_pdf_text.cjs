'use strict';
// Read Chromium's generated test PDF text in memory. This is not a general PDF reader or a product export path.
const {inflateSync}=require('node:zlib');
function printPdfText(buffer){
 const objects=new Map([...buffer.toString('latin1').matchAll(/(\d+) 0 obj\b([\s\S]*?)endobj/g)].map(m=>[m[1],m[2]]));
 const stream=value=>{
  const found=/stream\r?\n([\s\S]*?)\r?\nendstream/.exec(value||'');
  if(!found)return '';
  const bytes=Buffer.from(found[1],'latin1');
  return (/FlateDecode/.test(value)?inflateSync(bytes):bytes).toString('latin1');
 };
 const unicode=hex=>{const bytes=Buffer.from(hex,'hex');bytes.swap16();return bytes.toString('utf16le');};
 const fonts=new Map();
 for(const object of objects.values())for(const ref of object.matchAll(/\/(F\d+) (\d+) 0 R/g)){
  const font=objects.get(ref[2]),mapping=/\/ToUnicode (\d+) 0 R/.exec(font||'');if(!mapping)continue;
  const cmap=stream(objects.get(mapping[1])),map=new Map();
  for(const block of cmap.matchAll(/beginbfchar([\s\S]*?)endbfchar/g))for(const m of block[1].matchAll(/<([\da-f]+)>\s*<([\da-f]+)>/gi))map.set(parseInt(m[1],16),unicode(m[2]));
  for(const block of cmap.matchAll(/beginbfrange([\s\S]*?)endbfrange/g))for(const m of block[1].matchAll(/<([\da-f]+)>\s*<([\da-f]+)>\s*<([\da-f]+)>/gi)){
   for(let code=parseInt(m[1],16);code<=parseInt(m[2],16);code++)map.set(code,unicode((parseInt(m[3],16)+code-parseInt(m[1],16)).toString(16).padStart(m[3].length,'0')));
  }
  fonts.set(ref[1],{map,width:/begincodespacerange\s*<([\da-f]+)>/i.exec(cmap)[1].length});
 }
 let result='';
 for(const object of objects.values()){
  const content=stream(object);if(!content.includes('BT'))continue;
  // Chromium uses ActualText when a shaped glyph has a different Unicode mapping.
  for(const actual of content.matchAll(/\/ActualText\s*<FEFF([\da-f]+)>/gi))result+=unicode(actual[1]);
  let font;
  for(const token of content.matchAll(/\/(F\d+) [-.\d]+ Tf|<([\da-f]+)>\s*Tj|\[([^\]]*)\]\s*TJ|\(((?:\\.|[^\\)])*)\)\s*Tj/gi)){
   if(token[1])font=fonts.get(token[1]);
   else if(token[4]!==undefined){
    const literal=token[4].replace(/\\([0-7]{1,3}|.)/g,(_,value)=>/^[0-7]+$/.test(value)?String.fromCharCode(parseInt(value,8)):value);
    const hex=Buffer.from(literal,'latin1').toString('hex');
    for(let i=0;i<hex.length;i+=(font?.width||4))result+=font?.map.get(parseInt(hex.slice(i,i+(font?.width||4)),16))||'';
   }
   else for(const m of (token[2]?['<'+token[2]+'>']:token[3].match(/<[\da-f]+>/gi)||[])){
    const hex=m.slice(1,-1);for(let i=0;i<hex.length;i+=(font?.width||4))result+=font?.map.get(parseInt(hex.slice(i,i+(font?.width||4)),16))||'';
   }
  }
 }
 return result;
}
module.exports={printPdfText};
