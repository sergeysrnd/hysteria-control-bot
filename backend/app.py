"""Private owner-only Mini App API. Binds to loopback behind an SSH tunnel."""
import copy
import hashlib
import json
import logging
import os
import queue
import re
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from auth import AuthError, Sessions

ORIGIN = 'https://tgbot.batldc.ru'
ACTIONS = {'refresh', 'probe', 'start', 'stop', 'restart', 'sync', 'create', 'edit',
           'enable', 'disable', 'delete', 'reset', 'kick', 'rotate', 'download', 'send_profile'}


class BusyError(ValueError):
    pass


class Jobs:
    def __init__(self, state_dir, engine_factory):
        self.lock = threading.RLock()
        self.queue = queue.Queue(maxsize=1)
        self.factory = engine_factory
        self.stop = threading.Event()
        Path(state_dir).mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(Path(state_dir) / 'miniapp.db'), check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, key TEXT UNIQUE, digest TEXT, created REAL, payload TEXT)')
        self.db.commit()
        self.items, self.files = {}, {}
        self.state = {'nodes': [], 'clients': [], 'clientsAvailable': False, 'checked': None,
                      'errors': [], 'initializing': True, 'botHistory': []}
        self.engine = None
        for jid, key, digest, created, payload in list(self.db.execute('SELECT * FROM jobs ORDER BY created DESC LIMIT 100')):
            job = json.loads(payload)
            if job['status'] in ('queued', 'running'):
                job.update(status='interrupted', message='Сервис перезапустился. Результат операции нужно проверить вручную.')
            job.pop('result', None)
            self.items[jid] = (key, digest, job)
            self._save(jid)

    def _save(self, jid):
        key, digest, job = self.items[jid]
        safe = {k: v for k, v in job.items() if k != 'result'}
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?)',
                            (jid, key, digest, job['created'], json.dumps(safe, ensure_ascii=False)))
            self.db.execute('DELETE FROM jobs WHERE id NOT IN (SELECT id FROM jobs ORDER BY created DESC LIMIT 100)')

    def enqueue(self, action, data, key):
        if action not in ACTIONS or not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
            raise ValueError('Некорректное действие. Обнови приложение.')
        digest = hashlib.sha256(json.dumps([action, data], sort_keys=True).encode()).hexdigest()
        with self.lock:
            for old_key, old_digest, job in self.items.values():
                if old_key == key:
                    if old_digest != digest:
                        raise BusyError('Нельзя повторять идентификатор с другими параметрами.')
                    return copy.deepcopy(job)
            active = next((j for _, _, j in self.items.values() if j['status'] in ('queued', 'running')), None)
            if active:
                raise BusyError('Операция уже выполняется. Её ход виден внизу экрана.')
            jid = secrets.token_hex(12)
            job = {'id': jid, 'action': action, 'target': str(data.get('id', data.get('node', data.get('name', ''))))[:80],
                   'status': 'queued', 'message': 'Операция в очереди', 'created': time.time(), 'current': 0, 'total': 1}
            self.items[jid] = (key, digest, job)
            try:
                self._save(jid)
            except Exception:
                # Nothing was queued; a failed durable write must not block recovery.
                self.items.pop(jid,None)
                raise
            if len(self.items) > 100:
                oldest = min(self.items, key=lambda k: self.items[k][2]['created'])
                del self.items[oldest]
            self.queue.put_nowait((jid, copy.deepcopy(data)))
            return copy.deepcopy(job)

    def progress(self, jid, message, current, total):
        with self.lock:
            job = self.items[jid][2]
            job.update(status='running', message=message, current=current, total=total)
            self._save(jid)

    def snapshot(self):
        with self.lock:
            data = copy.deepcopy(self.state)
            jobs = [copy.deepcopy(j) for _, _, j in self.items.values()]
            data['jobs'] = sorted(jobs, key=lambda j: j['created'], reverse=True)[:40]
            return data

    def file(self, token, consume=True):
        with self.lock:
            now = time.time()
            # Native downloaders probe and retry URLs, sometimes using byte ranges.
            # Expiry bounds the capability; a request count must not break resumes.
            self.files = {k: v for k, v in self.files.items() if v['expires'] > now}
            value = self.files.get(token)
            if not value:
                return None
            if consume:
                value['uses'] += 1
            return value['name'], value['content']

    def refresh(self):
        try:
            state = self.engine.snapshot()
            state['botHistory'] = self.engine.bot_history()
            with self.lock:
                self.state = state
        except Exception as error:
            logging.warning('State refresh unavailable (%s)', type(error).__name__)
            with self.lock:
                self.state['errors'] = ['Не удалось обновить состояние. Показаны последние полученные данные.']

    def run_one(self, jid, data):
        job = self.items[jid][2]
        self.progress(jid, 'Начинаю операцию', 0, 1)
        try:
            result = self.engine.execute(job['action'], data, lambda m, i, n: self.progress(jid, m, i, n))
            if '_file' in result:
                name, content = result.pop('_file')
                name = re.sub(r'[^A-Za-z0-9_.-]', '_', name)
                if not name.lower().endswith('.json'):
                    raise ValueError('Не удалось подготовить файл настроек JSON.')
                ticket = secrets.token_urlsafe(32)
                expires = time.time() + 120
                with self.lock:
                    self.files = {k: v for k, v in self.files.items() if v['expires'] > time.time()}
                    self.files[ticket] = {'name': name, 'content': content, 'expires': expires, 'uses': 0}
                result['download'] = {'url': ORIGIN + '/api/download/' + ticket + '/' + name, 'name': name, 'expires': expires}
            status = result.pop('status', 'success')
            message = result.get('message', 'Готово')
        except Exception as error:
            # UserError is written by the existing adapter without upstream payloads.
            message = str(error) if isinstance(error, (ValueError, self.engine.UserError)) else 'Результат не подтверждён. Обнови состояние перед повтором.'
            status = 'partial' if 'основном узле выполнена' in message else 'error'
            result = {}
            logging.warning('Operation %s returned %s', job['action'], type(error).__name__)
        self.refresh()
        with self.lock:
            job.update(status=status, message=message[:400], finished=time.time(), result=result)
            if status == 'success':
                job['current'] = job['total']
            self._save(jid)

    def worker(self):
        try:
            self.engine = self.factory()
        except Exception as error:
            logging.critical('Panel worker initialization failed (%s)', type(error).__name__)
            os._exit(1)
        self.refresh()
        next_refresh = time.monotonic() + 30
        while not self.stop.is_set():
            try:
                jid, data = self.queue.get(timeout=1)
            except queue.Empty:
                if time.monotonic() >= next_refresh:
                    self.refresh()
                    next_refresh = time.monotonic() + 30
                continue
            self.run_one(jid, data)
            self.queue.task_done()
            next_refresh = time.monotonic() + 30


class Handler(BaseHTTPRequestHandler):
    server_version = 'MiniApp'

    def log_message(self, *args):
        # Never log Authorization, initData or short-lived download capability URLs.
        pass

    def response(self, code, value, content_type='application/json; charset=utf-8', filename=None, head=False, headers=None):
        body = json.dumps(value, ensure_ascii=False).encode() if not isinstance(value, bytes) else value
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if filename:
            self.send_header('Content-Disposition', 'attachment; filename="' + re.sub(r'[^A-Za-z0-9_.-]', '_', filename) + '"')
            self.send_header('Access-Control-Allow-Origin', 'https://web.telegram.org')
            self.send_header('Access-Control-Expose-Headers', 'Content-Disposition')
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def do_HEAD(self):
        self.handle_request(head=True)

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    def handle_request(self, head=False):
        try:
            path = urlsplit(self.path).path
            if self.command in ('GET', 'HEAD') and path == '/api/health':
                return self.response(200, {'ok': True, 'serverScopes': getattr(self.server, 'server_scopes', True)}, head=head)
            if self.command in ('GET', 'HEAD') and path.startswith('/api/download/'):
                parts = path.removeprefix('/api/download/').split('/')
                token = parts[0]
                if len(parts) > 2 or not re.fullmatch(r'[A-Za-z0-9_-]{40,64}', token):
                    return self.response(404, {'error': 'Ссылка недействительна'}, head=head)
                value = self.server.jobs.file(token, consume=not head)
                if not value:
                    return self.response(410, {'error': 'Ссылка истекла. Скачай профиль заново из карточки.'}, head=head)
                if len(parts) == 2 and parts[1] != value[0]:
                    return self.response(404, {'error': 'Ссылка недействительна'}, head=head)
                name, content = value
                headers = {'Accept-Ranges': 'bytes'}
                requested = self.headers.get('Range')
                if requested:
                    match = re.fullmatch(r'bytes=(\d*)-(\d*)', requested.strip())
                    total = len(content)
                    start, end = 0, total - 1
                    try:
                        if not match or not any(match.groups()):
                            raise ValueError()
                        first, last = match.groups()
                        if first:
                            start = int(first)
                            end = min(int(last), total - 1) if last else total - 1
                        else:
                            suffix = int(last)
                            if suffix <= 0:
                                raise ValueError()
                            start = max(0, total - suffix)
                        if start < 0 or start >= total or end < start:
                            raise ValueError()
                    except ValueError:
                        return self.response(416, b'', head=head, headers={'Content-Range': f'bytes */{total}', **headers})
                    headers['Content-Range'] = f'bytes {start}-{end}/{total}'
                    return self.response(206, content[start:end+1], filename=name, head=head, headers=headers)
                return self.response(200, content, filename=name, head=head, headers=headers)
            body = {}
            if self.command == 'POST':
                origin = self.headers.get('Origin')
                if origin and origin != ORIGIN:
                    return self.response(403, {'error': 'Источник запроса не разрешён'})
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 32768 or self.headers.get('Transfer-Encoding'):
                    return self.response(413, {'error': 'Недопустимый размер запроса'})
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError()
            if self.command == 'POST' and path == '/api/session':
                return self.response(200, self.server.sessions.issue(body.get('initData')))
            self.server.sessions.require(self.headers.get('Authorization', ''))
            if self.command == 'GET' and path == '/api/state':
                return self.response(200, self.server.jobs.snapshot())
            if self.command == 'POST' and path == '/api/jobs':
                data = body.get('data', {})
                if not isinstance(data, dict):
                    raise ValueError()
                job = self.server.jobs.enqueue(body.get('action'), data, body.get('key'))
                return self.response(202, job)
            self.response(404, {'error': 'Неизвестный запрос'}, head=head)
        except AuthError as error:
            self.response(401, {'error': str(error)}, head=head)
        except BusyError as error:
            self.response(409, {'error': str(error)}, head=head)
        except (ValueError, TypeError, KeyError):
            self.response(400, {'error': 'Проверь параметры запроса'}, head=head)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:
            logging.error('API request failed (%s)', type(error).__name__)
            self.response(500, {'error': 'Временная ошибка. Проверь состояние перед повтором.'}, head=head)


def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    sys.path.insert(0, '/opt/hui-client-bot')
    from engine import Engine
    settings = json.loads(Path('/etc/hui-client-bot/settings.json').read_text())
    directory = '/var/lib/hui-miniapp'
    jobs = Jobs(directory, lambda: Engine(settings, directory))
    thread = threading.Thread(target=jobs.worker, daemon=True, name='panel-worker')
    thread.start()
    server = ThreadingHTTPServer(('127.0.0.1', 18120), Handler)
    server.jobs, server.sessions = jobs, Sessions(settings['bot_token'], settings['owner_id'])
    server.server_scopes = bool(settings.get('replica'))
    logging.info('Owner Mini App API ready on loopback')
    server.timeout = 2
    while thread.is_alive():
        server.handle_request()
    logging.critical('Panel worker stopped; restarting API process')
    server.server_close()
    raise SystemExit(1)


if __name__ == '__main__':
    main()
