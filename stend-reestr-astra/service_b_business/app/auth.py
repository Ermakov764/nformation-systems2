"""Пароли пользователей и подписанные сессии учебного стенда.

Сессия — подписанная cookie. После выхода cookie удаляется.
Смена пароля или роли увеличивает версию сессии, и старая cookie перестаёт действовать.
"""
import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import db_client
from .roles import MESSAGES, Role, refuse

router = APIRouter()
ROLES = {item.value for item in Role}
ITERATIONS = 600_000
# Такой же дорогой хеш, как у настоящей записи. Его нет в базе.
DUMMY_HASH = "pbkdf2_sha256$600000$c3RhbmQtZHVtbXktc2FsdA$b4pPc4sMiU94FtktnRXnCqpIzzNtTW0AtXWUii3QZe0"
LOGIN_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
# Ключ — адрес соединения и логин. После пяти ошибок эта пара закрыта на 60 секунд.
# Отдельный счётчик адреса не даёт обходить блокировку сменой логина.
# Живая блокировка из словаря не удаляется: при переполнении новые попытки тоже получают отказ.
ATTEMPTS: dict[tuple[str, str], tuple[int, float]] = {}
ADDRESS_ATTEMPTS: dict[str, tuple[int, float]] = {}
FULL_UNTIL = 0.0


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


class LoginRequest(BaseModel):
    role: str = Field(max_length=64)
    password: str = Field(max_length=256)


def caller_address(request: Request) -> str:
    """Адрес берётся из соединения, а не из заголовка, который можно подставить."""
    if request.client is None:
        return ""
    return request.client.host


def _expired(until: float) -> bool:
    return bool(until) and time.time() >= until


def _drop_expired(table: dict) -> None:
    for key, value in list(table.items()):
        if _expired(value[1]):
            table.pop(key, None)


def _remember(table: dict, key, count: int, until: float) -> None:
    """Записывает счётчик. Если места нет, старые блокировки остаются, а новые попытки закрываются."""
    global FULL_UNTIL
    if key not in table and len(table) >= 1000:
        _drop_expired(table)
    if key not in table and len(table) >= 1000:
        FULL_UNTIL = time.time() + 60
        return
    table[key] = (count, until)


def _blocked(table: dict, key) -> bool:
    count, until = table.get(key, (0, 0.0))
    if _expired(until):
        table.pop(key, None)
        return False
    return bool(until)


def login_blocked(address: str, username: str) -> bool:
    if time.time() < FULL_UNTIL:
        return True
    return _blocked(ATTEMPTS, (address, username)) or _blocked(ADDRESS_ATTEMPTS, address)


def note_login_failure(address: str, username: str) -> None:
    for table, key, limit in (
        (ATTEMPTS, (address, username), 5),
        (ADDRESS_ATTEMPTS, address, 10),
    ):
        count, until = table.get(key, (0, 0.0))
        if _expired(until):
            count = 0
        count += 1
        _remember(table, key, count, time.time() + 60 if count >= limit else 0.0)


@router.post("/auth/login")
async def login(body: LoginRequest, request: Request):
    """Одинаковый ответ и для неверного пароля, и для отключённой учётной записи."""
    username = body.role.strip().lower()
    address = caller_address(request)
    if login_blocked(address, username):
        refuse(429)
    if not LOGIN_NAME.fullmatch(username):
        note_login_failure(address, username)
        refuse(401, "Неверная учётная запись или пароль")
    try:
        account = await db_client.db_call("GET", f"/db/v1/accounts/{username}")
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        account = None
    stored = account["password_hash"] if account else DUMMY_HASH
    password_ok = verify_password(body.password, stored)
    if not account or not account["active"] or not password_ok:
        journal_role = username if username in ROLES else "system"
        try:
            await db_client.db_call(
                "POST",
                "/db/v1/auth-logs",
                {
                    "role_code": journal_role,
                    "user_name": username,
                    "method": "POST",
                    "path": "/auth/login",
                    "http_status": 401,
                    "detail": "неудачный вход",
                },
            )
        except HTTPException:
            pass
        note_login_failure(address, username)
        refuse(401, "Неверная учётная запись или пароль")
    ATTEMPTS.pop((address, username), None)
    # Новый вход увеличивает версию сессии: ранее выданная cookie больше не подходит.
    try:
        account = await db_client.db_call("POST", f"/db/v1/accounts/{username}/session-version", {"version": account["session_version"]})
    except HTTPException as exc:
        if exc.status_code == 409:
            refuse(401, "Неверная учётная запись или пароль")
        raise
    try:
        token = create_session(username, account["role"], account["session_version"])
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=MESSAGES[503]) from exc
    response = JSONResponse({"role": account["role"], "username": username})
    response.set_cookie(
        "stend_session",
        token,
        httponly=True,
        samesite="strict",
        secure=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
        max_age=28800,
        path="/",
    )
    return response


@router.post("/auth/logout")
async def logout(request: Request):
    """Удаляет cookie и отзывает сессию, даже если её копию сохранили заранее."""
    response = JSONResponse({"ok": True})
    response.delete_cookie("stend_session", path="/")
    session = read_session(request.cookies.get("stend_session", ""))
    if session and LOGIN_NAME.fullmatch(session["username"]):
        try:
            await db_client.db_call("POST", f"/db/v1/accounts/{session['username']}/session-version", {"version": session["version"]})
        except HTTPException:
            pass
    return response


async def current_session(request: Request) -> dict:
    session = read_session(request.cookies.get("stend_session", ""))
    if not session or not LOGIN_NAME.fullmatch(session["username"]):
        refuse(401, MESSAGES[401])
    try:
        account = await db_client.db_call("GET", f"/db/v1/accounts/{session['username']}")
    except HTTPException as exc:
        if exc.status_code == 404:
            refuse(401, MESSAGES[401])
        raise
    if not account["active"] or account["role"] != session["role"] or account["session_version"] != session["version"]:
        refuse(401, "Сессия устарела")
    return session


@router.get("/auth/me")
async def whoami(request: Request):
    session = await current_session(request)
    return {"role": session["role"], "username": session["username"]}
