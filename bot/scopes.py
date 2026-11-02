"""Client placement and server-specific profiles shared by bot and Mini App."""
import copy
import json
import os
from pathlib import Path
import sqlite3
import time

SCOPES = ('both', 'primary', 'backup')
TITLES = {'both': 'Оба сервера', 'primary': 'Основной сервер', 'backup': 'Резервный сервер'}


def scope_nodes(scope):
    if scope not in SCOPES:
        raise ValueError('Выбери основной, резервный или оба сервера.')
    return ['primary', 'backup'] if scope == 'both' else [scope]


class Placements:
    """SQLite serializes writes from the two independent service processes."""
    def __init__(self, store, directory=None):
        self.store = store
        directory = directory or getattr(store, 'directory', None)
        self.db = None
        if directory:
            path = Path(directory) / 'client-placements.db'
            self.db = sqlite3.connect(str(path), timeout=10)
            self.db.execute('CREATE TABLE IF NOT EXISTS placements(username TEXT PRIMARY KEY, scope TEXT NOT NULL)')
            self.db.commit()
            os.chmod(path, 0o600)

    def get(self, name):
        if self.db:
            row = self.db.execute('SELECT scope FROM placements WHERE username=?', (name,)).fetchone()
            return row[0] if row else None
        return self.store.read('client-placements.json', {}).get(name)

    def set(self, name, scope):
        scope_nodes(scope)
        if self.db:
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO placements VALUES(?,?)', (name, scope))
        else:
            rows = self.store.read('client-placements.json', {})
            rows[name] = scope
            self.store.write('client-placements.json', rows)


def decorate(account, node, scope):
    result = dict(account)
    result.update(homeNode=node, scope=scope, nodes=scope_nodes(scope), _native_id=account['id'])
    if node == 'backup':
        result['id'] = 'b' + str(account['id'])
    return result


def settings_for(settings, node):
    selected = copy.deepcopy(settings)
    if node == 'backup':
        selected.update(settings['replica'])
        selected['template'] = copy.deepcopy(settings['template'])
        old = next(o for o in selected['template']['outbounds'] if o['type'] == 'hysteria2')
        outbound = copy.deepcopy(settings['replica']['outbound'])
        outbound['tag'] = old['tag']
        selected['template']['outbounds'] = [outbound if o is old else o for o in selected['template']['outbounds']]
    return selected


def build_profile(settings, panels, account, mode='full', scope=None, split_path='/opt/hui-client-bot/split-template.json'):
    from bot import Bot, UserError
    from capabilities import sync_outbound
    scope = scope or account.get('scope', 'both')
    nodes = scope_nodes(scope)
    if not set(nodes).issubset(account.get('nodes', ['primary', 'backup'])):
        raise UserError('У клиента нет доступа к выбранному серверу.')
    if mode not in ('full', 'split'):
        raise ValueError('Неизвестный формат профиля.')
    configs = []
    for node in nodes:
        panel = panels[node]
        # Resolve IDs independently: IDs from the two H-UI databases may coincide.
        a = next((a for a in panel.accounts() if a['username'] == account['username'] and a['role'] != 'admin'), None)
        if not a:
            raise UserError(TITLES[node] + ': клиент не найден.')
        if a['deleted'] or a['expireTime'] < time.time() * 1000:
            raise UserError(TITLES[node] + ': клиент отключён или срок доступа истёк.')
        cfg, _ = Bot(settings_for(settings, node), panel=panel).client_config(a)
        rows = panel.request('/config/listConfig', {'keys': ['HYSTERIA2_CONFIG_PORT_HOPPING']})
        hopping = next((x['value'] for x in rows if x['key'] == 'HYSTERIA2_CONFIG_PORT_HOPPING'), '')
        configs.append(sync_outbound(cfg, panel.request('/config/getHysteria2Config'), hopping))
    cfg = configs[0]
    if scope == 'both':
        primary = next(o for o in cfg['outbounds'] if o['type'] == 'hysteria2')
        tag = primary['tag']
        primary['tag'] = tag + '-primary'
        backup = copy.deepcopy(next(o for o in configs[1]['outbounds'] if o['type'] == 'hysteria2'))
        backup['tag'] = tag + '-backup'
        cfg['outbounds'].extend([backup, {'type': 'urltest', 'tag': tag,
            'outbounds': [primary['tag'], backup['tag']], 'url': 'https://1.1.1.1/cdn-cgi/trace',
            'interval': '30s', 'tolerance': 150, 'interrupt_exist_connections': True}])
    if mode == 'split':
        template = json.loads(Path(split_path).read_text())
        template['outbounds'] = cfg['outbounds'] + [o for o in template['outbounds'] if o['type'] != 'hysteria2']
        cfg = template
    suffix = '' if scope == 'both' else '-' + scope
    return 'sing-box-' + mode + suffix + '-' + account['username'] + '.json', json.dumps(cfg, ensure_ascii=False, indent=2).encode()
