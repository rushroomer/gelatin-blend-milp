/* Record the local Streamlit app. Authoring requires Playwright, Chromium and FFmpeg. */
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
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
let title='', description='', capture=false;
const fps=12;
const key = k => page.locator('.st-key-'+k);
const text = (str,exact=true) => page.getByText(str,{exact}).first();
const wait = ms => pause(capture?ms:Math.min(ms,210));
async function ready() {
  await page.locator('[data-testid="stApp"][data-test-script-state="running"]').waitFor({state:'hidden',timeout:45000}).catch(()=>{});
  await pause(170);
}
async function begin(id, name, desc) {
  current=id;title=name;description=desc;frames=0;cues=[];
  capture=!(fs.existsSync(resolve(id+'.json')) && fs.existsSync(resolve(id+'.mp4')));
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
  fs.writeFileSync(resolve(current+'.json'),JSON.stringify({id:current,title,description,duration:frames/fps,cues},null,2));
  console.log('saved',current,(frames/fps).toFixed(1));
  encoder=null;
}
async function cue(label) { cues.push({time:frames/fps,text:label}); console.log(' ',label); await wait(420); }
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
(async()=>{
  browser=await chromium.launch({channel:process.env.TUTORIAL_BROWSER||'msedge',headless:true});
  context=await browser.newContext({viewport:{width:1360,height:840},deviceScaleFactor:1,locale:'zh-CN',acceptDownloads:true});
  await attach(await context.newPage());
  if (!['08','09'].includes(process.env.TUTORIAL_ONLY)) {
  await begin('01','导入当前库存','上传 Excel 或 CSV，核对批号、结余和来源。');
  await cue('这里使用四条教学库存。后续的订单会始终绑定上传时的库存快照。');
  await upload('A');await expand('核对库存明细');await wait(1600);
  await cue('先核对库存，再进入订单要求。');await button('open_conditions');await key('wb_product_use').waitFor();await end();

  await begin('02','填写胶囊或糖果的产品需求','核对历史来源，记录产品方的验收口径，保存可复用需求单。');
  await cue('胶囊可以查到台账中明确标注用途的历史配方。');await radio('wb_product_use','胶囊');
  await expand('参考同用途的历史生产单');await focus(details('参考同用途的历史生产单').locator('table').first());await wait(1500);
  await cue('切换到糖果，这份台账没有对上的糖果规格。以下数字由教程填写，仅供试算。');
  await radio('wb_product_use','糖果');await input('brief_variant','凝胶软糖（教学样例）');
  await input('brief_reference','教学试算 v1');await radio('brief_family','牛皮');
  await expand('添加成品验收项 · 成品质构硬度');await click(key('brief_enable_check').getByText('记录成品质构硬度'));
  await input('finished_max',5);await input('finished_method','按产品方确认的样品测试条件验收');
  await cue('成品质构硬度交给质检。实际进入配料计算的是订单的冻力、粘度与选材条件。');
  await input('number_target_weight_kg',1200);
  for(const [k,v] of [['bloom_min',210],['bloom_target',230],['bloom_max',245],['visc_min',2.6],['visc_target',3.0],['visc_max',3.3]]) await input('number_'+k,v);
  await expand('保存或载入常用产品需求');await cue('核对单可发送给产品方。JSON 需求单可在另一次演示中导入。');
  await download(key('alignment_page').locator('button, a').first(),'教学产品核对单.html');
  await download(key('save_product_template').locator('button, a').first(),'教学产品需求单.json');await end();

  await begin('03','选材、配方偏好与一句话要求','设置成本和质量余量，检查自然语言解析成了哪些条件。');
  await expand('来源、配方偏好与求解时间');
  await click(key('wb_modes').locator('input'));await click(page.getByRole('option',{name:'原料成本最低',exact:true}));
  await input('wb_safety_margin_bloom',2);
  await cue('本单先在冻力上下限各留 2 g，再在有效范围里比较原料成本。');
  await expand('用一句话补充要求');await input('patch_draft','每批至少 500 kg，生成 3 套方案，30 秒内给结果');
  await button('parse_requirements');await focus(key('delete_patch_0'));await wait(1000);
  await cue('逐条核对补充要求。每条都能修改或删除，确认页会显示最终条件与工具输入。');
  await button('review_conditions');await key('start_solve').waitFor();await wait(1000);await end();

  await begin('04','看求解、比较方案与质量贡献','查看实际求解状态、候选配方、二维目标图和每批的加权贡献。');
  await cue('确认本次余量与成本要求，启动真实 MILP 求解。');
  await click(page.getByText('已核对本次余量与成本要求',{exact:true}));await button('start_solve');
  await text('配方单').waitFor({timeout:45000});await ready();
  await focus(page.getByText('实际投料',{exact:true}));await wait(1200);
  if(await text('并排比较本次配方').count()){await focus(text('并排比较本次配方'));await wait(1000);}
  await cue('目标图中，每一条虚线都从入选批次指向本单目标。橙色菱形是混配预测。');
  await focus(text('入选半成品的冻力与粘度'));await wait(1300);
  await expand('查看各批投料与指标明细');await focus(text('查看各批对混配结果的贡献'));await wait(900);
  await cue('贡献按属性、该批投料和总投料计算。回放来自本次求解实际记录。');
  await expand('查看求解过程');await focus(details('查看求解过程').locator('iframe').first());await wait(1500);await end();

  await begin('05','下载生产单和本方案余库','下载结果、创建 PDF，并核对领料后的库存数量。');
  await cue('选中哪一套，生产单与余库就对应哪一套。先下载工厂版式的模拟生产单。');
  await download(page.getByText('下载当前方案的模拟生产单',{exact:true}),'教学模拟生产单.xlsx');
  await expand('打印本方案的生产单');await button('build_pdf');await text('下载生产单 PDF').waitFor({timeout:45000});
  await download(page.getByText('下载生产单 PDF',{exact:true}),'教学模拟生产单.pdf');
  await expand('本方案投料后的库存');await focus(text('本方案投料后的库存'));
  await cue('核对原库存、本次投料和剩余量。下载文件可以作为下一单的库存输入。');
  await button('generate_balance');await download(key('download_balance').locator('button, a').first(),'教学余库.csv');await end();

  await begin('06','只换库存，重新检查同一张需求单','已填要求保留。原配方标注旧快照，材料不足时求解自动禁用。');
  await cue('库存 B 每批只剩 300 kg，同一产品需求仍要求每批至少投 500 kg。');
  await button('jump_step_1');await upload('B');await button('open_conditions');
  await focus(key('solve_order_now'));await wait(1200);
  await cue('这里直接提示不足，原方案可对照查看。换回库存 A 后继续试算。');
  await expand('上次配方 · 条件或库存已变更');await wait(900);
  await button('jump_step_1');await upload('A');await button('open_conditions');await end();

  await begin('07','测算单套与多套合计产量','同一组质量条件下，比较单套上限和多套共享库存后的合计量。');
  await cue('切换任务，设置设备每套最多 700 kg。套数留空，由求解器安排。');
  await radio('mode_picker','测算库存可配量');await input('capacity_max',700);await input('capacity_min',500);
  await button('solve_order_now');await text('库存可配量').waitFor({timeout:55000});await ready();
  await focus(text('库存可配量'));await wait(1400);
  await cue('查看各套用料和总量。限时结果会区分已找到的产量和已经证明的最大产量。');await wait(1700);await end();

  }
  if (process.env.TUTORIAL_ONLY !== '09') {
  const next=await context.newPage();await attach(next);
  await begin('08','历史订单和前后驱接口','复算 160BL 历史订单，查看求解器实际输入以及后驱选择依据。');
  await cue('打开内置历史订单，复核牛皮来源、10 吨重量和历史试算范围。');
  await button('load_historical_order');await key('review_conditions').waitFor();await ready();
  await button('review_conditions');await expand('查看算法实际输入');await focus(text('查看算法实际输入'));await wait(1300);
  await cue('库存快照、订单条件和备选数一起传给求解器。可下载 JSON 交给前驱重放。');
  await button('start_solve');await text('配方单').waitFor({timeout:60000});await ready();
  await cue('这张历史订单有多个入选批次。点的大小表示实际投料，连线汇向本单目标，橙色菱形给出整套混配预测。');
  await focus(text('入选半成品的冻力与粘度'));await wait(2000);
  await expand('查看求解过程');await focus(details('查看求解过程').locator('iframe').first());await wait(1300);
  await expand('AI 结构化结果');
  await focus(text('下载当前候选的后驱调用 JSON'));await wait(1000);
  await cue('后驱通过请求 ID、库存快照和方案 ID 读取这套配方。');await end();
  }
  if (process.env.TUTORIAL_ONLY !== '08') {
    await attach(await context.newPage());
    await begin('09','比较不同配方偏好的代价','载入同一份产品需求，比较成本优先、批次精简和其他硬条件的真实结果。');
    await upload('A');await expand('保存或载入常用产品需求');
    await key('product_template').locator('input[type=file]').setInputFiles(resolve('教学产品需求单.json'));
    await button('apply_product_template');await button('open_conditions');
    await cue('已载入同一份教学需求。先算成本优先的方案，再改变偏好作对照。');
    await expand('来源、配方偏好与求解时间');
    await click(key('wb_modes').locator('input'));await click(page.getByRole('option',{name:'原料成本最低',exact:true}));
    await button('review_conditions');await button('start_solve');await text('配方单').waitFor({timeout:45000});await ready();
    await focus(text('预计原料成本'));await wait(800);await button('edit_conditions');
    await expand('来源、配方偏好与求解时间');
    const remove=key('wb_modes').locator('[aria-label*="Remove"], [aria-label*="Clear"],[role=button][aria-label*="移除"]');
    if(await remove.count()) await click(remove.first());
    else {await click(key('wb_modes').locator('input'));await page.keyboard.press('Backspace');await page.keyboard.press('Escape');await ready();}
    await click(key('wb_modes').locator('input'));await click(page.getByRole('option',{name:'使用批号最少',exact:true}));
    await input('wb_headroom_bloom',15);
    await cue('本次提高冻力下限，并优先精简批号。用户也可在这里选择库存轮转或指定不可同配的来源。');
    await focus(text('不可同配的皮种组合'));await wait(800);
    await button('review_conditions');await button('start_solve');await text('配方单').waitFor({timeout:45000});await ready();
    await focus(text('同一订单、同一库存的偏好对照'));await wait(1250);
    await cue('对照表的每一行来自一次实际求解，可直接比较投料量、批数、成本和距下限的余量。');
    await wait(1150);await end();
  }
})().catch(async err=>{
  clearInterval(timer);
  console.error(current,err.stack||err);
  if(page) {await page.screenshot({path:resolve('recording-error.png')}).catch(()=>{});fs.writeFileSync(resolve('recording-error.txt'),await page.locator('body').innerText().catch(()=>''));}
  if(encoder) encoder.kill();
  process.exitCode=1;
}).finally(async()=>{if(browser) await browser.close();});
