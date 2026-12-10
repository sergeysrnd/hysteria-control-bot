"""Reuse the deployed bot's verified panel, replication and profile logic."""
import copy
import hashlib
import json
import re
import secrets
import sqlite3
import time
import urllib.parse
from pathlib import Path

from activity import ActivityTracker


def revision(a):
    fields = ['id', 'username', 'quota', 'expireTime', 'deviceNo', 'deleted', 'remark', 'kickUtilTime', 'scope', 'homeNode']
    return hashlib.sha256(json.dumps([a.get(k) for k in fields], ensure_ascii=False).encode()).hexdigest()[:24]


def public_client(a, replica=None):
    keys = ['id', 'username', 'quota', 'download', 'upload', 'expireTime', 'kickUtilTime',
            'deviceNo', 'deleted', 'online', 'device', 'conAt', 'remark']
    result = {k: a.get(k, '' if k in ('username', 'remark') else 0) for k in keys}
    result['revision'] = revision(a)
    result['homeNode'] = a.get('homeNode', 'primary')
    result['scope'] = a.get('scope', 'both')
    result['nodes'] = a.get('nodes', ['primary', 'backup'])
    result['replica'] = None if replica is None else {
        k: replica.get(k, 0) for k in ['download', 'upload', 'online', 'device', 'quota', 'deviceNo', 'deleted']}
    return result


class Engine:
    def __init__(self, settings, state_dir):
        from bot import Panel, UserError, Bot, NO_EXPIRY
        from capabilities import sync_outbound
        from operations import Store, ServerOps
        from ha import ReplicatedPanel
        self.s, self.UserError, self.NO_EXPIRY = settings, UserError, NO_EXPIRY
        self.sync_outbound, self.Bot = sync_outbound, Bot

        class FastPanel(Panel):
            def request(self, path, data=None, login=False, retry=0, timeout=5):
                return super().request(path, data, login, retry, timeout)

        self.multi = bool(settings.get('replica'))
        self.primary = FastPanel(settings)
        self.backup = FastPanel(settings['replica']) if self.multi else None
        self.store = Store(state_dir)
        # Seed the established replica password stamps. An empty stamp file would
        # make the existing bot helper unnecessarily reconnect every client once.
        stamp_path = self.store.directory / 'ha-password-stamps.json'
        existing_stamps = Path('/var/lib/hui-client-bot/ha-password-stamps.json')
        if not stamp_path.exists() and existing_stamps.exists():
            self.store.write('ha-password-stamps.json', json.loads(existing_stamps.read_text()))
        self.panel = ReplicatedPanel(self.primary, self.backup, self.store, UserError,
                                    settings.get('client_scope_directory', '/var/lib/hui-client-scopes')) if self.multi else self.primary
        self.ops = {'primary': ServerOps(settings, self.primary)}
        self.panels = {'primary': self.primary}
        if self.multi:
            self.ops['backup'] = ServerOps(dict(settings, health_config=settings['replica']['health_config']), self.backup)
            self.panels['backup'] = self.backup
        self.probes = self.store.read('miniapp-probes.json', {})
        self.client_rows = []
        self.activity = ActivityTracker(self.store)

    def snapshot(self):
        self.multi = bool(self.s.get('replica'))
        nodes, accounts, errors = [], {}, []
        node_specs = [('primary', 'Основной' if self.multi else 'VPN', self.s['server'])]
        if self.multi:
            node_specs.append(('backup', 'Резервный', self.s['replica']['server']))
        for key, title, address in node_specs:
            p = self.panels[key]
            node = {'id': key, 'title': title, 'address': address, 'panel': False,
                    'running': None, 'checked': time.time(), 'probe': self.probes.get(key)}
            try:
                system = p.request('/monitor/monitorSystem')
                hysteria = p.request('/monitor/monitorHysteria2')
                node.update(panel=True, running=bool(hysteria.get('running')),
                            cpu=system.get('cpuPercent'), memoryPercent=system.get('memPercent'),
                            panelVersion=system.get('huiVersion'), version=hysteria.get('version'),
                            online=hysteria.get('userTotal'), devices=hysteria.get('deviceTotal'))
                if key == 'primary':
                    local = self.ops[key].local()
                    node.update(cpu=local['cpu'] if local['cpu'] is not None else node.get('cpu'),
                                memoryUsed=local['mem_used'], memoryTotal=local['mem_total'],
                                diskUsed=local['disk_used'], diskTotal=local['disk_total'],
                                uptime=local['uptime'], cores=local['cores'], udp=local['udp'])
            except Exception:
                errors.append(title + ': панель недоступна')
            try:
                accounts[key] = [a for a in p.accounts() if a['role'] != 'admin']
            except Exception:
                accounts[key] = None
            nodes.append(node)
        replica = {a['username']: a for a in accounts.get('backup') or []}
        self.activity.update(accounts, int(time.time() * 1000))
        if any(rows is not None for rows in accounts.values()):
            if self.multi:
                merged = self.panel.merge_accounts(accounts)
            else:
                from scopes import decorate
                merged = [decorate(a, 'primary', 'primary') for a in accounts['primary'] or []]
            self.client_rows = [public_client(a, replica.get(a['username'])
                if a['homeNode'] == 'primary' and a['scope'] == 'both' else None) for a in merged]
        for row in self.client_rows:
            row['activity'] = self.activity.client(row)
        return {'nodes': nodes, 'clients': self.client_rows, 'features': {'serverScopes': self.multi},
                'clientsAvailable': any(rows is not None for rows in accounts.values()),
                'clientsChecked': time.time() if any(rows is not None for rows in accounts.values()) else None,
                'checked': time.time(), 'errors': errors,
                'sync': self.store.read('ha-status.json', {'ok': None}),
                'limitsPerNode': self.multi}

    def account(self, aid, expected=None):
        a = self.panel.account(aid) if hasattr(self.panel, 'account') else next(
            (a for a in self.primary.accounts() if a['role'] != 'admin' and str(a['id']) == str(aid)), None)
        if not a:
            raise self.UserError('Клиент не найден. Обнови список.')
        if not self.s.get('replica'):
            from scopes import decorate
            a = decorate(a, 'primary', 'primary')
        if expected is not None and (not expected or revision(a) != expected):
            raise self.UserError('Клиент изменился. Обнови карточку перед повторной операцией.')
        return a

    @staticmethod
    def integer(data, key, minimum, maximum, default=None):
        value = data.get(key, default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError('Проверь числовые параметры: срок, трафик и число устройств.')
        return value

    @staticmethod
    def remark(value):
        value = str(value).strip()
        if len(value) > 32:
            raise ValueError('Комментарий должен содержать не больше 32 символов.')
        return value

    def profile(self, a, mode, scope=None):
        if a['deleted'] or a['expireTime'] < time.time() * 1000:
            raise self.UserError('Клиент отключён или срок его доступа истёк.')
        if mode not in ('full', 'split'):
            raise ValueError('Неизвестный формат профиля.')
        from scopes import build_profile
        if not self.s.get('replica'):
            if scope not in (None, 'both', 'primary'):
                raise ValueError('Этот сервер недоступен.')
            scope = 'primary'
        return build_profile(self.s, self.panels, a, mode, scope)

    def execute(self, action, data, progress):
        if hasattr(self.panel, 'passwords'):
            # The bot is a separate process and can rotate passwords between jobs.
            self.panel.passwords.clear()
        if action == 'refresh':
            progress('Обновляю состояние серверов' if self.s.get('replica') else 'Обновляю состояние сервера', 0, len(self.panels))
            return {'message': 'Состояние обновлено'}
        if action == 'probe':
            if data.get('node') and data['node'] not in self.panels:
                raise ValueError('Этот сервер недоступен.')
            keys = [data['node']] if data.get('node') else list(self.panels)
            outcomes = []
            for index, key in enumerate(keys):
                title = 'основного' if key == 'primary' else 'резервного'
                progress('Проверка ' + title + ' сервера…', index, len(keys))
                result = self.ops[key].probe()
                result['checked'] = time.time()
                self.probes[key] = result
                self.store.write('miniapp-probes.json', self.probes)
                outcomes.append(result['ok'])
            return {'status': 'success' if all(outcomes) else 'partial',
                    'message': 'Проверка завершена' if all(outcomes) else 'Не все туннели прошли проверку. Открой состояние серверов.'}
        if action in ('start', 'stop', 'restart'):
            key = data.get('node')
            if key not in self.panels or data.get('confirm') is not True:
                raise ValueError('Подтверди действие для выбранного сервера.')
            p = self.panels[key]
            progress({'start': 'Запускаю Hysteria', 'stop': 'Останавливаю Hysteria', 'restart': 'Перезапускаю Hysteria'}[action], 0, 2)
            if action == 'restart':
                try:
                    p.request('/config/updateConfigs', {'configUpdateDtos': [{'key': 'HYSTERIA2_ENABLE', 'value': '0'}]})
                finally:
                    p.request('/config/updateConfigs', {'configUpdateDtos': [{'key': 'HYSTERIA2_ENABLE', 'value': '1'}]})
            else:
                p.request('/config/updateConfigs', {'configUpdateDtos': [{'key': 'HYSTERIA2_ENABLE', 'value': '0' if action == 'stop' else '1'}]})
            progress('Проверяю результат', 1, 2)
            desired = action != 'stop'
            state = None
            for _ in range(10):
                state = p.request('/monitor/monitorHysteria2')
                if bool(state.get('running')) == desired:
                    break
                time.sleep(1)
            if bool((state or {}).get('running')) != desired:
                raise self.UserError('Результат не подтверждён. Проверь состояние узла перед повтором.')
            self.probes.pop(key, None)
            self.store.write('miniapp-probes.json', self.probes)
            return {'message': 'Hysteria остановлена' if not desired else 'Hysteria работает. Для проверки трафика запусти проверку подключения.'}
        if action == 'sync':
            if not self.s.get('replica'):
                raise ValueError('Для одного сервера синхронизация не требуется.')
            progress('Синхронизирую клиентов с резервным сервером', 0, 2)
            self.panel.passwords.clear()
            self.panel.sync()
            return {'message': 'Клиенты синхронизированы на обоих серверах'}
        if action == 'create':
            from scopes import TITLES, scope_nodes
            scope = data.get('scope', 'both')
            if not self.s.get('replica'):
                if scope not in ('both', 'primary'):
                    raise ValueError('Этот сервер недоступен.')
                scope = 'primary'
            scope_nodes(scope)
            name = str(data.get('name', '')).strip()
            if not re.fullmatch(r'[A-Za-z0-9_]{1,24}', name) or name.startswith('client_'):
                raise ValueError('Имя: 1–24 латинские буквы, цифры или _. Префикс client_ добавляется автоматически.')
            days = self.integer(data, 'days', 0, 3650, 0)
            gb = self.integer(data, 'gb', 0, 100000, 0)
            devices = self.integer(data, 'devices', 1, 100, 3)
            remark = self.remark(data.get('remark', ''))
            username = 'client_' + name
            progress('Создаю клиента: ' + TITLES[scope].lower(), 0, len(scope_nodes(scope)))
            payload = {'username': username, 'pass': secrets.token_hex(16),
                'conPass': secrets.token_hex(16), 'quota': gb * 1024**3 if gb else -1,
                'expireTime': int((time.time() + days * 86400) * 1000) if days else self.NO_EXPIRY,
                'deviceNo': devices, 'deleted': 0, 'remark': remark}
            if self.s.get('replica'):
                self.panel.create_client(payload, scope)
            else:
                self.primary.request('/account/saveAccount', payload)
            node = 'backup' if scope == 'backup' else 'primary'
            a = next(a for a in self.panels[node].accounts() if a['username'] == username)
            aid = 'b' + str(a['id']) if node == 'backup' else a['id']
            return {'message': 'Клиент создан: ' + TITLES[scope].lower() + '. Настройки доступны в карточке.', 'clientId': aid}
        if action not in ('download', 'send_profile') and not data.get('revision'):
            raise ValueError('Обнови карточку клиента перед изменением.')
        a = self.account(data.get('id'), data.get('revision'))
        if action in ('download', 'send_profile'):
            progress('Формирую профиль sing-box', 0, 1)
            name, content = self.profile(a, data.get('mode', 'full'), data.get('scope'))
            if action == 'send_profile':
                self.Bot(self.s, panel=self.primary).document(name, content.decode())
                return {'message': 'Файл отправлен в твой чат с ботом'}
            return {'message': 'Профиль готов к скачиванию', '_file': (name, content)}
        if data.get('confirm') is not True:
            raise ValueError('Подтверди изменение клиента.')
        from scopes import TITLES
        placement = TITLES[a.get('scope', 'both')].lower()
        progress('Обновляю клиента: ' + placement, 0, len(a.get('nodes', ['primary', 'backup'])))
        aid = a['id']
        if action == 'edit':
            fields = {}
            if 'days' in data:
                days = self.integer(data, 'days', 0, 3650)
                fields['expireTime'] = int((time.time() + days * 86400) * 1000) if days else self.NO_EXPIRY
            if 'gb' in data:
                gb = self.integer(data, 'gb', 0, 100000)
                fields['quota'] = gb * 1024**3 if gb else -1
            if 'devices' in data:
                fields['deviceNo'] = self.integer(data, 'devices', 1, 100)
            if 'remark' in data:
                fields['remark'] = self.remark(data['remark'])
            if not fields:
                raise ValueError('Укажи, что изменить.')
            self.panel.request('/account/updateAccount', dict(fields, id=aid))
            fresh = self.account(aid)
            if any(fresh.get(k) != v for k, v in fields.items()):
                raise self.UserError('Сохранение параметров не подтверждено. Обнови карточку.')
        elif action in ('enable', 'disable'):
            deleted = int(action == 'disable')
            self.panel.request('/account/updateAccount', {'id': aid, 'deleted': deleted})
            if self.account(aid)['deleted'] != deleted:
                raise self.UserError('Изменение доступа не подтверждено.')
            if deleted:
                self.panel.request('/hysteria2/hysteria2Kick', {'ids': [aid], 'kickUtilTime': 1})
        elif action == 'delete':
            self.panel.request('/hysteria2/hysteria2Kick', {'ids': [aid], 'kickUtilTime': 1})
            self.panel.request('/account/deleteAccount', {'id': aid})
            if any(str(x['id']) == str(a.get('_native_id', aid)) for x in self.panels[a.get('homeNode', 'primary')].accounts()):
                raise self.UserError('Удаление не подтверждено.')
        elif action == 'reset':
            self.panel.request('/account/resetTraffic', {'id': aid})
        elif action == 'kick':
            self.panel.request('/hysteria2/hysteria2Kick', {'ids': [aid], 'kickUtilTime': 1})
        elif action == 'rotate':
            self.panel.request('/account/updateAccount', {'id': aid, 'conPass': secrets.token_hex(16)})
            self.panel.request('/hysteria2/hysteria2Kick', {'ids': [aid], 'kickUtilTime': 1})
            return {'message': 'Пароль изменён: ' + placement + '. Скачай и импортируй новый профиль.'}
        else:
            raise ValueError('Неизвестное действие.')
        return {'message': 'Изменение выполнено: ' + placement}

    def bot_history(self):
        try:
            with sqlite3.connect('file:/var/lib/hui-client-bot/audit.db?mode=ro', uri=True, timeout=1) as db:
                return [{'time': row[0], 'action': row[1], 'target': row[2], 'message': row[3], 'source': 'bot'}
                        for row in db.execute('SELECT ts,action,target,result FROM audit ORDER BY id DESC LIMIT 25')]
        except sqlite3.Error:
            return []
