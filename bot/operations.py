"""Local metrics, private tunnel probe, bounded audit and change notifications."""
import datetime
import json
import os
import platform
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path


class Store:
    def __init__(self, directory='/var/lib/hui-client-bot'):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.directory / 'audit.db'))
        self.db.execute('CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, ts REAL, actor INTEGER, action TEXT, target TEXT, result TEXT)')
        self.db.commit()

    def audit(self, actor, action, target='', result='успешно'):
        # Call sites supply fixed summaries, never API responses, passwords or URIs.
        with self.db:
            self.db.execute('INSERT INTO audit(ts,actor,action,target,result) VALUES(?,?,?,?,?)',
                (time.time(), actor, action, target, result))
            self.db.execute('DELETE FROM audit WHERE id NOT IN (SELECT id FROM audit ORDER BY id DESC LIMIT 500)')

    def recent(self):
        return self.db.execute('SELECT ts,action,target,result FROM audit ORDER BY id DESC LIMIT 15').fetchall()

    def read(self, name, default):
        try: return json.loads((self.directory / name).read_text())
        except (FileNotFoundError, ValueError): return default

    def write(self, name, value):
        path = self.directory / name
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(value))
        temp.replace(path)


class ServerOps:
    def __init__(self, settings, panel):
        self.s, self.panel = settings, panel
        self.previous_cpu = None
        self.previous_net = None

    @staticmethod
    def gib(value):
        return value / 1024**3

    def local(self):
        cpu = [int(x) for x in Path('/proc/stat').read_text().splitlines()[0].split()[1:]]
        total, idle = sum(cpu[:8]), cpu[3]+cpu[4]
        percent = None
        if self.previous_cpu:
            dt, di = total-self.previous_cpu[0], idle-self.previous_cpu[1]
            if dt > 0: percent = max(0, min(100, 100*(dt-di)/dt))
        self.previous_cpu = total, idle
        mem = {line.split(':')[0]: int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines()}
        disk = shutil.disk_usage('/')
        net = [0, 0]
        for line in Path('/proc/net/dev').read_text().splitlines()[2:]:
            name, raw = line.split(':',1)
            if name.strip() == 'lo' or name.strip().startswith(('docker','veth','br-')): continue
            fields = raw.split(); net[0] += int(fields[0]); net[1] += int(fields[8])
        now = time.monotonic(); rate = None
        if self.previous_net:
            elapsed = now-self.previous_net[0]
            if elapsed > 0: rate = [max(0, (net[i]-self.previous_net[i+1])/elapsed) for i in range(2)]
        self.previous_net = now, *net
        udp = False
        port = next(o['server_port'] for o in self.s['template']['outbounds'] if o['type']=='hysteria2')
        for path in ['/proc/net/udp','/proc/net/udp6']:
            for line in Path(path).read_text().splitlines()[1:]:
                if int(line.split()[1].rsplit(':',1)[1],16) == port: udp = True
        return {'cpu':percent, 'cores':os.cpu_count(), 'load':os.getloadavg(),
            'hostname':socket.gethostname(), 'os':platform.freedesktop_os_release().get('PRETTY_NAME','Linux'),
            'mem_total':mem['MemTotal'], 'mem_used':mem['MemTotal']-mem['MemAvailable'],
            'swap_total':mem['SwapTotal'], 'swap_used':mem['SwapTotal']-mem['SwapFree'],
            'disk_total':disk.total, 'disk_used':disk.used, 'disk_free':disk.free,
            'uptime':float(Path('/proc/uptime').read_text().split()[0]), 'network':net,
            'rate':rate, 'udp':udp, 'port':port}

    def snapshot(self):
        data = {'local':self.local(), 'errors':[]}
        for label, path in [('system','/monitor/monitorSystem'),('hysteria','/monitor/monitorHysteria2'),('accounts',None)]:
            try: data[label] = self.panel.accounts() if path is None else self.panel.request(path)
            except Exception: data[label] = None; data['errors'].append(label)
        return data

    def probe(self):
        started = time.monotonic()
        if self.panel is not None:
            try:
                from capabilities import sync_outbound
                self.s['health_config']=sync_outbound(self.s['health_config'],self.panel.request('/config/getHysteria2Config'))
            except Exception:
                # Still attempt the last known working configuration when the panel is unavailable.
                pass
        with tempfile.TemporaryDirectory(prefix='hui-probe-') as tmp:
            config = json.loads(json.dumps(self.s['health_config']))
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
            config['inbounds'] = [{'type':'socks','tag':'probe','listen':'127.0.0.1','listen_port':port}]
            config['route'] = {'final':'hy2'}
            config.pop('experimental', None)
            path = Path(tmp)/'config.json'; path.write_text(json.dumps(config)); path.chmod(0o600)
            log = open(Path(tmp)/'log','w+b')
            process = None
            try:
                process = subprocess.Popen([self.s['probe_binary'],'run','-c',str(path)], stdout=log,stderr=log)
                ready = False
                for _ in range(30):
                    if process.poll() is not None: break
                    try:
                        with socket.create_connection(('127.0.0.1',port),timeout=.2): ready=True; break
                    except OSError: time.sleep(.1)
                if not ready: return {'ok':False,'reason':'Пробный VPN-клиент не запустился.'}
                ok = False
                for attempt in range(2):
                    result = subprocess.run(['curl','--silent','--output','/dev/null','--write-out','%{http_code}',
                        '--noproxy','','--socks5-hostname',f'127.0.0.1:{port}','--max-time','12',
                        'https://www.gstatic.com/generate_204'],capture_output=True,timeout=15)
                    ok = result.returncode==0 and result.stdout==b'204'
                    if ok: break
                    if attempt == 0: time.sleep(1)
                return {'ok':ok,'seconds':round(time.monotonic()-started,2),
                    'reason':'HTTPS-запрос через Hysteria выполнен.' if ok else 'HTTPS-запрос через VPN не прошёл.'}
            except (OSError, subprocess.TimeoutExpired):
                return {'ok':False,'reason':'Проверка подключения не завершилась.'}
            finally:
                if process and process.poll() is None:
                    process.terminate()
                    try: process.wait(timeout=3)
                    except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=3)
                log.close()

    def restart(self):
        failure = None
        try:
            self.panel.request('/config/updateConfigs', {'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'0'}]})
        except Exception:
            failure = True
        finally:
            # Always attempt to restore the enabled state, including uncertain stop responses.
            self.panel.request('/config/updateConfigs', {'configUpdateDtos':[{'key':'HYSTERIA2_ENABLE','value':'1'}]})
        for _ in range(8):
            try:
                data = self.panel.request('/monitor/monitorHysteria2')
                if data.get('running') and self.local()['udp']:
                    result = self.probe(); result['stop_uncertain'] = bool(failure); return result
            except Exception: pass
            time.sleep(1)
        return {'ok':False,'reason':'Запуск Hysteria после перезапуска не подтверждён.'}


class Monitor:
    def __init__(self, store, notify):
        self.store, self.notify = store, notify
        self.state = store.read('monitor.json', {'reported':[], 'candidate':[], 'count':0})

    def observe(self, problems):
        problems = sorted(set(problems)); state = self.state
        if problems == state.get('candidate'): state['count'] += 1
        else: state['candidate']=problems; state['count']=1
        if state['count'] >= 2 and problems != state['reported']:
            old = state['reported']
            added = [x for x in problems if x not in old]; recovered = [x for x in old if x not in problems]
            lines = []
            if added: lines.append('Сбой или предупреждение:\n'+'\n'.join('• '+x for x in added))
            if recovered: lines.append('Восстановлено:\n'+'\n'.join('• '+x for x in recovered))
            self.notify('\n\n'.join(lines))
            state['reported'] = problems
        self.store.write('monitor.json',state)

    @staticmethod
    def problems(data, probe):
        local = data['local']; result=[]
        if data['system'] is None: result.append('Панель H‑UI недоступна')
        if not local['udp'] or (data['hysteria'] is not None and not data['hysteria'].get('running')):
            result.append('Hysteria не работает или UDP-порт закрыт')
        elif data['hysteria'] is None and data['system'] is not None:
            result.append('Статистика Hysteria недоступна')
        if local['disk_free']/local['disk_total'] < .1: result.append('На диске осталось меньше 10%')
        if local['mem_used']/local['mem_total'] > .95: result.append('Память занята более чем на 95%')
        if local['cpu'] is not None and local['cpu'] > 95: result.append('CPU занят более чем на 95%')
        if probe and not probe['ok']: result.append('Пробное подключение через VPN не проходит')
        return result
