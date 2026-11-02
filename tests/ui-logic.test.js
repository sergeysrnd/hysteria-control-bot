import {test} from 'node:test';
import assert from 'node:assert/strict';
import {profileScopes, scopeTitle} from '../frontend/logic.js';

test('single-server clients expose only their server and count its traffic once',()=>{
  for(const node of ['primary','backup']) {
    const a={nodes:[node],scope:node,homeNode:node,download:100,upload:50,quota:-1,replica:null};
    assert.deepEqual(profileScopes(a),[node]);
    assert.equal(clientTraffic(a).total,150);assert.equal(clientTraffic(a).complete,true);
    assert.equal(clientLimitLabel(a),'Без лимита');assert.ok(scopeTitle(node).includes('сервер'));
  }
  assert.deepEqual(profileScopes({nodes:['primary','backup']}),['both','primary','backup']);
});
import {escapeHTML, bytes, ago, clientState, clientActivity, filterClients, activeJob, percent, memoryPercent, countLabel, profileAvailable, visibleJob, clientComment, commentUpdate, clientEditValues, clientExpiryLabel, clientEditPatch, nodeTraffic, clientTraffic, trafficAmount, trafficLabel, trafficQuota, clientLimitLabel} from '../frontend/logic.js';
const base = {id:1,username:'client_phone',remark:'Телефон',expireTime:253370736000000,deleted:0,online:false,quota:-1,download:0,upload:0,kickUtilTime:0};
const clock = 1793253600000;
const presence = extra => ({...base,activity:{online:false,complete:true,checkedAt:clock,lastSeenAt:null,lastConnectedAt:null,...extra}});

test('activity ordering supports recent and old first and leaves never-connected clients last', () => {
  const rows=[{...presence({lastSeenAt:clock-600000}),id:1,username:'client_b'},
    {...presence({lastConnectedAt:clock-60000}),id:2,username:'client_a'},
    {...presence({}),id:3,username:'client_c'}];
  assert.deepEqual(filterClients(rows,'','all','recent',clock).map(a=>a.id),[2,1,3]);
  assert.deepEqual(filterClients(rows,'','all','oldest',clock).map(a=>a.id),[1,2,3]);
  assert.deepEqual(rows.map(a=>a.id),[1,2,3]);
});

test('current online is most recent and an unavailable node keeps its latest known activity', () => {
  const rows=[{...presence({online:true,lastSeenAt:clock-30000}),id:1,username:'client_z'},
    {...presence({online:null,lastSeenAt:clock-120000,lastConnectedAt:clock-1000}),id:2,username:'client_a'},
    {...presence({online:true,checkedAt:clock-120000,lastSeenAt:clock-120000}),id:3,username:'client_b'}];
  assert.deepEqual(filterClients(rows,'','all','recent',clock).map(a=>a.id),[1,2,3]);
  assert.deepEqual(filterClients(rows,'','all','oldest',clock).map(a=>a.id),[3,2,1]);
});

test('activity ordering preserves status/search filters with deterministic alphabetical ties', () => {
  const rows=[{...presence({lastSeenAt:clock-1000}),id:1,username:'client_z',deleted:1,remark:'Телефон'},
    {...presence({lastSeenAt:clock-1000}),id:2,username:'client_a',deleted:1,remark:'Телефон'},
    {...presence({online:true,lastSeenAt:clock}),id:3,username:'client_online',remark:'Телефон'}];
  assert.deepEqual(filterClients(rows,'телефон','disabled','recent',clock).map(a=>a.id),[2,1]);
  assert.deepEqual(filterClients(rows,'телефон','online','oldest',clock).map(a=>a.id),[3]);
  assert.deepEqual(filterClients(rows,'missing','all','recent',clock),[]);
});

test('invalid activity timestamps remain at the end in both directions', () => {
  const rows=[{...presence({lastSeenAt:NaN,lastConnectedAt:clock+900000}),id:1,username:'client_a'},
    {...presence({lastConnectedAt:clock-1000}),id:2,username:'client_z'}];
  for (const sort of ['recent','oldest']) assert.deepEqual(filterClients(rows,'','all',sort,clock).map(a=>a.id),[2,1]);
});

test('reopening an edited client retains saved quota devices and comment', () => {
  const account={...base,quota:25*1024**3,deviceNo:5,remark:'Рабочий телефон'};
  assert.deepEqual(clientEditValues(account),{gb:25,devices:5,remark:'Рабочий телефон'});
  assert.equal(clientEditValues({...account,quota:-1}).gb,0);
});

test('expiry shows the actual Moscow date including expired and unlimited access', () => {
  assert.match(clientExpiryLabel({...base,expireTime:clock+3600000},clock),/Доступ до .*2026.*МСК/);
  assert.match(clientExpiryLabel({...base,expireTime:clock-1},clock),/^Срок истёк /);
  assert.equal(clientExpiryLabel(base,clock),'Без срока');
  assert.equal(clientExpiryLabel({...base,expireTime:NaN},clock),'Нет данных о сроке');
});

test('saving a reopened form cannot silently reset quota renew expiry or clear a hidden legacy comment', () => {
  const account={...base,quota:25*1024**3,deviceNo:5,expireTime:clock+123456,remark:'Telegram owner bot'};
  assert.deepEqual(clientEditPatch(account,{...clientEditValues(account),expiry_mode:'keep',days:30}),{});
  assert.deepEqual(clientEditPatch(account,{...clientEditValues(account),expiry_mode:'keep',remark:'Новый комментарий'}),{remark:'Новый комментарий'});
  assert.deepEqual(clientEditPatch({...account,quota:1.5*1024**3},{gb:1.5,expiry_mode:'keep'}),{});
});

test('only explicit changed fields are sent and unlimited access has a separate action', () => {
  const account={...base,quota:25*1024**3,deviceNo:5,expireTime:clock+1000};
  assert.deepEqual(clientEditPatch(account,{...clientEditValues(account),gb:40,expiry_mode:'keep'}),{gb:40});
  assert.deepEqual(clientEditPatch(account,{...clientEditValues(account),expiry_mode:'unlimited'}),{days:0});
  assert.deepEqual(clientEditPatch(account,{...clientEditValues(account),expiry_mode:'days',days:30}),{days:30});
  assert.deepEqual(clientEditPatch(base,{...clientEditValues(base),expiry_mode:'unlimited'}),{});
});

test('invalid replacement durations and fractional limits are rejected before submitting', () => {
  for (const days of [undefined,0,-1,1.5,3651]) assert.throws(()=>clientEditPatch(base,{expiry_mode:'days',days}));
  for (const gb of [-1,1.5,100001]) assert.throws(()=>clientEditPatch(base,{expiry_mode:'keep',gb}));
  assert.throws(()=>clientEditPatch(base,{expiry_mode:'unknown'}));
});

test('activity shows current online on either server only while data is fresh', () => {
  const a = presence({online:true,lastSeenAt:clock});
  assert.equal(clientActivity(a,clock).label,'Сейчас онлайн');
  assert.equal(clientActivity(a,clock+120000).label,'Был онлайн: 2 мин. назад');
  assert.match(clientActivity(a,clock+120000).detail,/уточняется/);
  assert.equal(clientState(a,clock).label,'Подключён');
  assert.equal(clientState(a,clock+120000).label,'Доступ открыт');
});

test('observed presence and an old connection timestamp have different labels', () => {
  assert.equal(clientActivity(presence({lastSeenAt:clock-600000}),clock).label,'Был онлайн: 10 мин. назад');
  const connected = clientActivity(presence({lastConnectedAt:clock-600000}),clock);
  assert.equal(connected.label,'Подключался: 10 мин. назад');
  assert.match(connected.detail,/Последнее подключение: .*2026.*МСК/);
  assert.equal(clientActivity(presence({lastSeenAt:clock-600000,lastConnectedAt:clock-60000}),clock).label,'Подключался: 1 мин. назад');
});

test('no connections differs from unavailable panels and does not show the Unix epoch', () => {
  assert.equal(clientActivity(presence({}),clock).label,'Подключений пока не было');
  assert.equal(clientActivity(presence({online:null,complete:false}),clock).label,'Статус уточняется');
  for (const lastSeenAt of [0,-1,Infinity,NaN,'1793253600000',clock+900000]) {
    assert.equal(clientActivity(presence({lastSeenAt}),clock).timestamp,null);
  }
  assert.equal(clientActivity(base,clock).label,'Статус уточняется');
});

test('a failed node preserves known activity without claiming current offline/online', () => {
  const a = presence({online:null,complete:false,lastSeenAt:clock-300000});
  assert.equal(clientActivity(a,clock).label,'Был онлайн: 5 мин. назад');
  assert.match(clientActivity(a,clock).detail,/уточняется/);
  assert.equal(clientState({...a,online:true,replica:{online:true}},clock).label,'Доступ открыт');
});
test('user controlled client names/comments cannot inject HTML', () => {
  assert.equal(escapeHTML('<img src=x onerror="a()">&\''), '&lt;img src=x onerror=&quot;a()&quot;&gt;&amp;&#39;');
});
test('online on backup counts as online, not as offline primary', () => {
  const a = {...base,replica:{online:true,quota:-1}};
  assert.equal(clientState(a).label,'Подключён');
  assert.equal(filterClients([a],'phone','online').length,1);
});
test('disabled and expired override stale online counters', () => {
  assert.equal(clientState({...base,deleted:1,online:true}).label,'Отключён');
  assert.equal(clientState({...base,expireTime:1,online:true}).label,'Срок истёк');
});
test('search includes comments and keeps disabled filtering independent', () => {
  assert.equal(filterClients([{...base,deleted:1}], 'телеф','disabled').length,1);
  assert.equal(filterClients([{...base,deleted:1}], 'no-match','disabled').length,0);
});
test('one exhausted node does not mean both nodes exhausted', () => {
  assert.equal(clientState({...base,quota:10,upload:20,replica:{quota:10,upload:0,download:0}}).label,'Доступ открыт');
  assert.equal(clientState({...base,quota:10,upload:20,replica:{quota:10,upload:20,download:0}}).label,'Лимит исчерпан');
});
test('unknown metrics are not displayed as zero', () => {
  assert.equal(bytes(null),'—');
  assert.equal(bytes(0),'0 МБ');
  assert.equal(ago(null),'Ещё не обновлялось');
});
test('freshness and queued operations are explicit', () => {
  assert.equal(ago(100,130),'30 сек. назад');
  assert.equal(activeJob({jobs:[{status:'success'},{id:'q',status:'queued'}]}).id,'q');
});
test('memory uses percent for both nodes and preserves a real zero', () => {
  assert.equal(memoryPercent({memoryUsed:620*1024**2,memoryTotal:2*1024**3}),'30%');
  assert.equal(memoryPercent({memoryPercent:24}),'24%');
  assert.equal(memoryPercent({memoryPercent:0,memoryUsed:1,memoryTotal:2}),'0%');
  assert.equal(memoryPercent({memoryUsed:20,memoryTotal:null}),'Нет данных');
  assert.equal(memoryPercent({memoryPercent:undefined}),'Нет данных');
  assert.equal(percent(Infinity),'Нет данных');
  assert.equal(percent(-2),'Нет данных');
});
test('memory prefers the same panel metric on both nodes', () => {
  assert.equal(memoryPercent({memoryPercent:40.2,memoryUsed:1,memoryTotal:2}),'40%');
  assert.equal(memoryPercent({memoryPercent:101,memoryUsed:1,memoryTotal:2}),'50%');
});
test('Russian client counts handle 1 2 5 and teens', () => {
  for (const [n,label] of [[0,'0 клиентов'],[1,'1 клиент'],[2,'2 клиента'],[4,'4 клиента'],[5,'5 клиентов'],[11,'11 клиентов'],[21,'21 клиент'],[22,'22 клиента'],[114,'114 клиентов']]) assert.equal(countLabel(n),label);
});
test('an enabled disconnected client is not presented as broken', () => {
  assert.equal(clientState(base).label,'Доступ открыт');
  assert.equal(filterClients([{...base,deleted:1,online:true}],'','online').length,0);
  assert.equal(filterClients([{...base,expireTime:1,online:true}],'','online').length,0);
});
test('expired and disabled clients cannot request a profile from the UI', () => {
  assert.equal(profileAvailable(base),true);
  assert.equal(profileAvailable({...base,deleted:1}),false);
  assert.equal(profileAvailable({...base,expireTime:1}),false);
});
test('old operation banners expire while long running jobs stay visible', () => {
  assert.equal(visibleJob({jobs:[{id:'old',status:'success',finished:10}]},200),undefined);
  assert.equal(visibleJob({jobs:[{id:'recent',status:'partial',finished:150}]},200).id,'recent');
  assert.equal(visibleJob({jobs:[{id:'old',status:'success',finished:190},{id:'running',status:'running',created:1}]},200).id,'running');
});
test('legacy automatic labels are hidden without changing stored comments', () => {
  for (const remark of ['Telegram owner bot','telegram bot owner','  TELEGRAM   owner bot  ']) {
    const account={...base,remark};
    assert.equal(clientComment(account),'');
    assert.equal(account.remark,remark);
    assert.deepEqual(commentUpdate(account,''),{});
  }
});
test('useful comments including longer text mentioning the bot remain visible and searchable', () => {
  for (const remark of ['Телефон мамы','Ноутбук','Telegram owner bot — рабочий ПК','Алексей <тест>']) {
    assert.equal(clientComment({...base,remark}),remark);
    assert.equal(filterClients([{...base,remark}],remark,'all').length,1);
  }
  assert.equal(clientComment({}),'');
  assert.equal(filterClients([{...base,remark:'Telegram owner bot'}],'owner','all').length,0);
});
test('comment edit preserves unchanged data but allows useful replacement and clearing', () => {
  assert.deepEqual(commentUpdate({...base,remark:'Telegram owner bot'},'Телефон мамы'),{remark:'Телефон мамы'});
  assert.deepEqual(commentUpdate({...base,remark:'Телефон мамы'},'Телефон мамы'),{});
  assert.deepEqual(commentUpdate({...base,remark:'Телефон мамы'},''),{remark:''});
});
test('client traffic sums both directions on both nodes exactly once', () => {
  const a={...base,download:100,upload:20,device:3,replica:{download:300,upload:40,device:2}};
  assert.deepEqual(clientTraffic(a),{primary:120,backup:340,total:460,complete:true});
  assert.equal(clientTraffic({...a,download:0,upload:0,replica:{download:0,upload:0}}).total,0);
  assert.equal(trafficAmount(460),'<1 МБ');
});
test('missing node counters produce a lower bound instead of a complete zero', () => {
  const a={...base,download:2*1024**3,upload:0,replica:null};
  assert.equal(trafficLabel(a),'от 2 ГБ');
  assert.equal(clientTraffic(a).complete,false);
  assert.equal(nodeTraffic({download:1,upload:null}),null);
  assert.equal(nodeTraffic({download:-1,upload:0}),null);
  assert.equal(nodeTraffic({download:NaN,upload:0}),null);
  assert.equal(trafficLabel({download:null,upload:null,replica:null}),'Нет данных');
  assert.equal(clientTraffic({download:null,upload:null,replica:{download:12,upload:8}}).total,20);
});
test('combined traffic does not consume a shared quota across nodes', () => {
  const a={...base,download:80,upload:0,quota:100,replica:{download:80,upload:0,quota:100}};
  assert.equal(clientTraffic(a).total,160);
  assert.equal(trafficQuota(a).percent,80);
  assert.equal(trafficQuota(a.replica).percent,80);
  assert.equal(clientState(a).label,'Доступ открыт');
  assert.equal(clientLimitLabel(a),'0 МБ на сервер');
  assert.equal(clientLimitLabel({...a,replica:{...a.replica,quota:200}}),'Разные лимиты');
});
test('quota bars handle zero exhausted unlimited and unknown limits', () => {
  assert.equal(trafficQuota({download:0,upload:0,quota:0}).percent,100);
  assert.equal(trafficQuota({download:20,upload:5,quota:10}).percent,100);
  assert.equal(trafficQuota({download:20,upload:5,quota:-1}),null);
  assert.equal(trafficQuota({download:20,upload:5}),null);
  assert.equal(trafficQuota({download:null,upload:5,quota:10}),null);
  assert.equal(clientLimitLabel({...base,replica:{quota:-1}}),'Без лимита');
  assert.equal(clientLimitLabel({...base,replica:null}),'Лимиты по серверам');
});
test('traffic sorting includes backup usage preserves filters and puts unknown data last', () => {
  const rows=[{...base,id:1,username:'client_a',download:50,upload:0,replica:{download:0,upload:0}},
    {...base,id:2,username:'client_b',download:10,upload:0,replica:{download:90,upload:0}},
    {...base,id:3,username:'client_c',download:null,upload:null,replica:null}];
  assert.deepEqual(filterClients(rows,'','all','traffic').map(x=>x.id),[2,1,3]);
  assert.deepEqual(filterClients(rows,'','all').map(x=>x.id),[1,2,3]);
  assert.deepEqual(filterClients(rows,'client_a','all','traffic').map(x=>x.id),[1]);
  assert.deepEqual(rows.map(x=>x.id),[1,2,3]);
});
