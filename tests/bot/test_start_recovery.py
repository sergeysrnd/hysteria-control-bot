import importlib.util,os,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'bot'))
import bot as core
sys.modules['hui_bot']=core
spec=importlib.util.spec_from_file_location('navigation',os.environ.get('NAV_FILE',str(Path(__file__).resolve().parents[2]/'bot/navigation.py')))
navigation=importlib.util.module_from_spec(spec);sys.modules['navigation']=navigation;spec.loader.exec_module(navigation)
sys.path.insert(0,str(Path(__file__).resolve().parent))
if os.environ.get('NAV_TEST_FILE'):
    testspec=importlib.util.spec_from_file_location('test_navigation',os.environ['NAV_TEST_FILE'])
    tests=importlib.util.module_from_spec(testspec);sys.modules['test_navigation']=tests;testspec.loader.exec_module(tests)
from test_navigation import NavigationTests

class RecoveryTests(NavigationTests):
    def start(self):
        self.b.handle({'message':{'text':'/start','from':{'id':7},'chat':{'id':7,'type':'private'}}})
    def test_start_recovers_invalid_saved_message(self):
        self.b.screen_id=999
        self.b.fail=[None,core.TelegramError('deleteMessage','Bad Request: MESSAGE_ID_INVALID'),core.TelegramError('editMessageReplyMarkup','Bad Request: MESSAGE_ID_INVALID')]
        self.start()
        self.assertNotEqual(self.b.screen_id,999)
        self.assertEqual(sum(m=='sendMessage' for m,_ in self.b.calls),1)
        self.assertIn('add',self.keys())
    def test_start_replaces_current_screen_and_retires_old(self):
        self.b.menu();mid=self.b.screen_id;self.start();self.start()
        self.assertNotEqual(self.b.screen_id,mid)
        self.assertEqual(sum(m=='sendMessage' for m,_ in self.b.calls),3)
        self.assertEqual(sum(m=='deleteMessage' for m,_ in self.b.calls),2)
    def test_start_after_restart_replaces_current_screen(self):
        self.b.menu()
        self.b._payload=None
        self.start()
        self.assertEqual(sum(m=='sendMessage' for m,_ in self.b.calls),2)
    def test_start_cancels_dialog_and_pending(self):
        self.b.menu();self.cb('add');self.start()
        self.assertIsNone(self.b.dialog);self.assertFalse(self.b.pending)

if __name__=='__main__':unittest.main()
