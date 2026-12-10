"""H-UI 0.0.25 validates non-null proxy flags even when Hysteria defaults them."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bot'))
from capabilities import Tools, validate_patch
from operations import Store


def current_config():
    return {
        'listen':':443', 'speedTest':None, 'obfs':None, 'congestion':None,
        'tls':{'cert':'/fixture/server.crt','key':'/fixture/server.key','sniGuard':None},
        'trafficStats':{'listen':'127.0.0.1:9999'},
        'masquerade':{'type':'proxy','file':None,'string':None,
            'proxy':{'url':'https://example.org','rewriteHost':True,'insecure':None,'xForwarded':None},
            'listenHTTP':None,'listenHTTPS':None,'forceHTTPS':None}
    }


class HuiPanel:
    def __init__(self):
        self.current=current_config()
        self.writes=[]

    def request(self,path,data=None):
        if path=='/config/getHysteria2Config':return copy.deepcopy(self.current)
        if path=='/monitor/monitorHysteria2':return {'running':True}
        if path=='/config/updateHysteria2Config':
            proxy=(data.get('masquerade') or {}).get('proxy')
            if isinstance(proxy,dict) and any(type(proxy.get(k)) is not bool for k in ('rewriteHost','insecure','xForwarded')):
                raise ValueError('H-UI invalid: required proxy boolean is null')
            self.writes.append(copy.deepcopy(data));self.current=copy.deepcopy(data);return {}
        if path=='/config/updateConfigs':return {}
        raise AssertionError(path)


class ProtocolUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=Store(self.temp.name)
        self.panel=HuiPanel()
        self.bot=types.SimpleNamespace(panel=self.panel,store=self.store,
            sync_protocol=lambda:None,ops=types.SimpleNamespace(probe=lambda:{'ok':True}))
        self.tools=Tools(self.bot)

    def tearDown(self):
        self.store.db.close();self.temp.cleanup()

    def test_speedtest_enable_accepts_existing_nullable_masquerade(self):
        old=copy.deepcopy(self.panel.current)
        requested=validate_patch({'speedTest':True},old)
        self.tools.apply(requested)
        self.assertIs(self.panel.current['speedTest'],True)
        proxy=self.panel.current['masquerade']['proxy']
        self.assertIs(proxy['insecure'],False)
        self.assertIs(proxy['xForwarded'],False)
        self.assertIs(proxy['rewriteHost'],True)
        self.assertEqual(self.panel.current['tls'],old['tls'])
        self.assertEqual(self.panel.current['trafficStats'],old['trafficStats'])
        self.assertEqual(old,current_config())
        self.assertEqual(requested['masquerade']['proxy']['insecure'],None)

    def test_actual_original_config_is_archived_before_normalization(self):
        requested=validate_patch({'speedTest':True},self.panel.current)
        identifier=self.tools.apply(requested)
        saved=self.tools.load(identifier)
        self.assertIsNone(saved['server']['speedTest'])
        self.assertIsNone(saved['server']['masquerade']['proxy']['insecure'])

    def test_probe_failure_restores_previous_flag_with_valid_api_payload(self):
        values=iter([{'ok':False},{'ok':True}])
        self.bot.ops.probe=lambda:next(values)
        requested=validate_patch({'speedTest':True},self.panel.current)
        with self.assertRaisesRegex(ValueError,'Прежние настройки восстановлены'):
            self.tools.apply(requested)
        self.assertEqual(len(self.panel.writes),2)
        self.assertIsNone(self.panel.current['speedTest'])
        self.assertIs(self.panel.current['masquerade']['proxy']['insecure'],False)
        self.assertIs(self.panel.current['masquerade']['proxy']['xForwarded'],False)

    def test_explicit_proxy_flags_remain_unchanged(self):
        self.panel.current['masquerade']['proxy'].update(insecure=True,xForwarded=True,rewriteHost=False)
        self.tools.apply(validate_patch({'speedTest':True},self.panel.current))
        self.assertEqual(self.panel.current['masquerade']['proxy'],
            {'url':'https://example.org','rewriteHost':False,'insecure':True,'xForwarded':True})

    def test_other_protocol_changes_use_the_same_compatible_payload(self):
        self.tools.apply(validate_patch({'disableUDP':True},self.panel.current))
        self.assertIs(self.panel.current['disableUDP'],True)
        self.assertIsNone(self.panel.current['speedTest'])

    def test_absent_proxy_is_not_invented(self):
        self.panel.current['masquerade']=None
        self.tools.apply(validate_patch({'speedTest':True},self.panel.current))
        self.assertIsNone(self.panel.current['masquerade'])


if __name__=='__main__':unittest.main()
