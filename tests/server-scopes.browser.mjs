// Synthetic fixture only: no Telegram messages or production client mutations.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {chromium} from 'playwright-core';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const output=process.env.QA_OUTPUT_DIR;
let server,browser;
const errors=[],requests=[];
try {
  if(output)await fs.mkdir(output,{recursive:true});
  server=spawn(process.execPath,['tests/fixture-server.mjs'],{cwd:root,env:{...process.env,HUI_FIXTURE_PORT:'0'},windowsHide:true,stdio:['ignore','pipe','pipe']});
  let text='',diagnostics='';server.stderr.on('data',data=>diagnostics+=data);
  const base=await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error('Fixture startup timed out: '+diagnostics)),10000);
    server.once('exit',code=>{clearTimeout(timer);reject(new Error('Fixture exited: '+code));});
    server.stdout.on('data',data=>{text+=data;const match=text.match(/http:\/\/127\.0\.0\.1:\d+\//);if(match){clearTimeout(timer);resolve(match[0]);}});
  });
  browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHANNEL?{channel:process.env.PLAYWRIGHT_CHANNEL}:{})});
  const page=await browser.newPage({viewport:{width:390,height:844}});
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',message=>{if(message.type()==='error')errors.push(message.text());});
  page.on('request',request=>{if(request.url().endsWith('/api/jobs'))requests.push(request.postDataJSON());});
  await page.goto(base);
  assert.equal(new URL(page.url()).origin,new URL(base).origin);
  assert.ok(await page.title());
  await page.getByRole('heading',{name:'Обзор',exact:true}).waitFor();
  await page.getByRole('button',{name:'Клиенты',exact:true}).click();
  await page.locator('.client-row[data-id="1"]').click();
  await page.getByLabel('Сервер профиля',{exact:true}).selectOption('backup');
  await page.getByRole('button',{name:'Подготовить файл',exact:true}).click();
  await page.getByRole('button',{name:'Скачать файл',exact:true}).waitFor();
  await page.getByLabel('Сервер профиля',{exact:true}).selectOption('primary');
  assert.equal(await page.getByRole('button',{name:'Скачать файл',exact:true}).count(),0,'Switching servers must hide the prepared file');
  await page.getByRole('button',{name:'Подготовить файл',exact:true}).click();
  await page.getByRole('button',{name:'Скачать файл',exact:true}).waitFor();
  const [primaryDownload]=await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:'Скачать файл',exact:true}).click()]);
  assert.match(primaryDownload.suggestedFilename(),/full-primary-client_phone\.json$/);
  const primaryBody=JSON.parse(await fs.readFile(await primaryDownload.path(),'utf8'));
  assert.deepEqual(primaryBody.outbounds.map(o=>o.server),['primary.example.test']);
  await page.getByRole('button',{name:'К списку клиентов',exact:true}).click();
  await page.getByRole('button',{name:'Добавить клиента',exact:true}).click();
  await page.locator('input[name="name"]').fill('backup_only');
  await page.getByLabel('Создать на сервере',{exact:true}).selectOption('backup');
  await page.getByRole('button',{name:'Создать клиента',exact:true}).click();
  await page.getByRole('heading',{name:'backup_only',exact:true}).waitFor();
  assert.deepEqual(await page.locator('#profile-scope option').evaluateAll(options=>options.map(o=>o.value)),['backup']);
  await page.getByRole('button',{name:'По списку',exact:true}).click();
  await page.getByRole('button',{name:'Подготовить файл',exact:true}).click();
  await page.getByRole('button',{name:'Скачать файл',exact:true}).waitFor();
  if(output)await page.screenshot({path:path.join(output,'scopes-mobile-backup.png'),fullPage:true});
  const [backupDownload]=await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:'Скачать файл',exact:true}).click()]);
  assert.match(backupDownload.suggestedFilename(),/split-backup-client_backup_only\.json$/);
  const backupBody=JSON.parse(await fs.readFile(await backupDownload.path(),'utf8'));
  assert.deepEqual(backupBody.outbounds.map(o=>o.server),['backup.example.test']);
  const created=requests.find(r=>r.action==='create');assert.equal(created.data.scope,'backup');
  assert.deepEqual(requests.filter(r=>r.action==='download').map(r=>r.data.scope),['backup','primary','backup']);
  await page.reload();await page.getByRole('button',{name:'Клиенты',exact:true}).click();
  await page.locator('.client-row').filter({hasText:'backup_only'}).click();
  assert.equal(await page.getByLabel('Сервер профиля',{exact:true}).inputValue(),'backup');
  await page.setViewportSize({width:1280,height:900});
  await page.getByRole('button',{name:'К списку клиентов',exact:true}).click();
  await page.getByRole('button',{name:'Добавить клиента',exact:true}).click();
  assert.equal(await page.getByLabel('Создать на сервере',{exact:true}).locator('option').count(),3);
  if(output)await page.screenshot({path:path.join(output,'scopes-desktop-create.png'),fullPage:true});
  assert.deepEqual(errors,[]);
  const result={passed:true,browser_plugin:'not available; existing Playwright workflow',viewports:['390x844','1280x900'],create_backup:true,download_primary_and_backup:true,scope_switch_invalidates_file:true,selection_after_reload:true,console_errors:errors};
  if(output)await fs.writeFile(path.join(output,'server-scopes-browser.json'),JSON.stringify(result,null,2));
  console.log(JSON.stringify(result));
} finally {
  await browser?.close();
  if(server&&server.exitCode===null&&server.signalCode===null){server.kill();await new Promise(resolve=>server.once('exit',resolve));}
}
