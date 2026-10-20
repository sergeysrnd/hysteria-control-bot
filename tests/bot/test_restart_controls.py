import importlib.util,os,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'bot'))
import bot as core
sys.modules['hui_bot']=core
spec=importlib.util.spec_from_file_location('navigation',os.environ.get('NAV_FILE',str(Path(__file__).resolve().parents[2]/'bot/navigation.py')))
nav=importlib.util.module_from_spec(spec);sys.modules['navigation']=nav;spec.loader.exec_module(nav)
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_navigation import NavigationTests,Capture

class RestartTests(NavigationTests):
    def restart(self):
        self.b=Capture({'owner_id':7},panel=self.panel,store=self.b.store)
        self.b.calls=[];self.b.fail=[];self.b.counter=300
    def test_persisted_menu_buttons_after_restart(self):
        self.b.menu();mid=self.b.screen_id;self.restart();self.assertEqual(self.b.screen_id,mid)
        self.cb('listback');self.cb('card:1');self.cb('profiles:1');self.cb('menu')
        self.cb('add');self.assertEqual(self.b.dialog['step'],'name');self.cb('menu')
        self.cb('settings');self.assertIn('protocol',self.keys());self.cb('menu');self.cb('help');self.cb('menu')
        self.assertEqual(self.b.screen_id,mid)
        self.assertFalse(any(method=='sendMessage' for method,_ in self.b.calls))
    def test_expired_stale_callback_does_not_block_next_start(self):
        self.b.menu();self.restart()
        self.b.fail=[core.TelegramError('answerCallbackQuery','Bad Request: query is too old and response timeout expired or query ID is invalid')]
        self.cb('settings',mid=999)
        self.b.handle({'message':{'text':'/start','from':{'id':7},'chat':{'id':7,'type':'private'}}})
        self.assertIn('add',self.keys())
    def test_old_client_confirmation_cannot_execute_after_restart(self):
        self.b.menu();self.cb('disable:1');token=next(iter(self.b.pending));self.restart()
        self.cb('opconfirm:'+token)
        self.assertFalse(self.panel.mutations);self.assertFalse(self.b.pending)
        self.cb('menu');self.assertIn('add',self.keys())
    def test_old_add_confirmation_cannot_create_after_restart(self):
        self.b.menu();self.cb('add');self.b.dialog_input('fixture');token=self.b.dialog['token']
        self.cb('quickcreate:'+token);self.restart();self.cb('create:'+token)
        self.assertFalse(self.panel.mutations);self.assertIsNone(self.b.dialog)
        self.cb('menu');self.assertIn('add',self.keys())

if __name__=='__main__':unittest.main()
