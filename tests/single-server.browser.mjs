// Synthetic local QA; no live clients or Telegram messages are created.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';
import {chromium} from 'playwright-core';

const output=process.env.QA_OUTPUT_DIR;
let server,browser;
const errors=[],requests=[];
try {
  if(output)await fs.mkdir(output,{recursive:true});
  server=spawn(process.execPath,['tests/fixture-server.mjs'],{cwd:process.cwd(),windowsHide:true,
    env:{...process.env,HUI_FIXTURE_PORT:'0',HUI_FIXTURE_SINGLE:'1'},stdio:['ignore','pipe','pipe']});
  let text='';
  const base=await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error('Fixture startup timed out')),10000);
    server.once('exit',code=>reject(new Error('Fixture exited: '+code)));
    server.stdout.on('data',data=>{text+=data;const match=text.match(/http:\/\/127\.0\.0\.1:\d+\//);if(match){clearTimeout(timer);resolve(match[0]);}});
  });
  browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHANNEL?{channel:process.env.PLAYWRIGHT_CHANNEL}:{})});
  const page=await browser.newPage({viewport:{width:390,height:844}});
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',message=>{if(['error','warning'].includes(message.type()))errors.push(message.text());});
  page.on('request',request=>{if(request.url().endsWith('/api/jobs'))requests.push(request.postDataJSON());});
  await page.goto(base);
  assert.equal(new URL(page.url()).origin,new URL(base).origin);
  assert.equal(await page.title(),'Hysteria · Управление VPN');
  await page.getByRole('button',{name:'VPN работает. Состояние сервера',exact:true}).waitFor();
  assert.equal(await page.locator('.overview-client').count(),3);
  assert.equal(await page.locator('vite-error-overlay').count(),0);
  assert.doesNotMatch(await page.locator('body').innerText(),/обоих серверах|резервный/i);
  await page.getByRole('button',{name:'Сервер',exact:true}).click();
  assert.equal(await page.locator('.server').count(),1);
  assert.ok((await page.locator('body').innerText()).includes('203.0.113.23'));
  assert.equal(await page.getByRole('button',{name:'Синхронизировать клиентов',exact:true}).count(),0);
  await page.getByRole('button',{name:'Клиенты',exact:true}).click();
  await page.locator('.client-row[data-id="1"]').click();
  assert.equal(await page.locator('#profile-scope').count(),0);
  for(const mode of ['full','split']){
    await page.getByRole('button',{name:mode==='full'?'Весь интернет':'По списку',exact:true}).click();
    await page.locator('button[data-cmd="download"]').click();
    await page.getByRole('button',{name:'Скачать файл',exact:true}).waitFor();
    const [download]=await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:'Скачать файл',exact:true}).click()]);
    const config=JSON.parse(await fs.readFile(await download.path(),'utf8'));
    assert.equal(config.mode,mode);
    assert.deepEqual(config.outbounds.map(o=>o.server),['203.0.113.23']);
  }
  if(output)await page.screenshot({path:path.join(output,'single-node-mobile.png'),fullPage:true});
  await page.getByRole('button',{name:'К списку клиентов',exact:true}).click();
  await page.getByRole('button',{name:'Добавить клиента',exact:true}).click();
  assert.equal(await page.locator('select[name="scope"]').count(),0);
  await page.locator('input[name="name"]').fill('new_phone');
  await page.getByRole('button',{name:'Создать клиента',exact:true}).click();
  await page.getByRole('heading',{name:'new_phone',exact:true}).waitFor();
  assert.equal(requests.find(r=>r.action==='create').data.scope,'primary');
  assert.ok(requests.filter(r=>r.action==='download').every(r=>r.data.scope==='primary'));
  await page.setViewportSize({width:1280,height:900});
  await page.getByRole('button',{name:'Сервер',exact:true}).click();
  if(output)await page.screenshot({path:path.join(output,'single-node-desktop.png'),fullPage:true});
  assert.deepEqual(errors,[]);
  const result={passed:true,browser_plugin:'not available; existing Playwright workflow',viewports:['390x844','1280x900'],
    single_server:true,no_server_selectors:true,full_and_split_download:true,new_client:true,console_errors:errors};
  if(output)await fs.writeFile(path.join(output,'single-node-browser.json'),JSON.stringify(result,null,2));
  console.log(JSON.stringify(result));
} finally {
  await browser?.close();
  if(server&&server.exitCode===null&&server.signalCode===null){server.kill();await new Promise(resolve=>server.once('exit',resolve));}
}
