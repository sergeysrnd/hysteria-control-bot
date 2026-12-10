"""Real HTTP responses for mobile metadata probes, retries and resumed downloads."""
import hashlib
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'backend')]
from app import Handler, Jobs, ThreadingHTTPServer


class ResumeDownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.jobs = Jobs(self.tmp.name, lambda: None)
        self.content = json.dumps({'rules': ['192.0.2.0/24'] * 5000, 'comment': 'Проверка полного файла'}, ensure_ascii=False).encode()
        self.ticket = 'a' * 43
        self.jobs.files[self.ticket] = {'name': 'profile.json', 'content': self.content, 'expires': time.time()+120, 'uses': 0}
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.jobs = self.jobs
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown(); self.server.server_close()
        self.jobs.db.close(); self.tmp.cleanup()

    def request(self, method='GET', headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        c.request(method, '/api/download/'+self.ticket+'/profile.json', headers=headers or {})
        r = c.getresponse(); body=r.read(); result=(r.status, dict(r.getheaders()), body); c.close()
        return result

    def test_resumed_parts_reconstruct_the_complete_json(self):
        first = self.request(headers={'Range': 'bytes=0-65535'})
        last = self.request(headers={'Range': 'bytes=65536-'})
        self.assertEqual((first[0], last[0]), (206, 206))
        self.assertEqual(first[1]['Content-Range'], f'bytes 0-65535/{len(self.content)}')
        self.assertEqual(len(first[2]), 65536)
        self.assertEqual(last[1]['Content-Range'], f'bytes 65536-{len(self.content)-1}/{len(self.content)}')
        body=first[2]+last[2]
        self.assertEqual(hashlib.sha256(body).digest(), hashlib.sha256(self.content).digest())
        json.loads(body)

    def test_metadata_and_retries_do_not_consume_a_valid_link(self):
        for _ in range(4):
            self.assertEqual(self.request('HEAD')[0], 200)
            self.assertEqual(self.request()[0], 200)
        self.jobs.files[self.ticket]['expires'] = 1
        self.assertEqual(self.request()[0], 410)

    def test_suffix_head_and_unsatisfiable_ranges(self):
        status,h,body=self.request(headers={'Range':'bytes=-20'})
        self.assertEqual((status,body),(206,self.content[-20:]))
        status,h,body=self.request('HEAD',{'Range':'bytes=0-19'})
        self.assertEqual((status,body),(206,b''));self.assertEqual(h['Content-Length'],'20')
        status,h,body=self.request(headers={'Range':f'bytes={len(self.content)}-'})
        self.assertEqual(status,416);self.assertEqual(h['Content-Range'],f'bytes */{len(self.content)}')


if __name__ == '__main__':unittest.main()
