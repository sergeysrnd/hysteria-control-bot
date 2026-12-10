"""Fault injection at real panel, confirmation, rollback, process and job seams.

All credentials are fixtures. No live service, account or Telegram is contacted.
"""
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bot'))
sys.path.insert(0, str(ROOT / 'backend'))
import bot as core
from app import BusyError, Jobs
from capabilities import Tools, extend_bot, fingerprint, hui_config_payload
from ha import extend_ha
from navigation import enhance_bot
from operations import Monitor, ServerOps, Store
from test_protocol_updates import current_config
from engine import Engine
from test_scopes import Panel as ProfilePanel, account as profile_account, settings as profile_settings


class PanelTransportFailures(unittest.TestCase):
    def setUp(self):
        self.panel = core.Panel.__new__(core.Panel)
        self.panel.s = {'panel_url': 'https://panel.invalid', 'panel_username': 'fixture-owner',
                        'panel_password': 'fixture-private-value'}
        self.panel.token = 'fixture-existing-token'
        self.panel.ctx = None
        self.panel.last_request = 0
        self.sleep = patch('bot.time.sleep').start()
        self.addCleanup(patch.stopall)

    def response(self, value):
        return io.BytesIO(json.dumps(value).encode())

    def test_timeout_does_not_retry_a_mutation(self):
        with patch('bot.urllib.request.urlopen', side_effect=TimeoutError) as wire:
            with self.assertRaises(core.UserError): self.panel.request('/account/saveAccount', {'name':'fixture'})
        self.assertEqual(wire.call_count, 1)

    def test_lost_response_after_commit_does_not_resubmit(self):
        committed = []
        def wire(request, **kwargs):
            committed.append(json.loads(request.data)); raise ConnectionResetError
        with patch('bot.urllib.request.urlopen', side_effect=wire):
            with self.assertRaises(core.UserError): self.panel.request('/account/saveAccount', {'name':'fixture'})
        self.assertEqual(committed, [{'name':'fixture'}])

    def test_expired_token_reauthenticates_once(self):
        replies = [self.response({'type':'no','message':'token expired'}),
                   self.response({'type':'ok','data':{'accessToken':'fixture-fresh-token'}}),
                   self.response({'type':'ok','data':{'saved':True}})]
        with patch('bot.urllib.request.urlopen', side_effect=replies) as wire:
            self.assertEqual(self.panel.request('/account/updateAccount', {'id':1}), {'saved':True})
        self.assertEqual(wire.call_count, 3)
        self.assertEqual(self.panel.token, 'fixture-fresh-token')
        self.assertTrue(wire.call_args_list[-1].args[0].get_header('Authorization').endswith('fixture-fresh-token'))

    def test_rejected_new_token_does_not_loop(self):
        replies = [self.response({'type':'no','message':'token expired'}),
                   self.response({'type':'ok','data':{'accessToken':'fixture-fresh-token'}}),
                   self.response({'type':'no','message':'token expired'})]
        with patch('bot.urllib.request.urlopen', side_effect=replies) as wire:
            with self.assertRaises(core.UserError): self.panel.request('/account/updateAccount', {'id':1})
        self.assertEqual(wire.call_count, 3)

    def test_panel_burst_rejection_has_a_bounded_retry_budget(self):
        replies = [self.response({'type':'no','message':'click too fast'}) for _ in range(3)]
        with patch('bot.urllib.request.urlopen', side_effect=replies) as wire:
            with self.assertRaises(core.UserError): self.panel.request('/account/updateAccount', {'id':1})
        self.assertEqual(wire.call_count, 3)

    def test_invalid_business_response_hides_upstream_secrets(self):
        with patch('bot.urllib.request.urlopen', return_value=self.response({'type':'no','message':'fixture-private-value'})):
            with self.assertRaises(core.UserError) as result: self.panel.request('/account/updateAccount', {'id':1})
        self.assertNotIn('fixture-private-value', str(result.exception))

    def test_invalid_json_is_a_controlled_error(self):
        with patch('bot.urllib.request.urlopen', return_value=io.BytesIO(b'<html>unavailable</html>')):
            with self.assertRaises(core.UserError): self.panel.request('/monitor/monitorSystem')

    def test_wrong_envelope_types_are_controlled_errors(self):
        for value in (None, [], 'unavailable', 1):
            with self.subTest(value=value), patch('bot.urllib.request.urlopen', return_value=self.response(value)):
                with self.assertRaises(core.UserError): self.panel.request('/monitor/monitorSystem')

    def test_missing_login_token_is_a_controlled_error(self):
        self.panel.token = None
        with patch('bot.urllib.request.urlopen', return_value=self.response({'type':'ok','data':{}})):
            with self.assertRaises(core.UserError): self.panel.request('/account/updateAccount', {'id':1})

    def test_wrong_or_blank_login_token_never_reaches_a_mutation(self):
        for token in (None, [], 42, '', '  '):
            with self.subTest(token=token):
                self.panel.token=None
                with patch('bot.urllib.request.urlopen',return_value=self.response({'type':'ok','data':{'accessToken':token}})) as wire:
                    with self.assertRaises(core.UserError):self.panel.request('/account/updateAccount',{'id':1})
                self.assertEqual(wire.call_count,1)

    def test_http_denial_does_not_retry(self):
        error = urllib.error.HTTPError('https://panel.invalid', 403, 'denied', {}, None)
        with patch('bot.urllib.request.urlopen', side_effect=error) as wire:
            with self.assertRaises(core.UserError): self.panel.request('/account/updateAccount', {'id':1})
        self.assertEqual(wire.call_count, 1)

    def test_pagination_is_bounded_when_total_never_finishes(self):
        self.panel.request = Mock(return_value={'records':[{'username':'client_fixture'}], 'total':100001})
        with self.assertRaises(core.UserError): self.panel.accounts()
        self.assertEqual(self.panel.request.call_count, 100)

    def test_empty_page_stops_and_health_account_is_hidden(self):
        self.panel.request = Mock(side_effect=[{'records':[{'username':'bot_healthcheck'}, {'username':'client_fixture'}], 'total':4}, {'records':[], 'total':4}])
        self.assertEqual(self.panel.accounts(), [{'username':'client_fixture'}])
        self.assertEqual(self.panel.request.call_count, 2)


class FaultPanel:
    def __init__(self):
        self.config = current_config()
        self.running = True
        self.version = 'v2.12.3'
        self.options = {'HYSTERIA2_CONFIG_PORT_HOPPING':''}
        self.rows = [dict(id=1, username='client_phone', role='user', deleted=0,
            quota=-1, expireTime=core.NO_EXPIRY, download=123, upload=45,
            deviceNo=3, device=1, online=True, kickUtilTime=0, remark='', conPass='fixture-original-password')]
        self.writes = []
        self.faults = {}

    def accounts(self): return copy.deepcopy(self.rows)

    def request(self, path, data=None, *args, **kwargs):
        if path == '/config/getHysteria2Config': return copy.deepcopy(self.config)
        if path == '/monitor/monitorHysteria2': return {'running':self.running, 'version':self.version}
        if path == '/config/listConfig': return [{'key':key,'value':self.options.get(key,'')} for key in data['keys']]
        self.writes.append((path, copy.deepcopy(data)))
        outcome = self.faults.get(path, [])
        mode = outcome.pop(0) if outcome else 'normal'
        if mode == 'reject': raise core.UserError('Панель временно недоступна.')
        if mode == 'ignore': return {}
        if path == '/config/updateHysteria2Config': self.config = copy.deepcopy(data)
        elif path == '/config/updateConfigs':
            for item in data['configUpdateDtos']:
                if item['key']=='HYSTERIA2_ENABLE': self.running=item['value']=='1'
                else:self.options[item['key']]=item['value']
        elif path == '/hysteria2/hysteria2ChangeVersion': self.version=data['version']
        elif path == '/account/updateAccount': self.rows[0].update(data)
        elif path == '/account/deleteAccount': self.rows = []
        elif path not in ('/account/releaseKickAccount', '/hysteria2/hysteria2Kick', '/account/resetTraffic'):
            raise AssertionError(path)
        if mode == 'lost': raise core.UserError('Ответ панели потерян; результат нужно проверить.')
        return {}


class ProtocolFailures(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.store = Store(self.temp.name)
        self.addCleanup(self.temp.cleanup); self.addCleanup(self.store.db.close)
        self.panel = FaultPanel()
        self.bot = types.SimpleNamespace(panel=self.panel,store=self.store,sync_protocol=Mock(),ops=types.SimpleNamespace(probe=Mock(return_value={'ok':True})))
        self.tools = Tools(self.bot)
        self.old = hui_config_payload(self.panel.config)
        self.new = dict(copy.deepcopy(self.panel.config), speedTest=True)

    def test_rejected_update_preserves_settings_and_verifies_restore(self):
        self.panel.faults['/config/updateHysteria2Config'] = ['reject']
        with self.assertRaisesRegex(ValueError, 'восстановлены'): self.tools.apply(self.new)
        self.assertEqual(self.panel.config, self.old)

    def test_committed_update_with_lost_response_rolls_back(self):
        self.panel.faults['/config/updateHysteria2Config'] = ['lost']
        with self.assertRaisesRegex(ValueError, 'восстановлены'): self.tools.apply(self.new)
        self.assertEqual(self.panel.config, self.old)

    def test_silent_save_failure_is_detected(self):
        self.panel.faults['/config/updateHysteria2Config'] = ['ignore']
        with self.assertRaisesRegex(ValueError, 'восстановлены'): self.tools.apply(self.new)
        self.assertIsNone(self.panel.config['speedTest'])

    def test_silent_rollback_failure_never_claims_restored(self):
        self.panel.faults['/config/updateHysteria2Config'] = ['normal', 'ignore']
        self.bot.ops.probe.side_effect = [{'ok':False}, {'ok':True}]
        with self.assertRaisesRegex(RuntimeError, 'Rollback'): self.tools.apply(self.new)
        self.assertIs(self.panel.config['speedTest'], True)

    def test_unavailable_rollback_never_claims_restored(self):
        self.panel.faults['/config/updateHysteria2Config'] = ['normal', 'reject']
        self.bot.ops.probe.return_value = {'ok':False}
        with self.assertRaises(Exception) as result: self.tools.apply(self.new)
        self.assertNotIn('восстановлены', str(result.exception))

    def test_failed_vpn_after_rollback_never_claims_restored(self):
        self.bot.ops.probe.return_value = {'ok':False}
        with self.assertRaisesRegex(RuntimeError, 'Rollback'): self.tools.apply(self.new)

    def test_profile_sync_failure_triggers_verified_rollback(self):
        self.bot.sync_protocol.side_effect = [RuntimeError('fixture sync failure'), None]
        with self.assertRaisesRegex(ValueError, 'восстановлены'): self.tools.apply(self.new)
        self.assertEqual(self.panel.config, self.old)

    def test_backup_disk_full_aborts_before_mutating_panel(self):
        with patch.object(self.tools, 'archive', side_effect=OSError('fixture disk full')):
            with self.assertRaises(OSError): self.tools.apply(self.new)
        self.assertFalse(self.panel.writes)

    def test_stopped_protocol_is_not_started_by_a_successful_edit(self):
        self.panel.running = False
        self.tools.apply(self.new)
        self.assertFalse(self.panel.running)
        self.bot.ops.probe.assert_not_called()

    def test_stopped_protocol_stays_stopped_during_rollback(self):
        self.panel.running = False
        self.panel.faults['/config/updateHysteria2Config'] = ['lost']
        with self.assertRaises(ValueError): self.tools.apply(self.new)
        self.assertFalse(self.panel.running)
        self.assertFalse(any(path == '/config/updateConfigs' for path, _ in self.panel.writes))

    def test_backup_read_error_prevents_an_unprotected_edit(self):
        with patch.object(self.tools, 'config', side_effect=core.UserError('unavailable')):
            with self.assertRaises(core.UserError): self.tools.apply(self.new)
        self.assertFalse(self.panel.writes)


Base = extend_ha(enhance_bot(extend_bot(core.AdminBot, core.UserError, core.NO_EXPIRY), core.UserError, core.NO_EXPIRY), core.Panel, core.UserError)


class Capture(Base):
    def telegram(self, method, data, raw=False):
        self.calls.append((method, copy.deepcopy(data)))
        if self.fail.get(method): raise self.fail[method].pop(0)
        if method in ('sendMessage', 'sendRichMessage'):
            self.counter += 1; return {'message_id':self.counter}
        return {'message_id':self.screen_id}


class ConfirmationFailures(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.store=Store(self.temp.name)
        self.addCleanup(self.temp.cleanup); self.addCleanup(self.store.db.close)
        self.panel=FaultPanel()
        self.bot=Capture({'owner_id':7,'server':'203.0.113.23','rich_messages':True}, panel=self.panel, store=self.store)
        self.bot.calls=[]; self.bot.fail={}; self.bot.counter=100
        self.bot.menu()

    def cb(self, data, **fields):
        query={'id':'fixture','from':{'id':7},'message':{'message_id':self.bot.screen_id,'chat':{'id':7,'type':'private'}},'data':data}
        query.update(fields); self.bot.callback(query)

    def confirm(self, action='remark', changes=None):
        self.bot.confirm(action, 'Fixture confirmation', self.panel.accounts()[0], changes or {'remark':'Changed'})
        return next(iter(self.bot.pending))

    def visible(self): return self.bot._payload['text']

    def test_expired_confirmation_never_writes(self):
        token=self.confirm(); self.bot.pending[token]['until']=1
        self.cb('opconfirm:'+token); self.assertFalse(self.panel.writes)

    def test_changed_account_blocks_confirmation(self):
        token=self.confirm(); self.panel.rows[0]['deviceNo']=9
        self.cb('opconfirm:'+token); self.assertFalse(self.panel.writes)

    def test_deleted_account_blocks_confirmation(self):
        token=self.confirm(); self.panel.rows=[]
        self.cb('opconfirm:'+token); self.assertFalse(self.panel.writes)

    def test_double_tap_after_commit_and_lost_response_never_writes_twice(self):
        token=self.confirm(); self.panel.faults['/account/updateAccount']=['lost']
        self.cb('opconfirm:'+token); self.cb('opconfirm:'+token)
        self.assertEqual(len(self.panel.writes),1)
        self.assertEqual(self.panel.rows[0]['remark'],'Changed')
        self.assertNotIn('выполнено',self.visible())

    def test_ignored_account_update_is_not_success(self):
        token=self.confirm(); self.panel.faults['/account/updateAccount']=['ignore']
        self.cb('opconfirm:'+token)
        self.assertEqual(self.panel.rows[0]['remark'],'')
        self.assertIn('не подтверждено',self.visible())
        self.cb('menu'); self.assertEqual(self.bot._section,'menu')

    def test_kick_failure_reports_closed_access_without_claiming_disconnect(self):
        token=self.confirm('disable'); self.panel.faults['/hysteria2/hysteria2Kick']=['reject']
        self.cb('opconfirm:'+token)
        self.assertIs(self.panel.rows[0]['deleted'],1)
        self.assertIn('не подтверждён',self.visible())

    def test_delete_is_not_attempted_when_disconnect_failed(self):
        self.bot.tools.archive=Mock(return_value='fixture')
        token=self.confirm('delete'); self.panel.faults['/hysteria2/hysteria2Kick']=['reject']
        self.cb('opconfirm:'+token)
        self.assertEqual(len(self.panel.rows),1)
        self.assertFalse(any(path=='/account/deleteAccount' for path,_ in self.panel.writes))

    def test_ignored_delete_is_not_reported_successful(self):
        self.bot.tools.archive=Mock(return_value='fixture')
        token=self.confirm('delete'); self.panel.faults['/account/deleteAccount']=['ignore']
        self.cb('opconfirm:'+token)
        self.assertIn('Удаление не подтверждено',self.visible())

    def test_protocol_drift_invalidates_confirmation(self):
        before=copy.deepcopy(self.panel.config)
        self.bot.confirm('protocolchange','Fixture',changes={'new':dict(before,speedTest=True),'hash':fingerprint(before)})
        token=next(iter(self.bot.pending)); self.panel.config['disableUDP']=True
        self.cb('opconfirm:'+token); self.assertFalse(self.panel.writes)

    def test_failed_document_delivery_does_not_replay_the_mutation(self):
        self.bot.calls.clear(); self.bot.fail['sendDocument']=[RuntimeError('fixture connection lost')]
        with self.assertRaises(RuntimeError): self.bot.document('fixture.json','{}')
        self.assertEqual([m for m,_ in self.bot.calls],['sendDocument'])
        self.assertFalse(self.panel.writes)

    def test_telegram_edit_failure_consumes_confirmation_once(self):
        token=self.confirm(); self.bot.fail['editMessageText']=[RuntimeError('fixture offline')]
        self.cb('opconfirm:'+token)
        self.cb('opconfirm:'+token)
        self.assertEqual(len(self.panel.writes),1)

    def test_expired_or_exhausted_client_cannot_be_enabled(self):
        for fields in ({'expireTime':1},{'quota':0}):
            with self.subTest(fields=fields):
                self.panel.rows[0].update({'expireTime':core.NO_EXPIRY,'quota':-1,'deleted':1,**fields})
                token=self.confirm('enable'); self.cb('opconfirm:'+token)
        self.assertFalse(self.panel.writes)

    def test_non_owner_and_group_callback_never_reach_panel(self):
        self.cb('disable:1', **{'from':{'id':8}})
        self.cb('disable:1', message={'message_id':self.bot.screen_id,'chat':{'id':7,'type':'group'}})
        self.assertFalse(self.bot.pending); self.assertFalse(self.panel.writes)

    def test_stale_message_cannot_confirm_a_current_action(self):
        token=self.confirm()
        self.cb('opconfirm:'+token,message={'message_id':999,'chat':{'id':7,'type':'private'}})
        self.assertFalse(self.panel.writes)


class MaintenanceFailures(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.store=Store(self.temp.name)
        self.addCleanup(self.temp.cleanup); self.addCleanup(self.store.db.close)
        self.panel=FaultPanel()
        self.bot=Capture({'owner_id':7,'server':'203.0.113.23'},panel=self.panel,store=self.store)
        self.bot.calls=[]; self.bot.fail={}; self.bot.counter=100
        self.bot.tools.archive=Mock(return_value='fixture')
        self.bot.protocol=Mock(); self.bot.ops.probe=Mock(return_value={'ok':True})

    def execute(self, action, changes):
        self.bot.confirm(action,'Fixture maintenance',changes=changes)
        self.bot.execute(next(iter(self.bot.pending)))

    def version_change(self):
        return self.execute('versionchange',{'old':'v2.12.3','new':'v2.12.2'})

    def test_version_download_failure_restores_original_running_version(self):
        self.panel.faults['/hysteria2/hysteria2ChangeVersion']=['reject','normal']
        with self.assertRaisesRegex(core.UserError,'Восстановлена прежняя версия'):self.version_change()
        self.assertEqual(self.panel.version,'v2.12.3');self.assertTrue(self.panel.running)

    def test_version_rollback_ignored_by_panel_is_not_claimed_successful(self):
        self.panel.faults['/hysteria2/hysteria2ChangeVersion']=['normal','ignore']
        self.bot.ops.probe.side_effect=[{'ok':False},{'ok':True}]
        with self.assertRaises(core.UserError) as result:self.version_change()
        self.assertNotIn('Восстановлена прежняя версия',str(result.exception))
        self.assertEqual(self.panel.version,'v2.12.2')

    def test_version_rollback_restores_previously_stopped_state(self):
        self.panel.running=False
        self.panel.faults['/hysteria2/hysteria2ChangeVersion']=['reject','normal']
        with self.assertRaises(core.UserError):self.version_change()
        self.assertEqual(self.panel.version,'v2.12.3');self.assertFalse(self.panel.running)

    def test_version_drift_blocks_download(self):
        self.panel.version='v2.12.1'
        with self.assertRaisesRegex(core.UserError,'версия уже изменилась'):self.version_change()
        self.assertFalse(self.panel.writes)

    def test_hopping_failure_restores_previous_range(self):
        self.bot.ops.probe.return_value={'ok':False}
        with self.assertRaisesRegex(core.UserError,'диапазон восстановлен'):
            self.execute('hoppingchange',{'old':'','new':'20000-20010'})
        self.assertEqual(self.panel.options['HYSTERIA2_CONFIG_PORT_HOPPING'],'')

    def test_ignored_hopping_rollback_is_not_claimed_successful(self):
        self.panel.faults['/config/updateConfigs']=['normal','ignore']
        self.bot.ops.probe.return_value={'ok':False}
        with self.assertRaises(core.UserError) as result:
            self.execute('hoppingchange',{'old':'','new':'20000-20010'})
        self.assertNotIn('диапазон восстановлен',str(result.exception))


class OperationFailures(unittest.TestCase):
    def setUp(self):
        self.panel=FaultPanel(); self.ops=ServerOps({},self.panel)
        self.ops.local=Mock(return_value={'udp':True})
        self.ops.probe=Mock(return_value={'ok':True,'reason':'fixture'})
        self.sleep=patch('operations.time.sleep').start(); self.addCleanup(patch.stopall)

    def test_restart_always_starts_after_uncertain_stop(self):
        self.panel.faults['/config/updateConfigs']=['lost','normal']
        result=self.ops.restart()
        self.assertTrue(result['ok']); self.assertTrue(result['stop_uncertain']); self.assertTrue(self.panel.running)
        self.assertEqual([data['configUpdateDtos'][0]['value'] for _,data in self.panel.writes],['0','1'])

    def test_restart_start_rejection_is_not_success(self):
        self.panel.faults['/config/updateConfigs']=['normal','reject']
        with self.assertRaises(core.UserError): self.ops.restart()
        self.ops.probe.assert_not_called()

    def test_open_process_without_udp_is_not_a_successful_restart(self):
        self.ops.local.return_value={'udp':False}
        self.assertFalse(self.ops.restart()['ok']); self.ops.probe.assert_not_called()

    def test_failed_vpn_after_restart_is_not_success(self):
        self.ops.probe.return_value={'ok':False,'reason':'fixture failed'}
        self.assertFalse(self.ops.restart()['ok'])

    def test_partial_snapshot_keeps_available_data(self):
        self.ops.local.return_value={'udp':True}
        original=self.panel.request
        self.panel.request=lambda path,*a,**k: (_ for _ in ()).throw(core.UserError('unavailable')) if path=='/monitor/monitorSystem' else original(path,*a,**k)
        state=self.ops.snapshot()
        self.assertEqual(state['errors'],['system']); self.assertTrue(state['hysteria']['running'])
        self.assertEqual(len(state['accounts']),1)

    def test_failed_monitor_notification_is_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            store=Store(directory)
            try:
                notify=Mock(side_effect=[RuntimeError('fixture Telegram offline'),None])
                monitor=Monitor(store,notify); monitor.observe(['fixture outage'])
                with self.assertRaises(RuntimeError):monitor.observe(['fixture outage'])
                self.assertEqual(monitor.state['reported'],[])
                monitor.observe(['fixture outage']); monitor.observe(['fixture outage'])
                self.assertEqual(notify.call_count,2)
                self.assertEqual(monitor.state['reported'],['fixture outage'])
            finally:store.db.close()

    def test_monitor_debounces_outage_and_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            store=Store(directory)
            try:
                notify=Mock(); monitor=Monitor(store,notify)
                for value in (['down'],[],['down'],['down'],['down'],[],[]):monitor.observe(value)
                self.assertEqual(notify.call_count,2)
                self.assertIn('Восстановлено',notify.call_args.args[0])
            finally:store.db.close()


class ProbeFailures(unittest.TestCase):
    def setUp(self):
        self.ops=ServerOps({'health_config':{'inbounds':[],'outbounds':[]},'probe_binary':'fixture-binary'},None)
        self.process=Mock(); self.process.poll.return_value=None

    def test_missing_binary_is_a_failed_probe(self):
        with patch('operations.subprocess.Popen',side_effect=FileNotFoundError):
            self.assertFalse(self.ops.probe()['ok'])

    def test_early_process_exit_is_a_failed_probe(self):
        self.process.poll.return_value=1
        with patch('operations.subprocess.Popen',return_value=self.process):
            self.assertFalse(self.ops.probe()['ok'])
        self.process.terminate.assert_not_called()

    def test_curl_timeout_terminates_the_temporary_client(self):
        with patch('operations.subprocess.Popen',return_value=self.process), patch('operations.socket.create_connection'), patch('operations.subprocess.run',side_effect=subprocess.TimeoutExpired('fixture-curl',15)):
            self.assertFalse(self.ops.probe()['ok'])
        self.process.terminate.assert_called_once(); self.process.wait.assert_called_once()

    def test_stubborn_probe_client_is_killed_and_reaped(self):
        self.process.wait.side_effect=[subprocess.TimeoutExpired('fixture-client',3),0]
        with patch('operations.subprocess.Popen',return_value=self.process), patch('operations.socket.create_connection'), patch('operations.subprocess.run',side_effect=subprocess.TimeoutExpired('fixture-curl',15)):
            self.assertFalse(self.ops.probe()['ok'])
        self.process.kill.assert_called_once(); self.assertEqual(self.process.wait.call_count,2)


class JobFailures(unittest.TestCase):
    FIXTURE_JOB_ID = 'fixture-' + '0' * 16

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.jobs=Jobs(self.temp.name,lambda:None)
        self.addCleanup(self.temp.cleanup); self.addCleanup(self.jobs.db.close)
        self.engine=types.SimpleNamespace(UserError=core.UserError,execute=Mock(return_value={'message':'Done'}),snapshot=Mock(return_value={'checked':1,'errors':[]}),bot_history=lambda:[])
        self.jobs.engine=self.engine

    def run_job(self, action='edit', key=FIXTURE_JOB_ID):
        job=self.jobs.enqueue(action,{},key); self.jobs.queue.get_nowait()
        self.jobs.run_one(job['id'],{}); self.jobs.queue.task_done()
        return next(j for j in self.jobs.snapshot()['jobs'] if j['id']==job['id'])

    def test_unknown_exception_never_exposes_upstream_secrets(self):
        self.engine.execute.side_effect=RuntimeError('fixture-private-value')
        job=self.run_job(); self.assertEqual(job['status'],'error')
        self.assertNotIn('fixture-private-value',json.dumps(job))

    def test_document_send_failure_is_not_a_success_or_auto_retry(self):
        self.engine.execute.side_effect=RuntimeError('fixture delivery timeout')
        job=self.run_job('send_profile')
        self.assertEqual(job['status'],'error'); self.assertEqual(self.engine.execute.call_count,1)

    def test_snapshot_failure_does_not_relabel_a_confirmed_operation(self):
        self.engine.snapshot.side_effect=core.UserError('fixture unavailable')
        job=self.run_job(); self.assertEqual(job['status'],'success')
        self.assertIn('Не удалось обновить',self.jobs.snapshot()['errors'][0])

    def test_duplicate_id_after_uncertain_execution_does_not_rerun(self):
        self.engine.execute.side_effect=RuntimeError('fixture lost reply')
        job=self.run_job()
        again=self.jobs.enqueue('edit',{},self.FIXTURE_JOB_ID)
        self.assertEqual(again['id'],job['id']); self.assertTrue(self.jobs.queue.empty())
        self.assertEqual(self.engine.execute.call_count,1)

    def test_invalid_download_extension_publishes_no_file(self):
        self.engine.execute.return_value={'message':'file','_file':('fixture.html',b'<html>error</html>')}
        self.assertEqual(self.run_job('download')['status'],'error')
        self.assertFalse(self.jobs.files)

    def test_database_write_failure_does_not_leave_a_phantom_active_job(self):
        with patch.object(self.jobs,'_save',side_effect=OSError('fixture disk full')):
            with self.assertRaises(OSError):self.jobs.enqueue('edit',{},'fixture-failed-save-1234')
        self.assertFalse(self.jobs.items); self.assertTrue(self.jobs.queue.empty())
        self.assertEqual(self.jobs.enqueue('edit',{},'fixture-recovered-1234')['status'],'queued')

    def test_real_sqlite_write_denial_recovers_without_restarting_worker(self):
        self.jobs.db.execute('PRAGMA query_only=ON')
        with self.assertRaises(Exception):self.jobs.enqueue('edit',{},'fixture-sqlite-failure-1234')
        self.jobs.db.execute('PRAGMA query_only=OFF')
        self.assertFalse(self.jobs.items);self.assertTrue(self.jobs.queue.empty())
        self.assertEqual(self.jobs.enqueue('edit',{},'fixture-sqlite-recovered-1234')['status'],'queued')

    def test_busy_queue_rejects_other_operations_without_executing(self):
        self.jobs.enqueue('edit',{},'fixture-one-operation-1234')
        with self.assertRaises(BusyError):self.jobs.enqueue('delete',{},'fixture-another-operation-1234')
        self.engine.execute.assert_not_called(); self.assertEqual(self.jobs.queue.qsize(),1)

    def test_restart_preserves_uncertainty_without_replaying(self):
        self.jobs.enqueue('edit',{},'fixture-restart-operation-1234')
        restarted=Jobs(self.temp.name,lambda:None)
        try:
            self.assertEqual(restarted.snapshot()['jobs'][0]['status'],'interrupted')
            self.assertTrue(restarted.queue.empty())
        finally:restarted.db.close()


class ProfileDeliveryFailures(unittest.TestCase):
    def setUp(self):
        self.engine=Engine.__new__(Engine)
        self.engine.s=profile_settings();self.engine.s.pop('replica')
        self.engine.s['bot_token']='123:fixture-only-token'
        self.engine.primary=ProfilePanel('primary',[profile_account()])
        self.engine.panel=self.engine.primary;self.engine.panels={'primary':self.engine.primary}
        self.engine.UserError=core.UserError;self.engine.NO_EXPIRY=core.NO_EXPIRY;self.engine.Bot=core.Bot

    def test_single_node_profile_contains_only_the_actual_server(self):
        result=self.engine.execute('download',{'id':1,'mode':'full'},lambda *args:None)
        filename,body=result['_file'];data=json.loads(body)
        self.assertTrue(filename.endswith('.json'))
        self.assertEqual([o['server'] for o in data['outbounds'] if o['type']=='hysteria2'],['primary.example.test'])
        self.assertFalse(data['outbounds'][0]['tls'].get('insecure',False))

    def test_unavailable_panel_produces_no_telegram_document(self):
        self.engine.primary.fail=True
        with patch('bot.urllib.request.urlopen') as wire:
            with self.assertRaises(core.UserError):self.engine.execute('send_profile',{'id':1},lambda *args:None)
        wire.assert_not_called()

    def test_expired_or_disabled_client_cannot_receive_a_profile(self):
        for fields in ({'deleted':1},{'expireTime':1}):
            with self.subTest(fields=fields):
                self.engine.primary.rows[0].update({'deleted':0,'expireTime':core.NO_EXPIRY,**fields})
                with patch('bot.urllib.request.urlopen') as wire:
                    with self.assertRaises(core.UserError):self.engine.execute('send_profile',{'id':1},lambda *args:None)
                wire.assert_not_called()

    def test_real_engine_and_document_transport_report_lost_delivery_as_error(self):
        with tempfile.TemporaryDirectory() as directory:
            jobs=Jobs(directory,lambda:self.engine);jobs.engine=self.engine
            self.engine.snapshot=lambda:{'errors':[]};self.engine.bot_history=lambda:[]
            try:
                job=jobs.enqueue('send_profile',{'id':1,'mode':'full'},'fixture-real-delivery-1234')
                jobs.queue.get_nowait()
                with patch('bot.urllib.request.urlopen',side_effect=TimeoutError) as wire:
                    jobs.run_one(job['id'],{'id':1,'mode':'full'})
                jobs.queue.task_done()
                state=jobs.snapshot()['jobs'][0]
                self.assertEqual(state['status'],'error');self.assertEqual(wire.call_count,1)
                self.assertNotIn('Файл отправлен',state['message'])
                self.assertFalse(any(path.startswith('/account/') and data is not None for path,data in self.engine.primary.calls))
            finally:jobs.db.close()


if __name__ == '__main__': unittest.main()
