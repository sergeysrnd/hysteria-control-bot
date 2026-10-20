"""Telegram initData verification and short-lived in-memory owner sessions."""
import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.parse


class AuthError(ValueError):
    pass


def validate_init_data(raw, token, owner_id, now=None):
    now = time.time() if now is None else now
    try:
        if not isinstance(raw, str) or not raw or len(raw) > 16384:
            raise ValueError()
        pairs = urllib.parse.parse_qsl(raw, keep_blank_values=True, strict_parsing=True,
                                      max_num_fields=32, encoding='utf-8', errors='strict')
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError()
        received = fields.pop('hash')
        if len(received) != 64:
            raise ValueError()
        secret = hmac.new(b'WebAppData', token.encode(), hashlib.sha256).digest()
        check = '\n'.join(k + '=' + fields[k] for k in sorted(fields))
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received):
            raise ValueError()
        age = now - int(fields['auth_date'])
        user = json.loads(fields['user'])
        if age < -30 or age > 3600 or type(user['id']) is not int or user['id'] != owner_id or user.get('is_bot'):
            raise ValueError()
        return {'id': user['id'], 'name': str(user.get('first_name', 'Владелец'))[:80]}
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise AuthError('Открой приложение из меню нашего бота. Доступ есть только у владельца.') from None


class Sessions:
    def __init__(self, token, owner_id, ttl=8 * 3600):
        self.token, self.owner_id, self.ttl = token, owner_id, ttl
        self.sessions = {}
        self.attempts = []
        self.lock = threading.Lock()

    def issue(self, raw):
        with self.lock:
            now = time.time()
            self.attempts = [t for t in self.attempts if now - t < 60]
            if len(self.attempts) >= 20:
                raise AuthError('Слишком много попыток входа. Подожди минуту.')
            self.attempts.append(now)
            user = validate_init_data(raw, self.token, self.owner_id, now)
            self.sessions = {k: v for k, v in self.sessions.items() if v['expires'] > now}
            if len(self.sessions) >= 50:
                self.sessions.pop(next(iter(self.sessions)))
            bearer = secrets.token_urlsafe(32)
            self.sessions[bearer] = {'expires': now + self.ttl, 'user': user}
            return {'token': bearer, 'expires': now + self.ttl, 'user': user}

    def require(self, header):
        with self.lock:
            session = self.sessions.get(header[7:]) if header.startswith('Bearer ') else None
            if not session or session['expires'] <= time.time():
                raise AuthError('Сессия завершилась. Закрой и снова открой мини-приложение в Telegram.')
            return session
