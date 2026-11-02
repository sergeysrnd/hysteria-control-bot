// Local browser QA only. This file and its synthetic authentication are never deployed.
import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';
import {randomBytes} from 'node:crypto';
const root = path.resolve('dist');
const port = Number(process.env.HUI_FIXTURE_PORT || 4173);
const now = () => Date.now()/1000;
const downloads = new Map();
const sample = (id,username,extra={}) => ({id,username,scope:'both',nodes:['primary','backup'],homeNode:'primary',quota:-1,download:512*1024**2,upload:20*1024**2,expireTime:253370736000000,kickUtilTime:0,deviceNo:3,deleted:0,online:false,device:0,remark:'',revision:'fixture-'+id,replica:{upload:0,download:0,device:0,deviceNo:3,online:false,quota:-1},activity:{online:false,complete:true,checkedAt:Date.now(),lastSeenAt:Date.now()-600000,lastConnectedAt:Date.now()-3600000},...extra});
const state = {features:{serverScopes:true},
  nodes:[
    {id:'primary',title:'Основной',address:'85.202.86.26',panel:true,running:true,checked:now(),cpu:8,memoryUsed:620*1024**2,memoryTotal:2*1024**3,diskUsed:3*1024**3,diskTotal:20*1024**3,uptime:314000,cores:2,version:'v2.12.3',panelVersion:'v0.0.25',online:2,devices:2,probe:{ok:true,checked:now()-12,seconds:2.1}},
    {id:'backup',title:'Резервный',address:'193.42.122.162',panel:true,running:true,checked:now(),cpu:4,memoryPercent:24,version:'v2.12.3',panelVersion:'v0.0.25',online:1,devices:1,probe:{ok:true,checked:now()-12,seconds:3.4}}
  ],
  clients:[sample(1,'client_phone',{remark:'Мой телефон',online:true,device:1,download:2*1024**3,upload:512*1024**2,replica:{download:1024**3,upload:256*1024**2,quota:-1,device:0,deviceNo:3,online:false}}),sample(2,'client_laptop',{remark:'Ноутбук',quota:10*1024**3,download:9*1024**3,upload:0,replica:{download:2*1024**3,upload:0,quota:10*1024**3,device:0,deviceNo:3,online:false}}),sample(3,'client_alex',{remark:'Алексей',deleted:1,download:0,upload:0}),sample(4,'client_legacy',{remark:'Telegram owner bot',replica:null})],
  checked:now(),clientsAvailable:true,jobs:[],botHistory:[],sync:{ok:true},errors:[]
};
const server = http.createServer(async(req,res) => {
  const send = (code,data,type='application/json') => {res.writeHead(code,{'Content-Type':type,'Cache-Control':'no-store'});res.end(type==='application/json'?JSON.stringify(data):data);};
  const u = new URL(req.url,'http://127.0.0.1');
  if(u.pathname==='/favicon.ico'){res.writeHead(204);res.end();return;}
  if(u.pathname.startsWith('/api/download/')) {
    const [, , , token, name]=u.pathname.split('/'), file=downloads.get(token);
    if(!file || file.name!==name || file.uses>=3)return send(410,{error:'Expired'});
    if(req.method!=='HEAD')file.uses++;
    const body=JSON.stringify(file.content);
    res.writeHead(200,{'Content-Type':'application/json; charset=utf-8','Content-Length':Buffer.byteLength(body),'Content-Disposition':`attachment; filename="${file.name}"`,'Access-Control-Allow-Origin':'https://web.telegram.org','Access-Control-Expose-Headers':'Content-Disposition','Cache-Control':'no-store'});
    res.end(req.method==='HEAD'?'':body);return;
  }
  if(u.pathname === '/fixture-telegram.js') return send(200,`window.Telegram={WebApp:{initData:'fixture-only-local',ready(){},expand(){},setHeaderColor(){},setBackgroundColor(){},isVersionAtLeast(){return false},BackButton:{show(){},hide(){},onClick(){}},onEvent(){}}}`, 'application/javascript');
  if(u.pathname === '/api/session') return send(200,{token:'fixture-owner-token'});
  if(u.pathname === '/api/state') {
    for (const a of state.clients) a.activity = {...a.activity,online:!!a.online,checkedAt:Date.now()};
    state.clients[0].activity.lastSeenAt = Date.now();
    state.clients[2].activity.lastSeenAt = null; state.clients[2].activity.lastConnectedAt = Date.now()-86400000;
    state.clients[3].activity.lastSeenAt = null; state.clients[3].activity.lastConnectedAt = null;
    return send(200,state);
  }
  if(u.pathname === '/api/jobs') {
    let raw='';for await(const part of req)raw+=part;
    const {action,data} = JSON.parse(raw);
    const j={id:Math.random().toString(36).slice(2),action,status:'running',message:action==='probe'?'Проверка резервного сервера…':'Выполняю операцию…',created:now(),current:action==='probe'?1:0,total:2};state.jobs.unshift(j);
    send(202,j);
    setTimeout(() => {
      if(action==='create') {
        const scope=data.scope||'both', id=(scope==='backup'?'b':'')+(state.clients.length+1);
        const a=sample(id,'client_'+data.name,{scope,nodes:scope==='both'?['primary','backup']:[scope],homeNode:scope==='backup'?'backup':'primary',replica:scope==='both'?{upload:0,download:0,device:0,deviceNo:3,online:false,quota:-1}:null,remark:data.remark || '',deviceNo:data.devices || 3});state.clients.push(a);j.result={clientId:a.id};
      }
      if(action==='disable')state.clients.find(x=>x.id===data.id).deleted=1;
      if(action==='enable')state.clients.find(x=>x.id===data.id).deleted=0;
      if(action==='edit') {
        const a=state.clients.find(x=>x.id===data.id);
        if ('remark' in data) a.remark=data.remark;
        if ('devices' in data) a.deviceNo=data.devices;
        if ('gb' in data) a.quota=data.gb ? data.gb*1024**3 : -1;
        if ('days' in data) a.expireTime=data.days ? Date.now()+data.days*86400000 : 253370736000000;
        if(a.scope==='both')a.replica={...a.replica,quota:a.quota,deviceNo:a.deviceNo};
      }
      if(action==='probe')for(const n of state.nodes)n.probe={ok:true,checked:now(),seconds:2};
      if(action==='download') {
        const a=state.clients.find(x=>x.id===data.id), scope=data.scope||a.scope||'both', name=`sing-box-${data.mode||'full'}${scope==='both'?'':'-'+scope}-${a.username}.json`, ticket=randomBytes(32).toString('base64url');
        downloads.set(ticket,{name,content:{fixture:true,mode:data.mode||'full',scope,outbounds:(scope==='both'?['primary','backup']:[scope]).map(node=>({type:'hysteria2',server:node+'.example.test'}))},uses:0});
        j.result={download:{url:`http://127.0.0.1:${server.address().port}/api/download/${ticket}/${name}`,name,expires:now()+120}};
      }
      j.status='success';j.message=action==='create'?'Клиент создан':action==='download'?'Профиль готов к скачиванию':'Готово';j.finished=now();j.current=2;
    },action==='probe'?10000:1000);
    return;
  }
  try {
    const p=path.resolve(root,'.'+(u.pathname==='/'?'/index.html':u.pathname));
    if(!p.startsWith(root+path.sep))return send(404,{});
    let content=await fs.readFile(p);
    const types={'.html':'text/html; charset=utf-8','.js':'application/javascript','.css':'text/css','.svg':'image/svg+xml','.woff':'font/woff','.woff2':'font/woff2'};
    if(p.endsWith('index.html'))content=Buffer.from(content.toString().replace('https://telegram.org/js/telegram-web-app.js','/fixture-telegram.js'));
    send(200,content,types[path.extname(p)] || 'application/octet-stream');
  }catch{send(404,{error:'Not found'});}
});
server.listen(port,'127.0.0.1',()=>console.log(`Local synthetic browser QA: http://127.0.0.1:${server.address().port}/`));
