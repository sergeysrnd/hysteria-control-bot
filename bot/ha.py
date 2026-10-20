"""Independent H-UI replicas, explicit partial failures and client-side URLTest."""
import copy
import json
import secrets
import time
import urllib.parse


def automatic_profile(config,replica):
    cfg=copy.deepcopy(config)
    primary=next(o for o in cfg['outbounds'] if o['type']=='hysteria2')
    original=primary['tag'];primary['tag']=original+'-primary'
    backup=copy.deepcopy(replica);backup['tag']=original+'-backup'
    backup['password']=primary['password']
    cfg['outbounds'].extend([backup,{'type':'urltest','tag':original,
        # A literal HTTPS IP avoids resolving the health URL through the group being tested.
        'outbounds':[primary['tag'],backup['tag']],'url':'https://1.1.1.1/cdn-cgi/trace',
        'interval':'30s','tolerance':150,'interrupt_exist_connections':True}])
    return cfg


class ReplicatedPanel:
    FIELDS=('username','quota','expireTime','deviceNo','deleted','remark')
    MUTATIONS=('/account/saveAccount','/account/updateAccount','/account/deleteAccount',
               '/account/resetTraffic','/account/releaseKickAccount','/hysteria2/hysteria2Kick')

    def __init__(self,primary,replica,store,UserError):
        self.primary=primary;self.replica=replica;self.store=store;self.UserError=UserError
        self.passwords={};self.last_sync=0;self.error=False;self.replica_rows=[]
        self.syncing=False

    def __getattr__(self,name):return getattr(self.primary,name)
    def accounts(self):return self.primary.accounts()

    def password(self,a):
        if a['username'] not in self.passwords:
            data=self.primary.request('/hysteria2/hysteria2Url?'+urllib.parse.urlencode({'accountId':a['id'],'hostname':'85.202.86.26'}))
            self.passwords[a['username']]=urllib.parse.unquote(urllib.parse.urlsplit(data['url']).netloc.rsplit('@',1)[0])
        return self.passwords[a['username']]

    def sync(self):
        if self.syncing:return
        self.syncing=True
        try:
            primary=[a for a in self.primary.accounts() if a['role']!='admin']
            replica=[a for a in self.replica.accounts() if a['role']!='admin']
            by_name={a['username']:a for a in replica}
            for a in primary:
                name=a['username'];other=by_name.get(name);password=self.password(a)
                payload={k:a.get(k,'' if k=='remark' else None) for k in self.FIELDS}
                standard=password.startswith(name+'.')
                if standard:payload['conPass']=password[len(name)+1:]
                else:
                    if other is None:raise self.UserError('Нестандартный пароль требует переноса клиента через импорт панели.')
                    remote=self.replica.request('/hysteria2/hysteria2Url?'+urllib.parse.urlencode({'accountId':other['id'],'hostname':'193.42.122.162'}))
                    actual=urllib.parse.unquote(urllib.parse.urlsplit(remote['url']).netloc.rsplit('@',1)[0])
                    if actual!=password:raise self.UserError('Нестандартный пароль на резервном узле не совпадает.')
                if other is None:
                    self.replica.request('/account/saveAccount',dict(payload,**{'pass':secrets.token_hex(16)}))
                else:
                    # Compare a local digest of the connection password, never log it.
                    stamp=self.store.read('ha-password-stamps.json',{})
                    import hashlib
                    digest=hashlib.sha256(password.encode()).hexdigest()
                    if any(a.get(k)!=other.get(k) for k in self.FIELDS) or stamp.get(name)!=digest:
                        self.replica.request('/account/updateAccount',dict(payload,id=other['id']))
                        if a['deleted'] or stamp.get(name)!=digest:
                            # Disconnect without introducing a clock-dependent temporary ban.
                            self.replica.request('/hysteria2/hysteria2Kick',{'ids':[other['id']],'kickUtilTime':1})
                    stamp[name]=digest;self.store.write('ha-password-stamps.json',stamp)
                if a.get('kickUtilTime',0)>time.time()*1000 and (not other or a['kickUtilTime']!=other.get('kickUtilTime')):
                    if not other:other=next(x for x in self.replica.accounts() if x['username']==name)
                    self.replica.request('/hysteria2/hysteria2Kick',{'ids':[other['id']],'kickUtilTime':a['kickUtilTime']})
                elif other and other.get('kickUtilTime',0)>time.time()*1000 and a.get('kickUtilTime',0)<=time.time()*1000:
                    self.replica.request('/account/releaseKickAccount',{'id':other['id']})
            names={a['username'] for a in primary}
            for other in replica:
                if other['username'] not in names:
                    self.replica.request('/hysteria2/hysteria2Kick',{'ids':[other['id']],'kickUtilTime':int(time.time()*1000)+60000})
                    self.replica.request('/account/deleteAccount',{'id':other['id']})
            self.replica_rows=self.replica.accounts();self.last_sync=time.time();self.error=False
            self.store.write('ha-status.json',{'last_sync':self.last_sync,'ok':True})
        except Exception:
            self.error=True;self.store.write('ha-status.json',{'last_sync':self.last_sync,'ok':False})
            raise
        finally:self.syncing=False

    def request(self,path,data=None,**kwargs):
        mutation=path in self.MUTATIONS and data is not None
        target=None
        if mutation and data.get('id') is not None:
            target=next((a['username'] for a in self.primary.accounts() if a['id']==data['id']),None)
        result=self.primary.request(path,data,**kwargs)
        if mutation:
            if data.get('username') and 'conPass' in data:self.passwords.pop(data['username'],None)
            if target and 'conPass' in data:self.passwords.pop(target,None)
            try:
                self.sync()
                if path in ('/account/resetTraffic','/hysteria2/hysteria2Kick'):
                    source=self.primary.accounts()
                    ids=data.get('ids',[data.get('id')])
                    names={a['username'] for a in source if a['id'] in ids}
                    if target:names.add(target)
                    for a in self.replica_rows:
                        if a['username'] in names:
                            payload=({'id':a['id']} if path=='/account/resetTraffic' else {'ids':[a['id']],'kickUtilTime':data['kickUtilTime']})
                            self.replica.request(path,payload)
            except Exception:
                raise self.UserError('Операция на основном узле выполнена. На резервном результат не подтверждён; повтори после восстановления связи. Синхронизация также повторится автоматически.') from None
        return result


def extend_ha(Base,Panel,UserError):
    class ReplicaPanel(Panel):
        def request(self,path,data=None,login=False,retry=0,timeout=4):
            return super().request(path,data,login,retry,timeout)

    class HABot(Base):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs)
            self.replica=None;self.ha_last_attempt=0
            if self.s.get('replica'):
                self.replica=ReplicaPanel(self.s['replica'])
                self.panel=ReplicatedPanel(self.panel,self.replica,self.store,UserError)
                self.tools.panel=self.panel;self.ops.panel=self.panel

        def client_config(self,a):
            cfg,link=super().client_config(a)
            if self.replica:
                if not self.panel.last_sync or self.panel.error:self.panel.sync()
                cfg=automatic_profile(cfg,self.s['replica']['outbound'])
            return cfg,link

        def say(self,text):
            if self.replica:
                text=text.replace('Файл выше — полный туннель sing-box с проверкой сертификата.',
                    'JSON выше — полный туннель sing-box с автовыбором двух серверов и проверкой сертификатов.')
                text=text.replace('Ссылка для клиентов, поддерживающих pinSHA256:',
                    'Отдельная ссылка ниже — только основной сервер (с поддержкой pinSHA256):')
            return super().say(text)

        def status(self):
            super().status()
            if self.replica:
                try:
                    state=self.replica.request('/monitor/monitorHysteria2')
                    text='работает' if state.get('running') else 'остановлен'
                except Exception:text='панель недоступна'
                self.buttons(self._payload['text']+'\n\nРезервный 193.42.122.162: '+text,
                    [[('Серверы и резерв','ha:nodes')]]+self._rows)

        def profiles(self,a):
            super().profiles(a)
            if self.replica:
                self.buttons(self._payload['text']+'\nОба варианта sing-box содержат два сервера и автовыбор.\nАрхив Hysteria и отдельная ссылка — только основной узел.',self._rows)

        def settings_menu(self):
            super().settings_menu()
            if self.replica:
                self.buttons(self._payload['text'],[[('Серверы и резерв','ha:nodes')]]+self._rows)

        def card(self,a):
            super().card(a)
            if not self.replica:return
            text=self._payload['text'].replace('Трафик:','Трафик основного:').replace('Устройств:','Устройств основного:')
            other=next((x for x in self.panel.replica_rows if x['username']==a['username']),None)
            if other:text+=f'\nТрафик резервного: {(other["download"]+other["upload"])/1024**3:.2f} ГБ'
            text+='\nЛимиты трафика и устройств действуют отдельно на каждом узле.'
            if self.panel.error:text+='\n⚠ Синхронизация резервного не подтверждена.'
            self.buttons(text,self._rows)

        def nodes(self):
            self.dialog=None;self.pending.clear();self._section='settings'
            rows=['Два независимых узла. Автовыбор выполняет sing-box на устройстве.']
            for title,panel,address in [('Основной',self.panel.primary,self.s['server']),('Резервный',self.replica,self.s['replica']['server'])]:
                try:
                    status=panel.request('/monitor/monitorHysteria2')
                    state='Hysteria работает' if status.get('running') else 'Hysteria остановлена'
                except Exception:state='панель недоступна'
                rows.append(f'{title} {address}: {state}')
            rows.append('Синхронизация: '+('не подтверждена' if self.panel.error else (time.strftime('%d.%m %H:%M',time.localtime(self.panel.last_sync)) if self.panel.last_sync else 'ожидается')))
            self.buttons('\n\n'.join(rows),[[('Проверить оба туннеля','ha:check')],[('Синхронизировать клиентов','ha:sync')],[('Перезапустить резервный','ha:restart')],[('Назад к настройкам','settings')]])

        def check_both(self):
            from operations import ServerOps
            self.dialog=None
            first=self.ops.probe()
            settings=dict(self.s,health_config=self.s['replica']['health_config'])
            second=ServerOps(settings,self.replica).probe()
            text='Проверка выполняется с основного VPS, а не с телефона.\n'
            for label,result in [('Основной',first),('Резервный',second)]:
                text+=f'\n{label}: '+('HTTPS через VPN работает' if result['ok'] else 'проверка не прошла')
            self.buttons(text,[[('Повторить','ha:check'),('Серверы','ha:nodes')],[('Главная','menu')]])

        def check(self):
            if self.replica:return self.check_both()
            return super().check()

        def callback(self,query):
            msg=query.get('message',{});sender=query.get('from',{});chat=msg.get('chat',{})
            if sender.get('id')!=self.s['owner_id'] or sender.get('is_bot') or chat.get('type')!='private' or chat.get('id')!=self.s['owner_id']:return
            data=query.get('data','')
            token=data.split(':',1)[1] if data.startswith('opconfirm:') else None
            pending=self.pending.get(token,{}) if token else {}
            if self.replica and (data.startswith('ha:') or pending.get('action')=='ha_restart'):
                if self.screen_id and msg.get('message_id') and msg['message_id']!=self.screen_id:
                    self.acknowledge(query);return
                self.acknowledge(query)
                previous=self._interaction;self._interaction=True
                try:
                    if data=='ha:nodes':self.nodes()
                    elif data=='ha:sync':self.panel.passwords.clear();self.panel.sync();self.nodes()
                    elif data=='ha:check':self.check_both()
                    elif data=='ha:restart':self.confirm('ha_restart','Перезапустить только резервный узел? Его текущие соединения прервутся. Основной продолжит работать.')
                    elif pending:
                        self.pending.pop(token,None)
                        if pending['until']<time.time():raise UserError('Подтверждение устарело.')
                        try:self.replica.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'0'}]})
                        finally:self.replica.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'1'}]})
                        self.check_both()
                except Exception:self.say('Действие с резервным узлом не подтверждено. Открой «Серверы и резерв» и проверь состояние.')
                finally:self._interaction=previous
                return
            return super().callback(query)

        def tick(self):
            super().tick()
            if self.replica and time.time()-self.ha_last_attempt>=60:
                self.ha_last_attempt=time.time()
                self.panel.passwords.clear()
                try:self.panel.sync()
                except Exception:pass
    return HABot
