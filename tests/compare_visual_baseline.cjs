/* Optional local comparison; never creates or approves a baseline. */
'use strict';
const fs=require('node:fs'),path=require('node:path');
const {insideScratch,compareApprovedBaseline}=require('./gui_test_support.cjs');
function main(args){
 if(args.length!==2)throw Error('Usage: node tests/compare_visual_baseline.cjs <review-relative-path> <approved-baseline-relative-path>');
 const review=insideScratch(args[0]),baseline=insideScratch(args[1]);
 const result=compareApprovedBaseline(review,baseline);
 const filename=path.join(review,'pixel-comparison-'+Date.now()+'-'+process.pid+'.json');
 fs.writeFileSync(filename,JSON.stringify(result,null,2),{flag:'wx'});console.log(JSON.stringify(result));
}
if(require.main===module){try{main(process.argv.slice(2));}catch(error){console.error('Pixel comparison FAILED: '+error.message);process.exitCode=1;}}
module.exports=main;
