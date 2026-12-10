"""The installed Engine must work without any replica configuration or traffic."""
import json
import tempfile
import unittest
from unittest.mock import patch
from test_scopes import Panel, account, settings
from engine import Engine


class LocalPanel(Panel):
    def __init__(self, config):
        super().__init__('primary', [account()])

    def request(self, path, data=None, *args, **kwargs):
        if path == '/monitor/monitorSystem':
            return {'cpuPercent': 1, 'memPercent': 20}
        if path == '/monitor/monitorHysteria2':
            return {'running': True, 'version': 'fixture'}
        return super().request(path, data, *args, **kwargs)


class SingleNodeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.s = settings()
        self.s.pop('replica')
        self.s['server'] = '203.0.113.23'
        self.s['template']['outbounds'][0]['server'] = self.s['server']
        with patch('bot.Panel', LocalPanel):
            self.e = Engine(self.s, self.directory.name)
        self.addCleanup(self.e.store.db.close)
        self.e.ops['primary'].local = lambda: dict(cpu=1, mem_used=1, mem_total=2,
            disk_used=1, disk_total=2, uptime=100, cores=1, udp=True)

    def test_constructor_snapshot_and_revision_need_no_replica(self):
        state = self.e.snapshot()
        self.assertEqual(list(self.e.panels), ['primary'])
        self.assertFalse(state['features']['serverScopes'])
        self.assertFalse(state['limitsPerNode'])
        self.assertEqual(len(state['nodes']), 1)
        a = state['clients'][0]
        self.assertEqual(a['nodes'], ['primary'])
        self.e.execute('edit', dict(id=a['id'], revision=a['revision'], confirm=True,
            remark='Single server'), lambda *args: None)
        self.assertEqual(self.e.primary.rows[0]['remark'], 'Single server')

    def test_create_and_download_default_to_only_new_server(self):
        result = self.e.execute('create', {'name': 'single'}, lambda *args: None)
        a = self.e.account(result['clientId'])
        for scope in (None, 'both', 'primary'):
            result = self.e.execute('download', {'id': a['id'], 'scope': scope}, lambda *args: None)
            config = json.loads(result['_file'][1])
            self.assertEqual([o['type'] for o in config['outbounds']], ['hysteria2'])
            self.assertEqual(config['outbounds'][0]['server'], '203.0.113.23')
            self.assertEqual(config['route']['final'], 'hy2')

    def test_removed_server_and_sync_requests_fail_before_mutations(self):
        before = list(self.e.primary.calls)
        for action, data in [('create', {'name': 'wrong', 'scope': 'backup'}),
                             ('probe', {'node': 'backup'}), ('sync', {})]:
            with self.assertRaises(ValueError):
                self.e.execute(action, data, lambda *args: None)
        self.assertEqual(self.e.primary.calls, before)
        with self.assertRaises(ValueError):
            self.e.profile(self.e.account(1), 'full', 'backup')

    def test_probe_only_contacts_configured_server(self):
        calls = []
        self.e.ops['primary'].probe = lambda: calls.append('primary') or {'ok': True}
        result = self.e.execute('probe', {}, lambda *args: None)
        self.assertEqual(calls, ['primary'])
        self.assertEqual(result['status'], 'success')
