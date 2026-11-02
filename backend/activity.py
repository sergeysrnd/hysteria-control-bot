"""Persist observed VPN presence without changing panel accounts or VPN settings."""
import copy
import math


class ActivityTracker:
    FILE = 'miniapp-activity.json'

    def __init__(self, store):
        self.store = store
        saved = store.read(self.FILE, {})
        self.nodes = saved.get('nodes', {}) if isinstance(saved, dict) and saved.get('version') == 1 else {}
        if not isinstance(self.nodes, dict):
            self.nodes = {}

    @staticmethod
    def timestamp(value, now):
        # H-UI conAt and this tracker use Unix milliseconds, never loginAt.
        if type(value) not in (int, float) or not math.isfinite(value):
            return None
        return int(min(value, now)) if 946684800000 <= value <= now + 300000 else None

    @staticmethod
    def identity(account):
        return [account['username'], str(account.get('createTime', ''))]

    def update(self, accounts, now):
        before = copy.deepcopy(self.nodes)
        self.checked_at = now
        self.available = {node: rows is not None for node, rows in accounts.items()}
        self.online = {node: {a['username']: a.get('online') is True for a in rows or []}
                       for node, rows in accounts.items()}
        for node, rows in accounts.items():
            if rows is None:
                continue  # A failed request is not evidence of a deleted/offline account.
            old = self.nodes.get(node, {})
            if not isinstance(old, dict):
                old = {}
            current = {}
            for account in rows:
                key, identity = str(account['id']), self.identity(account)
                record = old.get(key, {})
                if not isinstance(record, dict) or record.get('identity') != identity:
                    record = {}
                seen = self.timestamp(record.get('lastSeenAt'), now)
                connected = [self.timestamp(v, now) for v in
                             (record.get('lastConnectedAt'), account.get('conAt'))]
                current[key] = {'identity': identity,
                                'lastSeenAt': now if account.get('online') is True else seen,
                                'lastConnectedAt': max((v for v in connected if v is not None), default=None)}
            self.nodes[node] = current
        if self.nodes != before:
            self.store.write(self.FILE, {'version': 1, 'nodes': self.nodes})

    def client(self, account):
        username = account['username']
        nodes = account.get('nodes', ['primary', 'backup'])
        records = []
        for node in nodes:
            node_records = self.nodes.get(node, {})
            if isinstance(node_records, dict):
                records.extend(r for r in node_records.values() if isinstance(r, dict)
                               and isinstance(r.get('identity'), list) and r['identity'][:1] == [username])
        online = any(self.online.get(node, {}).get(username) is True for node in nodes)
        complete = all(self.available.get(node, False) for node in nodes)
        latest = lambda field: max((self.timestamp(r.get(field), self.checked_at) or 0 for r in records), default=0) or None
        return {'online': True if online else False if complete else None,
                'lastSeenAt': latest('lastSeenAt'), 'lastConnectedAt': latest('lastConnectedAt'),
                'checkedAt': self.checked_at, 'complete': complete}
