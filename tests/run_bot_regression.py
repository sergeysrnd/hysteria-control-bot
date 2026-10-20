"""Run the deployed bot's navigation/restart suite against the additive WebApp button."""
import importlib.util
import os
from pathlib import Path
import sys
import types
import unittest

project = Path(__file__).resolve().parents[1]
baseline = Path(os.environ.get('BOT_BASELINE', str(project / 'bot')))
candidate = Path(os.environ.get('NAV_FILE', str(baseline / 'navigation.py')))
test_dir = project / 'tests/bot'
sys.path.insert(0, str(test_dir))
sys.path.insert(0, str(baseline))
default_bot = baseline / 'bot.py'
bot_source = Path(os.environ.get('BOT_FILE', str(default_bot if default_bot.exists() else baseline / 'bot.py')))
bot_spec = importlib.util.spec_from_file_location('bot', bot_source)
core = importlib.util.module_from_spec(bot_spec)
sys.modules['bot'] = core
bot_spec.loader.exec_module(core)
sys.modules['hui_bot'] = core
os.environ['NAV_FILE'] = str(candidate)

def load(name, path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module
    spec.loader.exec_module(module)
    return module

default_cap = baseline / 'capabilities.py'
cap_source = Path(os.environ.get('CAP_FILE', str(default_cap)))
if cap_source.exists():
    load('capabilities', cap_source)
load('navigation',candidate)
source=(test_dir/'test_navigation.py').read_text(encoding='utf-8')
# Legacy tests assumed every inline button was a callback. Preserve their
# callback assertions, while testing WebApp buttons independently below.
source=source.replace("return [x['callback_data'] for row in self.rows() for x in row]",
                      "return [x['callback_data'] for row in self.rows() for x in row if 'callback_data' in x]")
source=source.replace("x['callback_data'].startswith", "x.get('callback_data','').startswith")
source=source.replace("key['callback_data'].encode()", "key.get('callback_data','').encode()")
navigation_tests=types.ModuleType('test_navigation');navigation_tests.__file__=str(test_dir/'test_navigation.py')
sys.modules['test_navigation']=navigation_tests
exec(compile(source,str(baseline/'test_navigation.py'),'exec'),navigation_tests.__dict__)
restart=load('test_restart_controls',test_dir/'test_restart_controls.py')
recovery=load('test_start_recovery',test_dir/'test_start_recovery.py')
commands=load('test_commands',test_dir/'test_commands.py')

class MiniAppTests(navigation_tests.NavigationTests):
    def test_legacy_comment_hidden_in_bot_card_but_real_comment_preserved(self):
        self.panel.rows[0]['remark'] = 'Telegram owner bot'
        self.b.menu(); self.cb('card:1')
        self.assertNotIn('Telegram owner bot', self.b._payload['text'])
        self.assertEqual(self.panel.rows[0]['remark'], 'Telegram owner bot')
        self.panel.rows[0]['remark'] = 'Телефон мамы'
        self.cb('card:1')
        self.assertIn('Телефон мамы', self.b._payload['text'])

    def test_webapp_launch_is_https_and_has_no_callback(self):
        self.b.menu()
        launches=[x for row in self.rows() for x in row if 'web_app' in x]
        self.assertEqual(len(launches),1)
        self.assertEqual(launches[0]['web_app']['url'],'https://tgbot.batldc.ru/')
        self.assertNotIn('callback_data',launches[0])
        self.assertIn('add',self.keys());self.assertIn('check',self.keys())

    def test_restart_preserves_launch_and_classic_buttons(self):
        self.b.menu();mid=self.b.screen_id
        self.b=navigation_tests.Capture({'owner_id':7},panel=self.panel,store=self.b.store)
        self.b.calls=[];self.b.fail=[];self.b.counter=300
        self.b.menu()
        self.assertEqual(self.b.screen_id,mid)
        self.assertTrue(any('web_app' in x for row in self.rows() for x in row))
        self.cb('listback');self.cb('card:1');self.cb('profiles:1');self.cb('menu')
        self.assertFalse(any(m=='sendMessage' for m,_ in self.b.calls))

    def test_foreign_owner_cannot_trigger_menu_callbacks(self):
        self.b.menu();count=len(self.b.calls)
        self.cb('settings',owner=99)
        self.assertEqual(len(self.b.calls),count)

suite=unittest.TestSuite()
suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(navigation_tests.NavigationTests))
for cls in [restart.RestartTests,recovery.RecoveryTests,MiniAppTests,commands.CommandTests]:
    for method in cls.__dict__:
        if method.startswith('test_'):suite.addTest(cls(method))
result=unittest.TextTestRunner(verbosity=1).run(suite)
raise SystemExit(not result.wasSuccessful())
