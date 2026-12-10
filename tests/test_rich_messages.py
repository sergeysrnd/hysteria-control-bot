import copy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bot'))
import bot as core
from capabilities import extend_bot
from navigation import enhance_bot
from operations import Store
from rich_messages import build_message, can_fallback


def nodes(blocks):
    for block in blocks:
        yield block
        yield from nodes(block.get('blocks', []))


def controls(message):
    return [b for block in nodes(message['blocks']) for b in block.get('buttons', [])]


def texts(message):
    result = []
    for block in nodes(message['blocks']):
        if 'text' in block: result.append(block['text'])
        if 'summary' in block: result.append(block['summary'])
        result.extend(cell['text'] for row in block.get('cells', []) for cell in row)
    return '\n'.join(result)


class Panel:
    def __init__(self):
        self.rows = [dict(id=1, username='client_phone', role='user', deleted=0,
            quota=-1, expireTime=core.NO_EXPIRY, download=123, upload=45,
            deviceNo=3, device=1, online=True, kickUtilTime=0, remark='Phone <b>literal</b>')]
        self.mutations = []

    def accounts(self):
        return copy.deepcopy(self.rows)

    def request(self, path, data=None, **kwargs):
        if path == '/account/updateAccount':
            self.mutations.append((path, copy.deepcopy(data)))
            self.rows[0].update(data)
            return {}
        raise AssertionError('Unexpected panel operation: ' + path)


class Capture(enhance_bot(extend_bot(core.AdminBot, core.UserError, core.NO_EXPIRY), core.UserError, core.NO_EXPIRY)):
    def telegram(self, method, data, raw=False):
        self.calls.append((method, copy.deepcopy(data)))
        if self.fail and self.fail[0][0] == method:
            _, error = self.fail.pop(0)
            raise error
        if method in ('sendMessage', 'sendRichMessage'):
            self.counter += 1
            return {'message_id': self.counter, **({'rich_message': data['rich_message']} if method == 'sendRichMessage' else {})}
        if method == 'editMessageText':
            return {'message_id': data['message_id'], **({'rich_message': data['rich_message']} if 'rich_message' in data else {})}
        return {}


class RichTransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.panel = Panel()
        self.b = Capture({'owner_id': 7, 'server': '203.0.113.23', 'rich_messages': True},
                         panel=self.panel, store=Store(self.temp.name))
        self.b.calls = []; self.b.fail = []; self.b.counter = 100

    def tearDown(self):
        self.b.store.db.close()
        self.temp.cleanup()

    def cb(self, data, mid=None, owner=7):
        self.b.callback({'id':'fixture', 'from':{'id':owner}, 'message':{
            'message_id':mid or self.b.screen_id, 'chat':{'id':7,'type':'private'}}, 'data':data})

    def last_rich(self):
        return next(data['rich_message'] for _,data in reversed(self.b.calls)
                    if isinstance(data,dict) and 'rich_message' in data)

    def test_one_control_message_and_logical_contract_preserved(self):
        self.b.menu(); mid = self.b.screen_id
        self.cb('listback'); self.cb('card:1'); self.cb('profiles:1')
        self.assertEqual(sum(m == 'sendRichMessage' for m,_ in self.b.calls), 1)
        self.assertEqual(self.b.screen_id, mid)
        self.assertTrue(any(m == 'editMessageText' and 'rich_message' in d for m,d in self.b.calls))
        self.assertIn('text', self.b._payload)
        self.assertIn('reply_markup', self.b._payload)
        for method, data in self.b.calls:
            if method in ('sendRichMessage','editMessageText') and 'rich_message' in data:
                self.assertNotIn('text',data)
                if method == 'editMessageText':
                    self.assertEqual(data['reply_markup'], {'inline_keyboard':[]})

    def test_real_callbacks_and_webapp_preserved(self):
        self.b.menu()
        original = [b for row in self.b._payload['reply_markup']['inline_keyboard'] for b in row]
        rich = controls(self.last_rich())
        self.assertCountEqual([b['callback_data'] for b in original if 'callback_data' in b],
                              [b['callback_data'] for b in rich if 'callback_data' in b])
        app = [b for b in rich if 'web_app' in b]
        self.assertEqual(len(app),1)
        original_app = [b for b in original if 'web_app' in b]
        self.assertEqual(len(original_app), 1)
        self.assertEqual(app[0]['web_app'], original_app[0]['web_app'])
        self.assertNotIn('callback_data',app[0])

    def test_confirmation_still_mutates_once_and_preserves_other_fields(self):
        self.b.menu(); self.cb('editgb:1')
        before=copy.deepcopy(self.panel.rows[0])
        self.b._interaction=True
        self.b.dialog_input('5')
        self.b._interaction=False
        token=next(iter(self.b.pending))
        rich_tokens=[b['callback_data'] for b in controls(self.last_rich()) if b.get('callback_data','').startswith('opconfirm:')]
        self.assertEqual(rich_tokens,['opconfirm:'+token])
        self.assertFalse(self.panel.mutations)
        self.cb('opconfirm:'+token)
        self.assertEqual(self.panel.rows[0]['quota'],5*1024**3)
        for key in ('username','expireTime','download','upload','deviceNo'):
            self.assertEqual(self.panel.rows[0][key],before[key])
        count=len(self.panel.mutations)
        self.cb('opconfirm:'+token)
        self.assertEqual(len(self.panel.mutations),count)

    def test_owner_and_stale_control_guards(self):
        self.b.menu(); calls=len(self.b.calls)
        self.cb('disable:1',owner=8)
        self.assertEqual(len(self.b.calls),calls)
        self.cb('disable:1',mid=999)
        self.assertFalse(self.panel.mutations)
        self.assertIsNone(self.b.dialog)
        self.assertTrue(any(m=='answerCallbackQuery' for m,_ in self.b.calls))

    def test_network_send_never_falls_back_or_duplicates(self):
        self.b.fail=[('sendRichMessage',RuntimeError('network'))]
        with self.assertRaises(RuntimeError):self.b.menu()
        self.assertEqual([m for m,_ in self.b.calls],['sendRichMessage'])
        self.assertIsNone(self.b.screen_id)
        self.assertTrue(self.b.rich_messages)

    def test_method_rejection_falls_back_once(self):
        self.b.fail=[('sendRichMessage',core.TelegramError('sendRichMessage','Not Found'))]
        self.b.menu()
        self.assertEqual([m for m,_ in self.b.calls],['sendRichMessage','sendMessage'])
        self.assertIsNotNone(self.b.screen_id)
        self.assertFalse(self.b.rich_messages)
        self.cb('listback')
        self.assertNotIn('rich_message',self.b.calls[-1][1])

    def test_parse_rejection_edits_same_message_in_classic_format(self):
        self.b.menu();mid=self.b.screen_id
        self.b.fail=[('editMessageText',core.TelegramError('editMessageText',"Bad Request: can't parse rich message"))]
        self.cb('listback')
        edits=[d for m,d in self.b.calls if m=='editMessageText']
        self.assertEqual(len(edits),2)
        self.assertIn('rich_message',edits[0]);self.assertIn('text',edits[1])
        self.assertEqual(self.b.screen_id,mid)

    def test_auth_denial_does_not_trigger_compatibility_fallback(self):
        self.b.fail=[('sendRichMessage',core.TelegramError('sendRichMessage','Forbidden: bot was blocked by the user'))]
        with self.assertRaises(RuntimeError):self.b.menu()
        self.assertEqual([m for m,_ in self.b.calls],['sendRichMessage'])

    def test_deleted_control_recovers_with_rich_message(self):
        self.b.menu();mid=self.b.screen_id
        self.b.fail=[('editMessageText',core.TelegramError('editMessageText','Bad Request: message to edit not found'))]
        self.cb('listback')
        self.assertNotEqual(self.b.screen_id,mid)
        self.assertEqual(sum(m=='sendRichMessage' for m,_ in self.b.calls),2)

    def test_restart_reuses_saved_message(self):
        self.b.menu();mid=self.b.screen_id
        restored=Capture(self.b.s,panel=self.panel,store=self.b.store)
        restored.calls=[];restored.fail=[];restored.counter=200
        restored.menu()
        self.assertEqual(restored.calls[0][0],'editMessageText')
        self.assertIn('rich_message',restored.calls[0][1])
        self.assertEqual(restored.screen_id,mid)

    def test_start_replaces_and_retires_control_message(self):
        self.b.menu();mid=self.b.screen_id
        self.b.handle({'message':{'from':{'id':7},'chat':{'id':7,'type':'private'},'text':'/start'}})
        self.assertNotEqual(self.b.screen_id,mid)
        self.assertEqual(sum(m=='sendRichMessage' for m,_ in self.b.calls),2)
        self.assertTrue(any(m=='deleteMessage' and d['message_id']==mid for m,d in self.b.calls))

    def test_documents_and_background_alerts_keep_existing_transport(self):
        self.b.menu()
        self.b.document('fixture.json','{}')
        self.b.say('Service restored')
        self.assertTrue(any(m=='sendDocument' for m,_ in self.b.calls))
        self.assertTrue(any(m=='sendMessage' for m,_ in self.b.calls))
        self.assertEqual(sum(m=='sendRichMessage' for m,_ in self.b.calls),1)

    def test_comment_is_literal_rich_text(self):
        self.b.menu();self.cb('card:1')
        message=self.last_rich()
        self.assertIn('Phone <b>literal</b>',texts(message))
        self.assertNotIn('html',message)
        self.assertTrue(message['skip_entity_detection'])
        self.assertTrue(any(b['type']=='table' for b in nodes(message['blocks'])))


class RichLayoutTests(unittest.TestCase):
    def check_layout(self,text,keys,section=''):
        rows=[[{'text':k,'callback_data':k} for k in keys[i:i+2]] for i in range(0,len(keys),2)]
        before=copy.deepcopy(rows)
        result=build_message(text,rows,section)
        self.assertEqual(rows,before)
        self.assertCountEqual([b['callback_data'] for b in controls(result)],keys)
        return result

    def test_protocol_groups_preserve_every_action(self):
        message=self.check_layout('Hysteria 2\nПорт: :443\nМаскировка: нет',
          ['protocolview','protocoledit','obfs','hopping','udp','dns','congestion','bandwidth','speedtest','versions','restart','startproto','stopproto','menu'],'protocol')
        labels=[b['summary'] for b in nodes(message['blocks']) if b['type']=='details']
        self.assertEqual(labels,['Сеть и производительность','Конфигурация и версии','Управление службой'])

    def test_client_tools_preserve_dangerous_and_navigation_actions(self):
        result=self.check_layout('Действия для client_phone:',
          ['devices:1','remark:1','reset:1','streams:1','kick:1','pause:1','unpause:1','rotate:1','delete:1','card:1'])
        self.assertTrue(any(b.get('summary')=='Удаление клиента' for b in nodes(result['blocks'])))

    def test_profiles_preserve_both_modes_native_and_back(self):
        result=self.check_layout('Формат настроек для client_phone:',
          ['config:1','split:1','native:1','card:1'])
        self.assertIn('По списку IP',[b['text'] for b in controls(result)])
        self.assertTrue(any(b.get('summary')=='Официальный клиент Hysteria' for b in nodes(result['blocks'])))

    def test_backup_navigation_and_all_copy_ids_preserved(self):
        self.check_layout('Копии настроек хранятся на сервере.',
          ['backupmake','exportclients','importclients','backup:a','backup:b','menu'],'backups')

    def test_status_data_survives_grouping(self):
        text='Сервер: 203.0.113.23 · box-988920\nUbuntu 24.04.5 LTS\nРаботает: 3 дня\nCPU: 4%\nH‑UI: доступна\nБот: работает\nHysteria: работает\nUDP 443: открыт\nКлиенты: 3\nОнлайн: 1\nСеть с запуска ОС: 4 ГБ\nПоследняя проверка с VPS: прошла\nУведомления: сбой/восстановление\nНеизвестная будущая метрика'
        result=self.check_layout(text,['status','restart','menu'],'status')
        for expected in ('203.0.113.23','Ubuntu 24.04.5 LTS','4%','сбой/восстановление','Неизвестная будущая метрика'):
            self.assertIn(expected,texts(result))
        self.assertEqual(sum(b['type']=='details' for b in nodes(result['blocks'])),2)

    def test_empty_menu_never_invents_success(self):
        message=build_message('Управление VPN. Выбери действие:',[], 'menu',settings={'server':'203.0.113.23'})
        self.assertNotIn('проверка прошла',texts(message).lower())
        self.assertNotIn('vpn работает',texts(message).lower())

    def test_callback_utf8_limit_is_enforced(self):
        with self.assertRaises(ValueError):
            self.check_layout('Форма',['я'*33])

    def test_permission_and_network_errors_are_not_fallback_candidates(self):
        for error in (RuntimeError('network'),core.TelegramError('x','Unauthorized'),core.TelegramError('x','Too Many Requests')):
            self.assertFalse(can_fallback(error))


if __name__=='__main__':unittest.main()
