import {visiblePanelScreenshot} from './visible_panel.mjs';
import {createRequire} from 'node:module';
import {readFileSync,writeFileSync} from 'node:fs';
const require=createRequire(`${process.env.CULSMA_OS_BROWSER_MODULES}/package.json`);
const {chromium}=require('playwright-core'),{PNG}=require('pngjs');
const pixelmatch=(await import(`${process.env.CULSMA_OS_BROWSER_MODULES}/pixelmatch/index.js`)).default;
const [url,output,baselines]=process.argv.slice(2),browser=await chromium.launch({executablePath:process.env.CULSMA_OS_CHROME,headless:true});
try {
 const page=await browser.newPage({viewport:{width:1280,height:960}}),errors=[],posts=[];
 page.on('pageerror',error=>errors.push(error.message));
 page.on('request',request=>{
  if(request.method()!=='POST')return;
  const path=new URL(request.url()).pathname,action=request.postDataJSON()?.action;
  if(path==='/api/v1/configuration/labware' && action==='catalogue')return;
  if(path==='/api/v1/console/renderer' && ['register','poll','heartbeat','close','inspect'].includes(action))return;
  posts.push(path+' '+action);
 });
 await page.goto(url+'#station');
 const layout=page.locator('[data-region="workstation-layout"]');
 await layout.locator('[data-carrier-id="CAR_HHS_3DWP_0001"]').waitFor();
 if(await layout.locator('[data-carrier-id]').count()!==12) throw new Error('Configured deck is incomplete');
 const identity=await layout.getAttribute('data-configuration-fingerprint');
 await layout.getByRole('button',{name:/^Inspect deck item DWP96_E4 /}).click();
 const dialog=page.getByRole('dialog',{name:'Edit rack position',exact:true});
 await dialog.getByText('DWP96_E4',{exact:true}).waitFor();
 await dialog.getByRole('button',{name:'Close',exact:true}).click();
 await dialog.waitFor({state:'detached'});
 for(const width of [1280,390]) {
  await page.setViewportSize({width,height:960});
  await layout.locator('.setup-deck-scroll').evaluate(node=>node.scrollLeft=0);
  const actual=await visiblePanelScreenshot(layout, {path:`${output}/overview-layout-${width}.png`,animations:'disabled'}, layout.locator('.setup-deck-scroll')),file=`${baselines}/overview-layout-${width}.png`;
  if(process.env.CULSMA_OS_CAPTURE_GOLDEN==='1') writeFileSync(file,actual);
  else {const ref=PNG.sync.read(readFileSync(file)),img=PNG.sync.read(actual);
   if(ref.width!==img.width || ref.height!==img.height || pixelmatch(ref.data,img.data,null,img.width,img.height,{threshold:.1})>img.width*img.height*.001)
    throw new Error(`Overview golden changed at ${width}`);
  }
  const viewport=layout.locator('.setup-deck-scroll');
  const narrow=layout.locator('[data-carrier-id="PREVIEW_T36_5R60_SUBSTITUTE"]');
  const trackWidths=await layout.locator('.setup-deck-track').evaluateAll(nodes=>nodes.map(n=>n.getBoundingClientRect().width));
  if(Math.max(...trackWidths)-Math.min(...trackWidths)>.1)throw new Error('Track scale varies across the deck');
  const single=(await narrow.boundingBox()).width+4;
  const double=(await layout.locator('[data-carrier-id="PREVIEW_T37_38_4R200"]').boundingBox()).width+4;
  if(Math.abs(double-2*single)>.2)throw new Error('Two-track carrier footprint is not twice a single track');
  if(await narrow.locator('.setup-deck-stack-label').count())throw new Error('Narrow carrier repeats site labels');
  if(!(await narrow.locator('.setup-deck-site').evaluateAll(nodes=>nodes.every(node=>{
   const range=document.createRange();range.selectNodeContents(node);const style=getComputedStyle(node);
   return range.getBoundingClientRect().width+parseFloat(style.paddingLeft)+parseFloat(style.paddingRight)<=node.clientWidth+.1;
  }))))throw new Error('Numeric site label is clipped');
  const stack=layout.locator('[data-carrier-id="CAR_5STACK_0003"] .setup-deck-stack');
  const heights=await stack.locator('.setup-deck-site').evaluateAll(nodes=>nodes.map(node=>node.getBoundingClientRect().height));
  if(!heights.length || heights.some(height=>height<24))throw new Error('Stacked items are missing or squeezed');
  await viewport.evaluate(node=>node.scrollLeft=node.scrollWidth);
  const right=await visiblePanelScreenshot(layout, {path:`${output}/overview-layout-${width}-right.png`,animations:'disabled'}, layout.locator('.setup-deck-scroll')),rightFile=`${baselines}/overview-layout-${width}-right.png`;
  if(process.env.CULSMA_OS_CAPTURE_GOLDEN==='1')writeFileSync(rightFile,right);
  else {const ref=PNG.sync.read(readFileSync(rightFile)),img=PNG.sync.read(right);if(ref.width!==img.width || ref.height!==img.height || pixelmatch(ref.data,img.data,null,img.width,img.height,{threshold:.1})>img.width*img.height*.001)throw new Error(`Right deck golden changed at ${width}`);}
  await viewport.evaluate(node=>node.scrollLeft=0);
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw new Error(`Overflow at ${width}`);
 }
 await page.reload();await layout.locator('[data-carrier-id="CAR_HHS_3DWP_0001"]').waitFor();
 if(await layout.getAttribute('data-configuration-fingerprint')!==identity) throw new Error('Reload changed configuration identity');
 if(posts.length) throw new Error('Overview wrote state: '+posts.join(','));
 if(errors.length) throw new Error(errors.join('\n'));
 console.log(JSON.stringify({carriers:12,automatic_current_layout:true,posts:posts.length}));
} finally {await browser.close();}
