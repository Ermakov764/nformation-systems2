"""Учебные учётные записи, задаваемые переменными окружения.

Сессия подписана HMAC; пароли никогда не включаются в токен. Для промышленного
развёртывания используйте централизованную систему идентификации и TLS.
"""
import base64
import hashlib
import hmac
import json
import os
import time

ROLES = {'duty', 'senior', 'operator', 'admin', 'auditor'}


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + '=' * (-len(data) % 4))


def verify_password(role: str, password: str) -> bool:
    if role not in ROLES:
        return False
    expected = os.environ.get('AUTH_PASSWORD_' + role.upper(), '')
    return bool(expected) and hmac.compare_digest(expected.encode(), password.encode())


def create_session(role: str) -> str:
    secret = os.environ.get('SESSION_SECRET', '')
    if len(secret) < 32 or role not in ROLES:
        raise ValueError('SESSION_SECRET должен содержать не менее 32 символов')
    payload = _encode(json.dumps({'role': role, 'exp': int(time.time()) + 8 * 3600}, separators=(',', ':')).encode())
    signature = _encode(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return payload + '.' + signature


def read_session(token: str) -> str | None:
    try:
        secret = os.environ.get('SESSION_SECRET', '')
        if len(secret) < 32:
            return None
        payload, signature = token.split('.')
        expected = _encode(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        data = json.loads(_decode(payload))
        if data['role'] not in ROLES or not isinstance(data['exp'], int) or data['exp'] <= time.time():
            return None
        return data['role']
    except (ValueError, KeyError, TypeError, UnicodeError):
        return None
