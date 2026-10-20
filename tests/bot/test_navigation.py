import copy, json, pathlib, tempfile, time, unittest, sys
sys.path.insert(0,str(pathlib.Path(__file__).parent))
try: import hui_bot as core
except ImportError: import bot as core
from capabilities import extend_bot
from navigation import enhance_bot
from operations import Store

class Panel:
    def __init__(self):
        self.rows=[{'id':i+1,'username':('client_match_%02d'%i if i<12 else 'client_other_%02d'%i),'role':'user','deleted':int(i==13),'quota':-1,'expireTime':core.NO_EXPIRY if i!=14 else 1,'download':123,'upload':45,'deviceNo':3,'device':0,'kickUtilTime':0,'remark':'','online':i<2} for i in range(22)]
        self.mutations=[]
    def accounts(self): return copy.deepcopy(self.rows)
    def request(self,path,data=None,**kwargs):
        self.mutations.append((path,copy.deepcopy(data)))
        if path=='/account/updateAccount':
            a=next(a for a in self.rows if a['id']==data['id']); a.update(data); return {}
        if path=='/account/releaseKickAccount': return {}
        raise AssertionError('Unexpected API '+path)

class Capture(enhance_bot(extend_bot(core.AdminBot,core.UserError,core.NO_EXPIRY),core.UserError,core.NO_EXPIRY)):
    def telegram(self,method,data,raw=False):
        self.calls.append((method,copy.deepcopy(data)))
        if self.fail:
            failure=self.fail.pop(0)
            if failure: raise failure
        if method=='sendMessage': self.counter+=1; return {'message_id':self.counter}
        if method=='editMessageText': return {'message_id':data['message_id']}
        return {}

class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.panel=Panel()
        self.b=Capture({'owner_id':7},panel=self.panel,store=Store(self.temp.name)); self.b.calls=[]; self.b.fail=[]; self.b.counter=100
    def tearDown(self): self.b.store.db.close(); self.temp.cleanup()
    def cb(self,data,mid=None,owner=7):
        self.b.callback({'id':'fixture','from':{'id':owner},'message':{'message_id':mid or self.b.screen_id,'chat':{'id':7,'type':'private'}},'data':data})
    def rows(self): return self.b._payload['reply_markup']['inline_keyboard']
    def keys(self): return [x['callback_data'] for row in self.rows() for x in row]
    def test_single_message_navigation(self):
        self.b.menu(); self.cb('listback'); self.cb('card:1'); self.cb('profiles:1'); self.cb('card:1'); self.cb('menu')
        self.assertEqual(sum(method=='sendMessage' for method,_ in self.b.calls),1)
        self.assertGreaterEqual(sum(method=='editMessageText' for method,_ in self.b.calls),5)
        self.assertEqual(len(self.keys()),6); self.assertEqual(self.keys().count('check'),1)
    def test_search_pagination_and_back(self):
        self.b.menu(); self.cb('search'); self.b._interaction=True; self.b.dialog_input('match'); self.b._interaction=False
        self.cb('navpage:1'); self.assertIn('12',self.b._payload['text'])
        labels=[x['text'] for row in self.rows() for x in row if x['callback_data'].startswith('card:')]
        self.assertEqual(len(labels),4); self.assertTrue(all('match' in x for x in labels))
        self.cb('card:10'); self.cb('listback'); self.assertEqual(self.b.list_context,{'page':1,'mode':'search:match'})
    def test_filter_and_clamp_after_removal(self):
        self.b.menu(); self.cb('filter:disabled:0'); self.cb('card:14'); self.cb('listback'); self.assertEqual(self.b.list_context['mode'],'disabled')
        self.b.clients(2,'all'); self.panel.rows=self.panel.rows[:3]; self.b.clients(); self.assertEqual(self.b.list_context['page'],0)
    def test_separate_quota_preserves_expiry_password_and_counts(self):
        self.b.menu(); self.cb('editgb:1'); before=copy.deepcopy(self.panel.rows[0]); self.assertEqual(self.b.dialog['step'],'gb')
        self.b._interaction=True; self.b.dialog_input('5'); self.b._interaction=False
        token=next(iter(self.b.pending)); self.cb('opconfirm:'+token); after=self.panel.rows[0]
        self.assertEqual(after['quota'],5*1024**3)
        for key in ('expireTime','download','upload','username'): self.assertEqual(before[key],after[key])
        count=len(self.panel.mutations); self.cb('opconfirm:'+token); self.assertEqual(len(self.panel.mutations),count)
        self.assertFalse(any(x.startswith('opconfirm:') for x in self.keys()))
    def test_separate_days_no_quota_step(self):
        self.b.menu(); self.cb('editdays:1'); self.b._interaction=True; self.b.dialog_input('30'); self.b._interaction=False
        pending=next(iter(self.b.pending.values())); self.assertEqual(set(pending['changes']),{'expireTime'})
        self.assertIsNone(self.b.dialog)
    def test_unlimited_no_extend_and_status_labels(self):
        self.b.menu(); self.cb('card:1'); self.assertFalse(any(k.startswith('extend:') for k in self.keys()))
        self.assertIn('editdays:1',self.keys()); self.assertIn('editgb:1',self.keys())
        self.b.clients(1,'all'); self.assertIn('отключён',str(self.rows())); self.assertIn('срок истёк',str(self.rows()))
    def test_document_and_alert_separate_but_result_inline(self):
        self.b.menu(); self.b._interaction=True; self.b.say('Сохранено'); self.b.document('profile.json','{}'); self.b._interaction=False
        self.assertEqual(sum(method=='sendMessage' for method,_ in self.b.calls),1)
        self.assertTrue(any(method=='sendDocument' for method,_ in self.b.calls))
        self.b.say('Сбой сервера'); self.assertEqual(sum(method=='sendMessage' for method,_ in self.b.calls),2)
    def test_deleted_message_recovery(self):
        self.b.menu(); old=self.b.screen_id; self.b.fail=[core.TelegramError('editMessageText','Bad Request: message to edit not found')]
        self.b.clients(); self.assertNotEqual(self.b.screen_id,old)
        self.assertEqual(sum(method=='sendMessage' for method,_ in self.b.calls),2)
    def test_network_failure_does_not_duplicate_message(self):
        self.b.menu(); self.b.fail=[RuntimeError('network')]
        with self.assertRaises(RuntimeError): self.b.clients()
        self.assertEqual(sum(method=='sendMessage' for method,_ in self.b.calls),1)
    def test_unchanged_message_and_restart(self):
        self.b.menu(); self.b._payload=None; self.b.fail=[core.TelegramError('editMessageText','Bad Request: message is not modified')]; self.b.menu()
        self.assertEqual(sum(method=='sendMessage' for method,_ in self.b.calls),1)
        restored=Capture({'owner_id':7},panel=self.panel,store=self.b.store); restored.calls=[]; restored.fail=[]; restored.counter=200
        restored.menu(); self.assertEqual(restored.calls[0][0],'editMessageText'); self.assertEqual(restored.screen_id,self.b.screen_id)
    def test_stale_screen_and_owner_protection(self):
        self.b.menu(); self.cb('editgb:1',mid=999); self.assertIsNone(self.b.dialog)
        before=len(self.b.calls); self.cb('settings',owner=8); self.assertEqual(len(self.b.calls),before)
    def test_settings_main_and_callback_sizes(self):
        self.b.menu(); self.cb('settings'); self.assertNotIn('check',self.keys()); self.assertIn('protocol',self.keys()); self.assertIn('menu',self.keys())
        for _,data in self.b.calls:
            if isinstance(data,dict):
                for row in data.get('reply_markup',{}).get('inline_keyboard',[]):
                    for key in row: self.assertLessEqual(len(key['callback_data'].encode()),64)

    def test_start_replaces_the_single_control_message(self):
        self.b.menu(); old=self.b.screen_id
        self.b.handle({'message':{'from':{'id':7},'chat':{'id':7,'type':'private'},'text':'/start'}})
        self.assertNotEqual(old,self.b.screen_id)
        retired=[data for method,data in self.b.calls if method=='deleteMessage']
        self.assertEqual(retired[-1]['message_id'],old)
        self.assertEqual(sum(method=='sendMessage' for method,_ in self.b.calls),2)

    def test_cancel_returns_to_client_and_expired_dialog_no_change(self):
        self.b.menu(); self.cb('editdays:1'); self.b.dialog['until']=0
        with self.assertRaises(core.UserError): self.b.dialog_input('30')
        self.assertFalse(self.panel.mutations)
        self.b.handle({'message':{'from':{'id':7},'chat':{'id':7,'type':'private'},'text':'/cancel'}})
        self.assertIn('client_match_00',self.b._payload['text']); self.assertIsNone(self.b.dialog)

    def test_command_message_is_not_rejected_as_old_keyboard(self):
        self.b.menu()
        self.b.handle({'message':{'message_id':999,'from':{'id':7},'chat':{'id':7,'type':'private'},'text':'/help'}})
        self.assertIn('Расширенные функции',self.b._payload['text'])

    def test_quick_unlimited_creation_confirmation_and_stale_button(self):
        self.b.menu(); self.cb('add'); self.b.dialog_input('ivan'); token=self.b.dialog['token']
        self.assertIn('quickcreate:'+token,self.keys())
        self.cb('quickcreate:'+token); self.assertEqual(self.b.dialog['days'],0); self.assertEqual(self.b.dialog['gb'],0)
        self.assertIn('create:'+token,self.keys()); self.assertFalse(self.panel.mutations)
        self.cb('menu'); self.cb('quickcreate:'+token); self.assertIsNone(self.b.dialog); self.assertFalse(self.panel.mutations)

    def test_creation_offers_profile_instead_of_unrequested_full_file(self):
        self.b.menu(); self.b._creating=True; self.b.issue(self.panel.rows[0]); self.b._creating=False
        self.assertIn('split:1',self.keys()); self.assertIn('config:1',self.keys())
        self.assertFalse(any(method=='sendDocument' for method,_ in self.b.calls))

if __name__=='__main__': unittest.main(verbosity=2)
