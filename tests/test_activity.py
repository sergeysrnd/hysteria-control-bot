import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from activity import ActivityTracker
from engine import Engine

NOW = 1793253600000


class FileStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.writes = 0

    def read(self, name, default):
        path = self.directory / name
        return json.loads(path.read_text()) if path.exists() else default

    def write(self, name, value):
        self.writes += 1
        (self.directory / name).write_text(json.dumps(value))


def account(**extra):
    return dict(id=7, username='client_fixture', createTime='2026-10-01', online=False,
                conAt=0, role='user', **extra)


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = FileStore(self.tmp.name)
        self.tracker = ActivityTracker(self.store)

    def update(self, primary, backup, now=NOW):
        self.tracker.update({'primary': primary, 'backup': backup}, now)

    def test_old_panel_timestamp_is_connection_not_observed_online(self):
        a = account(); a['conAt'] = NOW - 100000
        self.update([a], [account()])
        result = self.tracker.client(a)
        self.assertEqual(result['lastConnectedAt'], a['conAt'])
        self.assertIsNone(result['lastSeenAt'])
        self.assertIs(result['online'], False)

    def test_backup_presence_counts_and_latest_connection_wins(self):
        a, b = account(), account(); a['conAt'] = NOW - 100000; b.update(conAt=NOW - 1000, online=True)
        self.update([a], [b])
        result = self.tracker.client(a)
        self.assertEqual((result['online'], result['lastSeenAt'], result['lastConnectedAt']), (True, NOW, NOW - 1000))

    def test_last_seen_survives_offline_and_process_restart(self):
        a = account(); a['online'] = True
        self.update([a], [])
        self.tracker = ActivityTracker(self.store)
        a['online'] = False
        self.update([a], [], NOW + 30000)
        self.assertEqual(self.tracker.client(a)['lastSeenAt'], NOW)
        self.assertIs(self.tracker.client(a)['online'], False)

    def test_a_new_short_connection_is_not_lost_between_samples(self):
        a = account(); a['online'] = True
        self.update([a], [])
        a.update(online=False, conAt=NOW + 15000)
        self.update([a], [], NOW + 30000)
        result = self.tracker.client(a)
        self.assertEqual(result['lastSeenAt'], NOW)
        self.assertEqual(result['lastConnectedAt'], NOW + 15000)

    def test_failed_node_does_not_mark_offline_or_remove_history(self):
        a, b = account(), account(); b['online'] = True
        self.update([a], [b])
        self.update([a], None, NOW + 30000)
        result = self.tracker.client(a)
        self.assertIsNone(result['online'])
        self.assertFalse(result['complete'])
        self.assertEqual(result['lastSeenAt'], NOW)
        a['online'] = True
        self.update([a], None, NOW + 60000)
        self.assertIs(self.tracker.client(a)['online'], True)

    def test_no_connection_and_unknown_connection_are_distinct(self):
        a = account()
        self.update([a], [])
        self.assertEqual((self.tracker.client(a)['online'], self.tracker.client(a)['lastConnectedAt']), (False, None))
        self.update([a], None)
        self.assertIsNone(self.tracker.client(a)['online'])

    def test_invalid_or_seconds_timestamps_are_not_1970_or_future(self):
        for value in [None, 0, -1, True, '1793253600000', NOW // 1000, float('nan'), float('inf'), NOW + 900000]:
            a = account(); a['conAt'] = value
            self.update([a], [])
            self.assertIsNone(self.tracker.client(a)['lastConnectedAt'], repr(value))

    def test_recreated_account_does_not_inherit_observed_history(self):
        a = account(); a['online'] = True
        self.update([a], [])
        a.update(online=False, createTime='2026-10-29')
        self.update([a], [], NOW + 30000)
        self.assertIsNone(self.tracker.client(a)['lastSeenAt'])

    def test_confirmed_deletion_prunes_only_the_available_node(self):
        a = account(); a['online'] = True
        self.update([a], [a])
        self.update([], None, NOW + 30000)
        self.assertEqual(self.tracker.nodes['primary'], {})
        self.assertTrue(self.tracker.nodes['backup'])
        self.update([], [], NOW + 60000)
        self.assertEqual(self.tracker.nodes, {'primary': {}, 'backup': {}})

    def test_no_unnecessary_writes_and_no_private_account_data(self):
        a = account(); a.update(conAt=NOW - 1000, conPass='never-persist-this')
        before = copy.deepcopy(a)
        self.update([a], [])
        self.update([a], [], NOW + 30000)
        self.assertEqual(self.store.writes, 1)
        self.assertEqual(a, before)
        self.assertNotIn('never-persist-this', (self.store.directory / ActivityTracker.FILE).read_text())

    def test_snapshot_updates_cached_client_activity_when_primary_fails(self):
        a = account(); a['online'] = True
        self.update([a], [])
        class Panel:
            def request(self, *args): raise OSError('unavailable')
            def accounts(self): raise OSError('unavailable')
        engine = Engine.__new__(Engine)
        engine.s = {'server':'192.0.2.10','replica':{'server':'192.0.2.20'}}
        engine.panels = {'primary':Panel(),'backup':Panel()}
        engine.probes = {}; engine.store = self.store; engine.activity = self.tracker
        engine.client_rows = [a]
        with patch('engine.time.time', return_value=(NOW + 30000) / 1000):
            snapshot = engine.snapshot()
        self.assertFalse(snapshot['clientsAvailable'])
        self.assertIsNone(snapshot['clients'][0]['activity']['online'])
        self.assertEqual(snapshot['clients'][0]['activity']['lastSeenAt'], NOW)


if __name__ == '__main__':
    unittest.main()
