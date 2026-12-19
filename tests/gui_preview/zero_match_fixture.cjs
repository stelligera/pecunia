'use strict';
// Diagnostic control for native zero-match discovery. Resource types contain no launch URLs or credentials.
const {test,before,after}=require('node:test');
console.log('discovery: before Playwright import',process.getActiveResourcesInfo());
const {chromium}=require('playwright/test');
console.log('discovery: after Playwright import',process.getActiveResourcesInfo());
let browser;
before(async()=>{
 console.log('discovery: before hook entered');
 browser=await chromium.launch();
 console.log('discovery: before hook acquired browser');
});
after(async()=>{
 console.log('discovery: after hook entered, browser assigned:',Boolean(browser));
 await browser?.close();
 console.log('discovery: after hook finished');
});
test('Zero-match fixture valid browser control',async()=>{
 console.log('discovery: valid body ran, browser assigned:',Boolean(browser));
});
console.log('discovery: registration ended',process.getActiveResourcesInfo());
