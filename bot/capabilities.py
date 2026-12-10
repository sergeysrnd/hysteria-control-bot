"""Version-aware H-UI tools. No shell input, root commands or public profile hosting."""
import copy
import datetime
import hashlib
import io
import ipaddress
import json
import re
import secrets
import ssl
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path


def fingerprint(value):
    def normalize(v):
        if isinstance(v,dict): return {k:normalize(x) for k,x in v.items() if x is not None}
        if isinstance(v,list): return [normalize(x) for x in v]
        return v
    return hashlib.sha256(json.dumps(normalize(value),sort_keys=True,separators=(',',':')).encode()).hexdigest()


def saved_matches(expected,actual):
    # H-UI materializes optional struct members as zero values on save.
    if isinstance(expected,dict):
        if not isinstance(actual,dict): return False
        if any(k not in actual or not saved_matches(v,actual[k]) for k,v in expected.items()): return False
        return all(v in (None,False,0,'',[],{}) for k,v in actual.items() if k not in expected)
    if isinstance(expected,list):
        return isinstance(actual,list) and len(expected)==len(actual) and all(saved_matches(x,y) for x,y in zip(expected,actual))
    return expected==actual


def hui_config_payload(config):
    """Materialize Hysteria's false defaults required by the H-UI proxy DTO."""
    result=copy.deepcopy(config)
    masquerade=result.get('masquerade')
    proxy=masquerade.get('proxy') if isinstance(masquerade,dict) else None
    if isinstance(proxy,dict):
        # H-UI GET can return null here, but its update validator requires bools.
        for key in ('rewriteHost','insecure','xForwarded'):
            if proxy.get(key) is None:
                proxy[key]=False
    return result


def redact(value):
    if isinstance(value,dict):
        return {k: ('[скрыто]' if re.search(r'pass|secret|token|auth|conPass',k,re.I) else redact(v)) for k,v in value.items()}
    if isinstance(value,list): return [redact(v) for v in value]
    if isinstance(value,str):
        value=re.sub(r'(?:hysteria2|hy2)://\S+','[ссылка скрыта]',value,flags=re.I)
        value=re.sub(r'https?://\S+','[URL скрыт]',value,flags=re.I)
        value=re.sub(r'\b\d{6,12}:[A-Za-z0-9_-]{25,}\b','[токен скрыт]',value)
        value=re.sub(r'(?i)(password|conpass|authorization|auth|token|secret)(["\s:=]+)[^\s,;}]+',r'\1: [скрыто]',value)
        return value
    return value


def sync_outbound(config, server, hopping=''):
    cfg=copy.deepcopy(config)
    outbound=next(o for o in cfg['outbounds'] if o['type']=='hysteria2')
    port=int(server['listen'].rsplit(':',1)[1])
    if not 1 <= port <= 65535: raise ValueError('Invalid port')
    outbound['server_port']=port
    outbound.pop('server_ports',None)
    if hopping:
        outbound.pop('server_port',None)
        outbound['server_ports']=[item.replace('-',':') for item in hopping.split(',')]
    obfs=server.get('obfs') or {}
    if obfs.get('type')=='salamander':
        outbound['obfs']={'type':'salamander','password':obfs['salamander']['password']}
    elif obfs.get('type')=='gecko':
        g=obfs['gecko']; outbound['obfs']={'type':'gecko','password':g['password']}
        for source,target in [('minPacketSize','min_packet_size'),('maxPacketSize','max_packet_size')]:
            if g.get(source): outbound['obfs'][target]=g[source]
    elif obfs.get('type'):
        raise ValueError('Current sing-box profile does not support this obfuscation')
    else: outbound.pop('obfs',None)
    return cfg


def native_bundle(config,server,hopping=''):
    o=next(o for o in config['outbounds'] if o['type']=='hysteria2')
    port=server['listen'].rsplit(':',1)[1]
    native={'server':o['server']+':'+(hopping or port),'auth':o['password'],
        'tls':{'sni':o['tls']['server_name'],'ca':'server-ca.pem'},
        'socks5':{'listen':'127.0.0.1:1080'},'http':{'listen':'127.0.0.1:8080'}}
    if server.get('obfs'): native['obfs']=copy.deepcopy(server['obfs'])
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('config.json',json.dumps(native,ensure_ascii=False,indent=2))
        archive.writestr('server-ca.pem',o['tls']['certificate'][0])
        archive.writestr('README.txt','Распакуй архив и запусти официальный клиент Hysteria из этой папки:\nhysteria client -c config.json\nSOCKS5: 127.0.0.1:1080; HTTP: 127.0.0.1:8080.\nЭтот архив не является профилем sing-box.\n')
    return buffer.getvalue()


def validate_patch(patch,current):
    """Supported H-UI 0.0.25 settings that preserve TLS/auth/statistics ownership."""
    if not isinstance(patch,dict) or not patch or len(json.dumps(patch))>16384: raise ValueError('Нужен небольшой JSON-объект настроек.')
    allowed={'bandwidth','ignoreClientBandwidth','speedTest','congestion','disableUDP','udpIdleTimeout','quic','resolver','sniff','acl','outbounds','masquerade'}
    if set(patch)-allowed: raise ValueError('Этот раздел нельзя менять через редактор. TLS, авторизация, порт и служебное API защищены.')
    result=copy.deepcopy(current)
    for key,value in patch.items():
        if value is None:
            result[key]=None; continue
        if key in {'ignoreClientBandwidth','speedTest','disableUDP'}:
            if type(value) is not bool: raise ValueError(key+': требуется true или false.')
        elif key=='udpIdleTimeout':
            if not isinstance(value,str) or not re.fullmatch(r'(?:[1-9]\d?|[1-5]\d\d|600)s',value): raise ValueError('Тайм-аут: от 1s до 600s.')
        elif key=='bandwidth':
            if not isinstance(value,dict) or set(value)-{'up','down','disableLossCompensation'}: raise ValueError('Неизвестные поля bandwidth.')
            for field in ('up','down'):
                if not re.fullmatch(r'(?:0|[1-9]\d{0,4})\s(?:kbps|mbps|gbps)',str(value.get(field,''))): raise ValueError('Скорость: например 100 mbps; 0 mbps = без ограничения.')
            if type(value.get('disableLossCompensation',False)) is not bool: raise ValueError('disableLossCompensation должен быть true/false.')
            value=dict(value,disableLossCompensation=value.get('disableLossCompensation',False))
        elif key=='congestion':
            if not isinstance(value,dict) or set(value)-{'type','bbrProfile'} or value.get('type') not in ('bbr','reno') or value.get('bbrProfile','standard') not in ('standard','conservative','aggressive'): raise ValueError('Congestion: bbr/reno; профиль standard/conservative/aggressive.')
            value=dict(value,bbrProfile=value.get('bbrProfile','standard'))
        elif key=='quic':
            integers={'initStreamReceiveWindow':(65536,67108864),'maxStreamReceiveWindow':(65536,67108864),'initConnReceiveWindow':(65536,134217728),'maxConnReceiveWindow':(65536,134217728),'maxIncomingStreams':(1,8192)}
            if not isinstance(value,dict) or set(value)-set(integers)-{'maxIdleTimeout','disablePathMTUDiscovery'}: raise ValueError('Неизвестные QUIC-параметры.')
            for field,number in value.items():
                if field in integers and (type(number) is not int or not integers[field][0] <= number <= integers[field][1]): raise ValueError('QUIC: значение вне допустимого диапазона.')
                if field=='disablePathMTUDiscovery' and type(number) is not bool: raise ValueError('QUIC: нужен true/false.')
                if field=='maxIdleTimeout' and not re.fullmatch(r'(?:[1-9]\d?|[1-5]\d\d|600)s',str(number)): raise ValueError('QUIC timeout: 1s–600s.')
            for prefix in ('Stream','Conn'):
                lo=value.get('init'+prefix+'ReceiveWindow'); hi=value.get('max'+prefix+'ReceiveWindow')
                if lo and hi and lo>hi: raise ValueError('Начальное окно QUIC не может превышать максимальное.')
        elif key=='resolver':
            if not isinstance(value,dict) or set(value)-{'type','udp','tcp','tls','https'}: raise ValueError('Неизвестные поля resolver.')
            kind=value.get('type'); data=value.get(kind,{})
            if kind not in ('udp','tcp','tls','https') or not isinstance(data,dict) or set(data)-{'addr','timeout','sni','insecure'}: raise ValueError('Resolver: udp/tcp/tls/https.')
            host,port=str(data.get('addr','')).rsplit(':',1)
            ip=ipaddress.ip_address(host.strip('[]'))
            if not ip.is_global or not port.isdigit() or not 1<=int(port)<=65535: raise ValueError('Нужен публичный DNS-сервер и допустимый порт.')
            if not re.fullmatch(r'[1-9]\d?s',str(data.get('timeout',''))): raise ValueError('DNS timeout: 1s–99s.')
            if kind in ('tls','https'):
                if not re.fullmatch(r'[A-Za-z0-9.-]{1,253}',str(data.get('sni',''))) or data.get('insecure') is not False: raise ValueError('DNS TLS требует SNI и insecure=false.')
            value={'type':kind,kind:data}
        elif key=='sniff':
            if not isinstance(value,dict) or set(value)-{'enable','timeout','rewriteDomain','tcpPorts','udpPorts'}: raise ValueError('Неизвестные sniff-поля.')
            if type(value.get('enable')) is not bool or type(value.get('rewriteDomain',False)) is not bool or not re.fullmatch(r'[1-5]s',str(value.get('timeout','2s'))): raise ValueError('Sniff: enable/rewriteDomain true/false; timeout 1s–5s.')
            for field in ('tcpPorts','udpPorts'):
                if field in value and value[field]!='all': parse_ports(value[field],allow_system=True)
            value=dict(value,timeout=value.get('timeout','2s'),rewriteDomain=value.get('rewriteDomain',False))
        elif key=='acl':
            if not isinstance(value,dict) or set(value)!={'inline'} or not isinstance(value['inline'],list) or len(value['inline'])>100: raise ValueError('ACL: до 100 строк inline; внешние файлы не принимаются.')
            if any(not isinstance(x,str) or len(x)>256 or not re.fullmatch(r'[A-Za-z0-9_.*,:()/=+!| &@\[\]-]+',x) for x in value['inline']): raise ValueError('Неверная строка ACL.')
        elif key=='outbounds':
            if not isinstance(value,list) or not 1<=len(value)<=8: raise ValueError('Outbounds: 1–8 выходов.')
            for item in value:
                if not isinstance(item,dict) or set(item)-{'name','type','direct','socks5','http'} or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',str(item.get('name',''))): raise ValueError('Неверный outbound.')
                kind=item.get('type'); d=item.get(kind,{})
                if not isinstance(d,dict): raise ValueError('Outbound: параметры должны быть объектом.')
                if kind=='direct':
                    if set(d)-{'mode','bindIPv4','bindIPv6','bindDevice','fastOpen'} or d.get('mode') not in ('auto','64','46','4','6') or d.get('bindDevice') or d.get('bindIPv4') or d.get('bindIPv6'): raise ValueError('Direct: только режим IP без привязки интерфейсов.')
                    d=dict(d,bindIPv4='',bindIPv6='',bindDevice='',fastOpen=bool(d.get('fastOpen',False)))
                elif kind=='socks5':
                    if set(d)-{'addr','username','password'}: raise ValueError('Неизвестные SOCKS5-поля.')
                    validate_address(d.get('addr',''))
                elif kind=='http':
                    if set(d)-{'url','insecure'} or d.get('insecure') is not False: raise ValueError('HTTP outbound: проверка TLS обязательна.')
                    validate_url(d.get('url',''))
                else: raise ValueError('Outbound: direct/socks5/http.')
                item[kind]=d
        elif key=='masquerade':
            if not isinstance(value,dict) or set(value)-{'type','proxy','string','forceHTTPS'}: raise ValueError('Masquerade: proxy/string; локальные файлы и дополнительные порты не принимаются.')
            if value.get('type')=='proxy':
                data=value.get('proxy',{})
                if not isinstance(data,dict): raise ValueError('Masquerade proxy: нужен объект.')
                if set(data)-{'url','rewriteHost','insecure','xForwarded'} or data.get('insecure') is not False: raise ValueError('Masquerade proxy: проверка TLS обязательна.')
                validate_url(data.get('url','')); value={'type':'proxy','proxy':dict(data,rewriteHost=bool(data.get('rewriteHost',True)),xForwarded=bool(data.get('xForwarded',False)))}
            elif value.get('type')=='string':
                data=value.get('string',{})
                if not isinstance(data,dict) or type(data.get('statusCode',200)) is not int: raise ValueError('Masquerade string: нужен объект с целым HTTP-кодом.')
                if set(data)-{'content','headers','statusCode'} or not isinstance(data.get('content'),str) or len(data['content'])>4096 or not 200<=data.get('statusCode',200)<=599: raise ValueError('Masquerade string: текст до 4096 символов и HTTP-код 200–599.')
            else: raise ValueError('Masquerade: proxy или string.')
        result[key]=value
    return result


def validate_address(address):
    host,port=str(address).rsplit(':',1)
    if not re.fullmatch(r'[A-Za-z0-9.\[\]:-]{1,253}',host) or not port.isdigit() or not 1<=int(port)<=65535: raise ValueError('Неверный адрес host:port.')


def validate_url(url):
    parsed=urllib.parse.urlsplit(url)
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or not re.fullmatch(r'[A-Za-z0-9.-]+',parsed.hostname): raise ValueError('Требуется HTTPS URL без пароля и имени пользователя.')
    try:
        if not ipaddress.ip_address(parsed.hostname).is_global: raise ValueError('Нужен публичный адрес.')
    except ValueError:
        if re.fullmatch(r'[0-9.]+',parsed.hostname): raise


def parse_ports(value,allow_system=False):
    if not isinstance(value,str) or len(value)>128 or not re.fullmatch(r'\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*',value): raise ValueError('Порты: например 20000-20100 или 20000,20001.')
    ports=set()
    for part in value.split(','):
        span=list(map(int,part.split('-'))); lo=span[0]; hi=span[-1]
        if not (1 if allow_system else 1024)<=lo<=hi<=65535 or hi-lo>1000: raise ValueError('Диапазон до 1000 портов, номера 1024–65535.')
        ports.update(range(lo,hi+1))
    if len(ports)>2000: raise ValueError('Слишком большой набор портов.')
    if not allow_system and ports & {8081,18082,48442}: raise ValueError('Диапазон пересекается с портом панели, статистики или Amnezia.')
    return value


class Tools:
    def __init__(self,bot): self.bot=bot; self.panel=bot.panel; self.store=bot.store

    def config(self): return self.panel.request('/config/getHysteria2Config')

    def get(self,key):
        rows=self.panel.request('/config/listConfig',{'keys':[key]})
        return next((x['value'] for x in rows if x['key']==key),'')

    def stats(self,path):
        if path not in ('/traffic','/online','/dump/streams'): raise ValueError('Unknown stats endpoint')
        config=self.config(); listen=config['trafficStats']['listen']; host,port=listen.rsplit(':',1)
        if host not in ('127.0.0.1','localhost','[::1]') or not port.isdigit(): raise ValueError('Statistics API must stay local')
        secret=self.get('JWT_SECRET')
        request=urllib.request.Request('http://'+listen+path,headers={'Authorization':secret})
        with urllib.request.urlopen(request,timeout=5) as response: return json.load(response)

    def archive(self,label,account=None,clients=False):
        directory=self.store.directory/'backups'; directory.mkdir(mode=0o700,exist_ok=True)
        identifier=time.strftime('%Y%m%dT%H%M%S',time.gmtime())+'-'+secrets.token_hex(3)
        data={'id':identifier,'time':time.time(),'label':label,'server':self.config()}
        if account is not None or clients:
            rows=[account] if account else [a for a in self.panel.accounts() if a['role']!='admin']
            saved=[]
            for a in rows:
                cfg,_=self.bot.client_config(a)
                record=copy.deepcopy(a)
                record['connection_password']=next(o['password'] for o in cfg['outbounds'] if o['type']=='hysteria2')
                saved.append(record)
            data['clients']=saved
        path=directory/(identifier+'.json'); path.write_text(json.dumps(data,ensure_ascii=False,indent=2)); path.chmod(0o600)
        files=sorted(directory.glob('*.json'))
        for old in files[:-30]: old.unlink()
        return identifier

    def backups(self):
        directory=self.store.directory/'backups'
        return sorted(directory.glob('*.json'),reverse=True)[:10] if directory.exists() else []

    def load(self,identifier):
        if not re.fullmatch(r'\d{8}T\d{6}-[a-f0-9]{6}',identifier): raise ValueError('Неверный идентификатор копии.')
        return json.loads((self.store.directory/'backups'/(identifier+'.json')).read_text())

    def apply(self,config):
        old=self.config(); backup=self.archive('Перед изменением протокола')
        candidate=hui_config_payload(config)
        running=self.panel.request('/monitor/monitorHysteria2').get('running',False)
        try:
            self.panel.request('/config/updateHysteria2Config',candidate)
            after=self.config()
            if not saved_matches(candidate,after): raise ValueError('Панель не сохранила настройки полностью.')
            self.bot.sync_protocol()
            if running and not self.bot.ops.probe()['ok']: raise ValueError('Проверка подключения после изменения не прошла.')
            return backup
        except Exception:
            self.panel.request('/config/updateHysteria2Config',hui_config_payload(old))
            # A failed start can leave the process stopped; explicitly restore it.
            if running:
                self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'1'}]})
            if not saved_matches(hui_config_payload(old),self.config()):
                raise RuntimeError('Rollback configuration could not be verified') from None
            self.bot.sync_protocol()
            if running and not self.bot.ops.probe()['ok']: raise RuntimeError('Rollback could not be verified') from None
            raise ValueError('Изменение не прошло проверку. Прежние настройки восстановлены.') from None


def extend_bot(Base,UserError,NO_EXPIRY):
    class InventoryBot(Base):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs); self.tools=Tools(self)
            self.notice_state=self.store.read('client-notices.json',{})
            self.options=self.store.read('preferences.json',{'alerts':True,'client_alerts':True})

        @staticmethod
        def fingerprint(a):
            return Base.fingerprint(a)+[a.get('deviceNo'),a.get('remark'),a.get('kickUtilTime')]

        def menu(self):
            self.dialog=None; self.actions.clear(); self.pending.clear()
            self.buttons('Управление VPN. Выбери раздел:',[
                [('Добавить клиента','add'),('Клиенты','list:0')],
                [('Состояние сервера','status'),('Проверить подключение','check')],
                [('Протокол','protocol'),('Панель','paneltools')],
                [('Резервные копии','backups'),('Логи','logs')],
                [('Уведомления','notices'),('Журнал действий','history')],
                [('Возможности','inventory'),('Помощь','help')]])

        def sync_protocol(self):
            config=self.tools.config(); self.s['health_config']=sync_outbound(self.s['health_config'],config)
            self.s['template']=sync_outbound(self.s['template'],config)
            return config

        def acknowledge(self,query):
            if query.get('id')!='command': return super().acknowledge(query)

        def client_config(self,a):
            config,link=super().client_config(a); server=self.tools.config(); hopping=self.tools.get('HYSTERIA2_CONFIG_PORT_HOPPING')
            config=sync_outbound(config,server,hopping)
            o=next(o for o in config['outbounds'] if o['type']=='hysteria2')
            cert=o['tls']['certificate'][0]; pin=hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert)).hexdigest()
            query={'sni':o['tls']['server_name'],'pinSHA256':pin}
            if o.get('obfs'): query.update(obfs=o['obfs']['type'],**{'obfs-password':o['obfs']['password']})
            link='hysteria2://'+urllib.parse.quote(o['password'],safe='')+'@'+self.s['server']+':'+(hopping or server['listen'].rsplit(':',1)[1])+'/?'+urllib.parse.urlencode(query)
            return config,link

        def file(self,name,content,mime='application/octet-stream'):
            boundary=secrets.token_hex(16)
            body=(f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{self.s["owner_id"]}\r\n'+
                f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{name}"\r\nContent-Type: {mime}\r\n\r\n').encode()+content+f'\r\n--{boundary}--\r\n'.encode()
            self.telegram('sendDocument',(body,'multipart/form-data; boundary='+boundary),True)

        def issue(self,a):
            if (self.tools.config().get('obfs') or {}).get('type')=='gecko':
                if a['deleted']: raise UserError('Клиент отключён.')
                cfg,_=self.client_config(a)
                self.document('sing-box-'+a['username']+'.json',json.dumps(cfg,ensure_ascii=False,indent=2))
                self.say('Профиль Gecko отправлен. Требуется sing-box 1.14 или новее. Импортируй JSON-файл.')
                self.audit('Выдача настроек',a['username']); return
            return super().issue(a)

        def card(self,a):
            self.dialog=None; self.actions.clear(); self.pending.clear()
            gb=lambda n:f'{n/1024**3:.2f} ГБ'
            expiry='без срока' if a['expireTime']>=NO_EXPIRY else self.date(a['expireTime'])
            status='отключён' if a['deleted'] else 'включён'
            if a['expireTime']<time.time()*1000: status+=' · срок истёк'
            if a['quota']>=0 and a['download']+a['upload']>=a['quota']: status+=' · лимит исчерпан'
            text=f'Клиент: {a["username"]}\nДоступ: {status}\nСрок: {expiry}\nСкачано: {gb(a["download"])}\nОтправлено: {gb(a["upload"])}\nЛимит: '+('без лимита' if a['quota']<0 else gb(a['quota']))
            text+=f'\nУстройств сейчас: {a.get("device",0)} / {a["deviceNo"]}'
            if a.get('kickUtilTime',0)>time.time()*1000: text+='\nВременная блокировка до '+self.date(a['kickUtilTime'])
            if a.get('remark') and ' '.join(a['remark'].split()).casefold() not in ('telegram owner bot', 'telegram bot owner'): text+='\nКомментарий: '+a['remark']
            if a.get('conAt'): text+='\nПоследнее подключение: '+self.date(a['conAt'])
            aid=str(a['id']); keys=[]
            keys.append([('Включить клиента','enable:'+aid)] if a['deleted'] else [('Получить настройки','profiles:'+aid),('Отключить','disable:'+aid)])
            keys.extend([[('Срок и лимит','edit:'+aid),('Продлить на 30 дней','extend:'+aid)],
                [('Другие действия','clienttools:'+aid),('Обновить','card:'+aid)],[('Клиенты','list:0'),('Меню','menu')]])
            self.buttons(text,keys)

        @staticmethod
        def date(ms):
            return datetime.datetime.fromtimestamp(ms/1000,datetime.timezone(datetime.timedelta(hours=3))).strftime('%d.%m.%Y %H:%M МСК')

        def clienttools(self,a):
            aid=str(a['id']); self.pending.clear(); self.dialog=None
            self.buttons('Действия для '+a['username']+':',[
                [('Лимит устройств','devices:'+aid),('Комментарий','remark:'+aid)],
                [('Сбросить трафик','reset:'+aid),('Соединения','streams:'+aid)],
                [('Разорвать соединения','kick:'+aid),('Временно заблокировать','pause:'+aid)],
                [('Снять временный блок','unpause:'+aid),('Сменить пароль','rotate:'+aid)],
                [('Удалить клиента','delete:'+aid),('Карточка','card:'+aid)]])

        def clients(self,page=0,mode='all'):
            self.dialog=None; self.pending.clear(); self.actions.clear()
            rows=[a for a in self.panel.accounts() if a['role']!='admin']; now=time.time()*1000
            if mode=='online': rows=[a for a in rows if a.get('online')]
            if mode=='expired': rows=[a for a in rows if a['expireTime']<now]
            if mode=='disabled': rows=[a for a in rows if a['deleted']]
            if mode.startswith('search:'):
                search=mode.split(':',1)[1].lower(); rows=[a for a in rows if search in a['username'].lower() or search in a.get('remark','').lower()]
                mode='all'
            rows.sort(key=lambda a:a['username']); page=max(0,min(page,max(0,(len(rows)-1)//8)))
            keys=[[(a['username']+(' · онлайн' if a.get('online') else ''),'card:'+str(a['id']))] for a in rows[page*8:page*8+8]]
            nav=[]
            if page: nav.append(('Назад','filter:'+mode+':'+str(page-1)))
            if (page+1)*8<len(rows): nav.append(('Далее','filter:'+mode+':'+str(page+1)))
            if nav: keys.append(nav)
            keys.extend([[('Все','filter:all:0'),('Онлайн','filter:online:0')],
                [('Истёкшие','filter:expired:0'),('Отключённые','filter:disabled:0')],
                [('Найти клиента','search'),('Добавить','add')],[('Меню','menu')]])
            self.buttons(f'Клиенты: {len(rows)} · страница {page+1}',keys)

        def profiles(self,a):
            aid=str(a['id'])
            self.buttons('Формат настроек для '+a['username']+':',[
                [('sing-box: полный туннель','config:'+aid)],[('sing-box: выбранные IP через VPN','split:'+aid)],
                [('Официальный клиент Hysteria (архив)','native:'+aid)],[('Карточка','card:'+aid)]])

        def alternate_profile(self,a,kind):
            if a['deleted']: raise UserError('Клиент отключён.')
            cfg,_=self.client_config(a)
            if kind=='native': self.file('hysteria-'+a['username']+'.zip',native_bundle(cfg,self.tools.config(),self.tools.get('HYSTERIA2_CONFIG_PORT_HOPPING')),'application/zip')
            else:
                path=Path('/opt/hui-client-bot/split-template.json')
                if not path.exists(): raise UserError('Шаблон выбранных IP недоступен.')
                template=json.loads(path.read_text()); template['outbounds']=cfg['outbounds']+[o for o in template['outbounds'] if o['type']!='hysteria2']
                self.document('sing-box-split-'+a['username']+'.json',json.dumps(template,ensure_ascii=False,indent=2))
            self.audit('Выдача профиля '+kind,a['username'])
            self.say('Настройки отправлены. '+('Архив предназначен для официального клиента Hysteria на компьютере.' if kind=='native' else 'Через VPN идут IP из твоего списка; остальной трафик — напрямую. DNS настроен через VPN.'))

        def import_entity(self,entity):
            self.panel.request('/monitor/monitorSystem')
            req=urllib.request.Request(self.s['panel_url']+'/hui/account/exportAccount',data=b'{}',headers={'Authorization':'Bearer '+self.panel.token,'Content-Type':'application/json'})
            try:
                with urllib.request.urlopen(req,context=self.panel.ctx,timeout=15) as response: raw=response.read(2*1024*1024+1)
                if len(raw)>2*1024*1024: raise ValueError('Экспорт клиентов слишком большой.')
                rows=json.loads(raw)
                row=next(r for r in rows if r['id']==entity['id'] and r['username']==entity['username'])
                if row.get('role')=='admin' or row['username']=='bot_healthcheck': raise ValueError('Служебную запись восстанавливать нельзя.')
                if not re.fullmatch(r'[a-fA-F0-9]{56}',str(row.get('pass',''))): raise ValueError('Формат учётной записи изменился.')
                for key in ('download','upload'):
                    if type(entity[key]) is not int or not 0<=entity[key]<2**63: raise ValueError('Неверный счётчик трафика.')
                    row[key]=entity[key]
                content=json.dumps([row]).encode(); boundary=secrets.token_hex(16)
                body=f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="restore.json"\r\nContent-Type: application/json\r\n\r\n'.encode()+content+f'\r\n--{boundary}--\r\n'.encode()
                req=urllib.request.Request(self.s['panel_url']+'/hui/account/importAccount',data=body,headers={'Authorization':'Bearer '+self.panel.token,'Content-Type':'multipart/form-data; boundary='+boundary})
                with urllib.request.urlopen(req,context=self.panel.ctx,timeout=15) as response: result=json.load(response)
                if result.get('type')!='ok': raise ValueError('Панель не восстановила счётчики.')
                restored=self.by_id(str(entity['id']))
                if any(restored[k]!=entity[k] for k in ('download','upload')): raise ValueError('Счётчики после восстановления не совпали.')
            except Exception:
                self.panel.request('/account/updateAccount',{'id':entity['id'],'deleted':1})
                raise UserError('Счётчики не удалось восстановить. Созданная запись отключена; проверь её карточку.') from None

        def protocol(self):
            self.dialog=None; self.pending.clear(); c=self.sync_protocol(); hopping=self.tools.get('HYSTERIA2_CONFIG_PORT_HOPPING')
            text='Hysteria 2\nПорт: '+c['listen']+'\nМаскировка: '+str((c.get('obfs') or {}).get('type','нет'))
            text+='\nПрыжки по портам: '+(hopping or 'выключены')+'\nПередача UDP: '+('выключена' if c.get('disableUDP') else 'включена')
            text+='\nКонтроллер: '+str((c.get('congestion') or {}).get('type','bbr (по умолчанию)'))
            text+='\nТест скорости на сервере: '+('включён' if c.get('speedTest') else 'выключен')
            self.buttons(text,[
                [('Показать настройки','protocolview'),('Редактор настроек','protocoledit')],
                [('Маскировка','obfs'),('Прыжки по портам','hopping')],
                [('Передача UDP','udp'),('DNS сервера','dns')],
                [('BBR / Reno','congestion'),('Лимиты скорости','bandwidth')],
                [('Тест скорости: вкл/выкл','speedtest'),('Версии','versions')],
                [('Перезапустить Hysteria','restart'),('Запустить Hysteria','startproto')],
                [('Остановить Hysteria','stopproto'),('Меню','menu')]])

        def backup_menu(self):
            self.dialog=None; self.pending.clear()
            keys=[[('Создать копию протокола и клиентов','backupmake')],[('Экспорт списка клиентов','exportclients')],[('Импорт списка клиентов','importclients')]]
            for path in self.tools.backups():
                data=json.loads(path.read_text()); keys.append([(self.date(data['time']*1000)+' · '+data['label'][:30],'backup:'+data['id'])])
            self.buttons('Копии настроек хранятся на сервере. Они содержат секреты и не публикуются. В списке последние 10 копий; хранится до 30.',keys+[[('Меню','menu')]])

        def logs(self,kind=None):
            if kind is None:
                self.buttons('Логи:',[[('Панель H‑UI','logs:system'),('Hysteria','logs:protocol')],[('Меню','menu')]]); return
            path='/log/logSystem' if kind=='system' else '/log/logHysteria2'
            data=self.panel.request(path+'?numLine=50'); rows=data.get('records',[]) if isinstance(data,dict) else data
            public=[]
            for row in rows:
                # Request URI can contain subscription passwords. Never export it.
                item={k:redact(row.get(k)) for k in ('time','level','msg','statusCode','latencyTime') if k in row}
                if kind=='system': item['msg']='Запрос к панели'
                public.append(item)
            self.document('logs-'+kind+'.json',json.dumps(public,ensure_ascii=False,indent=2))
            self.buttons(f'Отправлены последние {len(public)} записей; ссылки и секреты скрыты.',[[('Логи','logs'),('Меню','menu')]])

        def streams(self,a):
            data=self.tools.stats('/dump/streams'); rows=[r for r in data.get('streams',[]) if r.get('auth')==a['username']]
            lines=['TCP-потоки: '+a['username']+f' · {len(rows)}']
            for row in rows[:15]: lines.append(str(row.get('state',''))+' · '+str(redact(row.get('hooked_req_addr') or row.get('req_addr','')))[:100]+f' · ↑ {row.get("tx",0)} Б / ↓ {row.get("rx",0)} Б')
            lines.append('Это потоки TCP-прокси, а не число устройств; UDP здесь не отображается.')
            self.buttons('\n'.join(lines),[[('Обновить','streams:'+str(a['id'])),('Карточка','card:'+str(a['id']))]])

        def inventory(self):
            path=Path('/opt/hui-client-bot/inventory.md')
            self.file('vpn-inventory.md',path.read_bytes(),'text/markdown')
            self.buttons('Инвентаризация Hysteria 2, H‑UI и бота отправлена файлом. Там отмечены реализованные функции и ограничения совместимости.',[[('Меню','menu')]])

        def notices(self):
            a=self.options.get('alerts',True); b=self.options.get('client_alerts',True)
            self.buttons('Уведомления\nСбои и ресурсы: '+('включены' if a else 'выключены')+'\nСроки и лимиты клиентов: '+('включены' if b else 'выключены'),
                [[('Сбои: '+('выключить' if a else 'включить'),'notice:alerts:'+str(int(not a)))],
                 [('Клиенты: '+('выключить' if b else 'включить'),'notice:client_alerts:'+str(int(not b)))],[('Меню','menu')]])

        def paneltools(self):
            self.buttons('Панель H‑UI: административные операции.',[
                [('Логи панели','logs:system'),('Перезапустить панель','panelrestart')],
                [('Экспорт клиентов','exportclients'),('Импорт клиентов','importclients')],
                [('Автосброс трафика','resetcron'),('Меню','menu')]])

        def begin(self,kind,text,a=None):
            self.pending.clear(); self.actions.clear()
            self.dialog={'kind':kind,'token':secrets.token_hex(8),'until':time.time()+600,'step':'input'}
            if a: self.dialog.update(id=str(a['id']),expected=self.fingerprint(a),name=a['username'])
            self.buttons(text,[[('Отмена','card:'+str(a['id']) if a else 'menu')]])

        def protocol_confirm(self,new,label):
            old=self.tools.config(); self.confirm('protocolchange',label+'\nHysteria перезапустится. При неудачной проверке будут восстановлены прежние настройки.',changes={'new':new,'hash':fingerprint(old)})

        def dialog_input(self,text):
            d=self.dialog
            if not d or d.get('kind') not in ('devices','remark','delete','search','protocolpatch','hopping','bandwidth','importclients'): return super().dialog_input(text)
            if d['until']<time.time(): self.dialog=None; raise UserError('Диалог истёк. Открой меню заново.')
            kind=d['kind']; a=self.by_id(d['id']) if 'id' in d else None
            if a and self.fingerprint(a)!=d['expected']: self.dialog=None; raise UserError('Клиент изменился. Открой карточку заново.')
            try:
                if kind=='search':
                    if not 1<=len(text)<=32: raise ValueError('Поиск: 1–32 символа.')
                    self.clients(mode='search:'+text); return
                if kind=='devices':
                    if not text.isascii() or not text.isdigit() or not 1<=int(text)<=100: raise ValueError('Число устройств: 1–100.')
                    self.confirm('devices','Установить лимит '+text+' устройств для '+a['username']+'? Текущие подключения сохранятся; новый лимит действует при подключении.',a,{'deviceNo':int(text)})
                elif kind=='remark':
                    if len(text)>32: raise ValueError('Комментарий: до 32 символов. «-» очищает комментарий.')
                    self.confirm('remark','Сохранить комментарий для '+a['username']+'?',a,{'remark':'' if text=='-' else text})
                elif kind=='delete':
                    if text!=a['username']: raise ValueError('Введи точное имя клиента: '+a['username'])
                    self.confirm('delete','Окончательно удалить '+a['username']+'? Настройки подключения перестанут работать.',a)
                elif kind=='hopping':
                    ports='' if text=='0' else parse_ports(text)
                    self.confirm('hoppingchange','Изменить прыжки по портам на '+(ports or 'выключено')+'? Новые профили будут содержать выбранные порты.',changes={'new':ports,'old':self.tools.get('HYSTERIA2_CONFIG_PORT_HOPPING')})
                elif kind=='bandwidth':
                    numbers=text.split()
                    if len(numbers)!=2 or any(not x.isascii() or not x.isdigit() or not 0<=int(x)<=10000 for x in numbers): raise ValueError('Введи два числа Мбит/с: скачивание и отправка клиента. Например 100 30. 0 0 снимает лимиты.')
                    old=self.tools.config(); new=validate_patch({'bandwidth':{'up':numbers[0]+' mbps','down':numbers[1]+' mbps'}},old)
                    self.protocol_confirm(new,'Изменить лимиты скорости? Они относятся к режиму Brutal, а не являются гарантированной скоростью сети.')
                elif kind=='protocolpatch':
                    old=self.tools.config(); new=validate_patch(json.loads(text),old)
                    self.protocol_confirm(new,'Применить изменения разделов: '+', '.join(json.loads(text))+'?')
                elif kind=='importclients':
                    records=json.loads(text)
                    if not isinstance(records,list) or not 1<=len(records)<=100: raise ValueError('Нужен JSON-массив из 1–100 клиентов.')
                    existing={x['username'] for x in self.panel.accounts()}; checked=[]; names=set()
                    for item in records:
                        if not isinstance(item,dict) or set(item)-{'name','days','gb','devices','remark'}: raise ValueError('Импорт: поля name, days, gb, devices, remark.')
                        name=item.get('name'); days=item.get('days',0); gb=item.get('gb',0); devices=item.get('devices',3); remark=item.get('remark','')
                        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,24}',name) or name in names or 'client_'+name in existing: raise ValueError('Неверное, повторное или уже существующее имя клиента.')
                        if type(days) is not int or not 0<=days<=3650 or type(gb) is not int or not 0<=gb<=100000 or type(devices) is not int or not 1<=devices<=100 or not isinstance(remark,str) or len(remark)>32: raise ValueError('Неверные ограничения клиента.')
                        names.add(name); checked.append(dict(name=name,days=days,gb=gb,devices=devices,remark=remark))
                    self.confirm('importclients',f'Создать {len(checked)} клиентов с новыми случайными паролями? Уже существующие клиенты не изменятся.',changes={'records':checked})
            except (ValueError,KeyError,TypeError) as e: raise UserError(str(e) if isinstance(e,ValueError) else 'Неверный формат данных.') from None

        def execute(self,token):
            p=self.pending.get(token)
            custom={'devices','remark','reset','kick','pause','unpause','rotate','delete','protocolchange','hoppingchange','protoenable','panelrestart','resetcron','restoreprotocol','restoreclients','importclients','versionchange'}
            if not p or p['action'] not in custom: return super().execute(token)
            self.pending.pop(token)
            if p['until']<time.time(): raise UserError('Подтверждение устарело.')
            action=p['action']; a=self.by_id(p['id']) if p['id'] else None
            if a and self.fingerprint(a)!=p['expected']: raise UserError('Клиент изменился. Повтори действие из карточки.')
            changes=p.get('changes') or {}
            try:
                if action in ('devices','remark'):
                    self.panel.request('/account/updateAccount',dict(changes,id=a['id']))
                    after=self.by_id(str(a['id']))
                    if any(after.get(k)!=v for k,v in changes.items()): raise ValueError('Изменение не подтверждено.')
                elif action=='reset':
                    self.panel.request('/account/resetTraffic',{'id':a['id']})
                    # Active clients can already send bytes after reset; verify counters did not increase past pre-reset values.
                    after=self.by_id(str(a['id']))
                    if after['download']+after['upload']>a['download']+a['upload']: raise ValueError('Сброс не подтверждён; обнови карточку.')
                elif action in ('kick','pause'):
                    until=int(time.time()*1000)+changes.get('minutes',0)*60000
                    self.panel.request('/hysteria2/hysteria2Kick',{'ids':[a['id']],'kickUtilTime':until})
                elif action=='unpause': self.panel.request('/account/releaseKickAccount',{'id':a['id']})
                elif action=='rotate':
                    password=secrets.token_hex(12)
                    self.panel.request('/account/updateAccount',{'id':a['id'],'username':a['username'],'conPass':password})
                    cfg,_=self.client_config(a)
                    if next(o['password'] for o in cfg['outbounds'] if o['type']=='hysteria2')!=a['username']+'.'+password: raise ValueError('Смена пароля не подтверждена.')
                    self.panel.request('/hysteria2/hysteria2Kick',{'ids':[a['id']],'kickUtilTime':int(time.time()*1000)})
                    self.issue(self.by_id(str(a['id'])))
                elif action=='delete':
                    self.tools.archive('Перед удалением '+a['username'],a)
                    self.panel.request('/hysteria2/hysteria2Kick',{'ids':[a['id']],'kickUtilTime':int(time.time()*1000)+60000})
                    self.panel.request('/account/deleteAccount',{'id':a['id']})
                    if any(x['id']==a['id'] for x in self.panel.accounts()): raise ValueError('Удаление не подтверждено.')
                elif action in ('protocolchange','restoreprotocol'):
                    if fingerprint(self.tools.config())!=changes['hash']: raise ValueError('Настройки протокола изменились. Подтверди заново.')
                    self.say('Применяю настройки и проверяю подключение…'); self.tools.apply(changes['new'])
                elif action=='hoppingchange':
                    if self.tools.get('HYSTERIA2_CONFIG_PORT_HOPPING')!=changes['old']: raise ValueError('Настройка уже изменилась.')
                    self.tools.archive('Перед изменением прыжков по портам')
                    try:
                        self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_CONFIG_PORT_HOPPING','value':changes['new']}]})
                        if self.tools.get('HYSTERIA2_CONFIG_PORT_HOPPING')!=changes['new']: raise ValueError('Набор портов не подтверждён.')
                        if not self.ops.probe()['ok']: raise ValueError('Основной туннель не прошёл проверку.')
                    except Exception:
                        self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_CONFIG_PORT_HOPPING','value':changes['old']}]})
                        if self.tools.get('HYSTERIA2_CONFIG_PORT_HOPPING')!=changes['old']: raise RuntimeError('Port hopping rollback not verified') from None
                        raise ValueError('Изменение прыжков не подтверждено. Прежний диапазон восстановлен.') from None
                    self.say('Основной туннель проверен. Доступность дополнительных портов из сети телефона проверь новым профилем; локальная проверка её не подтверждает.')
                elif action=='protoenable':
                    self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':changes['value']}]})
                    expected=changes['value']=='1'
                    time.sleep(.5)
                    if self.panel.request('/monitor/monitorHysteria2').get('running')!=expected: raise ValueError('Состояние протокола не подтверждено.')
                elif action=='versionchange':
                    old=self.panel.request('/monitor/monitorHysteria2'); current=old.get('version')
                    if current!=changes['old']: raise ValueError('Установленная версия уже изменилась.')
                    self.tools.archive('Перед сменой версии Hysteria')
                    self.say('Меняю версию Hysteria. Соединения будут прерваны на время загрузки и проверки.')
                    was_running=old.get('running',False)
                    try:
                        self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'0'}]})
                        self.panel.request('/hysteria2/hysteria2ChangeVersion',{'version':changes['new']},timeout=45)
                        self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'1'}]})
                        if self.panel.request('/monitor/monitorHysteria2').get('version')!=changes['new'] or not self.ops.probe()['ok']: raise ValueError('Новая версия не прошла проверку.')
                    except Exception:
                        self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'0'}]})
                        self.panel.request('/hysteria2/hysteria2ChangeVersion',{'version':current},timeout=45)
                        self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'1' if was_running else '0'}]})
                        restored=self.panel.request('/monitor/monitorHysteria2')
                        if restored.get('version')!=current or bool(restored.get('running'))!=was_running:
                            raise RuntimeError('Version rollback not verified') from None
                        if was_running and not self.ops.probe()['ok']: raise RuntimeError('Version rollback not verified') from None
                        raise ValueError('Новая версия не прошла проверку. Восстановлена прежняя версия.') from None
                    if not was_running:
                        self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'0'}]})
                elif action=='restoreclients':
                    records=self.tools.load(changes['id']).get('clients',[]); existing={x['username'] for x in self.panel.accounts()}; done=0
                    for record in records:
                        name=record['username']
                        if record.get('role')=='admin' or name=='bot_healthcheck' or name in existing: continue
                        if not re.fullmatch(r'[A-Za-z0-9_]{6,32}',name): raise ValueError('Копия содержит неподдерживаемое имя клиента.')
                        password=record.get('connection_password','')
                        if not password.startswith(name+'.') or not re.fullmatch(r'[A-Za-z0-9_]{6,32}',password[len(name)+1:]): raise ValueError('Копия содержит неподдерживаемый пароль.')
                        self.panel.request('/account/saveAccount',{'username':name,'pass':secrets.token_hex(12),'conPass':password[len(name)+1:],'quota':record['quota'],'expireTime':record['expireTime'],'deviceNo':record['deviceNo'],'deleted':record['deleted'],'remark':record.get('remark','')})
                        restored=self.find(name)
                        # Restore consumed traffic through the import API only for the newly created regular account.
                        imported={'id':restored['id'],'username':name,'conPass':password,'quota':record['quota'],'expireTime':record['expireTime'],'download':record['download'],'upload':record['upload'],'deviceNo':record['deviceNo'],'role':record['role'],'deleted':record['deleted'],'remark':record.get('remark',''),'kickUtilTime':0}
                        # Counters are deliberately not overwritten through updateAccount (its DTO cannot set them).
                        if record['download'] or record['upload']:
                            self.import_entity(imported)
                        done+=1; existing.add(name); self.audit('Восстановление клиента',name)
                    self.say(f'Восстановлено недостающих клиентов: {done}. Существующие записи не изменены.'); self.clients(); return
                elif action in ('panelrestart','resetcron'):
                    try:
                        if action=='panelrestart': self.panel.request('/config/restartServer',{})
                        else: self.panel.request('/config/updateConfigs',{'configUpdateDtos':[{'key':'RESET_TRAFFIC_CRON','value':changes['value']}]})
                    except UserError:
                        # H-UI may close the response connection while restarting.
                        self.say('Ответ панели прервался. Проверяю восстановление и результат операции…')
                    self.panel.token=None
                    ready=False
                    for _ in range(12):
                        time.sleep(1)
                        try: self.panel.request('/monitor/monitorSystem'); ready=True; break
                        except UserError: pass
                    if not ready: raise ValueError('Панель не восстановилась за время проверки.')
                    if action=='resetcron' and self.tools.get('RESET_TRAFFIC_CRON')!=changes['value']: raise ValueError('Расписание не сохранилось.')
                elif action=='importclients':
                    done=[]
                    for record in changes['records']:
                        username='client_'+record['name']
                        if any(x['username']==username for x in self.panel.accounts()): continue
                        days=record['days']; gb=record['gb']
                        self.panel.request('/account/saveAccount',{'username':username,'pass':secrets.token_hex(12),'conPass':secrets.token_hex(12),'quota':gb*1024**3 if gb else -1,'expireTime':int((time.time()+days*86400)*1000) if days else NO_EXPIRY,'deviceNo':record['devices'],'deleted':0,'remark':record['remark']})
                        done.append(username); self.audit('Импорт клиента',username)
                    self.say(f'Создано клиентов: {len(done)}. Получить настройки можно из карточек.'); self.clients(); return
                labels={'devices':'Лимит устройств','remark':'Комментарий','reset':'Сброс трафика','kick':'Разрыв соединений','pause':'Временная блокировка','unpause':'Снятие временного блока','rotate':'Смена пароля','delete':'Удаление','protocolchange':'Настройки протокола','hoppingchange':'Прыжки по портам','protoenable':'Состояние протокола','panelrestart':'Перезапуск панели','resetcron':'Автосброс трафика','restoreprotocol':'Восстановление протокола','versionchange':'Смена версии Hysteria'}
                self.audit(labels[action],a['username'] if a else '')
                self.say(labels[action]+': выполнено.')
                if a and action!='delete': self.card(self.by_id(str(a['id'])))
                elif action=='delete': self.clients()
                elif action in ('panelrestart','resetcron'): self.paneltools()
                else: self.protocol()
            except Exception as e:
                self.audit('Операция '+action,a['username'] if a else '', 'не завершена или результат не подтверждён')
                if isinstance(e,UserError): raise
                if isinstance(e,ValueError): raise UserError(str(e)) from None
                raise UserError('Операция не завершена. Проверь состояние; подробности без секретов сохранены в журнале.') from None

        def callback(self,query):
            msg=query.get('message',{}); sender=query.get('from',{}); chat=msg.get('chat',{})
            if sender.get('id')!=self.s['owner_id'] or sender.get('is_bot') or chat.get('type')!='private' or chat.get('id')!=self.s['owner_id']: return
            data=query.get('data','')
            plain={'protocol','protocolview','protocoledit','paneltools','backups','backupmake','exportclients','importclients','logs','inventory','notices','search','obfs','hopping','udp','dns','congestion','bandwidth','speedtest','versions','startproto','stopproto','panelrestart','resetcron'}
            prefixes=('profiles:','split:','native:','clienttools:','devices:','remark:','reset:','streams:','kick:','pause:','unpause:','rotate:','delete:','filter:','logs:','backup:','restore:','restoreclients:','notice:','preset:','pausefor:','cron:','version:')
            if data not in plain and not data.startswith(prefixes): return super().callback(query)
            self.acknowledge(query)
            try:
                if data=='protocol': self.protocol()
                elif data=='protocolview': self.document('hysteria-server-settings.json',json.dumps(redact(self.tools.config()),ensure_ascii=False,indent=2))
                elif data=='protocoledit':
                    self.document('protocol-edit-example.json',json.dumps({'congestion':{'type':'bbr','bbrProfile':'standard'},'udpIdleTimeout':'60s'},indent=2))
                    self.begin('protocolpatch','Пришли JSON-объект изменяемых разделов. Разделы: bandwidth, congestion, QUIC (quic), resolver, sniff, acl, outbounds, masquerade, speedTest, disableUDP, udpIdleTimeout, ignoreClientBandwidth. Неуказанные разделы сохранятся. Пример отправлен файлом; его можно приложить после редактирования.')
                elif data=='paneltools': self.paneltools()
                elif data=='inventory': self.inventory()
                elif data=='logs': self.logs()
                elif data.startswith('logs:'): self.logs(data.split(':')[1])
                elif data=='backups': self.backup_menu()
                elif data=='backupmake': self.tools.archive('Ручная копия',clients=True); self.audit('Резервная копия'); self.backup_menu()
                elif data.startswith('backup:'):
                    d=self.tools.load(data.split(':',1)[1]); keys=[[('Восстановить протокол','restore:'+d['id'])]]
                    if d.get('clients'): keys.append([('Восстановить недостающих клиентов','restoreclients:'+d['id'])])
                    self.buttons('Копия: '+d['label']+'\nСоздана: '+self.date(d['time']*1000)+f'\nКлиентов в копии: {len(d.get("clients",[]))}',keys+[[('Копии','backups')]])
                elif data.startswith('restore:'):
                    saved=self.tools.load(data.split(':',1)[1]); self.confirm('restoreprotocol','Восстановить настройки протокола из копии '+saved['label']+'? Hysteria перезапустится.',changes={'new':saved['server'],'hash':fingerprint(self.tools.config())})
                elif data.startswith('restoreclients:'):
                    saved=self.tools.load(data.split(':',1)[1]); self.confirm('restoreclients',f'Восстановить недостающих клиентов из копии ({len(saved.get("clients",[]))} записей)? Пароли подключения сохранятся; существующие записи не перезаписываются.',changes={'id':saved['id']})
                elif data=='exportclients':
                    rows=[{k:a[k] for k in ['username','expireTime','quota','download','upload','deviceNo','deleted','remark']} for a in self.panel.accounts() if a['role']!='admin']
                    self.document('clients-inventory.json',json.dumps(rows,ensure_ascii=False,indent=2)); self.audit('Экспорт списка клиентов')
                    self.say('Это список и ограничения без паролей. Для пакетного создания используется шаблон импорта; экспорт не является полной резервной копией доступа.')
                elif data=='importclients':
                    self.document('clients-import-example.json',json.dumps([{'name':'ivan','days':0,'gb':0,'devices':3,'remark':''}],ensure_ascii=False,indent=2))
                    self.begin('importclients','Пришли JSON-массив новых клиентов по шаблону. Можно приложить отредактированный JSON-файл. Импорт создаёт новые пароли; существующие клиенты не перезаписываются.')
                elif data=='search': self.begin('search','Введи часть имени или комментария клиента.')
                elif data.startswith('filter:'):
                    _,mode,page=data.split(':');
                    if mode not in ('all','online','expired','disabled') or not page.isdigit(): raise ValueError('Неверный фильтр.')
                    self.clients(int(page),mode)
                elif data=='notices': self.notices()
                elif data.startswith('notice:'):
                    _,key,value=data.split(':')
                    if key not in ('alerts','client_alerts') or value not in ('0','1'): raise ValueError('Неверная настройка.')
                    self.options[key]=value=='1'; self.store.write('preferences.json',self.options); self.audit('Уведомления',key,'включены' if value=='1' else 'выключены'); self.notices()
                elif data in ('startproto','stopproto'):
                    self.confirm('protoenable',('Запустить Hysteria?' if data=='startproto' else 'Остановить Hysteria? VPN перестанет работать до повторного запуска.'),changes={'value':'1' if data=='startproto' else '0'})
                elif data=='panelrestart': self.confirm('panelrestart','Перезапустить H‑UI? Панель и Hysteria ненадолго остановятся; бот дождётся восстановления.')
                elif data=='resetcron': self.buttons('Автосброс счётчиков трафика всех клиентов. Меняет расписание H‑UI; потребует перезапуска панели.',[[('Выключить','cron:off')],[('Каждый день в 00:00 МСК','cron:daily')],[('1-го числа месяца, 00:00 МСК','cron:monthly')],[('Панель','paneltools')]])
                elif data.startswith('cron:'):
                    key=data.split(':')[1]; value={'off':'','daily':'0 0 * * *','monthly':'0 0 1 * *'}[key]
                    self.confirm('resetcron','Изменить автосброс трафика для всех клиентов: '+key+'?',changes={'value':value})
                elif data=='hopping': self.begin('hopping','Введи UDP-порты: например 20000-20100. 0 выключает прыжки. Диапазоны не должны пересекаться с панелью, статистикой и Amnezia.')
                elif data=='obfs': self.buttons('Маскировка меняет формат пакетов; всем клиентам потребуется новый профиль. Gecko требует sing-box 1.14 или совместимого официального клиента. Для Gecko используй JSON-профиль, а не ссылку.',[[('Salamander','preset:obfs_on'),('Gecko (новые клиенты)','preset:obfs_gecko')],[('Выключить','preset:obfs_off')],[('Протокол','protocol')]])
                elif data=='udp': self.buttons('Передача UDP через VPN:',[[('Включить','preset:udp_on'),('Выключить','preset:udp_off')],[('Протокол','protocol')]])
                elif data=='speedtest': self.buttons('Встроенный тест скорости Hysteria. Измерение с телефона выполняется официальным клиентом; локальная проверка с этого VPS не измеряет мобильную сеть.',[[('Разрешить тесты','preset:speed_on'),('Запретить','preset:speed_off')],[('Протокол','protocol')]])
                elif data=='dns': self.buttons('DNS, которым Hysteria разрешает адреса назначения:',[[('Cloudflare DNS-over-TLS','preset:dns_cf')],[('Системный DNS','preset:dns_system')],[('Протокол','protocol')]])
                elif data=='congestion': self.buttons('Контроллер сервера. Для направлений без Brutal:',[[('BBR standard','preset:bbr'),('BBR conservative','preset:bbr_safe')],[('Reno','preset:reno')],[('Протокол','protocol')]])
                elif data=='bandwidth': self.begin('bandwidth','Введи два числа Мбит/с: скачивание и отправка клиента, например 100 30. 0 0 = без лимитов. Ограничения сервера действуют в режиме Brutal.')
                elif data=='versions':
                    h=self.panel.request('/monitor/monitorHysteria2'); releases=self.panel.request('/hysteria2/listRelease')
                    tags=[(r.get('tag_name') or r.get('tagName') or r.get('tag')) if isinstance(r,dict) else r for r in releases] if isinstance(releases,list) else []
                    tags=[t.removeprefix('app/') for t in tags if isinstance(t,str) and re.fullmatch(r'(?:app/)?v\d+\.\d+\.\d+',t)]
                    self.buttons('Установлена Hysteria: '+str(h.get('version'))+'\nВыбери версию из официальных релизов. Смена версии прервёт подключения; при неудаче бот попробует вернуть прежнюю.',[[(t,'version:'+t)] for t in tags[:5]]+[[('Протокол','protocol')]])
                elif data.startswith('version:'):
                    new=data.split(':')[1]
                    if not re.fullmatch(r'v\d+\.\d+\.\d+',new): raise ValueError('Неверная версия.')
                    old=self.panel.request('/monitor/monitorHysteria2').get('version')
                    if old==new: raise UserError('Эта версия уже установлена.')
                    self.confirm('versionchange','Установить Hysteria '+new+' вместо '+str(old)+'? Соединения прервутся. Если загрузка или запуск не пройдут проверку, бот попробует вернуть '+str(old)+'.',changes={'old':old,'new':new})
                elif data.startswith('preset:'):
                    key=data.split(':')[1]; old=self.tools.config(); new=copy.deepcopy(old)
                    presets={'udp_on':{'disableUDP':False},'udp_off':{'disableUDP':True},'speed_on':{'speedTest':True},'speed_off':{'speedTest':False},'dns_system':{'resolver':None},'dns_cf':{'resolver':{'type':'tls','tls':{'addr':'1.1.1.1:853','timeout':'5s','sni':'cloudflare-dns.com','insecure':False}}},'bbr':{'congestion':{'type':'bbr','bbrProfile':'standard'}},'bbr_safe':{'congestion':{'type':'bbr','bbrProfile':'conservative'}},'reno':{'congestion':{'type':'reno','bbrProfile':'standard'}}}
                    if key=='obfs_on': new['obfs']={'type':'salamander','salamander':{'password':secrets.token_hex(16)}}
                    elif key=='obfs_gecko': new['obfs']={'type':'gecko','gecko':{'password':secrets.token_hex(16),'minPacketSize':512,'maxPacketSize':1200}}
                    elif key=='obfs_off': new['obfs']=None
                    else: new=validate_patch(presets[key],old)
                    self.protocol_confirm(new,'Применить выбранную настройку?'+(' Всем клиентам нужно будет получить новые профили.' if key.startswith('obfs') else ''))
                else:
                    parts=data.split(':'); action=parts[0]; a=self.by_id(parts[1])
                    if action=='profiles': self.profiles(a)
                    elif action in ('split','native'): self.alternate_profile(a,action)
                    elif action=='clienttools': self.clienttools(a)
                    elif action=='devices': self.begin('devices','Введи максимальное количество устройств (1–100).',a)
                    elif action=='remark': self.begin('remark','Введи комментарий до 32 символов. «-» очищает его.',a)
                    elif action=='streams': self.streams(a)
                    elif action=='delete': self.begin('delete','Для удаления введи точное имя: '+a['username']+'. Затем бот запросит подтверждение.',a)
                    elif action=='reset': self.confirm('reset','Обнулить скачанный и отправленный трафик '+a['username']+'? Это вернёт весь установленный лимит.',a)
                    elif action=='kick': self.confirm('kick','Разорвать текущие соединения '+a['username']+'? Клиент сможет подключиться снова.',a)
                    elif action=='pause': self.buttons('На сколько заблокировать '+a['username']+'?',[[('5 минут','pausefor:'+str(a['id'])+':5'),('60 минут','pausefor:'+str(a['id'])+':60')],[('Карточка','card:'+str(a['id']))]])
                    elif action=='pausefor':
                        if parts[2] not in ('5','60'): raise ValueError('Неверное время.')
                        self.confirm('pause','Заблокировать '+a['username']+' на '+parts[2]+' минут и разорвать соединения?',a,{'minutes':int(parts[2])})
                    elif action=='unpause': self.confirm('unpause','Снять временную блокировку '+a['username']+'? Истёкший срок и отключённый доступ сохранятся.',a)
                    elif action=='rotate': self.confirm('rotate','Сменить пароль подключения '+a['username']+'? Старые настройки перестанут работать; бот отправит новые.',a)
            except UserError as e: self.say(str(e))
            except (ValueError,KeyError,TypeError,FileNotFoundError): self.say('Данные или настройка недоступны. Обнови раздел и проверь формат.')

        def handle(self,update):
            if 'callback_query' in update: return self.callback(update['callback_query'])
            message=update.get('message',{}); chat=message.get('chat',{}); sender=message.get('from',{})
            if sender.get('id')!=self.s['owner_id'] or sender.get('is_bot') or chat.get('type')!='private' or chat.get('id')!=self.s['owner_id']: return
            if message.get('document') and self.dialog and self.dialog.get('kind') in ('protocolpatch','importclients'):
                doc=message['document']
                try:
                    if doc.get('file_size',0)>65536 or not doc.get('file_name','').lower().endswith('.json'): raise UserError('Нужен JSON-файл до 64 КБ.')
                    info=self.telegram('getFile',{'file_id':doc['file_id']}); path=info['file_path']
                    if not re.fullmatch(r'[A-Za-z0-9_./-]+',path) or '..' in path.split('/'): raise UserError('Неверный путь файла.')
                    request=urllib.request.Request('https://api.telegram.org/file/bot'+self.s['bot_token']+'/'+path)
                    try:
                        with urllib.request.urlopen(request,timeout=15) as response: data=response.read(65537)
                    except Exception: raise UserError('Не удалось скачать файл из Telegram.') from None
                    if len(data)>65536: raise UserError('Файл слишком большой.')
                    self.dialog_input(data.decode('utf-8-sig'))
                except (UnicodeError,UserError) as e: self.say(str(e) if isinstance(e,UserError) else 'Файл должен быть в UTF-8.')
                return
            command=message.get('text','').split('@')[0].strip()
            commands={'/protocol':'protocol','/logs':'logs','/backup':'backups','/inventory':'inventory','/notifications':'notices'}
            if command in commands:
                return self.callback({'id':'command','from':sender,'message':message,'data':commands[command]})
            return super().handle(update)

        def tick(self):
            now=time.time()
            if now-self.last_tick<60: return
            self.last_tick=now
            try: self.sync_protocol()
            except Exception: pass
            data=self.ops.snapshot()
            if now-self.last_probe_time>=300:
                self.last_probe=self.ops.probe(); self.last_probe_time=now; self.store.write('probe.json',dict(self.last_probe,checked=now))
            if self.options.get('alerts',True): self.monitor.observe(self.monitor.problems(data,self.last_probe))
            if not self.options.get('client_alerts',True) or data['accounts'] is None: return
            for a in data['accounts']:
                if a['role']=='admin' or a['deleted']: continue
                conditions=[]; remaining=a['expireTime']/1000-now
                if remaining<=0: conditions.append('срок истёк')
                elif remaining<3*86400: conditions.append('до конца срока осталось меньше 3 дней')
                if a['quota']>=0:
                    ratio=(a['download']+a['upload'])/max(1,a['quota'])
                    if ratio>=1: conditions.append('лимит трафика исчерпан')
                    elif ratio>=.9: conditions.append('израсходовано более 90% трафика')
                key=str(a['id']); before=self.notice_state.get(key,[])
                added=[c for c in conditions if c not in before]
                if added: self.say('Клиент '+a['username']+': '+', '.join(added)+'.')
                self.notice_state[key]=conditions
            self.store.write('client-notices.json',self.notice_state)

    return InventoryBot
