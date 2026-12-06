"""Пароли пользователей и подписанные сессии учебного стенда."""
import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import time

ROLES = {'duty', 'senior', 'operator', 'admin', 'auditor'}
ITERATIONS = 600_000


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + '=' * (-len(data) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, ITERATIONS)
    return f'pbkdf2_sha256${ITERATIONS}${_encode(salt)}${_encode(digest)}'


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, count, salt, digest = stored.split('$')
        if algorithm != 'pbkdf2_sha256' or int(count) != ITERATIONS:
            return False
        result = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), _decode(salt), int(count))
        return hmac.compare_digest(result, _decode(digest))
    except (ValueError, TypeError, binascii.Error):
        return False


def create_session(username: str, role: str, version: int) -> str:
    secret = os.environ.get('SESSION_SECRET', '')
    if len(secret) < 32 or role not in ROLES:
        raise ValueError('SESSION_SECRET должен содержать не менее 32 символов')
    data = {'username': username, 'role': role, 'version': version, 'exp': int(time.time()) + 8 * 3600}
    payload = _encode(json.dumps(data, separators=(',', ':')).encode())
    signature = _encode(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return payload + '.' + signature


def read_session(token: str) -> dict | None:
    try:
        secret = os.environ.get('SESSION_SECRET', '')
        if len(secret) < 32:
            return None
        payload, signature = token.split('.')
        expected = _encode(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        data = json.loads(_decode(payload))
        if (data['role'] not in ROLES or not isinstance(data['username'], str)
            or not isinstance(data['version'], int) or not isinstance(data['exp'], int)
            or data['exp'] <= time.time()):
            return None
        return data
    except (ValueError, KeyError, TypeError, UnicodeError, binascii.Error):
        return None
