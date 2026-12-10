import copy
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from auth import AuthError, Sessions, validate_init_data
from app import Jobs, Handler, ThreadingHTTPServer, ORIGIN, BusyError
from engine import Engine, revision, public_client

TOKEN = '123:fixture-only-token'


def signed(user=7, age=0, fields=None):
    data = {'auth_date': str(int(time.time()) - age), 'query_id': 'qa', 'user': json.dumps({'id':user, 'first_name':'QA'})}
    data.update(fields or {})
    check = '\n'.join(k+'='+data[k] for k in sorted(data))
    secret = hmac.new(b'WebAppData', TOKEN.encode(), hashlib.sha256).digest()
    data['hash'] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(data)


class AuthTests(unittest.TestCase):
    def test_correct_owner_and_signature(self):
        self.assertEqual(validate_init_data(signed(), TOKEN, 7)['id'], 7)

    def test_new_signature_field_is_part_of_hmac_payload(self):
        self.assertEqual(validate_init_data(signed(fields={'signature':'telegram-ed25519-value'}), TOKEN, 7)['id'], 7)

    def test_forged_owner_tampered_signature_expired_and_future(self):
        for raw in [signed(8),signed(age=3601),signed(age=-120),signed().replace('auth_date=', 'auth_date=1'), 'user=x', signed()+'&hash=other', signed()+'&user=other']:
            with self.subTest(raw=raw[:10]), self.assertRaises(AuthError):
                validate_init_data(raw, TOKEN, 7)

    def test_empty_malformed_and_oversized(self):
        for raw in [None, {}, '', 'x'*17000, 'foo', 'hash='+'0'*64]:
            with self.assertRaises(AuthError):validate_init_data(raw,TOKEN,7)

    def test_sessions_expire_and_do_not_survive_restart(self):
        sessions = Sessions(TOKEN,7)
        token = sessions.issue(signed())['token']
        self.assertEqual(sessions.require('Bearer '+token)['user']['id'],7)
        with self.assertRaises(AuthError):Sessions(TOKEN,7).require('Bearer '+token)
        sessions.sessions[token]['expires'] = 1
        with self.assertRaises(AuthError):sessions.require('Bearer '+token)


class FakeEngine:
    UserError = ValueError
    def snapshot(self):return {'nodes':[], 'clients':[], 'checked':time.time()}
    def bot_history(self):return []
    def execute(self, action, data, progress):
        progress('Шаг 1',0,2)
        if action == 'disable':raise ValueError('Операция на основном узле выполнена. На резервном результат не подтверждён; проверь состояние.')
        if action == 'download':return {'message':'Профиль готов','_file':('fixture.json',b'{"test":true}')}
        return {'message':'Готово'}


class JobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.jobs = Jobs(self.tmp.name, FakeEngine)
        self.jobs.engine = FakeEngine()
    def tearDown(self):
        self.jobs.db.close();self.tmp.cleanup()
    def test_double_tap_is_one_job_and_different_payload_conflicts(self):
        one = self.jobs.enqueue('create', {'name':'test'}, 'same-key-123456789')
        two = self.jobs.enqueue('create', {'name':'test'}, 'same-key-123456789')
        self.assertEqual(one['id'],two['id']);self.assertEqual(self.jobs.queue.qsize(),1)
        with self.assertRaises(BusyError):self.jobs.enqueue('create',{'name':'other'},'same-key-123456789')
    def test_only_one_operation_can_run(self):
        self.jobs.enqueue('probe',{},'probe-key-123456789')
        with self.assertRaises(BusyError):self.jobs.enqueue('restart',{},'restart-key-123456789')
    def test_restart_marks_uncertain_job_and_never_replays_it(self):
        job=self.jobs.enqueue('create',{},'create-key-123456789')
        other=Jobs(self.tmp.name, FakeEngine)
        self.assertEqual(other.snapshot()['jobs'][0]['status'],'interrupted')
        self.assertTrue(other.queue.empty());other.db.close()
    def test_partial_failure_is_not_success(self):
        j=self.jobs.enqueue('disable',{},'disable-key-123456789')
        self.jobs.run_one(j['id'],{})
        self.assertEqual(self.jobs.snapshot()['jobs'][0]['status'],'partial')
    def test_download_scoped_expiring_and_not_persisted(self):
        j=self.jobs.enqueue('download',{},'download-key-123456789');self.jobs.run_one(j['id'],{})
        result=self.jobs.snapshot()['jobs'][0]['result'];token=result['download']['url'].split('/api/download/',1)[1].split('/')[0]
        self.assertEqual(result['download']['expires'],self.jobs.files[token]['expires'])
        self.assertEqual(self.jobs.file(token)[1],b'{"test":true}')
        persisted=self.jobs.db.execute('SELECT payload FROM jobs').fetchone()[0]
        self.assertNotIn(token,persisted);self.assertNotIn('result',json.loads(persisted))
        self.jobs.files[token]['expires']=1;self.assertIsNone(self.jobs.file(token))
    def test_action_allowlist(self):
        for action in ['shell','/config/updateConfigs','arbitrary']:
            with self.assertRaises(ValueError):self.jobs.enqueue(action,{},'invalid-key-123456789')


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory();cls.jobs=Jobs(cls.tmp.name,FakeEngine)
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        cls.server.jobs=cls.jobs;cls.server.sessions=Sessions(TOKEN,7)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.jobs.db.close();cls.tmp.cleanup()
    def request(self,path,method='GET',body=None,headers=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
        raw=None if body is None else json.dumps(body)
        conn.request(method,path,body=raw,headers=headers or {})
        r=conn.getresponse();value=json.loads(r.read());headers=dict(r.getheaders());conn.close()
        return r.status,value,headers
    def test_anonymous_cannot_read_or_mutate_and_health_is_generic(self):
        self.assertEqual(self.request('/api/state')[0],401)
        self.assertEqual(self.request('/api/jobs','POST',{'action':'create'})[0],401)
        status,data,_=self.request('/api/health');self.assertEqual((status,data),(200,{'ok':True,'serverScopes':True}))
    def test_signed_owner_can_read_state_and_wrong_origin_rejected(self):
        status,session,_=self.request('/api/session','POST',{'initData':signed()},{'Origin':ORIGIN})
        self.assertEqual(status,200)
        status,state,h=self.request('/api/state',headers={'Authorization':'Bearer '+session['token']})
        self.assertEqual(status,200);self.assertEqual(h['Cache-Control'],'no-store')
        self.assertEqual(self.request('/api/session','POST',{'initData':signed()},{'Origin':'https://evil.invalid'})[0],403)
    def test_non_owner_cannot_login(self):
        self.assertEqual(self.request('/api/session','POST',{'initData':signed(99)})[0],401)
    def test_unknown_download_not_found_or_gone(self):
        self.assertEqual(self.request('/api/download/not-valid')[0],404)
        self.assertEqual(self.request('/api/download/'+'a'*43)[0],410)
    def test_first_download_has_named_json_url_and_telegram_headers(self):
        self.jobs.engine=FakeEngine()
        job=self.jobs.enqueue('download',{},'named-first-download-12345')
        self.jobs.run_one(job['id'],{})
        result=next(j for j in self.jobs.snapshot()['jobs'] if j['id']==job['id'])['result']['download']
        path=urllib.parse.urlsplit(result['url']).path
        self.assertTrue(path.endswith('/fixture.json'),'Download URL itself must retain the .json filename')
        for method in ['HEAD','HEAD','HEAD','HEAD','GET']:
            conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
            conn.request(method,path)
            response=conn.getresponse();body=response.read()
            self.assertEqual(response.status,200)
            self.assertEqual(response.getheader('Content-Disposition'),'attachment; filename="fixture.json"')
            self.assertEqual(response.getheader('Content-Type'),'application/json; charset=utf-8')
            self.assertEqual(response.getheader('Access-Control-Allow-Origin'),'https://web.telegram.org')
            self.assertEqual(response.getheader('Access-Control-Expose-Headers'),'Content-Disposition')
            self.assertEqual(body,b'' if method=='HEAD' else b'{"test":true}')
            conn.close()
        self.assertIsNone(self.request('/api/state')[2].get('Access-Control-Allow-Origin'))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.a={'id':1,'role':'user','username':'client_qa','deleted':0,'quota':-1,'download':100,'upload':200,
                'expireTime':253370736000000,'deviceNo':3,'remark':'test','kickUtilTime':0,'secret':'must-not-leak'}
        self.calls=[]
        owner=self
        class Panel:
            def accounts(self):return [copy.deepcopy(owner.a)]
            def request(self,path,data):
                owner.calls.append((path,data));owner.a.update({k:v for k,v in data.items() if k!='id'})
        self.engine=Engine.__new__(Engine);self.engine.UserError=ValueError;self.engine.NO_EXPIRY=253370736000000
        self.engine.primary=self.engine.panel=Panel()
        self.engine.s={}
        self.engine.panels={'primary':self.engine.primary}
        self.a.update(scope='primary',homeNode='primary',nodes=['primary'])
    def test_no_secret_fields_leak(self):
        self.assertNotIn('secret', public_client(self.a));self.assertNotIn('role',public_client(self.a))
    def test_revisions_ignore_counters_but_detect_settings_changes(self):
        before=revision(self.a);self.a['upload']+=999;self.assertEqual(before,revision(self.a))
        self.a['quota']=1024;self.assertNotEqual(before,revision(self.a))
    def test_stale_and_missing_revisions_do_not_mutate(self):
        for rev in ['', 'stale']:
            with self.assertRaises(ValueError):self.engine.execute('edit',{'id':1,'revision':rev,'gb':3,'confirm':True},lambda *a:None)
        self.assertEqual(self.calls,[])
    def test_unlimited_edit_preserves_password_and_usage(self):
        self.engine.execute('edit',{'id':1,'revision':revision(self.a),'days':0,'gb':0,'devices':5,'confirm':True},lambda *a:None)
        self.assertEqual(self.a['quota'],-1);self.assertEqual(self.a['expireTime'],253370736000000)
        self.assertEqual((self.a['upload'],self.a['download']),(200,100))
        self.assertNotIn('conPass',self.calls[0][1]);self.assertEqual(self.a['deviceNo'],5)
    def test_no_confirmation_no_change(self):
        with self.assertRaises(ValueError):self.engine.execute('delete',{'id':1,'revision':revision(self.a)},lambda *a:None)
        self.assertEqual(self.calls,[])
    def test_negative_or_fractional_quota_rejected(self):
        for value in [-1,1.5,True,'10']:
            with self.assertRaises(ValueError):self.engine.execute('edit',{'id':1,'revision':revision(self.a),'gb':value,'confirm':True},lambda *a:None)
    def test_hui_comment_limit_checked_before_request(self):
        with self.assertRaisesRegex(ValueError,'32'):
            self.engine.execute('edit',{'id':1,'revision':revision(self.a),'remark':'x'*33,'confirm':True},lambda *a:None)
        self.assertEqual(self.calls,[])
    def test_comment_only_edit_preserves_exact_expiry_quota_and_device_limit(self):
        self.a.update(expireTime=1794000123456,quota=25*1024**3,deviceNo=5)
        before=copy.deepcopy(self.a)
        self.engine.execute('edit',{'id':1,'revision':revision(self.a),'remark':'Updated','confirm':True},lambda *args:None)
        self.assertEqual(self.calls[0][1],{'id':1,'remark':'Updated'})
        for key in ['expireTime','quota','deviceNo','upload','download']:
            self.assertEqual(self.a[key],before[key])


class ServerControlTests(unittest.TestCase):
    def setUp(self):
        class Panel:
            def __init__(self):self.values=[];self.running=True;self.fail_stop=False
            def request(self,path,data=None):
                if path=='/monitor/monitorHysteria2':return {'running':self.running}
                value=data['configUpdateDtos'][0]['value'];self.values.append(value)
                if value=='0' and self.fail_stop:raise ValueError('Stop response uncertain')
                self.running=value=='1'
        class Store:
            def write(self,*args):pass
        self.primary,self.backup=Panel(),Panel()
        self.engine=Engine.__new__(Engine);self.engine.UserError=ValueError
        self.engine.panels={'primary':self.primary,'backup':self.backup}
        self.engine.panel=self.primary;self.engine.probes={'primary':{'ok':True},'backup':{'ok':True}};self.engine.store=Store()
    def test_backup_restart_does_not_touch_primary(self):
        self.engine.execute('restart',{'node':'backup','confirm':True},lambda *args:None)
        self.assertEqual(self.primary.values,[]);self.assertEqual(self.backup.values,['0','1'])
        self.assertNotIn('backup',self.engine.probes)
    def test_uncertain_stop_still_attempts_restore(self):
        self.backup.fail_stop=True
        with self.assertRaises(ValueError):self.engine.execute('restart',{'node':'backup','confirm':True},lambda *args:None)
        self.assertEqual(self.backup.values,['0','1']);self.assertTrue(self.backup.running)
    def test_stop_and_start_verify_running_state(self):
        self.engine.execute('stop',{'node':'primary','confirm':True},lambda *args:None)
        self.assertFalse(self.primary.running)
        self.engine.execute('start',{'node':'primary','confirm':True},lambda *args:None)
        self.assertTrue(self.primary.running);self.assertEqual(self.backup.values,[])
    def test_confirmation_and_node_allowlist_required(self):
        for data in [{'node':'primary'},{'node':'arbitrary','confirm':True}]:
            with self.assertRaises(ValueError):self.engine.execute('stop',data,lambda *args:None)
        self.assertEqual(self.primary.values,[]);self.assertEqual(self.backup.values,[])


if __name__=='__main__':unittest.main()
