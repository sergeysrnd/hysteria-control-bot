// Official Telegram SDK: Android uses chat delivery; iOS tests the native gesture guard.
import {spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import {once} from 'node:events';
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';
import {chromium} from 'playwright-core';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const output=process.env.QA_OUTPUT_DIR;
let browser,server,activePage;
const results=[];
const errors=[],jobs=[];
try {
  if(output)await fs.mkdir(output,{recursive:true});
  const sdk=process.env.TELEGRAM_SDK_PATH ? await fs.readFile(process.env.TELEGRAM_SDK_PATH,'utf8') :
    await (await fetch('https://telegram.org/js/telegram-web-app.js',{signal:AbortSignal.timeout(30000)})).text();
  assert.ok(sdk.includes('WebAppDownloadFilePopupOpened'),'Official Telegram SDK did not load');
  server=spawn(process.execPath,['tests/fixture-server.mjs'],{cwd:root,env:{...process.env,HUI_FIXTURE_PORT:'0'},windowsHide:true,stdio:['ignore','pipe','pipe']});
  let startup='',diagnostics='';
  server.stderr.on('data',data=>diagnostics+=data);
  const base=await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error('Fixture startup timed out: '+diagnostics)),10000);
    server.once('exit',code=>{clearTimeout(timer);reject(new Error('Fixture stopped: '+code+' '+diagnostics));});
    server.stdout.on('data',data=>{startup+=data;const match=startup.match(/http:\/\/127\.0\.0\.1:\d+\//);if(match){clearTimeout(timer);resolve(match[0]);}});
  });
  browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHANNEL ? {channel:process.env.PLAYWRIGHT_CHANNEL} : {})});
  const page=await browser.newPage({viewport:{width:390,height:844}});
  activePage=page;
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',message=>{if(['error','warning'].includes(message.type()))errors.push(message.text());});
  page.on('request',request=>{if(request.url().endsWith('/api/jobs'))jobs.push(request.postDataJSON());});
  await page.addInitScript(()=>{
    window.review={lastClick:0,nativeRequests:[],nextStatus:'downloading'};
    document.addEventListener('pointerdown',()=>window.review.lastClick=Date.now(),true);
    window.TelegramWebviewProxy={postEvent(type,raw){
      if(type!=='web_app_request_file_download')return;
      const elapsed=Date.now()-window.review.lastClick, ignored=elapsed>10000;
      window.review.nativeRequests.push({elapsed,ignored,filename:JSON.parse(raw).file_name});
      if(ignored)return;
      const status=window.review.nextStatus;window.review.nextStatus='downloading';
      setTimeout(()=>window.Telegram.WebView.receiveEvent('file_download_requested',{status}),0);
    }};
  });
  let headCount=0;
  await page.route('https://review.invalid/**',async route=>{
    const req=route.request(),url=new URL(req.url());
    if(url.pathname==='/favicon.ico')return route.fulfill({status:204});
    if(url.pathname==='/fixture-telegram.js')return route.fulfill({contentType:'application/javascript',body:sdk});
    if(req.method()==='HEAD'&&url.pathname.startsWith('/api/download/')) {
      headCount++;await new Promise(resolve=>setTimeout(resolve,11000));
    }
    const upstream=await route.fetch({url:new URL(url.pathname+url.search,base).href});
    let body=await upstream.body();
    if(upstream.headers()['content-type']?.includes('application/json'))body=Buffer.from(body.toString().replaceAll(base.slice(0,-1),'https://review.invalid'));
    const headers={...upstream.headers()};delete headers['content-length'];
    await route.fulfill({status:upstream.status(),headers,body});
  });
  const params=new URLSearchParams({tgWebAppVersion:'8.0',tgWebAppPlatform:'android',tgWebAppData:'query_id=fixture&user=%7B%22id%22%3A7%7D'});
  await page.goto('https://review.invalid/#'+params);
  assert.equal(await page.title(),'Hysteria · Управление VPN');
  assert.equal(new URL(page.url()).origin,'https://review.invalid');
  assert.equal(await page.locator('vite-error-overlay').count(),0);
  await page.getByRole('button',{name:'Клиенты',exact:true}).click();
  await page.locator('.client-row[data-id="1"]').click();
  for(const mode of ['full','split']) {
    if(mode==='split')await page.getByRole('button',{name:'По списку',exact:true}).click();
    await page.getByRole('button',{name:'Получить файл в Telegram',exact:true}).click();
    await page.getByText('Файл отправлен в твой чат с ботом',{exact:true}).waitFor();
    const action=jobs.at(-1);
    assert.equal(action.action,'send_profile');assert.equal(action.data.mode,mode);
    assert.equal(action.data.id,1);
    assert.equal(await page.locator('[data-cmd="download"]').count(),0);
    assert.equal(await page.evaluate(()=>window.review.nativeRequests.length),0);
    if(output)await page.screenshot({path:path.join(output,`android-chat-${mode}.png`),fullPage:true});
    results.push({scenario:'Android chat delivery',mode,native_requests:0,action:action.action});
  }
  params.set('tgWebAppPlatform','ios');
  // Force a new document so the SDK does not keep the Android session in memory.
  await page.goto('https://review.invalid/?qa=ios#'+params);
  assert.equal(await page.evaluate(()=>window.Telegram.WebApp.platform),'ios');
  await page.getByRole('button',{name:'Клиенты',exact:true}).click();
  await page.locator('.client-row[data-id="1"]').click();
  for(const [index,mode] of ['full','split'].entries()) {
    if(mode==='split')await page.getByRole('button',{name:'По списку',exact:true}).click();
    const nativeBefore=await page.evaluate(()=>window.review.nativeRequests.length);
    await page.locator('[data-cmd="download"]').click();
    await page.getByRole('button',{name:'Скачать файл',exact:true}).waitFor({timeout:30000});
    assert.equal(await page.evaluate(()=>window.review.nativeRequests.length),nativeBefore,'Preparation must never request a native download');
    const headsBefore=headCount;
    if(output){await fs.mkdir(output,{recursive:true});await page.screenshot({path:path.join(output,`prepared-${mode}.png`),fullPage:true});}
    if(index===0)await page.evaluate(()=>window.review.nextStatus='cancelled');
    await page.getByRole('button',{name:'Скачать файл',exact:true}).click();
    await page.waitForFunction(count=>window.review.nativeRequests.length===count,nativeBefore+1);
    assert.equal(headCount,headsBefore,'The save click must not perform another HEAD');
    if(index===0) {
      await page.getByRole('button',{name:'Скачать файл',exact:true}).click();
      await page.waitForFunction(count=>window.review.nativeRequests.length===count,nativeBefore+2);
    }
    await page.getByText('Файл передан на скачивание.',{exact:true}).waitFor();
    const calls=await page.evaluate(()=>window.review.nativeRequests);
    assert.ok(calls.every(c=>!c.ignored&&c.elapsed<10000));
    assert.equal(calls.at(-1).filename,`sing-box-${mode}-client_phone.json`);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    results.push({scenario:'iOS slow native preparation',mode,head_delay_ms:11000,requests:calls.length,latest_click_age_ms:calls.at(-1).elapsed});
  }
  await page.close();
  const fallback=await browser.newPage({viewport:{width:1280,height:900},acceptDownloads:true});
  await fallback.route('**/favicon.ico',r=>r.fulfill({status:204}));
  await fallback.goto(base);
  await fallback.getByRole('button',{name:'Клиенты',exact:true}).click();
  await fallback.locator('.client-row[data-id="1"]').click();
  let downloads=0;fallback.on('download',()=>downloads++);
  await fallback.getByRole('button',{name:'Подготовить файл',exact:true}).click();
  await fallback.getByRole('button',{name:'Скачать файл',exact:true}).waitFor();
  assert.equal(downloads,0);
  const downloaded=fallback.waitForEvent('download');
  await fallback.getByRole('button',{name:'Скачать файл',exact:true}).click();
  const file=await downloaded;
  assert.equal(file.suggestedFilename(),'sing-box-full-client_phone.json');
  assert.equal(await file.failure(),null);assert.match(file.url(),/\/api\/download\/.*\.json$/);
  assert.equal(JSON.parse(await fs.readFile(await file.path(),'utf8')).fixture,true);
  results.push({scenario:'explicit fallback save',filename:file.suggestedFilename(),downloads});
  await fallback.close();
  assert.deepEqual(errors,[],'Relevant browser errors');
  const result={passed:true,browser_plugin:'not available; existing Playwright workflow',sdk_sha256:createHash('sha256').update(sdk).digest('hex'),actual_phone:false,console_errors:errors,results};
  if(output)await fs.writeFile(path.join(output,'profile-download-browser.json'),JSON.stringify(result,null,2));
  console.log(JSON.stringify(result));
} catch(error) {
  if(output&&activePage&&!activePage.isClosed()) {
    await activePage.screenshot({path:path.join(output,'failed.png'),fullPage:true});
    await fs.writeFile(path.join(output,'failed.txt'),await activePage.locator('body').innerText());
  }
  throw error;
} finally {
  if(browser)await browser.close();
  if(server&&server.exitCode===null&&server.signalCode===null){const stopped=once(server,'exit');server.kill();await stopped.catch(()=>{});}
}
