"""Independent H-UI replicas, explicit partial failures and client-side URLTest."""
import copy
import json
import secrets
import time
import urllib.parse
from scopes import Placements, TITLES, decorate, scope_nodes, build_profile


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

    def __init__(self,primary,replica,store,UserError,scope_directory=None):
        self.primary=primary;self.replica=replica;self.store=store;self.UserError=UserError
        self.passwords={};self.last_sync=0;self.error=False;self.replica_rows=[]
        self.syncing=False
        self.placements=Placements(store,scope_directory)
        self.creation_scope='both'
        self.node_rows={};self.available={}

    def __getattr__(self,name):return getattr(self.primary,name)
    def scope_for(self,name,node='primary'):
        explicit=self.placements.get(name)
        if explicit:return explicit
        if node=='primary' or not self.available.get('primary',False):return 'both'
        return 'both' if any(a['username']==name for a in self.node_rows.get('primary',[])) else 'backup'

    def merge_accounts(self,accounts):
        self.available={key:rows is not None for key,rows in accounts.items()}
        self.node_rows={key:rows for key,rows in accounts.items() if rows is not None}
        result=[];paired=set()
        for a in accounts.get('primary') or []:
            scope=self.scope_for(a['username'])
            if scope=='backup':scope='primary'
            result.append(decorate(a,'primary',scope))
            if scope=='both':paired.add(a['username'])
        for a in accounts.get('backup') or []:
            if a['username'] not in paired:
                scope=self.scope_for(a['username'],'backup')
                # A separately created record never becomes a mirror merely by name.
                if scope=='primary':scope='backup'
                result.append(decorate(a,'backup',scope))
        return result

    def accounts(self):
        if self.creation_scope!='both':
            node=self.creation_scope;panel=self.primary if node=='primary' else self.replica
            return [decorate(a,node,node) for a in panel.accounts()]
        rows={}
        for node,panel in [('primary',self.primary),('backup',self.replica)]:
            try:rows[node]=panel.accounts()
            except Exception:rows[node]=None
        if all(value is None for value in rows.values()):raise self.UserError('Обе панели недоступны. Попробуй позже.')
        return self.merge_accounts(rows)

    def account(self,aid):
        value=str(aid)
        node='backup' if value.startswith('b') else 'primary'
        native=value[1:] if node=='backup' else value
        if not native.isascii() or not native.isdigit():raise self.UserError('Клиент не найден. Обнови список.')
        panel=self.replica if node=='backup' else self.primary
        a=next((a for a in panel.accounts() if str(a['id'])==native and a['role']!='admin'),None)
        if not a:raise self.UserError('Клиент не найден. Обнови список.')
        scope=self.scope_for(a['username'],node)
        if scope!='both' and scope!=node:scope=node
        return decorate(a,node,scope)

    def create_client(self,data,scope='both'):
        nodes=scope_nodes(scope);name=data['username']
        for node in nodes:
            panel=self.primary if node=='primary' else self.replica
            if any(a['username']==name for a in panel.accounts()):raise self.UserError('Такой клиент уже существует на выбранном сервере.')
        previous=self.placements.get(name)
        if previous and previous!=scope:raise self.UserError('Имя уже закреплено за другим набором серверов. Выбери другое имя.')
        # Reserve before the panel write: the other process may synchronize now.
        self.placements.set(name,scope)
        self.passwords.pop(name,None)
        selected=self.replica if scope=='backup' else self.primary
        result=selected.request('/account/saveAccount',data)
        if scope=='both':
            try:self.sync()
            except Exception:raise self.UserError('Операция на основном узле выполнена. На резервном результат не подтверждён; синхронизация повторится автоматически.') from None
        return result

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
                if self.placements.get(a['username']) in ('primary','backup'):continue
                if self.placements.get(a['username']) is None:self.placements.set(a['username'],'both')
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
            # Only known mirrors follow primary deletion. Independent and unknown
            # backup accounts are never inferred to be disposable orphans.
            names={a['username'] for a in primary}
            for other in replica:
                if other['username'] not in names and self.placements.get(other['username'])=='both':
                    self.replica.request('/hysteria2/hysteria2Kick',{'ids':[other['id']],'kickUtilTime':1})
                    self.replica.request('/account/deleteAccount',{'id':other['id']})
            self.replica_rows=self.replica.accounts();self.last_sync=time.time();self.error=False
            self.store.write('ha-status.json',{'last_sync':self.last_sync,'ok':True})
        except Exception:
            self.error=True;self.store.write('ha-status.json',{'last_sync':self.last_sync,'ok':False})
            raise
        finally:self.syncing=False

    def request(self,path,data=None,**kwargs):
        if path=='/account/saveAccount' and data is not None:return self.create_client(data,self.creation_scope)
        mutation=path in self.MUTATIONS and data is not None
        target=None
        account=None
        ids=data.get('ids',[data.get('id')]) if mutation else []
        if ids and any(str(aid).startswith('b')!=str(ids[0]).startswith('b') for aid in ids):
            raise self.UserError('Выбери клиентов одного сервера.')
        if ids and ids[0] is not None:
            account=self.account(ids[0]);target=account['username']
            if account['homeNode']=='backup':
                if account['scope']=='both':raise self.UserError('Для изменения общего клиента восстанови связь с основным сервером. Настройки резервного можно скачать отдельно.')
                mapped=dict(data)
                if 'id' in mapped:mapped['id']=account['_native_id']
                if 'ids' in mapped:
                    accounts=[self.account(aid) for aid in mapped['ids']]
                    if any(a['homeNode']!='backup' or a['scope']=='both' for a in accounts):raise self.UserError('Выбери клиентов одного сервера.')
                    mapped['ids']=[a['_native_id'] for a in accounts]
                return self.replica.request(path,mapped,**kwargs)
            if account['scope']=='primary':return self.primary.request(path,data,**kwargs)
        if mutation and data.get('id') is not None:
            target=next((a['username'] for a in self.primary.accounts() if a['id']==data['id']),None)
        result=self.primary.request(path,data,**kwargs)
        if mutation:
            if data.get('username') and 'conPass' in data:self.passwords.pop(data['username'],None)
            if target and 'conPass' in data:self.passwords.pop(target,None)
            try:
                self.sync()
                if path=='/account/deleteAccount' and target:
                    for a in self.replica_rows:
                        if a['username']==target:
                            self.replica.request('/hysteria2/hysteria2Kick',{'ids':[a['id']],'kickUtilTime':1})
                            self.replica.request(path,{'id':a['id']})
                if path in ('/account/resetTraffic','/hysteria2/hysteria2Kick'):
                    source=self.primary.accounts()
                    ids=data.get('ids',[data.get('id')])
                    names={a['username'] for a in source if a['id'] in ids}
                    if target:names.add(target)
                    for a in self.replica_rows:
                        if a['username'] in names and self.placements.get(a['username']) not in ('primary','backup'):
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
                self.panel=ReplicatedPanel(self.panel,self.replica,self.store,UserError,
                    self.s.get('client_scope_directory','/var/lib/hui-client-scopes'))
                self.tools.panel=self.panel;self.ops.panel=self.panel

        def client_config(self,a):
            if not self.replica:return super().client_config(a)
            _,content=build_profile(self.s,{'primary':self.panel.primary,'backup':self.replica},a)
            return json.loads(content),''

        def by_id(self,aid):
            return self.panel.account(aid) if self.replica else super().by_id(aid)

        def prompt(self,step):
            super().prompt(step)
            if self.replica and self.dialog and self.dialog.get('scope'):
                self.buttons(TITLES[self.dialog['scope']]+'\n\n'+self._payload['text'],self._rows)

        def dialog_input(self,text):
            if not self.replica:return super().dialog_input(text)
            old=self.panel.creation_scope
            try:
                self.panel.creation_scope=(self.dialog or {}).get('scope','both')
                result=super().dialog_input(text)
                if self.dialog and self.dialog.get('step')=='create' and self.dialog.get('scope'):
                    self.buttons(TITLES[self.dialog['scope']]+'\n\n'+self._payload['text'],self._rows)
                return result
            finally:self.panel.creation_scope=old

        def issue(self,a):
            if self.replica:return self.profiles(a)
            return super().issue(a)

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
            if not self.replica:return super().profiles(a)
            choices=['both','primary','backup'] if a.get('scope','both')=='both' else [a['scope']]
            rows=[]
            for scope in choices:
                rows.append([(TITLES[scope]+' · весь интернет',f'ha:file:{scope}:full:{a["id"]}')])
                rows.append([(TITLES[scope]+' · по списку',f'ha:file:{scope}:split:{a["id"]}')])
            for node in a.get('nodes',['primary','backup']):
                rows.append([('Hysteria: '+TITLES[node].lower()+' (архив)',f'ha:native:{node}:{a["id"]}')])
            rows.append([('Карточка','card:'+str(a['id']))])
            self.buttons('Настройки для '+a['username']+'.\nВыбери сервер и режим. «Оба сервера» включает автовыбор; отдельный профиль содержит только выбранный сервер.',rows)

        def settings_menu(self):
            super().settings_menu()
            if self.replica:
                self.buttons(self._payload['text'],[[('Серверы и резерв','ha:nodes')]]+self._rows)

        def card(self,a):
            super().card(a)
            if not self.replica:return
            title='резервного' if a.get('homeNode')=='backup' else 'основного'
            text=self._payload['text'].replace('Трафик:','Трафик '+title+':').replace('Устройств:','Устройств '+title+':')
            other=next((x for x in self.panel.replica_rows if x['username']==a['username']),None)
            if other and a.get('homeNode','primary')=='primary' and a.get('scope','both')=='both':text+=f'\nТрафик резервного: {(other["download"]+other["upload"])/1024**3:.2f} ГБ'
            text+='\nРазмещение: '+TITLES[a.get('scope','both')]+'.'
            if self.panel.error and a.get('scope','both')=='both':text+='\n⚠ Синхронизация резервного не подтверждена.'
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
            if self.replica and (data=='add' or data.startswith('ha:') or pending.get('action')=='ha_restart'):
                if self.screen_id and msg.get('message_id') and msg['message_id']!=self.screen_id:
                    self.acknowledge(query);return
                self.acknowledge(query)
                previous=self._interaction;self._interaction=True
                try:
                    if data=='add':
                        self.dialog=None;self.pending.clear()
                        self.buttons('Где создать клиента?',[[('Основной сервер','ha:add:primary'),('Резервный сервер','ha:add:backup')],[('Оба сервера','ha:add:both')],[('Главная','menu')]])
                    elif data.startswith('ha:add:'):
                        scope=data.split(':')[2];scope_nodes(scope)
                        self.actions.clear();self.pending.clear()
                        self.dialog={'step':'name','token':secrets.token_hex(8),'until':time.time()+600,'scope':scope}
                        self.prompt('name')
                    elif data.startswith('ha:file:'):
                        _,_,scope,mode,aid=data.split(':')
                        a=self.by_id(aid)
                        name,content=build_profile(self.s,{'primary':self.panel.primary,'backup':self.replica},a,mode,scope)
                        self.document(name,content.decode())
                        self.audit('Выдача настроек '+scope,a['username'])
                        self.profiles(a)
                    elif data.startswith('ha:native:'):
                        from capabilities import native_bundle
                        _,_,node,aid=data.split(':');scope_nodes(node)
                        if node=='both':raise ValueError('Для архива выбери один сервер.')
                        a=self.by_id(aid);panels={'primary':self.panel.primary,'backup':self.replica}
                        _,content=build_profile(self.s,panels,a,'full',node)
                        config=panels[node].request('/config/getHysteria2Config')
                        rows=panels[node].request('/config/listConfig',{'keys':['HYSTERIA2_CONFIG_PORT_HOPPING']})
                        hopping=next((x['value'] for x in rows if x['key']=='HYSTERIA2_CONFIG_PORT_HOPPING'),'')
                        self.file('hysteria-'+node+'-'+a['username']+'.zip',native_bundle(json.loads(content),config,hopping),'application/zip')
                        self.audit('Выдача архива '+node,a['username']);self.profiles(a)
                    elif data=='ha:nodes':self.nodes()
                    elif data=='ha:sync':self.panel.passwords.clear();self.panel.sync();self.nodes()
                    elif data=='ha:check':self.check_both()
                    elif data=='ha:restart':self.confirm('ha_restart','Перезапустить только резервный узел? Его текущие соединения прервутся. Основной продолжит работать.')
                    elif pending:
                        self.pending.pop(token,None)
                        if pending['until']<time.time():raise UserError('Подтверждение устарело.')
                        try:self.replica.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'0'}]})
                        finally:self.replica.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'1'}]})
                        self.check_both()
                except (ValueError,UserError) as error:self.say(str(error))
                except Exception:self.say('Действие не подтверждено. Проверь состояние выбранного сервера.')
                finally:self._interaction=previous
                return
            old=self.panel.creation_scope if self.replica else 'both'
            try:
                if self.replica and data.startswith('create:'):
                    self.panel.creation_scope=(self.dialog or {}).get('scope','both')
                result=super().callback(query)
                if data.startswith('quickcreate:') and self.dialog and self.dialog.get('scope'):
                    self.buttons(TITLES[self.dialog['scope']]+'\n\n'+self._payload['text'],self._rows)
                return result
            finally:
                if self.replica:self.panel.creation_scope=old

        def handle(self,update):
            if not self.replica:return super().handle(update)
            message=update.get('message',{})
            if message and (message.get('from',{}).get('id')!=self.s['owner_id'] or message.get('from',{}).get('is_bot') or message.get('chat',{}).get('type')!='private' or message.get('chat',{}).get('id')!=self.s['owner_id']):return
            parts=message.get('text','').split()
            old=self.panel.creation_scope
            try:
                if parts and parts[0].split('@')[0].lower()=='/add' and parts[-1].startswith('--server='):
                    scope=parts.pop().split('=',1)[1]
                    try:scope_nodes(scope)
                    except ValueError:return self.say('Сервер: --server=primary, --server=backup или --server=both.')
                    self.panel.creation_scope=scope
                    update=copy.deepcopy(update);update['message']['text']=' '.join(parts)
                return super().handle(update)
            finally:self.panel.creation_scope=old

        def tick(self):
            super().tick()
            if self.replica and time.time()-self.ha_last_attempt>=60:
                self.ha_last_attempt=time.time()
                self.panel.passwords.clear()
                try:self.panel.sync()
                except Exception:pass
    return HABot
