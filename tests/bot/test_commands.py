import importlib.util,sys,unittest,os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
spec=importlib.util.spec_from_file_location('navigation',os.environ.get('NAV_FILE',str(Path(__file__).resolve().parents[2]/'bot/navigation.py')))
module=importlib.util.module_from_spec(spec);sys.modules['navigation']=module;spec.loader.exec_module(module)
from test_navigation import NavigationTests

class CommandTests(NavigationTests):
    def send(self,text):
        self.b.handle({'message':{'text':text,'from':{'id':7},'chat':{'id':7,'type':'private'}}})
    def test_add_opens_name_dialog(self):
        self.send('/add'); self.assertEqual(self.b.dialog['step'],'name')
    def test_config_opens_paginated_picker(self):
        self.send('/config');self.assertIn('profiles:1',self.keys());self.assertIn('pick:profiles:1',self.keys())
        self.cb('pick:profiles:1');self.assertIn('pick:profiles:0',self.keys())
    def test_disable_requires_selection_and_confirmation(self):
        self.send('/disable');self.assertIn('disable:1',self.keys());self.assertNotIn('disable:14',self.keys())
        self.assertFalse(self.panel.mutations)
        self.cb('disable:1');self.assertFalse(self.panel.mutations)
        self.assertTrue(any(k.startswith('opconfirm:') for k in self.keys()))
    def test_menu_alias(self):
        self.send('/menu');self.assertIn('add',self.keys())
    def test_bot_mention_without_args(self):
        self.send('/add@fixturebot');self.assertEqual(self.b.dialog['step'],'name')
    def test_unauthorized_command_ignored(self):
        self.b.handle({'message':{'text':'/add','from':{'id':8},'chat':{'id':8,'type':'private'}}})
        self.assertIsNone(self.b.dialog);self.assertEqual(self.b.calls,[])

if __name__=='__main__':unittest.main()
