"""No network: real placement, replication, profile and Telegram routes."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'bot'), str(ROOT / 'backend')]
from bot import Bot, AdminBot, NO_EXPIRY, UserError
from capabilities import extend_bot
from navigation import enhance_bot
from ha import ReplicatedPanel, extend_ha
from scopes import build_profile, decorate
from engine import Engine, revision
from operations import Store
from activity import ActivityTracker


def account(name='client_old', aid=1, **extra):
    return dict(id=aid, username=name, role='user', deleted=0, expireTime=NO_EXPIRY,
                quota=-1, deviceNo=3, device=0, download=0, upload=0, remark='',
                conAt=0, online=False, kickUtilTime=0, **extra)


class Panel:
    def __init__(self, node, rows=()):
        self.node=node;self.rows=copy.deepcopy(list(rows));self.calls=[];self.fail=False
        self.port=443 if node=='primary' else 5443
        self.obfs={} if node=='primary' else {'type':'salamander','salamander':{'password':'fixture-obfs'}}
    def accounts(self):
        if self.fail:raise UserError('Fixture panel unavailable')
        return copy.deepcopy(self.rows)
    def request(self,path,data=None,*args,**kwargs):
        if self.fail:raise UserError('Fixture panel unavailable')
        self.calls.append((path,copy.deepcopy(data)))
        if path.startswith('/hysteria2/hysteria2Url?'):
            aid=urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)['accountId'][0]
            a=next(a for a in self.rows if str(a['id'])==aid)
            password=a['username']+'.'+a.get('conPass',self.node+'-fixture')
            return {'url':'hysteria2://'+urllib.parse.quote(password,safe='')+'@example.test:443/'}
        if path=='/config/listConfig':return []
        if path=='/config/getHysteria2Config':return {'listen':':'+str(self.port),'obfs':self.obfs}
        if path=='/account/saveAccount':
            a=account(data['username'],max([a['id'] for a in self.rows]+[0])+1)
            a.update(data);self.rows.append(a)
        elif path=='/account/updateAccount':
            next(a for a in self.rows if a['id']==data['id']).update(data)
        elif path=='/account/deleteAccount':self.rows=[a for a in self.rows if a['id']!=data['id']]
        elif path=='/account/resetTraffic':next(a for a in self.rows if a['id']==data['id']).update(download=0,upload=0)
        elif path=='/hysteria2/hysteria2Kick':pass
        else:raise AssertionError(path)


def settings():
    outbound={'type':'hysteria2','tag':'hy2','server':'primary.example.test','server_port':443,
              'tls':{'enabled':True,'server_name':'primary.example.test',
                     'certificate':['-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n']}}
    backup=copy.deepcopy(outbound);backup.update(server='backup.example.test')
    backup['tls'].update(server_name='backup.example.test',certificate=['-----BEGIN CERTIFICATE-----\nAQ==\n-----END CERTIFICATE-----\n'])
    return {'owner_id':7,'server':'primary.example.test','replica':{'server':'backup.example.test','outbound':backup},
            'template':{'outbounds':[outbound], 'dns':{'servers':[{'type':'udp','tag':'remote','server':'1.1.1.1','detour':'hy2'}]},'route':{'final':'hy2'}}}


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(self.temp.name)
        self.addCleanup(self.store.db.close)
        self.primary=Panel('primary',[account()]);self.backup=Panel('backup',[account(aid=41)])
        self.panel=ReplicatedPanel(self.primary,self.backup,self.store,UserError)
        self.addCleanup(self.panel.placements.db.close)
        self.panels={'primary':self.primary,'backup':self.backup};self.s=settings()
    def create(self,scope,name='client_single'):
        return self.panel.create_client({'username':name,'pass':'fixture-login','conPass':'fixture-connect',
            'quota':-1,'expireTime':NO_EXPIRY,'deviceNo':3,'deleted':0,'remark':''},scope)
    def test_primary_only_not_copied_by_manual_or_periodic_sync(self):
        self.create('primary');self.panel.sync();self.panel.sync()
        self.assertTrue(any(a['username']=='client_single' for a in self.primary.rows))
        self.assertFalse(any(a['username']=='client_single' for a in self.backup.rows))
    def test_backup_only_survives_sync_and_registry_restart(self):
        self.create('backup')
        restarted=ReplicatedPanel(self.primary,self.backup,self.store,UserError)
        self.addCleanup(restarted.placements.db.close)
        restarted.sync()
        a=next(a for a in restarted.accounts() if a['username']=='client_single')
        self.assertEqual((a['scope'],a['homeNode'],a['nodes']),('backup','backup',['backup']))
        self.assertTrue(str(a['id']).startswith('b'))
        self.assertFalse(any(a['username']=='client_single' for a in self.primary.rows))
    def test_new_backup_client_works_when_primary_is_unavailable(self):
        self.primary.fail=True;self.create('backup')
        a=next(a for a in self.panel.accounts() if a['username']=='client_single')
        name,body=build_profile(self.s,self.panels,a,scope='backup')
        self.assertIn('-backup-',name);self.assertEqual(len(json.loads(body)['outbounds']),1)
    def test_both_retains_replication_and_independent_ids(self):
        self.create('both')
        self.assertTrue(any(a['username']=='client_single' for a in self.backup.rows))
        self.assertEqual(len([a for a in self.panel.accounts() if a['username']=='client_single']),1)
    def test_coincident_ids_route_updates_to_the_correct_server(self):
        self.backup.rows=[account('client_backup',1)]
        self.panel.placements.set('client_backup','backup')
        a=next(a for a in self.panel.accounts() if a['homeNode']=='backup')
        self.panel.request('/account/updateAccount',{'id':a['id'],'remark':'backup only'})
        self.assertEqual(self.backup.rows[0]['remark'],'backup only')
        self.assertEqual(self.primary.rows[0]['remark'],'')
    def test_single_node_delete_does_not_delete_other_node(self):
        self.backup.rows=[account('client_backup',1)];self.panel.placements.set('client_backup','backup')
        self.panel.request('/account/deleteAccount',{'id':'b1'})
        self.assertEqual(self.backup.rows,[]);self.assertEqual(len(self.primary.rows),1)
    def test_legacy_mirrored_delete_is_explicit(self):
        self.panel.accounts();self.panel.request('/account/deleteAccount',{'id':1})
        self.assertFalse(self.primary.rows);self.assertFalse(self.backup.rows)
    def test_unknown_backup_records_not_deleted_by_sync(self):
        self.backup.rows.append(account('client_manual',42));self.panel.sync()
        self.assertTrue(any(a['username']=='client_manual' for a in self.backup.rows))
    def test_known_mirror_still_follows_primary_deletion(self):
        self.panel.sync();self.assertEqual(self.panel.placements.get('client_old'),'both')
        self.primary.rows=[];self.panel.sync();self.assertFalse(self.backup.rows)
    def test_scope_validation_precedes_all_mutations(self):
        for bad in ['other','',None,[],True]:
            with self.assertRaises(ValueError):self.create(bad)
        self.assertEqual(self.primary.calls,[]);self.assertEqual(self.backup.calls,[])
    def test_profile_on_primary_contains_no_backup_and_no_group(self):
        a=decorate(self.primary.rows[0],'primary','both')
        _,body=build_profile(self.s,self.panels,a,scope='primary')
        cfg=json.loads(body)
        self.assertEqual([o['tag'] for o in cfg['outbounds']],['hy2'])
        self.assertEqual(cfg['outbounds'][0]['server'],'primary.example.test')
        self.assertEqual(self.backup.calls,[])
        self.assertEqual(cfg['route']['final'],'hy2');self.assertEqual(cfg['dns']['servers'][0]['detour'],'hy2')
    def test_backup_profile_uses_its_own_password_tls_port_and_obfs(self):
        self.primary.fail=True
        a=decorate(self.backup.rows[0],'backup','both')
        _,body=build_profile(self.s,self.panels,a,scope='backup')
        o=json.loads(body)['outbounds'][0]
        self.assertEqual(o['server'],'backup.example.test');self.assertEqual(o['server_port'],5443)
        self.assertEqual(o['tls']['server_name'],'backup.example.test')
        self.assertEqual(o['tls']['certificate'],self.s['replica']['outbound']['tls']['certificate'])
        self.assertEqual(o['password'],'client_old.backup-fixture')
        self.assertEqual(o['obfs'],{'type':'salamander','password':'fixture-obfs'})
    def test_both_profiles_keep_each_nodes_credentials(self):
        a=decorate(self.primary.rows[0],'primary','both')
        _,body=build_profile(self.s,self.panels,a,scope='both')
        out=json.loads(body)['outbounds']
        self.assertEqual(out[0]['password'],'client_old.primary-fixture')
        self.assertEqual(out[1]['password'],'client_old.backup-fixture')
        self.assertEqual(out[2]['outbounds'],['hy2-primary','hy2-backup'])
    def test_split_profile_keeps_rules_and_selected_node(self):
        path=Path(self.temp.name)/'split.json'
        path.write_text(json.dumps({'route':{'final':'direct','rules':[{'ip_cidr':['192.0.2.0/24'],'outbound':'hy2'}]},'outbounds':[{'type':'direct','tag':'direct'}]}))
        _,body=build_profile(self.s,self.panels,decorate(self.primary.rows[0],'primary','both'),'split','backup',path)
        cfg=json.loads(body)
        self.assertEqual(cfg['route']['rules'][0]['outbound'],'hy2')
        self.assertEqual([o['type'] for o in cfg['outbounds']],['hysteria2','direct'])
        self.assertEqual(cfg['outbounds'][0]['server'],'backup.example.test')
    def test_unavailable_or_disallowed_scope_never_emits_wrong_profile(self):
        a=decorate(self.primary.rows[0],'primary','primary')
        with self.assertRaises(UserError):build_profile(self.s,self.panels,a,scope='backup')
        with self.assertRaises(UserError):build_profile(self.s,self.panels,a,scope='both')
        self.backup.fail=True
        with self.assertRaises(UserError):build_profile(self.s,self.panels,decorate(self.primary.rows[0],'primary','both'),scope='backup')
    def test_api_create_and_download_backup_independently(self):
        self.primary.fail=True
        e=Engine.__new__(Engine);e.s=self.s;e.UserError=UserError;e.NO_EXPIRY=NO_EXPIRY
        e.panel=self.panel;e.primary=self.primary;e.backup=self.backup;e.panels=self.panels
        result=e.execute('create',{'name':'api','scope':'backup'},lambda *args:None)
        self.assertTrue(result['clientId'].startswith('b'))
        a=self.panel.account(result['clientId'])
        result=e.execute('download',{'id':a['id'],'revision':revision(a),'scope':'backup'},lambda *args:None)
        self.assertIn('-backup-',result['_file'][0])
    def test_api_existing_common_client_can_download_backup_when_primary_is_down(self):
        self.primary.fail=True
        a=next(a for a in self.panel.accounts() if a['username']=='client_old')
        self.assertEqual(a['scope'],'both')
        e=Engine.__new__(Engine);e.s=self.s;e.UserError=UserError;e.NO_EXPIRY=NO_EXPIRY
        e.panel=self.panel;e.primary=self.primary;e.backup=self.backup;e.panels=self.panels
        data={'id':a['id'],'revision':revision(a),'scope':'backup'}
        result=e.execute('download',data,lambda *args:None)
        self.assertEqual(json.loads(result['_file'][1])['outbounds'][0]['server'],'backup.example.test')
        with self.assertRaises(UserError):
            e.execute('edit',dict(data,remark='must not overwrite',confirm=True),lambda *args:None)
        self.assertEqual(self.backup.rows[0]['remark'],'')
    def test_snapshot_includes_backup_only_and_excludes_absent_node_activity(self):
        self.create('backup')
        e=Engine.__new__(Engine);e.s=self.s;e.panels=self.panels;e.panel=self.panel
        e.ops={};e.probes={};e.store=self.store;e.activity=ActivityTracker(self.store);e.client_rows=[]
        data=e.snapshot();a=next(a for a in data['clients'] if a['username']=='client_single')
        self.assertEqual(a['nodes'],['backup']);self.assertEqual(a['homeNode'],'backup')
        self.assertTrue(a['activity']['complete']);self.assertIsNone(a['replica'])
        self.primary.fail=True
        data=e.snapshot();self.assertTrue(data['clientsAvailable'])
        self.assertTrue(all(str(a['id']).startswith('b') for a in data['clients']))
        a=next(a for a in data['clients'] if a['username']=='client_single')
        self.assertEqual(a['revision'],revision(self.panel.account(a['id'])))
    def test_shared_placement_registry_visible_from_another_process_store(self):
        other=ReplicatedPanel(self.primary,self.backup,self.store,UserError,self.temp.name)
        self.addCleanup(other.placements.db.close)
        self.create('backup');other.sync()
        self.assertEqual(other.placements.get('client_single'),'backup')
        self.assertTrue(any(a['username']=='client_single' for a in self.backup.rows))


class TelegramScopeTests(unittest.TestCase):
    def setUp(self):
        ScopeTests.setUp(self)
        s=self.s;s['client_scope_directory']=self.temp.name
        # ReplicaPanel subclasses its Panel argument; supply a tiny real type.
        backup=self.backup
        class Replica(Panel):
            def __init__(self,settings):self.__dict__=backup.__dict__
        Base=extend_ha(enhance_bot(extend_bot(AdminBot,UserError,NO_EXPIRY),UserError,NO_EXPIRY),Replica,UserError)
        self.b=Base(s,panel=self.primary,store=self.store)
        self.addCleanup(self.b.panel.placements.db.close)
        self.sent=[]
        def telegram(method,data,raw=False):
            self.sent.append((method,data));return {'message_id':101}
        self.b.telegram=telegram
        self.b.menu()
    def cb(self,data,owner=7):
        self.b.callback({'id':'fixture','from':{'id':owner},'message':{'message_id':self.b.screen_id,'chat':{'type':'private','id':owner}},'data':data})
    def test_telegram_create_choice_and_backup_only_quick_flow(self):
        self.cb('add');self.assertIn('Где создать',self.b._payload['text'])
        self.cb('ha:add:backup');self.assertEqual(self.b.dialog['scope'],'backup')
        self.b.dialog_input('phone')
        self.cb('quickcreate:'+self.b.dialog['token'])
        self.cb('create:'+self.b.dialog['token'])
        self.assertTrue(any(a['username']=='client_phone' for a in self.backup.rows))
        self.assertFalse(any(a['username']=='client_phone' for a in self.primary.rows))
        self.assertIn('ha:file:backup:full:',str(self.b._rows))
    def test_callback_profile_sends_only_selected_server(self):
        documents=[];self.b.document=lambda name,body:documents.append((name,json.loads(body)))
        self.cb('ha:file:backup:full:1')
        self.assertEqual(documents[0][1]['outbounds'][0]['server'],'backup.example.test')
        self.assertEqual(len(documents[0][1]['outbounds']),1)
    def test_native_archive_uses_the_selected_servers_config(self):
        import io
        import zipfile
        files=[];self.b.file=lambda name,body,mime:files.append((name,body,mime))
        self.cb('ha:native:backup:1')
        self.assertIn('hysteria-backup-',files[0][0])
        with zipfile.ZipFile(io.BytesIO(files[0][1])) as archive:
            cfg=json.loads(archive.read('config.json'))
            self.assertEqual(cfg['server'],'backup.example.test:5443')
            self.assertEqual(cfg['auth'],'client_old.backup-fixture')
            self.assertEqual(archive.read('server-ca.pem').decode(),self.s['replica']['outbound']['tls']['certificate'][0])
    def test_old_or_foreign_callback_cannot_create_client(self):
        self.cb('ha:add:backup',owner=99)
        self.assertIsNone(self.b.dialog)
        self.assertEqual(len(self.backup.rows),1)


if __name__=='__main__':unittest.main()
