/* Record the local Streamlit app. Authoring requires Playwright, Chromium and FFmpeg. */
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const [url, directory, ffmpeg] = process.argv.slice(2);
if (!url || !directory || !ffmpeg) throw Error('Usage: node record_tutorial.cjs LOCAL_URL OUTPUT_DIR FFMPEG');
const location = new URL(url);
if (!['localhost','127.0.0.1'].includes(location.hostname)) throw Error('Choose the local demo server.');
const dir = path.resolve(directory);
fs.mkdirSync(dir, {recursive:true});
const resolve = name => path.join(dir,name);
const pause = ms => new Promise(done => setTimeout(done,ms));
const rows = [
  ['B-101','酸法牛皮',1200,'600+600',220,2.9,33,'2022-01-10','2027-01-10','A-01'],
  ['B-102','碱法牛皮',1200,'600+600',240,3.2,40,'2022-02-10','2027-03-10','A-02'],
  ['B-103','酸法牛皮',900,'450+450',230,3.05,35,'2022-02-20','2027-02-10','B-03'],
  ['P-201','猪皮',800,'400+400',205,2.6,29,'2022-01-01','2027-01-01','B-04'],
];
const header='批号,皮种,结余数量,分别数量,冻力,粘度,单价（元/kg）,检验日期,到期日期,库位编码';
for (const [name,stock] of [['A',rows],['B',rows.map(r=>[...r.slice(0,2),300,'300',...r.slice(4)])]]) {
  fs.writeFileSync(resolve('教程库存-'+name+'.csv'),'\ufeff'+[header,...stock.map(r=>r.join(','))].join('\r\n')+'\r\n');
}
let browser, context, page, cdp, timer, encoder, frame, frames=0, cues=[], current='', lastPointer=[18,18];
const requested = new Set((process.env.TUTORIAL_ONLY || '').split(',').filter(Boolean));
let title='', description='', capture=false, posterTime=0;
const fps=12;
const key = k => page.locator('.st-key-'+k);
const text = (str,exact=true) => page.getByText(str,{exact}).first();
const wait = ms => pause(capture?ms:Math.min(ms,210));
async function ready() {
  await page.locator('[data-testid="stApp"][data-test-script-state="running"]').waitFor({state:'hidden',timeout:45000}).catch(()=>{});
  await pause(170);
}
async function begin(id, name, desc) {
  current=id;title=name;description=desc;frames=0;cues=[];posterTime=0;
  capture=requested.size ? requested.has(id) : !(fs.existsSync(resolve(id+'.json')) && fs.existsSync(resolve(id+'.mp4')));
  console.log(capture?'recording':'replaying',id,name);
  if (!capture) return;
  encoder = spawn(ffmpeg,['-hide_banner','-loglevel','error','-y','-f','image2pipe','-framerate',String(fps),'-vcodec','mjpeg','-i','pipe:0','-an','-c:v','libx264','-preset','fast','-crf','22','-pix_fmt','yuv420p','-movflags','+faststart',resolve(id+'.tmp.mp4')], {windowsHide:true,stdio:['pipe','ignore','inherit']});
  frame=await page.screenshot({type:'jpeg',quality:85});
  await cdp.send('Page.startScreencast',{format:'jpeg',quality:83,maxWidth:1360,maxHeight:840,everyNthFrame:1});
  timer=setInterval(()=>{if(frame && encoder.stdin.writable && encoder.stdin.writableLength<6000000) {encoder.stdin.write(frame);frames++;}},1000/fps);
}
async function end() {
  if (!capture) return;
  await wait(1000);
  clearInterval(timer); await cdp.send('Page.stopScreencast');
  const done=once(encoder,'close'); encoder.stdin.end();
  const [status]=await done;
  if (status || frames<15) throw Error('Video encoder failed for '+current);
  fs.renameSync(resolve(current+'.tmp.mp4'),resolve(current+'.mp4'));
  fs.writeFileSync(resolve(current+'.json'),JSON.stringify({id:current,title,description,duration:frames/fps,posterTime,cues},null,2));
  console.log('saved',current,(frames/fps).toFixed(1));
  encoder=null;
}
async function cue(label) { cues.push({time:frames/fps,text:label}); console.log(' ',label); await wait(420); }
function markPoster() { posterTime=frames/fps; }

async function reveal(loc) {
  const ancestors=loc.locator('xpath=ancestor::details');
  for (let i=0; i<await ancestors.count(); i++) {
    const box=ancestors.nth(i);
    if (await box.getAttribute('open')===null) await box.locator('summary').first().click();
  }
  return loc;
}
async function focus(loc) {
  await loc.waitFor({state:'visible',timeout:35000});
  await loc.evaluate(e=>{
    const b=e.getBoundingClientRect();
    if(b.top<60 || b.bottom>innerHeight-35) e.scrollIntoView({block:'center',behavior:'smooth'});
  });
  await wait(480);
  const box=await loc.boundingBox(); if(!box) return;
  const x=Math.min(1330,box.x+Math.min(65,box.width*.52)), y=Math.min(820,Math.max(15,box.y+Math.min(24,box.height*.55)));
  await page.mouse.move(lastPointer[0],lastPointer[1]);
  await page.mouse.move(x,y,{steps:capture?14:2});lastPointer=[x,y];
}
async function click(loc) { await focus(loc); await wait(230); await loc.click(); await pause(290); await ready(); }
async function button(k) {await click(key(k).locator('button').first());}
async function input(k,value) {
  const l=key(k).locator('input,textarea').first(); await focus(l);await l.fill(String(value));await wait(260);await l.press('Tab');await pause(280);await ready();
}
async function radio(k,name) {await click(key(k).getByText(name,{exact:true}));}
function details(label) {return page.locator('summary').getByText(label,{exact:true}).locator('xpath=ancestor::details[1]').first();}
async function expand(label,open=true) {
  const d=details(label);await d.waitFor();
  if ((await d.getAttribute('open')!==null)!==open) await click(d.locator('summary').first());
}
async function download(loc,file) {
  const event=page.waitForEvent('download');await click(loc);
  const d=await event;if(file) await d.saveAs(resolve(file));
}
async function upload(name) {
  await focus(key('wiz_upload'));await key('wiz_upload').locator('input[type=file]').setInputFiles(resolve('教程库存-'+name+'.csv'));
  await text('教程库存-'+name+'.csv',false).waitFor();await pause(450);await ready();
}
async function attach(p) {
  page=p;cdp=await context.newCDPSession(p);
  cdp.on('Page.screencastFrame',async e=>{frame=Buffer.from(e.data,'base64');await cdp.send('Page.screencastFrameAck',{sessionId:e.sessionId}).catch(()=>{});});
  await page.addInitScript(()=>{
    document.addEventListener('mousemove',e=>{
      let dot=document.getElementById('lesson-pointer');
      if(!dot){dot=document.createElement('i');dot.id='lesson-pointer';
        dot.style.cssText='position:fixed;z-index:2147483647;pointer-events:none;width:21px;height:21px;border:2px solid #087b70;border-radius:50%;background:#a2e8cf66;transform:translate(-50%,-50%);box-shadow:0 0 0 3px #fff9';
        document.body.append(dot);}
      dot.style.left=e.clientX+'px';dot.style.top=e.clientY+'px';
    });
  });
  await p.goto(url);await key('wiz_upload').waitFor();await ready();
}

async function optionsForOrder() {
  await radio('order_spec_picker', '客户自定');
  await input('number_target_weight_kg',1200);
  await reveal(key('number_weight_overflow_kg'));
  await input('number_weight_overflow_kg',0);
  await key('wb_cfg_min_mode').getByRole('combobox').click();
  await page.getByRole('option',{name:'固定重量',exact:true}).click();
  await ready();
  await input('number_min_use_kg',500);
  for (const [metric,limits] of [['bloom',[210,230,245]],['visc',[2.6,3.05,3.3]]]) {
    for (const [index,side] of ['min','target','max'].entries()) {
      await input('number_'+metric+'_'+side,limits[index]);
    }
  }
}

async function getRecipe() {
  const action=key('solve_order_now').getByRole('button',{name:'生成配方单',exact:true});
  assert.ok(await action.isEnabled(),'The order should be ready to solve');
  await click(action);
  const heading=page.getByRole('heading',{name:'配方单',exact:true});
  await heading.waitFor({timeout:65000});
  await ready();
  return heading;
}

async function showQualityPlot() {
  const chart=page.locator('[class*="st-key-quality_map_"] [data-testid="stPlotlyChart"]').first();
  const displayed=(await chart.count()) ? chart : page.locator('[class*="st-key-quality_map_"]').first();
  await focus(displayed);
  await displayed.evaluate(el=>el.scrollIntoView({block:'center',behavior:'smooth'}));
  await wait(900);
  return displayed;
}

async function record() {
  browser=await chromium.launch({channel:process.env.TUTORIAL_BROWSER||'msedge',headless:true});
  context=await browser.newContext({
    viewport:{width:1360,height:840},deviceScaleFactor:1,locale:'zh-CN',acceptDownloads:true,
  });
  if (requested.size===0 || [...requested].some(x=>x!=='06')) {
    await attach(await context.newPage());
    await begin('01','生成第一张配方单','导入当前库存，填写重量、冻力和粘度，直接得到各批投料。');
    await cue('上传教学库存 A。四个批次带有各自的结余、冻力和粘度。');
    await upload('A');
    await key('order_spec_picker').waitFor();
    await cue('这单需要 1,200 kg。选择客户自定，填入订单要求的冻力和粘度。');
    await optionsForOrder();
    await cue('点生成配方单。每行列出一个入选批号、投料量和占比。');
    const first=await getRecipe();
    await focus(first);
    await wait(1250);
    markPoster();
    await end();

    await begin('02','看每批投料与目标','在二维图中比较原料、订单目标与整套配方的预测值。');
    await cue('每种颜色代表一个入选批次，虚线连到订单目标。点越大，这一批投得越多。');
    await showQualityPlot();
    await wait(900);
    markPoster();
    await cue('橙色菱形是整套配方的预测值。冻力和粘度分别按各批的投料重量加权。');
    await expand('查看各批投料与指标明细');
    await focus(text('查看各批对混配结果的贡献'));
    await wait(1000);
    await end();

    await begin('03','导出生产单与余库','为当前方案下载生产单，再按实际投料计算剩余库存。');
    await cue('点击生产单上的任意单元格修改，保存后可在历史版本中重新打开。');
    const sheet=page.frameLocator('iframe[title="可编辑生产单"]');
    const note=sheet.locator('[data-cell="B21"]');
    await note.fill('教学演示 · 包装前复核');await note.press('Tab');
    await click(sheet.locator('#paper-save'));
    await text('最近保存',false).waitFor();
    await cue('Excel 导出当前编辑内容。打印时也可以选择保存为 PDF。');
    await download(sheet.locator('#paper-export'),'教学模拟生产单.xlsx');
    const printPage=await context.newPage();
    await printPage.setContent(await sheet.locator('html').evaluate(e=>e.outerHTML));
    await printPage.pdf({path:resolve('教学模拟生产单.pdf'),preferCSSPageSize:true});
    await printPage.close();
    await cue('展开余库，核对本次投料和剩余数量。下载的文件可作为下一单的库存。');
    await reveal(key('generate_balance'));
    await button('generate_balance');
    await focus(key('download_balance'));
    await wait(750);
    markPoster();
    await download(key('download_balance').locator('button,a').first(),'教学余库.csv');
    await end();

    await begin('04','换库存，沿用订单','保存可复用的订单，再比较两份库存对同一张订单的影响。');
    await cue('返回配料条件，保存本单，之后可以重新载入相同要求。');
    await button('edit_conditions');
    await reveal(key('save_product_template'));
    await download(key('save_product_template').locator('button,a').first(),'教学配料订单.json');
    await cue('保持订单要求，换成库存 B。每批只剩 300 kg，达不到本单每批至少 500 kg 的下限。');
    await button('jump_step_1');
    await upload('B');
    await key('order_spec_picker').waitFor();
    await focus(key('solve_order_now'));
    assert.ok(!await key('solve_order_now').locator('button').isEnabled(),'B must fail the current lot minimum');
    await wait(1100);
    markPoster();
    await end();

    if (!requested.size || requested.has('05')) {
      await button('jump_step_1');
      await upload('A');
      await key('order_spec_picker').waitFor();
      await begin('05','看单套和多套产量','给定同一质量区间，计算一套最多能配多少，多套共享库存一共能配多少。');
      await cue('切换到库存可配量。设备每套最多 700 kg，套数留空。');
      await radio('mode_picker','测算库存可配量');
      await input('capacity_max',700);
      await input('capacity_min',500);
      await button('solve_order_now');
      const capacity=page.getByRole('heading',{name:'库存可配量',exact:true});
      await capacity.waitFor({timeout:60000});
      await focus(capacity);
      await cue('先看单套可配量，再看多套合计。各套共同使用同一份库存。');
      await wait(1200);
      markPoster();
      await end();
    }
  }

  if (!requested.size || requested.has('06')) {
    await attach(await context.newPage());
    await begin('06','复算一张历史订单','使用内置的 10 吨历史订单，查看多批选材和真实求解记录。');
    await cue('选择内置的 160BL 历史订单，系统会带入当时的库存和本单条件。');
    await button('load_historical_order');
    await cue('直接生成配方，查看各批实际投料。');
    await getRecipe();
    await cue('每个蓝点对应一个入选半成品，虚线表示它到订单目标的位置关系。');
    await showQualityPlot();
    await wait(1000);
    markPoster();
    await end();
  }
}
record().catch(async err=>{
  clearInterval(timer);
  console.error(current,err.stack||err);
  if(page) {
    await page.screenshot({path:resolve('recording-error.png')}).catch(()=>{});
    fs.writeFileSync(resolve('recording-error.txt'),await page.locator('body').innerText().catch(()=>''));
  }
  if(encoder) encoder.kill();
  process.exitCode=1;
}).finally(async()=>{if(browser) await browser.close();});
