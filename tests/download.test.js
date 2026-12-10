import {test} from 'node:test';
import assert from 'node:assert/strict';
import {saveProfile, ProfileDownload} from '../frontend/download.js';

test('a prepared file belongs to the selected server as well as client and mode',async()=>{
  const now=Date.now(), origin='https://miniapp.example.test', name='sing-box-full-backup-client_fixture.json';
  const request=async()=>({ok:true,headers:new Headers({'Content-Type':'application/json','Content-Disposition':`attachment; filename="${name}"`})});
  const download={name,url:origin+'/api/download/'+'b'.repeat(43)+'/'+name,expires:now/1000+120};
  const owner={id:1,mode:'full',scope:'backup',revision:'fixture'};
  const state=new ProfileDownload({origin,request,now:()=>now});
  state.begin(owner);state.attach(owner,'job');await state.check('job',download);
  assert.equal(state.view(owner).phase,'ready');
  for(const scope of ['primary','both']) {
    assert.equal(state.view({...owner,scope}).phase,'idle');
    assert.equal(state.save({...owner,scope},{}),false);
  }
  assert.equal(state.view(owner).phase,'ready');
});

const origin='https://miniapp.example.test';
const file={name:'sing-box-full-client_fixture.json',url:origin+'/api/download/'+'a'.repeat(43)+'/sing-box-full-client_fixture.json'};
function environment(telegram) {
  const events=[], link={click(){events.push(['click',this.href,this.download]);},remove(){events.push(['remove']);}};
  const document={createElement(tag){assert.equal(tag,'a');return link;},body:{append(a){assert.equal(a,link);events.push(['append']);}}};
  return {events,link,options:{origin,telegram,document}};
}
test('first and repeated fallback downloads keep a real HTTP .json filename without blobs',()=>{
  const env=environment({isVersionAtLeast:()=>false});
  saveProfile(file,env.options);saveProfile(file,env.options);
  assert.deepEqual(env.events,[['append'],['click',file.url,file.name],['remove'],['append'],['click',file.url,file.name],['remove']]);
});
test('native Telegram download gets the same URL and full filename',()=>{
  let sent;
  const env=environment({isVersionAtLeast:v=>v==='8.0',downloadFile:params=>{sent=params;}});
  saveProfile(file,env.options);
  assert.deepEqual(sent,{url:file.url,file_name:file.name});assert.deepEqual(env.events,[]);
});

test('Android never starts the background system downloader for a profile',()=>{
  const env=environment({platform:'android',isVersionAtLeast:()=>true,downloadFile:()=>assert.fail('Android native downloader must not start')});
  assert.throws(()=>saveProfile(file,env.options),/Получить файл в Telegram/);
  assert.deepEqual(env.events,[]);
});
test('a cancelled native popup never starts a second download',()=>{
  let cancelled=0;
  const env=environment({isVersionAtLeast:()=>true,downloadFile:(params,callback)=>callback(false)});
  saveProfile(file,{...env.options,cancelled:()=>cancelled++});
  assert.equal(cancelled,1);assert.deepEqual(env.events,[]);
});
test('missing names cross-origin URLs and HTML pages cannot be saved as VPN profiles',()=>{
  const env=environment();
  for (const bad of [{...file,name:'hysteria'},{...file,name:undefined},{...file,name:'a/b.json'},
    {...file,url:'https://example.org'+new URL(file.url).pathname},{...file,url:origin+'/'},
    {...file,url:'blob:'+origin+'/fixture'}]) assert.throws(()=>saveProfile(bad,env.options));
  assert.deepEqual(env.events,[]);
});

const clock=1793253600000;
const owner={id:1,mode:'full',revision:'original'};
const preparedFile={...file,expires:clock/1000+120};
const head=(status=200,type='application/json; charset=utf-8')=>({ok:status===200,status,headers:new Headers({'Content-Type':type,'Content-Disposition':`attachment; filename="${file.name}"`})});

test('a slow preparation never downloads automatically; a fresh click saves synchronously',async()=>{
  let now=clock, release, checks=0, calls=0, lastClick=clock;
  const flow=new ProfileDownload({origin,now:()=>now,request:()=>{checks++;return new Promise(resolve=>release=resolve);}});
  flow.begin(owner);flow.attach(owner,'job');
  const pending=flow.check('job',preparedFile);
  now+=15000;
  assert.equal(flow.view(owner).phase,'checking');assert.equal(calls,0);
  release(head());await pending;
  assert.equal(flow.view(owner).phase,'ready');assert.equal(calls,0);
  lastClick=now;
  const env=environment({isVersionAtLeast:()=>true,downloadFile:(params,callback)=>{
    assert.ok(now-lastClick<10000);calls++;callback(true);
  }});
  assert.equal(flow.save(owner,env.options),true);
  assert.equal(calls,1);assert.equal(checks,1);assert.equal(flow.view(owner).phase,'done');
});

test('a native popup blocks double taps and cancellation permits another fresh click',async()=>{
  let callback,calls=0;
  const flow=new ProfileDownload({origin,now:()=>clock,request:async()=>head()});
  flow.begin(owner);flow.attach(owner,'job');await flow.check('job',preparedFile);
  const env=environment({isVersionAtLeast:()=>true,downloadFile:(params,cb)=>{calls++;callback=cb;}});
  flow.save(owner,env.options);assert.equal(flow.save(owner,env.options),false);assert.equal(calls,1);
  callback(false);assert.equal(flow.view(owner).phase,'ready');
  flow.save(owner,env.options);assert.equal(calls,2);callback(true);
  assert.equal(flow.view(owner).phase,'done');
});

test('expired links require preparation again without making a native request',async()=>{
  let now=clock;
  const flow=new ProfileDownload({origin,now:()=>now,request:async()=>head()});
  flow.begin(owner);flow.attach(owner,'job');await flow.check('job',preparedFile);
  now+=116000;
  const env=environment({isVersionAtLeast:()=>true,downloadFile:()=>assert.fail('Expired native request')});
  assert.equal(flow.view(owner).phase,'expired');assert.equal(flow.save(owner,env.options),false);
  assert.equal(flow.view(owner).phase,'error');
});

test('only the prepared client mode and revision can save a profile',async()=>{
  const flow=new ProfileDownload({origin,now:()=>clock,request:async()=>head()});
  flow.begin(owner);flow.attach(owner,'job');await flow.check('job',preparedFile);
  const env=environment();
  for(const other of [{...owner,id:2},{...owner,mode:'split'},{...owner,revision:'new'}]) {
    assert.equal(flow.view(other).phase,'idle');assert.equal(flow.save(other,env.options),false);
  }
  assert.deepEqual(env.events,[]);
});

test('expired and HTML responses cannot produce a download button',async()=>{
  for(const response of [head(410),head(200,'text/html')]) {
    const flow=new ProfileDownload({origin,now:()=>clock,request:async()=>response});
    flow.begin(owner);flow.attach(owner,'job');await flow.check('job',preparedFile);
    assert.equal(flow.view(owner).phase,'error');assert.equal(flow.save(owner,environment().options),false);
  }
});

test('an old preparation cannot overwrite a newer request or survive logout',async()=>{
  const releases=[];
  const flow=new ProfileDownload({origin,now:()=>clock,request:()=>new Promise(resolve=>releases.push(resolve))});
  flow.begin(owner);flow.attach(owner,'old');const old=flow.check('old',preparedFile);
  flow.begin(owner);flow.attach(owner,'new');const fresh=flow.check('new',preparedFile);
  releases[1](head());await fresh;releases[0](head());await old;
  assert.equal(flow.state.jobId,'new');assert.equal(flow.view(owner).phase,'ready');
  flow.clear();assert.equal(flow.view(owner).phase,'idle');
});
