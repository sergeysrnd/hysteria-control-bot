import {test} from 'node:test';
import assert from 'node:assert/strict';
import {saveProfile} from '../frontend/download.js';

const origin='https://tgbot.batldc.ru';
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
