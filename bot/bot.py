import copy
import datetime
import hashlib
import json
import logging
import os
import re
import secrets
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HELP = """Управление Hysteria 2:
/add имя — без срока и лимита трафика
/add имя дни ГБ — добавить клиента (0 дней = без срока; 0 ГБ = без лимита)
Пример: /add ivan 30 50
/users — список клиентов
/config имя — получить файл sing-box и ссылку
/disable имя — отключить клиента с подтверждением
/cancel — отменить диалог
/status — подробное состояние сервера
/check — проверить подключение через VPN
/restart — перезапустить Hysteria с подтверждением
/history — журнал действий
/protocol — настройки и управление протоколом
/logs — журналы панели и протокола
/backup — копии, экспорт и импорт клиентов
/notifications — управление уведомлениями
/inventory — отчёт о возможностях
Имена: латинские буквы, цифры, подчёркивание, до 24 символов.
Команды доступны только владельцу в личном чате."""

# H-UI requires a future expiry timestamp even for unlimited accounts.
NO_EXPIRY = 253370736000000


class UserError(Exception):
    pass


class TelegramError(RuntimeError):
    def __init__(self,method,description=''):
        super().__init__('Telegram request failed: '+method)
        self.description=description


class Panel:
    def __init__(self, settings):
        self.s = settings
        self.token = None
        self.last_request = 0
        self.ctx = ssl.create_default_context(cadata=settings['panel_certificate'])

    def request(self, path, data=None, login=False, retry=0, timeout=15):
        if not login and self.token is None:
            result = self.request('/auth/login', {'username': self.s['panel_username'], 'pass': self.s['panel_password']}, True)
            if not isinstance(result,dict) or not isinstance(result.get('accessToken'),str) or not result['accessToken'].strip():
                raise UserError('Панель не подтвердила вход. Попробуй позже.')
            self.token = result['accessToken']
        # H-UI limits bursts. Keep the bot below four requests per second.
        delay = .26 - (time.monotonic()-self.last_request)
        if delay > 0: time.sleep(delay)
        self.last_request = time.monotonic()
        headers = {'Content-Type': 'application/json'}
        if not login:
            headers['Authorization'] = 'Bearer ' + self.token
        req = urllib.request.Request(self.s['panel_url'] + '/hui' + path,
                                     data=None if data is None else json.dumps(data).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=timeout) as response:
                result = json.load(response)
        except Exception:
            raise UserError('Панель временно недоступна. Попробуй позже.') from None
        if not isinstance(result,dict):
            raise UserError('Панель вернула неожиданный ответ. Попробуй позже.')
        if result.get('type') != 'ok':
            message = str(result.get('message', 'Ошибка панели'))
            if 'click too fast' in message.lower() and retry < 2:
                time.sleep(.5)
                return self.request(path,data,login,retry+1,timeout)
            if not login and ('token' in message.lower() or message.strip().lower() == 'authentication failed'):
                self.token = None
                if retry < 1: return self.request(path,data,login,retry+1,timeout)
            # Do not include upstream payloads or credentials in replies or logs.
            raise UserError('Панель отклонила операцию. Проверь параметры и состояние клиента.')
        return result.get('data')

    def accounts(self):
        accounts = []
        for page in range(1, 101):
            result = self.request('/account/pageAccount?' + urllib.parse.urlencode({'pageNum': page, 'pageSize': 100}))
            batch = result.get('records') or []
            accounts.extend(batch)
            if len(accounts) >= result['total'] or not batch:
                return [a for a in accounts if a['username'] != 'bot_healthcheck']
        raise UserError('Слишком много клиентов для вывода.')


class Bot:
    def __init__(self, settings, panel=None):
        self.s = settings
        self.panel = panel or Panel(settings)
        self.dialog = None
        self.actions = {}

    def buttons(self, text, rows):
        return self.telegram('sendMessage', {'chat_id': self.s['owner_id'], 'text': text,
            'reply_markup': {'inline_keyboard': [[{'text': label, 'callback_data': data}
                for label, data in row] for row in rows]}})

    def menu(self):
        self.dialog = None
        self.actions.clear()
        self.buttons('Управление VPN. Выбери действие:', [
            [('Добавить клиента', 'add'), ('Клиенты', 'list:0')],
            [('Состояние', 'status'), ('Помощь', 'help')]])

    def by_id(self, account_id):
        account = next((a for a in self.panel.accounts()
            if str(a['id']) == account_id and a['role'] != 'admin'), None)
        if not account:
            raise UserError('Клиент не найден. Открой список заново.')
        return account

    def clients(self, page=0):
        self.actions.clear()
        rows = sorted((a for a in self.panel.accounts() if a['role'] != 'admin'), key=lambda a: a['username'])
        page = max(0, min(page, max(0, (len(rows)-1)//8)))
        keys = [[(a['username'] + (' · отключён' if a['deleted'] else ''), 'card:' + str(a['id']))]
                for a in rows[page*8:page*8+8]]
        nav = []
        if page: nav.append(('Назад', 'list:' + str(page-1)))
        if (page+1)*8 < len(rows): nav.append(('Далее', 'list:' + str(page+1)))
        if nav: keys.append(nav)
        keys.append([('Добавить клиента', 'add'), ('Меню', 'menu')])
        self.buttons('Клиенты · страница ' + str(page+1) if rows else 'Клиентов пока нет.', keys)

    def card(self, account):
        self.dialog = None
        self.actions.clear()
        a = account
        used = (a['download'] + a['upload']) / 1024**3
        limit = 'без лимита' if a['quota'] < 0 else f'{a["quota"]/1024**3:g} ГБ'
        expiry = 'без срока' if a['expireTime'] >= NO_EXPIRY else datetime.datetime.fromtimestamp(
            a['expireTime']/1000, datetime.timezone.utc).strftime('%d.%m.%Y %H:%M UTC')
        keys = []
        if not a['deleted']:
            keys = [[('Получить настройки', 'config:' + str(a['id']))],
                    [('Отключить клиента', 'disable:' + str(a['id']))]]
        keys.append([('Клиенты', 'list:0'), ('Меню', 'menu')])
        self.buttons(f'Клиент: {a["username"]}\nДоступ: ' + ('отключён' if a['deleted'] else 'включён') +
            f'\nТрафик: {used:.2f} ГБ / {limit}\nСрок: {expiry}', keys)

    def confirm_disable(self, account):
        self.dialog = None
        self.actions.clear()
        token = secrets.token_hex(8)
        self.actions[token] = (str(account['id']), time.time()+600)
        self.buttons('Отключить ' + account['username'] + '? Его текущие соединения будут закрыты.',
            [[('Да, отключить', 'confirm:' + token), ('Отмена', 'card:' + str(account['id']))]])

    def disable(self, a):
        self.panel.request('/account/updateAccount', {'id': a['id'], 'deleted': 1})
        try:
            self.panel.request('/hysteria2/hysteria2Kick', {'ids': [a['id']], 'kickUtilTime': int(time.time()*1000)+60000})
        except UserError:
            self.say('Доступ отключён. Принудительный разрыв текущих соединений не подтверждён.')
            return
        self.say('Клиент ' + a['username'] + ' отключён; текущие соединения закрыты.')

    def prompt(self, step):
        token = self.dialog['token']
        choices = {'name': ('Введи имя клиента: латинские буквы, цифры и подчёркивание, до 24 символов.', []),
            'days': ('На сколько дней? Можно ввести число от 0 до 3650.', [[('Без срока', 'days:'+token+':0'), ('30 дней', 'days:'+token+':30')]]),
            'gb': ('Лимит трафика в ГБ? Можно ввести число от 0 до 100000.', [[('Без лимита', 'gb:'+token+':0'), ('50 ГБ', 'gb:'+token+':50')]])}
        text, keys = choices[step]
        self.buttons(text, keys + [[('Отмена', 'menu')]])

    def dialog_input(self, text):
        d = self.dialog
        if not d or d['until'] < time.time():
            self.dialog = None
            raise UserError('Диалог завершён. Нажми «Добавить клиента» заново.')
        step = d['step']
        if step == 'name':
            if not re.fullmatch(r'[A-Za-z0-9_]{1,24}', text):
                raise UserError('Имя: латинские буквы, цифры и подчёркивание, от 1 до 24 символов.')
            if any(a['username'] == 'client_'+text for a in self.panel.accounts()):
                raise UserError('Такой клиент уже существует. Выбери другое имя или открой его в списке.')
            d['name'] = text; d['step'] = 'days'; self.prompt('days')
        elif step in ('days', 'gb'):
            if not text.isascii() or not text.isdigit() or not 0 <= int(text) <= (3650 if step == 'days' else 100000):
                raise UserError('Введи целое число: 0–3650 дней или 0–100000 ГБ. 0 означает отсутствие ограничения.')
            d[step] = int(text)
            if step == 'days': d['step'] = 'gb'; self.prompt('gb')
            else:
                d['step'] = 'create'
                duration = str(d['days'])+' дней' if d['days'] else 'без срока'
                limit = str(d['gb'])+' ГБ' if d['gb'] else 'без лимита'
                self.buttons(f'Создать client_{d["name"]}?\nСрок: {duration}\nТрафик: {limit}',
                    [[('Создать', 'create:'+d['token']), ('Отмена', 'menu')]])
        else:
            raise UserError('Подтверди создание кнопкой или нажми «Отмена».')

    def callback(self, query):
        message = query.get('message', {})
        if (query.get('from', {}).get('id') != self.s['owner_id'] or query.get('from', {}).get('is_bot') or
            message.get('chat', {}).get('type') != 'private' or message.get('chat', {}).get('id') != self.s['owner_id']):
            return
        self.acknowledge(query)
        self.actions = {k:v for k,v in self.actions.items() if v[1] >= time.time()}
        data = query.get('data', '')
        try:
            if data == 'menu': self.menu()
            elif data.startswith('list:') and data[5:].isdigit(): self.dialog = None; self.clients(int(data[5:]))
            elif data == 'add':
                self.actions.clear()
                self.dialog = {'step':'name', 'token':secrets.token_hex(8), 'until':time.time()+600}
                self.prompt('name')
            elif data in ('help','status'):
                self.handle({'message': {'chat':message['chat'], 'from':query['from'], 'text':'/'+data}})
            elif data.startswith(('card:', 'config:', 'disable:')):
                action, account_id = data.split(':',1); a = self.by_id(account_id)
                if action == 'card': self.card(a)
                elif action == 'config': self.issue(a)
                elif a['deleted']: self.card(a)
                else: self.confirm_disable(a)
            elif data.startswith('confirm:'):
                pending = self.actions.pop(data[8:], None)
                if not pending: raise UserError('Подтверждение устарело. Открой карточку клиента заново.')
                a = self.by_id(pending[0]); self.disable(a); self.card(self.by_id(pending[0]))
            elif data.startswith(('days:', 'gb:', 'create:')):
                bits = data.split(':'); d = self.dialog
                if not d or d['until'] < time.time() or bits[1] != d['token'] or bits[0] != d['step']:
                    raise UserError('Эта кнопка устарела. Открой меню: /start.')
                if bits[0] == 'create':
                    text = f'/add {d["name"]} {d["days"]} {d["gb"]}'; self.dialog = None
                    self.handle({'message': {'chat':message['chat'], 'from':query['from'], 'text':text}})
                elif len(bits) == 3: self.dialog_input(bits[2])
        except UserError as e:
            self.say(str(e))

    def acknowledge(self,query):
        try: self.telegram('answerCallbackQuery', {'callback_query_id': query['id']})
        except RuntimeError:
            # An expired callback must not block processing all subsequent updates.
            logging.info('Callback acknowledgement unavailable')

    def telegram(self, method, data, raw=False):
        url = 'https://api.telegram.org/bot' + self.s['bot_token'] + '/' + method
        if raw:
            body, content_type = data
        else:
            body, content_type = json.dumps(data).encode(), 'application/json'
        req = urllib.request.Request(url, data=body, headers={'Content-Type': content_type})
        try:
            with urllib.request.urlopen(req, timeout=40) as response:
                result = json.load(response)
            if not result.get('ok'):
                raise TelegramError(method,result.get('description',''))
            return result['result']
        except urllib.error.HTTPError as error:
            try: description=json.loads(error.read(16384)).get('description','')
            except Exception: description=''
            raise TelegramError(method,description) from None
        except TelegramError:
            raise
        except Exception:
            raise RuntimeError('Telegram request failed: ' + method) from None

    def say(self, text):
        for offset in range(0, len(text), 3800):
            self.telegram('sendMessage', {'chat_id': self.s['owner_id'], 'text': text[offset:offset + 3800],
                                         'link_preview_options': {'is_disabled': True}})

    def document(self, name, content):
        boundary = secrets.token_hex(16)
        chunks = [f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{self.s["owner_id"]}\r\n'.encode(),
                  f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{name}"\r\nContent-Type: application/json\r\n\r\n'.encode(),
                  content.encode(), f'\r\n--{boundary}--\r\n'.encode()]
        self.telegram('sendDocument', (b''.join(chunks), 'multipart/form-data; boundary=' + boundary), True)

    def find(self, name):
        for account in self.panel.accounts():
            if account['username'] in [name, 'client_' + name] and account['role'] != 'admin':
                return account
        raise UserError('Клиент не найден.')

    def client_config(self, account):
        data = self.panel.request('/hysteria2/hysteria2Url?' + urllib.parse.urlencode(
            {'accountId': account['id'], 'hostname': self.s['server']}))
        parsed = urllib.parse.urlsplit(data['url'])
        password = urllib.parse.unquote(parsed.netloc.rsplit('@', 1)[0])
        cfg = copy.deepcopy(self.s['template'])
        outbound = next(o for o in cfg['outbounds'] if o['type'] == 'hysteria2')
        outbound['password'] = password
        certificate = outbound['tls']['certificate'][0]
        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate)).hexdigest()
        query = urllib.parse.urlencode({'sni': outbound['tls']['server_name'], 'pinSHA256': pin})
        link = 'hysteria2://' + urllib.parse.quote(password, safe='') + '@' + self.s['server'] + ':' + str(outbound['server_port']) + '/?' + query
        return cfg, link

    def issue(self, account):
        if account.get('deleted'):
            raise UserError('Клиент отключён.')
        cfg, link = self.client_config(account)
        self.document('sing-box-' + account['username'] + '.json', json.dumps(cfg, ensure_ascii=False, indent=2))
        self.say('Клиент: ' + account['username'] + '\nФайл выше — полный туннель sing-box с проверкой сертификата.\n'
                 'Ссылка для клиентов, поддерживающих pinSHA256:\n' + link)

    def handle(self, update):
        if 'callback_query' in update:
            self.callback(update['callback_query']); return
        message = update.get('message', {})
        if (message.get('chat', {}).get('type') != 'private' or
                message.get('chat', {}).get('id') != self.s['owner_id'] or
                message.get('from', {}).get('id') != self.s['owner_id'] or message.get('from', {}).get('is_bot')):
            return
        parts = message.get('text', '').split()
        if not parts:
            return
        command = parts[0].split('@')[0].lower()
        args = parts[1:]
        try:
            if not parts[0].startswith('/'):
                if self.dialog: self.dialog_input(message['text'].strip())
                else: self.menu()
                return
            self.dialog = None
            if command in ['/start', '/help']:
                self.say(HELP)
                self.menu()
            elif command == '/cancel':
                self.menu()
            elif command == '/add':
                if len(args) not in (1, 3) or not re.fullmatch(r'[A-Za-z0-9_]{1,24}', args[0]):
                    raise UserError('Формат: /add ivan — без срока и лимита; /add ivan 30 50 — дни и ГБ. 0 отключает соответствующее ограничение.')
                try:
                    days, gb = (0, 0) if len(args) == 1 else (int(args[1]), int(args[2]))
                except ValueError:
                    raise UserError('Дни и ГБ должны быть целыми числами.') from None
                if not 0 <= days <= 3650 or not 0 <= gb <= 100000:
                    raise UserError('Дни: 0–3650. Лимит: 0–100000 ГБ. 0 означает отсутствие ограничения.')
                username = 'client_' + args[0]
                existing = next((a for a in self.panel.accounts() if a['username'] == username), None)
                if existing:
                    self.say('Клиент уже существует; повторно не создан. Его срок и лимит не изменены.')
                    self.issue(existing)
                    return
                self.panel.request('/account/saveAccount', {'username': username, 'pass': secrets.token_hex(12),
                    'conPass': secrets.token_hex(12), 'quota': gb * 1024 ** 3 if gb else -1,
                    'expireTime': int((time.time() + days * 86400) * 1000) if days else NO_EXPIRY, 'deviceNo': 3, 'deleted': 0,
                    'remark': ''})
                account = self.find(username)
                duration = f'{days} дней' if days else 'без срока'
                self.say(f'Создан {username}: {duration}, ' + (f'{gb} ГБ.' if gb else 'без лимита трафика.'))
                self.issue(account)
            elif command == '/users':
                self.clients()
            elif command == '/config' and len(args) == 1:
                self.issue(self.find(args[0]))
            elif command == '/disable' and len(args) == 1:
                self.confirm_disable(self.find(args[0]))
            elif command == '/status':
                rows = self.panel.accounts()
                self.say('H‑UI доступна. Клиентов: ' + str(sum(a['role'] != 'admin' for a in rows)) +
                         '. Онлайн: ' + str(sum(bool(a.get('online')) for a in rows)))
            else:
                self.say(HELP)
        except UserError as e:
            self.say(str(e))


class AdminBot(Bot):
    def __init__(self, settings, panel=None, store=None, ops=None):
        super().__init__(settings, panel)
        from operations import Store, ServerOps, Monitor
        self.store = store or Store()
        self.ops = ops or ServerOps(settings, self.panel)
        self.monitor = Monitor(self.store, self.say)
        self.pending = {}
        self.last_tick = 0
        self.last_probe_time = 0
        self.last_probe = self.store.read('probe.json', None)
        self.started_at = time.time()

    def audit(self, action, target='', result='успешно'):
        self.store.audit(self.s['owner_id'],action,target,result)

    def menu(self):
        self.dialog = None; self.actions.clear(); self.pending.clear()
        self.buttons('Управление VPN. Выбери действие:', [
            [('Добавить клиента','add'),('Клиенты','list:0')],
            [('Состояние сервера','status'),('Проверить подключение','check')],
            [('Перезапустить Hysteria','restart'),('Журнал действий','history')],
            [('Помощь','help')]])

    def clients(self,page=0):
        self.pending.clear()
        super().clients(page)

    @staticmethod
    def fingerprint(a):
        return [a['id'],a['username'],a['expireTime'],a['quota'],a['deleted']]

    def card(self, a):
        self.dialog=None; self.actions.clear(); self.pending.clear()
        used=(a['download']+a['upload'])/1024**3
        quota='без лимита' if a['quota'] < 0 else f'{a["quota"]/1024**3:g} ГБ'
        expiry='без срока' if a['expireTime'] >= NO_EXPIRY else datetime.datetime.fromtimestamp(
            a['expireTime']/1000,datetime.timezone(datetime.timedelta(hours=3))).strftime('%d.%m.%Y %H:%M МСК')
        state='отключён' if a['deleted'] else 'включён'
        warnings=[]
        if a['expireTime'] < time.time()*1000: warnings.append('Срок истёк')
        if a['quota'] >= 0 and a['download']+a['upload'] >= a['quota']: warnings.append('Лимит трафика исчерпан')
        keys=[]; aid=str(a['id'])
        if a['deleted']: keys.append([('Включить клиента','enable:'+aid)])
        else: keys.extend([[('Получить настройки','config:'+aid)],[('Отключить клиента','disable:'+aid)]])
        keys.append([('Срок и лимит','edit:'+aid),('Продлить на 30 дней','extend:'+aid)])
        keys.append([('Обновить','card:'+aid),('Клиенты','list:0'),('Меню','menu')])
        text=f'Клиент: {a["username"]}\nДоступ: {state}\nТрафик: {used:.2f} ГБ / {quota}\nСрок: {expiry}'
        text+=f'\nСейчас устройств: {a.get("device",0)} / {a.get("deviceNo",3)}'
        if warnings: text+='\n'+'. '.join(warnings)
        self.buttons(text,keys)

    def confirm(self, action, text, a=None, changes=None):
        self.pending.clear(); self.actions.clear(); self.dialog=None
        token=secrets.token_hex(8)
        self.pending[token]={'action':action,'until':time.time()+300,'id':str(a['id']) if a else None,
            'expected':self.fingerprint(a) if a else None,'changes':changes}
        cancel='card:'+str(a['id']) if a else 'menu'
        self.buttons(text,[[('Подтвердить','opconfirm:'+token),('Отмена',cancel)]])

    def confirm_disable(self,a):
        self.confirm('disable','Отключить '+a['username']+'? Текущие соединения будут закрыты.',a)

    def disable(self,a):
        try:
            self.panel.request('/account/updateAccount',{'id':a['id'],'deleted':1})
            if not self.by_id(str(a['id']))['deleted']: raise UserError('Отключение не подтверждено.')
        except Exception:
            self.audit('Отключение',a['username'],'ошибка или результат не подтверждён'); raise
        try:
            self.panel.request('/hysteria2/hysteria2Kick',{'ids':[a['id']],'kickUtilTime':int(time.time()*1000)+60000})
        except UserError:
            self.audit('Отключение',a['username'],'доступ закрыт, разрыв соединений не подтверждён')
            self.say('Доступ отключён. Разрыв текущих соединений не подтверждён.'); return
        self.audit('Отключение',a['username']); self.say('Клиент '+a['username']+' отключён; текущие соединения закрыты.')

    def issue(self,a):
        try: super().issue(a)
        except RuntimeError:
            self.audit('Доставка настроек',a['username'],'не завершена')
            self.say('Настройки не удалось отправить полностью. Клиент сохранён. Повтори /config '+a['username'])
            return
        self.audit('Доставка настроек',a['username'])

    def edit_prompt(self):
        d=self.dialog; token=d['token']
        if d['step']=='days':
            text='Срок для '+d['name']+'. Введи число дней от сегодняшнего дня (0 = без срока) или выбери:'
            keys=[[('Срок не менять','days:'+token+':keep')],[('Без срока','days:'+token+':0'),('30 дней','days:'+token+':30')]]
        else:
            text='Общий лимит трафика в ГБ (0 = без лимита). Уже потраченный трафик не сбрасывается.'
            keys=[[('Лимит не менять','gb:'+token+':keep')],[('Без лимита','gb:'+token+':0'),('50 ГБ','gb:'+token+':50')]]
        self.buttons(text,keys+[[('Отмена','card:'+d['id'])]])

    def dialog_input(self,text):
        d=self.dialog
        if not d or d.get('kind')!='edit': return super().dialog_input(text)
        if d['until'] < time.time(): self.dialog=None; raise UserError('Диалог завершён. Открой карточку клиента заново.')
        step=d['step']
        if text!='keep' and (not text.isascii() or not text.isdigit() or
            not 0 <= int(text) <= (3650 if step=='days' else 100000)):
            raise UserError('Введи целое число в допустимом диапазоне. 0 отключает ограничение.')
        d[step]=text if text=='keep' else int(text)
        if step=='days': d['step']='gb'; self.edit_prompt(); return
        a=self.by_id(d['id'])
        if self.fingerprint(a)!=d['expected']: self.dialog=None; raise UserError('Клиент изменился. Открой карточку заново.')
        changes={}
        if d['days']!='keep': changes['expireTime']=NO_EXPIRY if d['days']==0 else int((time.time()+d['days']*86400)*1000)
        if d['gb']!='keep': changes['quota']=-1 if d['gb']==0 else d['gb']*1024**3
        if not changes: self.card(a); return
        if changes.get('quota',-1)>=0 and changes['quota'] <= a['download']+a['upload']:
            self.say('Этот лимит уже израсходован: после сохранения доступ будет ограничен.')
        days='не менять' if d['days']=='keep' else ('без срока' if d['days']==0 else str(d['days'])+' дней от текущего момента')
        limit='не менять' if d['gb']=='keep' else ('без лимита' if d['gb']==0 else str(d['gb'])+' ГБ')
        self.confirm('edit',f'Изменить {a["username"]}?\nСрок: {days}\nЛимит: {limit}\nПароль и использованный трафик сохранятся.',a,changes)

    def execute(self,token):
        pending=self.pending.pop(token,None)
        if not pending or pending['until'] < time.time(): raise UserError('Подтверждение устарело. Открой меню заново.')
        action=pending['action']
        if action=='restart':
            self.say('Перезапускаю Hysteria. Проверка может занять до минуты.')
            try: result=self.ops.restart()
            except Exception:
                self.audit('Перезапуск Hysteria',result='ошибка или запуск не подтверждён')
                raise UserError('Перезапуск не подтверждён. Открой «Состояние сервера» и «Проверить подключение».')
            self.last_probe=result; self.last_probe_time=time.time(); self.store.write('probe.json',dict(result,checked=time.time()))
            self.audit('Перезапуск Hysteria',result='успешно' if result['ok'] else 'проверка не прошла')
            self.say(('Hysteria перезапущена. ' if result['ok'] else 'Перезапуск выполнен, но проверка не прошла. ')+result['reason'])
            self.status(); return
        a=self.by_id(pending['id'])
        if self.fingerprint(a)!=pending['expected']: raise UserError('Клиент изменился. Открой его карточку и повтори действие.')
        if action=='disable': self.disable(a)
        else:
            changes=pending['changes'] or {}
            if action=='enable':
                if a['expireTime'] <= time.time()*1000 or (a['quota']>=0 and a['download']+a['upload']>=a['quota']):
                    raise UserError('Сначала измени истёкший срок или исчерпанный лимит в карточке клиента.')
                self.panel.request('/account/releaseKickAccount',{'id':a['id']})
                changes={'deleted':0}
            label={'enable':'Включение','edit':'Изменение срока/лимита','extend':'Продление на 30 дней'}[action]
            try: self.panel.request('/account/updateAccount',dict(changes,id=a['id']))
            except Exception: self.audit(label,a['username'],'ошибка или результат не подтверждён'); raise
            updated=self.by_id(str(a['id']))
            if any(updated.get(k)!=v for k,v in changes.items()):
                self.audit(label,a['username'],'изменение не подтверждено'); raise UserError('Сохранение не подтверждено. Обнови карточку клиента.')
            self.audit(label,a['username']); self.say(label+': '+a['username']+'.')
        self.card(self.by_id(str(a['id'])))

    def status(self):
        data=self.ops.snapshot(); l=data['local']; sys=data['system'] or {}; hy=data['hysteria'] or {}
        cpu=l['cpu'] if l['cpu'] is not None else sys.get('cpuPercent')
        cpu='нет данных' if cpu is None else f'{cpu:.1f}%'
        days=int(l['uptime']//86400); hours=int(l['uptime']%86400//3600); minutes=int(l['uptime']%3600//60)
        gb=lambda n:f'{n/1024**3:.2f} ГБ'
        lines=[f'Сервер: {self.s["server"]} · {l["hostname"]}',l['os'],f'Работает: {days} дн. {hours} ч. {minutes} мин.',
            'CPU: '+cpu+f' · ядер: {l["cores"]}', 'Нагрузка 1/5/15 мин.: '+' / '.join(f'{v:.2f}' for v in l['load']),
            f'Память: {gb(l["mem_used"])} / {gb(l["mem_total"])} ({100*l["mem_used"]/l["mem_total"]:.1f}%)',
            f'Swap: {gb(l["swap_used"])} / {gb(l["swap_total"])}',
            f'Диск: {gb(l["disk_used"])} / {gb(l["disk_total"])} · свободно {gb(l["disk_free"])}',
            f'Сеть с запуска ОС: принято {gb(l["network"][0])}, отправлено {gb(l["network"][1])}']
        if l['rate']: lines.append('Скорость за последний интервал: ↓ '+f'{l["rate"][0]/1024:.1f} КБ/с · ↑ {l["rate"][1]/1024:.1f} КБ/с')
        lines.extend(['', 'H‑UI: '+('доступна · '+str(sys.get('huiVersion','')) if data['system'] is not None else 'недоступна'),
            'Бот: работает · '+str(int((time.time()-self.started_at)/60))+' мин. с запуска',
            'Hysteria: '+('работает' if hy.get('running') else ('не работает' if data['hysteria'] is not None else 'статус недоступен'))+' · '+str(hy.get('version','')),
            f'UDP {l["port"]}: '+('порт открыт на сервере' if l['udp'] else 'порт не слушается')])
        if data['accounts'] is not None:
            rows=[a for a in data['accounts'] if a['role']!='admin']; total=sum(a['download']+a['upload'] for a in rows)
            lines.extend([f'Клиенты: {len(rows)} · включено {sum(not a["deleted"] for a in rows)} · отключено {sum(bool(a["deleted"]) for a in rows)}',
                f'Онлайн: {sum(bool(a.get("online")) for a in rows)} клиентов · устройств {sum(a.get("device",0) for a in rows)}',
                'Трафик клиентов по счётчикам панели: '+gb(total)])
        else: lines.append('Список клиентов недоступен.')
        saved=self.store.read('probe.json',None)
        if saved:
            stamp=datetime.datetime.fromtimestamp(saved['checked'],datetime.timezone(datetime.timedelta(hours=3))).strftime('%d.%m %H:%M МСК')
            lines.append('Последняя проверка с VPS: '+('прошла' if saved['ok'] else 'не прошла')+' · '+stamp)
        lines.append('Уведомления: только сбой/восстановление. Службы и ресурсы: раз в минуту; пробное подключение: раз в 5 минут.')
        self.buttons('\n'.join(lines),[[('Обновить','status')],
            [('Перезапустить Hysteria','restart'),('Меню','menu')]])

    def check(self):
        self.say('Проверяю HTTPS-подключение через Hysteria с этого VPS…')
        result=self.ops.probe(); self.last_probe=result; self.last_probe_time=time.time()
        self.store.write('probe.json',dict(result,checked=time.time()))
        self.audit('Проверка подключения',result='прошла' if result['ok'] else 'не прошла')
        text=('Проверка прошла. ' if result['ok'] else 'Проверка не прошла. ')+result['reason']
        if 'seconds' in result: text+=f' Время: {result["seconds"]:.2f} с.'
        text+='\nЭто проверка с VPS; доступ из мобильной сети проверяется отдельно на телефоне.'
        self.buttons(text,[[('Состояние сервера','status'),('Меню','menu')]])

    def history(self):
        lines=['Последние действия:']
        for stamp,action,target,result in self.store.recent():
            when=datetime.datetime.fromtimestamp(stamp,datetime.timezone(datetime.timedelta(hours=3))).strftime('%d.%m %H:%M')
            lines.append(f'{when} · {action}'+(' · '+target if target else '')+' · '+result)
        if len(lines)==1: lines.append('Журнал пока пуст.')
        self.buttons('\n'.join(lines),[[('Обновить','history'),('Меню','menu')]])

    def tick(self):
        now=time.time()
        if now-self.last_tick < 60: return
        self.last_tick=now
        data=self.ops.snapshot()
        if now-self.last_probe_time >= 300:
            self.last_probe=self.ops.probe(); self.last_probe_time=now
            self.store.write('probe.json',dict(self.last_probe,checked=now))
        self.monitor.observe(self.monitor.problems(data,self.last_probe))

    def callback(self,query):
        message=query.get('message',{})
        if (query.get('from',{}).get('id')!=self.s['owner_id'] or query.get('from',{}).get('is_bot') or
            message.get('chat',{}).get('type')!='private' or message.get('chat',{}).get('id')!=self.s['owner_id']): return
        data=query.get('data',''); custom=data in ('check','restart','history','status') or data.startswith(('enable:','edit:','extend:','opconfirm:'))
        if self.dialog and self.dialog.get('kind')=='edit' and data.startswith(('days:','gb:')): custom=True
        if not custom:
            if data in ('menu','add') or data.startswith(('list:','card:')): self.pending.clear()
            return super().callback(query)
        self.acknowledge(query)
        try:
            if data=='status': self.dialog=None; self.status()
            elif data=='history': self.dialog=None; self.history()
            elif data=='check': self.dialog=None; self.check()
            elif data=='restart': self.confirm('restart','Перезапустить Hysteria 2? Соединения всех VPN-клиентов прервутся. После запуска бот проверит подключение.')
            elif data.startswith('opconfirm:'): self.execute(data.split(':',1)[1])
            elif data.startswith(('days:','gb:')):
                parts=data.split(':'); d=self.dialog
                if len(parts)!=3 or not d or d['token']!=parts[1] or d['step']!=parts[0]: raise UserError('Кнопка устарела. Открой карточку заново.')
                self.dialog_input(parts[2])
            else:
                action,aid=data.split(':',1); a=self.by_id(aid)
                if action=='enable': self.confirm('enable','Включить доступ для '+a['username']+'? Пароль сохранится.',a)
                elif action=='extend':
                    if a['expireTime']>=NO_EXPIRY: raise UserError('У этого клиента уже нет срока окончания.')
                    new_time=int(max(time.time()*1000,a['expireTime'])+30*86400000)
                    date=datetime.datetime.fromtimestamp(new_time/1000,datetime.timezone(datetime.timedelta(hours=3))).strftime('%d.%m.%Y %H:%M МСК')
                    self.confirm('extend','Продлить '+a['username']+' на 30 дней, до '+date+'? Лимит и состояние доступа сохранятся.',a,{'expireTime':new_time})
                elif action=='edit':
                    self.actions.clear(); self.pending.clear()
                    self.dialog={'kind':'edit','step':'days','id':aid,'name':a['username'],'expected':self.fingerprint(a),'token':secrets.token_hex(8),'until':time.time()+600}
                    self.edit_prompt()
        except UserError as e: self.say(str(e))

    def handle(self,update):
        if 'callback_query' in update: return self.callback(update['callback_query'])
        message=update.get('message',{}); sender=message.get('from',{}); chat=message.get('chat',{})
        authorized=sender.get('id')==self.s['owner_id'] and not sender.get('is_bot') and chat.get('type')=='private' and chat.get('id')==self.s['owner_id']
        if not authorized: return
        text=message.get('text',''); command=text.split()[0].split('@')[0].lower() if text.split() else ''
        if command in ('/status','/check','/history','/restart'):
            self.dialog=None
            try:
                if command=='/status': self.status()
                elif command=='/check': self.check()
                elif command=='/history': self.history()
                else: self.confirm('restart','Перезапустить Hysteria? Все VPN-соединения прервутся; после запуска бот проверит подключение.')
            except UserError as e: self.say(str(e))
            return
        before=None; name=None
        parts=text.split()
        if command=='/add' and len(parts) in (2,4) and re.fullmatch(r'[A-Za-z0-9_]{1,24}',parts[1]):
            name='client_'+parts[1]
            try: before=next((a for a in self.panel.accounts() if a['username']==name),None)
            except UserError: pass
        try: super().handle(update)
        finally:
            if name and before is None:
                try:
                    if any(a['username']==name for a in self.panel.accounts()): self.audit('Создание клиента',name)
                except UserError: pass


def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    settings = json.loads(Path('/etc/hui-client-bot/settings.json').read_text())
    from capabilities import extend_bot
    from navigation import enhance_bot
    from ha import extend_ha
    bot = extend_ha(enhance_bot(extend_bot(AdminBot,UserError,NO_EXPIRY),UserError,NO_EXPIRY),Panel,UserError)(settings)
    state = Path('/var/lib/hui-client-bot/state.json')
    offset = json.loads(state.read_text()).get('offset', 0) if state.exists() else 0
    while True:
        try:
            bot.tick()
            updates = bot.telegram('getUpdates', {'offset': offset, 'timeout': 25, 'allowed_updates': ['message', 'callback_query']})
            for update in updates:
                bot.handle(update)
                offset = update['update_id'] + 1
                temp = state.with_suffix('.tmp')
                temp.write_text(json.dumps({'offset': offset}))
                temp.replace(state)
        except Exception as e:
            logging.warning('Temporary failure (%s); retrying', type(e).__name__)
            time.sleep(5)


if __name__ == '__main__':
    main()
