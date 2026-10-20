"""Exercise the bot's real /add and confirmation routes without network calls."""
import copy
import importlib.util
import os
from pathlib import Path
import time
import unittest

root = Path(__file__).resolve().parents[1]
source = Path(os.environ.get('BOT_FILE', str(root / 'bot/bot.py')))
spec = importlib.util.spec_from_file_location('candidate_bot', source)
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)


class Panel:
    def __init__(self):
        self.rows = []
        self.saves = []

    def accounts(self):
        return copy.deepcopy(self.rows)

    def request(self, path, data=None):
        assert path == '/account/saveAccount', path
        self.saves.append(copy.deepcopy(data))
        self.rows.append(dict(data, id=len(self.rows) + 1, role='user'))


class CreationTests(unittest.TestCase):
    def setUp(self):
        self.panel = Panel()
        self.bot = core.Bot({'owner_id': 7}, panel=self.panel)
        self.bot.say = lambda *a: None
        self.bot.issue = lambda *a: None
        self.bot.telegram = lambda *a, **kw: {}
        self.message = {'from': {'id': 7}, 'chat': {'id': 7, 'type': 'private'}}

    def test_unlimited_command_has_no_automatic_comment(self):
        self.bot.handle({'message': dict(self.message, text='/add phone')})
        saved = self.panel.saves[0]
        self.assertEqual(saved.get('remark', ''), '')
        self.assertEqual(saved['quota'], -1)
        self.assertEqual(saved['expireTime'], core.NO_EXPIRY)

    def test_limited_command_has_no_automatic_comment(self):
        self.bot.handle({'message': dict(self.message, text='/add laptop 30 50')})
        saved = self.panel.saves[0]
        self.assertEqual(saved.get('remark', ''), '')
        self.assertEqual(saved['quota'], 50 * 1024 ** 3)
        self.assertGreater(saved['expireTime'], time.time() * 1000)

    def test_confirmation_button_has_no_automatic_comment(self):
        self.bot.dialog = {'kind': 'add', 'step': 'create', 'name': 'tablet',
                           'days': 0, 'gb': 0, 'token': 'fixture', 'until': time.time() + 60}
        self.bot.callback({'id': 'fixture', 'from': {'id': 7},
                           'message': self.message, 'data': 'create:fixture'})
        self.assertEqual(self.panel.saves[0].get('remark', ''), '')


if __name__ == '__main__':
    unittest.main()
