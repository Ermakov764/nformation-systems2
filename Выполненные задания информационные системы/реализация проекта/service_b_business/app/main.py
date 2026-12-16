"""Слой бизнес-логики. Проверяет роли и правила A, B, C. В базу ходит только через слой данных."""
from __future__ import annotations

import os
import re
import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from .auth import verify_password, hash_password, create_session, read_session
from pydantic import BaseModel, Field

DB_BASE_URL = os.environ.get("DB_BASE_URL", "http://127.0.0.1:8300").rstrip("/")
ROLES = {"duty", "senior", "operator", "admin", "auditor", "system"}
LEVELS = ("L1", "L2", "L3", "L4")
OPEN_STATUSES = {"новый", "в_работе", "нужен_разбор"}
STATUSES = OPEN_STATUSES | {"закрыт", "ложная_тревога"}

logger = logging.getLogger(__name__)


async def rule_scheduler():
    interval = max(5, int(os.environ.get("RULE_CHECK_INTERVAL_SECONDS", "30")))
    while True:
        try:
            await evaluate_rules(x_role="system", x_now=None)
            await flush_escalation_outbox()
        except Exception:
            logger.exception("Не удалось проверить таймауты доставки")
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # При первом запуске переносим прежние учётные записи в БД; существующие не меняем.
    existing = {row['username'] for row in await db_call('GET', '/db/v1/accounts')}
    for role in sorted(ROLES - {'system'}):
        password = os.environ.get('AUTH_PASSWORD_' + role.upper(), '')
        if role not in existing and password:
            await db_call('POST', '/db/v1/accounts', {'username': role, 'role': role, 'password_hash': hash_password(password)})
    task = asyncio.create_task(rule_scheduler()) if os.environ.get("RULE_SCHEDULER_ENABLED", "true").lower() == "true" else None
    try:
        yield
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(
    lifespan=lifespan,
    title="Стенд → Реестр — бизнес-логика",
    description=(
        "Живая API инцидентов учебного стенда. "
        "Роль передаётся заголовком X-Role: duty, senior, operator, admin, auditor, system. "
        "Автор записи — заголовок X-Actor. "
        "Для правила B можно передать учебное время заголовком X-Now."
    ),
    version="1.0.0",
)


def business_ok(data: Any, role: str) -> dict[str, Any]:
    return {"ok": True, "layer": "business", "called_db": True, "role": role, "data": data}


def require_role(x_role: str | None) -> str:
    if not x_role:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "business", "error": "Укажите заголовок X-Role"})
    role = x_role.strip().lower()
    if role not in ROLES:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "business", "error": f"Неизвестная роль: {x_role}"})
    return role


def forbid(message: str) -> None:
    raise HTTPException(status_code=403, detail={"ok": False, "layer": "business", "error": message})


def allow(role: str, permitted: set[str], message: str) -> None:
    if role == "auditor":
        forbid("Роли auditor запрещена запись")
    if role not in permitted:
        forbid(message)


def actor_name(x_actor: str | None, fallback: str) -> str:
    name = (x_actor or "").strip()
    return name or fallback


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def as_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def clock(x_now: str | None) -> datetime:
    if not x_now:
        return utcnow()
    try:
        parsed = parse_dt(x_now.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "business", "error": "X-Now должен быть датой ISO"}) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@app.middleware("http")
async def write_access_journal(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    role = (request.headers.get("x-role") or "").strip().lower()
    if path.startswith("/api/") and role in ROLES:
        actor = (request.headers.get("x-actor") or "").strip()
        try:
            await db_call(
                "POST",
                "/db/v1/auth-logs",
                {
                    "role_code": role,
                    "user_name": actor,
                    "method": request.method,
                    "path": path,
                    "http_status": response.status_code,
                    "detail": "",
                },
            )
        except HTTPException:
            pass
    return response


class LoginRequest(BaseModel):
    role: str = Field(max_length=64)
    password: str = Field(max_length=256)


@app.post("/auth/login")
async def login(body: LoginRequest):
    username = body.role.strip().lower()
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,63}', username):
        raise HTTPException(401, detail="Неверная учётная запись или пароль")
    try:
        account = await db_call('GET', f'/db/v1/accounts/{username}')
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        account = None
    if not account or not account['active'] or not verify_password(body.password, account['password_hash']):
        journal_role = username if username in ROLES else "system"
        try:
            await db_call(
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
        raise HTTPException(status_code=401, detail="Неверная учётная запись или пароль")
    try:
        token = create_session(username, account['role'], account['session_version'])
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Сервер авторизации не настроен") from exc
    response = JSONResponse({"role": account['role'], "username": username})
    response.set_cookie("stend_session", token, httponly=True, samesite="strict", secure=os.environ.get("COOKIE_SECURE", "false").lower() == "true", max_age=28800)
    return response


@app.post("/auth/logout")
async def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie("stend_session")
    return response


async def current_session(request: Request) -> dict:
    session = read_session(request.cookies.get("stend_session", ""))
    if not session:
        raise HTTPException(status_code=401, detail="Войдите в систему")
    try:
        account = await db_call('GET', f"/db/v1/accounts/{session['username']}")
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(401, 'Учётная запись недоступна') from exc
        raise
    if not account['active'] or account['role'] != session['role'] or account['session_version'] != session['version']:
        raise HTTPException(401, 'Сессия устарела')
    return session


@app.get("/auth/me")
async def whoami(request: Request):
    session = await current_session(request)
    return {"role": session['role'], "username": session['username']}


@app.middleware("http")
async def authenticate(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        try:
            session = await current_session(request)
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        if request.headers.get("x-requested-by") != "stend-ui":
            return JSONResponse({"detail": "Не указан заголовок X-Requested-By"}, status_code=403)
        headers = [(k, v) for k, v in request.scope["headers"] if k.lower() not in {b"x-role", b"x-actor"}]
        headers += [(b"x-role", session['role'].encode()), (b"x-actor", session['username'].encode())]
        request.scope["headers"] = headers
    return await call_next(request)


def db_headers() -> dict[str, str]:
    token = os.environ.get("DB_API_TOKEN", "")
    return {"X-Db-Token": token} if token else {}


async def db_call(method: str, path: str, json_body: dict | None = None) -> Any:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.request(method, f"{DB_BASE_URL}{path}", json=json_body, headers=db_headers())
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail={"ok": False, "layer": "business", "error": "Слой данных недоступен"}) from exc
    if response.status_code >= 400:
        code = response.status_code if response.status_code < 500 else 502
        raise HTTPException(
            status_code=code,
            detail={"ok": False, "layer": "business", "error": "Ошибка слоя данных", "upstream": response.text},
        )
    payload = response.json()
    return payload.get("data", payload)


class IncidentIn(BaseModel):
    service_code: str
    type_code: str
    description: str = Field(min_length=1)
    author: str | None = None


class LevelIn(BaseModel):
    level: str


class StatusIn(BaseModel):
    status: str


async def find_code(path: str, code: str, label: str) -> dict[str, Any]:
    rows = await db_call("GET", path)
    for row in rows:
        if row["code"] == code:
            return row
    raise HTTPException(status_code=400, detail={"ok": False, "layer": "business", "error": f"Неизвестный {label}: {code}"})


async def load_incident(incident_id: int) -> dict[str, Any]:
    return await db_call("GET", f"/db/v1/incidents/{incident_id}")


async def write_log(role: str, actor: str, action: str, detail: str, incident_id: int | None = None) -> None:
    await db_call(
        "POST",
        "/db/v1/logs",
        {
            "role": role,
            "actor": actor,
            "action": action,
            "incident_id": incident_id,
            "detail": detail,
        },
    )


async def write_history(incident_id: int, actor: str, old_level: str | None, new_level: str, source: str) -> None:
    await db_call(
        "POST",
        "/db/v1/level-history",
        {
            "incident_id": incident_id,
            "actor": actor,
            "old_level": old_level,
            "new_level": new_level,
            "source": source,
        },
    )


async def send_registry(incident: dict[str, Any]) -> bool:
    url = os.environ.get("REGISTRY_URL", "http://registry:8400/v1/cards")
    allowed = os.environ.get("REGISTRY_ALLOWED_URL", "http://registry:8400/v1/cards")
    token = os.environ.get("REGISTRY_TOKEN", "")
    status = None
    result = ""
    try:
        if not token or url != allowed:
            raise ValueError("Адрес не разрешён или токен не настроен")
        payload = {key: incident[key] for key in ("id", "level", "service_title", "type_title", "description", "accumulation_flag", "accumulation_note")}
        payload["incident_id"] = payload.pop("id")
        async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
            response = await client.post(url, headers={"X-Registry-Token": token}, json=payload)
        status = response.status_code
        response.raise_for_status()
        result = "принято HTTP"
    except (httpx.HTTPError, ValueError) as exc:
        result = type(exc).__name__
    await db_call("POST", "/db/v1/external-calls", {"incident_id": incident["id"], "url": url, "http_status": status, "result": result})
    return result == "принято HTTP"


async def flush_escalation_outbox() -> None:
    rules = await db_call('GET', '/db/v1/rules')
    if not rules['webhook_enabled']:
        return
    target = os.environ.get('REGISTRY_URL', 'http://registry:8400/v1/cards')
    allowed = os.environ.get('REGISTRY_ALLOWED_URL', 'http://registry:8400/v1/cards')
    token = os.environ.get('REGISTRY_TOKEN', '')
    for event in await db_call('GET', '/db/v1/escalation-outbox'):
        status = None
        delivered = False
        event_url = target.removesuffix('/cards') + '/escalations'
        try:
            if target != allowed or not target.endswith('/v1/cards') or not token:
                raise ValueError('Адрес webhook не разрешён')
            async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
                response = await client.post(event_url, headers={'X-Registry-Token': token}, json={'event_id': event['id'], 'incident_id': event['incident_id']})
            status = response.status_code
            response.raise_for_status()
            delivered = True
            result = 'эскалация принята HTTP'
        except (httpx.HTTPError, ValueError) as exc:
            result = type(exc).__name__
        await db_call('POST', '/db/v1/external-calls', {'incident_id': event['incident_id'], 'url': event_url, 'http_status': status, 'result': result})
        await db_call('POST', f"/db/v1/escalation-outbox/{event['id']}", {'delivered': delivered})


async def open_delivery(incident: dict[str, Any], rules: dict[str, Any]) -> None:
    level = incident["level"]
    state = "не_требуется" if level == "L1" else "отказ"
    sent_at = as_iso(utcnow()) if level != "L1" else None
    await db_call("POST", "/db/v1/deliveries", {"incident_id": incident["id"], "state": state, "sent_at": sent_at, "attempt_count": 0})
    if level == "L1" or not rules["webhook_enabled"]:
        return
    delivered = await send_registry(incident)
    await db_call("PATCH", f"/db/v1/deliveries/{incident['id']}", {"state": "отправлено" if delivered else "отказ", "attempt_count": 1})
    if delivered and level in {"L3", "L4"}:
        await db_call("POST", "/db/v1/notifications", {"role": "operator", "incident_id": incident["id"], "message": f"Новый инцидент {level}: {incident['service_title']}"})


async def apply_rule_c(incident: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    rows = await db_call("GET", "/db/v1/incidents")
    cutoff = utcnow() - timedelta(minutes=rules["t_minutes"])
    same = []
    for row in rows:
        if row["service_id"] != incident["service_id"]:
            continue
        if row["status"] not in OPEN_STATUSES:
            continue
        if parse_dt(row["opened_at"]) >= cutoff:
            same.append(row)
    if len(same) < rules["n"]:
        return incident
    note = "правило C: инциденты " + ", ".join(str(row["id"]) for row in same)
    patch: dict[str, Any] = {"accumulation_flag": True, "accumulation_note": note}
    if incident["level"] in ("L1", "L2"):
        patch["level"] = "L3"
        patch["level_source"] = "правило_C"
        await write_history(incident["id"], "система", incident["level"], "L3", "правило_C")
    await db_call("PATCH", f"/db/v1/incidents/{incident['id']}", patch)
    return await load_incident(incident["id"])


@app.get("/health")
async def health():
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(f"{DB_BASE_URL}/health", headers=db_headers())
            db_ok = response.status_code == 200
    except httpx.HTTPError:
        db_ok = False
    if not db_ok:
        raise HTTPException(status_code=503, detail={"ok": False, "layer": "business", "error": "Слой данных недоступен"})
    return {"ok": True, "layer": "business", "called_db": True}


@app.get("/api/v1/incident-types")
async def incident_types(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    return business_ok(await db_call("GET", "/db/v1/incident-types"), role)


@app.get("/api/v1/services")
async def services(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    return business_ok(await db_call("GET", "/db/v1/services"), role)


@app.get("/api/v1/incidents")
async def list_incidents(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    return business_ok(await db_call("GET", "/db/v1/incidents"), role)


@app.get("/api/v1/incidents/{incident_id}")
async def get_incident(incident_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    return business_ok(await load_incident(incident_id), role)


@app.post("/api/v1/incidents", status_code=201)
async def create_incident(
    body: IncidentIn,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_role(x_role)
    if role not in {"duty", "senior"}:
        await write_log(role, actor_name(x_actor, role), "отказ", "создание инцидента запрещено")
    allow(role, {"duty", "senior"}, "Создавать инцидент может дежурный или старший смены")
    service = await find_code("/db/v1/services", body.service_code, "сервис")
    incident_type = await find_code("/db/v1/incident-types", body.type_code, "тип")
    author = actor_name(x_actor, "Дежурный")
    created = await db_call(
        "POST",
        "/db/v1/incidents",
        {
            "author": author,
            "service_id": service["id"],
            "type_id": incident_type["id"],
            "description": body.description,
            "level": incident_type["default_level"],
            "level_source": "правило_A",
            "status": "новый",
        },
    )
    await write_history(created["id"], author, None, created["level"], "правило_A")
    await write_log(
        role,
        author,
        "создание",
        f"уровень {created['level']}, тип {body.type_code}, сервис {body.service_code}",
        created["id"],
    )
    rules = await db_call("GET", "/db/v1/rules")
    created = await apply_rule_c(created, rules)
    if created["accumulation_flag"]:
        await write_log(role, "система", "правило_C", created["accumulation_note"], created["id"])
    await open_delivery(created, rules)
    created = await load_incident(created["id"])
    await write_log(role, "система", "доставка", f"состояние {created['delivery_state']}", created["id"])
    return business_ok(created, role)


@app.post("/api/v1/incidents/{incident_id}/level")
async def change_level(
    incident_id: int,
    body: LevelIn,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_role(x_role)
    allow(role, {"duty", "senior"}, "Менять уровень может дежурный или старший смены")
    if body.level not in LEVELS:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "business", "error": "Уровень должен быть L1, L2, L3 или L4"})
    current = await load_incident(incident_id)
    if current["level"] != body.level:
        await db_call(
            "PATCH",
            f"/db/v1/incidents/{incident_id}",
            {"level": body.level, "level_source": "вручную"},
        )
        await write_history(incident_id, actor_name(x_actor, role), current["level"], body.level, "вручную")
        await write_log(
            role,
            actor_name(x_actor, role),
            "смена_уровня",
            f"{current['level']} → {body.level}",
            incident_id,
        )
    updated = await load_incident(incident_id)
    if current["level"] == "L1" and updated["level"] != "L1" and updated["delivery_state"] == "не_требуется":
        rules = await db_call("GET", "/db/v1/rules")
        await db_call("PATCH", f"/db/v1/deliveries/{incident_id}", {"state": "отказ", "sent_at": as_iso(utcnow())})
        if rules["webhook_enabled"]:
            delivered = await send_registry(updated)
            await db_call("PATCH", f"/db/v1/deliveries/{incident_id}", {"state": "отправлено" if delivered else "отказ", "attempt_count": 1})
        await write_log(role, "система", "доставка", "маршрут после изменения уровня", incident_id)

    return business_ok(await load_incident(incident_id), role)


@app.patch("/api/v1/incidents/{incident_id}")
async def change_status(
    incident_id: int,
    body: StatusIn,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_role(x_role)
    allow(role, {"duty", "senior"}, "Менять статус может дежурный или старший смены")
    if body.status not in STATUSES:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "business", "error": "Неизвестный статус"})
    await load_incident(incident_id)
    await db_call("PATCH", f"/db/v1/incidents/{incident_id}", {"status": body.status})
    await write_log(role, actor_name(x_actor, role), "смена_статуса", f"статус {body.status}", incident_id)
    return business_ok(await load_incident(incident_id), role)


@app.get("/api/v1/registry/queue")
async def registry_queue(level: str | None = None, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role not in {"operator", "auditor", "senior"}:
        forbid("Очередь реестра доступна оператору, старшему смены и аудитору")
    cards = await db_call("GET", "/db/v1/registry")
    if level is not None:
        if level not in LEVELS:
            raise HTTPException(422, 'Неизвестный уровень')
        cards = [card for card in cards if card['level'] == level]
    order = {"L4": 0, "L3": 1, "L2": 2, "L1": 3}
    cards.sort(key=lambda card: (order.get(card["level"], 9), card["id"]))
    return business_ok(cards, role)


@app.post("/api/v1/registry/cards/{card_id}/ack")
async def ack_card(
    card_id: int,
    actor: str | None = None,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_role(x_role)
    allow(role, {"operator"}, "Подтверждать приём может только оператор реестра")
    cards = await db_call("GET", "/db/v1/registry")
    card = next((item for item in cards if item["id"] == card_id), None)
    if card is None:
        raise HTTPException(status_code=404, detail={"ok": False, "layer": "business", "error": "Карточка реестра не найдена"})
    if card["ack_status"] != "принято":
        acked_by = actor_name(x_actor, "Оператор реестра")
        target = os.environ.get("REGISTRY_URL", "http://registry:8400/v1/cards")
        allowed = os.environ.get("REGISTRY_ALLOWED_URL", "http://registry:8400/v1/cards")
        token = os.environ.get("REGISTRY_TOKEN", "")
        if target != allowed or not token:
            raise HTTPException(503, 'Адрес реестра не разрешён или токен не настроен')
        ack_url = f"{target}/{card_id}/ack"
        status = None
        try:
            async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
                response = await client.post(ack_url, headers={'X-Registry-Token': token}, json={'actor': acked_by})
            status = response.status_code
            response.raise_for_status()
        except httpx.HTTPError as exc:
            await db_call('POST', '/db/v1/external-calls', {'incident_id': card['incident_id'], 'url': ack_url, 'http_status': status, 'result': type(exc).__name__})
            raise HTTPException(503, 'Реестр недоступен: подтверждение не записано') from exc
        await db_call('POST', '/db/v1/external-calls', {'incident_id': card['incident_id'], 'url': ack_url, 'http_status': status, 'result': 'подтверждение принято HTTP'})
        await write_log(role, acked_by, "приём", "реестр подтвердил карточку", card["incident_id"])
    return business_ok(await load_incident(card["incident_id"]), role)


@app.post("/api/v1/rules/evaluate")
async def evaluate_rules(
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_now: str | None = Header(default=None, alias="X-Now"),
):
    role = require_role(x_role)
    allow(role, {"system", "senior"}, "Проверку таймаутов запускает система или старший смены")
    if x_now and role != "senior":
        forbid("Сдвигать часы проверки может только старший смены")
    now = clock(x_now)
    rules = await db_call("GET", "/db/v1/rules")
    incidents = await db_call("GET", "/db/v1/incidents")
    changed: list[dict[str, Any]] = []
    for incident in incidents:
        if incident["delivery_state"] == "эскалация" and not incident.get("registry_ack") and rules["webhook_enabled"]:
            delivered = await send_registry(incident)
            if delivered:
                await db_call("POST", "/db/v1/notifications", {"role": "operator", "incident_id": incident["id"], "message": "В реестр поступил инцидент после эскалации"})
            await db_call("PATCH", f"/db/v1/deliveries/{incident['id']}", {"state": "эскалация", "attempt_count": incident["delivery_attempts"] + 1})
            continue
        if incident["delivery_state"] not in {"отправлено", "повтор", "отказ"} or not incident["delivery_sent_at"]:
            continue
        sent_at = parse_dt(incident["delivery_sent_at"])
        state = incident["delivery_state"]
        elapsed = now - sent_at
        if incident["level"] in {"L3", "L4"} and elapsed >= timedelta(minutes=rules["t2_minutes"]):
            new_state = "эскалация"
        elif state == "отказ" and rules["webhook_enabled"]:
            delivered = await send_registry(incident)
            await db_call("PATCH", f"/db/v1/deliveries/{incident['id']}", {"state": "отправлено" if delivered else "отказ", "attempt_count": incident["delivery_attempts"] + 1})
            if delivered:
                if incident["level"] in {"L3", "L4"}:
                    await db_call("POST", "/db/v1/notifications", {"role": "operator", "incident_id": incident["id"], "message": "В реестр поступил инцидент после повторной отправки"})
                changed.append({"incident_id": incident["id"], "delivery": "отправлено"})
            continue
        elif incident["level"] in {"L3", "L4"} and state == "отправлено" and elapsed >= timedelta(minutes=rules["t1_minutes"]):
            delivered = await send_registry(incident)
            new_state = "повтор" if delivered else "отказ"
        else:
            continue
        attempt = incident["delivery_attempts"] + (1 if new_state in {"повтор", "отказ"} else 0)
        if new_state == "эскалация":
            result = await db_call("POST", f"/db/v1/incidents/{incident['id']}/escalate", {})
            if not result.get('changed'):
                continue
        else:
            await db_call("PATCH", f"/db/v1/deliveries/{incident['id']}", {"state": new_state, "attempt_count": attempt})
        changed.append({"incident_id": incident["id"], "delivery": new_state})
        await write_log(role, "система", "правило_B", f"доставка {new_state}", incident["id"])
    return business_ok(changed, role)


@app.get("/api/v1/auth-logs")
async def auth_log(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role not in {"duty", "senior", "auditor"}:
        forbid("Журнал доступа читают дежурный, старший смены и аудитор")
    return business_ok(await db_call("GET", "/db/v1/auth-logs"), role)


@app.get("/api/v1/logs")
async def action_log(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role not in {"duty", "senior", "auditor"}:
        forbid("Журнал читают дежурный, старший смены и аудитор")
    return business_ok(await db_call("GET", "/db/v1/logs"), role)


@app.get("/api/v1/audit/summary")
async def audit_summary(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role != "auditor":
        forbid("Сводку смотрит только аудитор")
    incidents = await db_call("GET", "/db/v1/incidents")
    by_level = {level: 0 for level in LEVELS}
    sent = accepted = escalation = accumulation = 0
    for incident in incidents:
        by_level[incident["level"]] += 1
        if incident["accumulation_flag"]:
            accumulation += 1
        state = incident["delivery_state"]
        if state in {"отправлено", "повтор", "принято", "эскалация"}:
            sent += 1
        if state == "принято":
            accepted += 1
        if state == "эскалация":
            escalation += 1
    return business_ok(
        {
            "total": len(incidents),
            "by_level": by_level,
            "sent": sent,
            "accepted": accepted,
            "without_ack": sent - accepted,
            "escalation": escalation,
            "accumulation": accumulation,
        },
        role,
    )


@app.get("/", include_in_schema=False)
async def interface():
    return FileResponse(Path(__file__).with_name("index.html"))


class HandoverRequest(BaseModel):
    note: str = Field(default="", max_length=4000)


@app.get("/api/v1/handovers")
async def handovers(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role not in {"duty", "senior", "auditor"}:
        forbid("Сдачи смены доступны дежурному, старшему и аудитору")
    return business_ok(await db_call("GET", "/db/v1/handovers"), role)


@app.post("/api/v1/handovers", status_code=201)
async def create_handover(body: HandoverRequest, x_role: str | None = Header(default=None, alias="X-Role"), x_actor: str | None = Header(default=None, alias="X-Actor")):
    role = require_role(x_role)
    allow(role, {"duty", "senior"}, "Сдачу создаёт дежурный или старший смены")
    actor = actor_name(x_actor, role)
    incidents = await db_call("GET", "/db/v1/incidents")
    snapshot = [{k: row.get(k) for k in ("id", "service_title", "type_title", "level", "status", "delivery_state", "registry_ack")} for row in incidents if row["status"] in OPEN_STATUSES]
    result = await db_call("POST", "/db/v1/handovers", {"author": actor, "note": body.note, "incidents": snapshot})
    await write_log(role, actor, "сдача_смены", f"Сдача {result['id']}, открытых карточек: {len(snapshot)}")
    return business_ok(result, role)


@app.post("/api/v1/handovers/{handover_id}/accept")
async def accept_handover(handover_id: int, x_role: str | None = Header(default=None, alias="X-Role"), x_actor: str | None = Header(default=None, alias="X-Actor")):
    role = require_role(x_role)
    allow(role, {"senior"}, "Сдачу принимает старший смены")
    actor = actor_name(x_actor, role)
    result = await db_call("POST", f"/db/v1/handovers/{handover_id}/accept", {"actor": actor})
    await write_log(role, actor, "приём_смены", f"Сдача {handover_id}")
    return business_ok(result, role)


@app.get("/api/v1/notifications")
async def notifications(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    return business_ok(await db_call("GET", f"/db/v1/notifications/{role}"), role)


@app.post("/api/v1/notifications/{notification_id}/read")
async def read_notification(notification_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    return business_ok(await db_call("POST", f"/db/v1/notifications/{notification_id}/read?role={role}"), role)


@app.get("/api/v1/external-calls")
async def external_calls(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role not in {"duty", "senior", "auditor"}:
        forbid("Журнал вызовов доступен дежурному, старшему и аудитору")
    return business_ok(await db_call("GET", "/db/v1/external-calls"), role)


class CommentRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class AssigneeRequest(BaseModel):
    assignee: str = Field(max_length=200)


class RuleSettings(BaseModel):
    n: int = Field(ge=2, le=1000)
    t_minutes: int = Field(ge=1, le=10080)
    t1_minutes: int = Field(ge=1, le=10080)
    t2_minutes: int = Field(ge=2, le=20160)
    webhook_enabled: bool


@app.get('/api/v1/incidents/{incident_id}/comments')
async def get_comments(incident_id: int, x_role: str | None = Header(default=None, alias='X-Role')):
    role = require_role(x_role)
    await load_incident(incident_id)
    return business_ok(await db_call('GET', f'/db/v1/incidents/{incident_id}/comments'), role)


@app.post('/api/v1/incidents/{incident_id}/comments', status_code=201)
async def add_comment(incident_id: int, body: CommentRequest, x_role: str | None = Header(default=None, alias='X-Role'), x_actor: str | None = Header(default=None, alias='X-Actor')):
    role = require_role(x_role)
    allow(role, {'duty', 'senior'}, 'Комментирует дежурный или старший')
    await load_incident(incident_id)
    actor = actor_name(x_actor, role)
    result = await db_call('POST', '/db/v1/comments', {'incident_id': incident_id, 'author': actor, 'text': body.text})
    await write_log(role, actor, 'комментарий', 'Добавлен комментарий', incident_id)
    return business_ok(result, role)


@app.post('/api/v1/incidents/{incident_id}/assignee')
async def assign_incident(incident_id: int, body: AssigneeRequest, x_role: str | None = Header(default=None, alias='X-Role'), x_actor: str | None = Header(default=None, alias='X-Actor')):
    role = require_role(x_role)
    allow(role, {'duty', 'senior'}, 'Ответственного назначает дежурный или старший')
    await load_incident(incident_id)
    await db_call('PATCH', f'/db/v1/incidents/{incident_id}', {'assignee': body.assignee})
    await write_log(role, actor_name(x_actor, role), 'ответственный', body.assignee, incident_id)
    return business_ok(await load_incident(incident_id), role)


@app.get('/api/v1/rules')
async def get_rules(x_role: str | None = Header(default=None, alias='X-Role')):
    role = require_role(x_role)
    if role not in {'admin', 'senior', 'auditor'}:
        forbid('Правила доступны администратору, старшему и аудитору')
    return business_ok(await db_call('GET', '/db/v1/rules'), role)


@app.put('/api/v1/rules')
async def update_rules(body: RuleSettings, x_role: str | None = Header(default=None, alias='X-Role'), x_actor: str | None = Header(default=None, alias='X-Actor')):
    role = require_role(x_role)
    allow(role, {'admin'}, 'Параметры изменяет администратор')
    if body.t2_minutes <= body.t1_minutes:
        raise HTTPException(422, 'T2 должно быть больше T1')
    result = await db_call('PATCH', '/db/v1/rules', body.model_dump())
    await write_log(role, actor_name(x_actor, role), 'параметры_правил', str(body.model_dump()))
    return business_ok(result, role)


@app.get('/api/v1/audit/report')
async def audit_report(start: str | None = None, end: str | None = None, x_role: str | None = Header(default=None, alias='X-Role')):
    role = require_role(x_role)
    if role != 'auditor':
        forbid('Отчёт доступен аудитору')
    try:
        start_dt = clock(start) if start else None
        end_dt = clock(end) if end else None
        if start_dt and end_dt and start_dt > end_dt:
            raise ValueError()
    except (ValueError, HTTPException) as exc:
        raise HTTPException(422, 'Некорректный период; используйте ISO 8601') from exc
    incidents = await db_call('GET', '/db/v1/incidents')
    cards = await db_call('GET', '/db/v1/registry')
    by_card = {c['incident_id']: c for c in cards}
    handovers = await db_call('GET', '/db/v1/handovers')
    handovers = [h for h in handovers if (not start_dt or parse_dt(h['created_at']) >= start_dt) and (not end_dt or parse_dt(h['created_at']) <= end_dt)]
    selected = [i for i in incidents if (not start_dt or parse_dt(i['opened_at']) >= start_dt) and (not end_dt or parse_dt(i['opened_at']) <= end_dt)]
    by_level = {level: 0 for level in LEVELS}
    by_service: dict[str, int] = {}
    by_type: dict[str, int] = {}
    by_author: dict[str, int] = {}
    durations = []
    for i in selected:
        by_level[i['level']] += 1
        for bucket, key in ((by_service, 'service_title'), (by_type, 'type_title'), (by_author, 'author')):
            label = i[key]
            bucket[label] = bucket.get(label, 0) + 1
        card = by_card.get(i['id'])
        if card and card.get('acked_at') and i.get('delivery_sent_at'):
            durations.append((parse_dt(card['acked_at']) - parse_dt(i['delivery_sent_at'])).total_seconds())
    routed = [i for i in selected if i['delivery_state'] not in {None, 'не_требуется'}]
    waiting = [i for i in routed if i['delivery_state'] != 'принято']
    return business_ok({'total': len(selected), 'by_level': by_level, 'by_service': by_service, 'by_type': by_type, 'by_author': by_author,
                        'handover_snapshots': [{'id': h['id'], 'created_at': h['created_at'], 'author': h['author'], 'open_incidents': len(h['incidents'])} for h in handovers],
                        'routed': len(routed), 'accepted': len(routed)-len(waiting), 'without_ack': len(waiting),
                        'without_ack_percent': round(100 * len(waiting) / len(routed), 2) if routed else 0,
                        'mean_ack_seconds': round(sum(durations) / len(durations), 1) if durations else None,
                        'escalation': sum(i['delivery_state'] == 'эскалация' for i in selected),
                        'accumulation': sum(bool(i['accumulation_flag']) for i in selected)}, role)


@app.post('/api/v1/incidents/{incident_id}/send')
async def retry_delivery(incident_id: int, x_role: str | None = Header(default=None, alias='X-Role'), x_actor: str | None = Header(default=None, alias='X-Actor')):
    role = require_role(x_role)
    allow(role, {'duty', 'senior'}, 'Повторяет отправку дежурный или старший')
    incident = await load_incident(incident_id)
    if incident['level'] == 'L1' or incident['delivery_state'] == 'принято':
        raise HTTPException(409, 'Для этой карточки повтор не требуется')
    rules = await db_call('GET', '/db/v1/rules')
    if not rules['webhook_enabled']:
        raise HTTPException(409, 'Отправка выключена')
    sent = await send_registry(incident)
    state = incident['delivery_state'] if incident['delivery_state'] == 'эскалация' else ('повтор' if sent else 'отказ')
    await db_call('PATCH', f'/db/v1/deliveries/{incident_id}', {'state': state, 'sent_at': incident.get('delivery_sent_at') or as_iso(utcnow()), 'attempt_count': (incident.get('delivery_attempts') or 0) + 1})
    await write_log(role, actor_name(x_actor, role), 'ручная_отправка', 'успех' if sent else 'ошибка', incident_id)
    return business_ok(await load_incident(incident_id), role)


@app.post('/api/v1/incidents/{incident_id}/escalate')
async def escalate_incident(incident_id: int, x_role: str | None = Header(default=None, alias='X-Role'), x_actor: str | None = Header(default=None, alias='X-Actor')):
    role = require_role(x_role)
    allow(role, {'duty', 'senior'}, 'Эскалацию запускает дежурный или старший')
    incident = await load_incident(incident_id)
    if incident['delivery_state'] in {'принято', 'не_требуется', 'эскалация'}:
        raise HTTPException(409, 'Эскалация доставки недоступна')
    result = await db_call('POST', f'/db/v1/incidents/{incident_id}/escalate', {})
    if not result['changed']:
        raise HTTPException(409, 'Доставка уже принята или эскалирована')
    await write_log(role, actor_name(x_actor, role), 'ручная_эскалация', 'Доставка требует внимания', incident_id)
    return business_ok(await load_incident(incident_id), role)


class NewAccount(BaseModel):
    username: str = Field(pattern=r'^[a-z0-9][a-z0-9_.-]{0,63}$')
    role: str
    password: str = Field(min_length=12, max_length=256)


class ChangeAccount(BaseModel):
    role: str | None = None
    active: bool | None = None
    password: str | None = Field(default=None, min_length=12, max_length=256)


@app.get('/api/v1/accounts')
async def list_accounts(x_role: str | None = Header(default=None, alias='X-Role')):
    role = require_role(x_role)
    if role != 'admin':
        forbid('Пользователи доступны администратору')
    return business_ok(await db_call('GET', '/db/v1/accounts'), role)


@app.post('/api/v1/accounts', status_code=201)
async def create_account(body: NewAccount, x_role: str | None = Header(default=None, alias='X-Role'), x_actor: str | None = Header(default=None, alias='X-Actor')):
    role = require_role(x_role)
    allow(role, {'admin'}, 'Пользователей создаёт администратор')
    if body.role not in ROLES - {'system'}:
        raise HTTPException(422, 'Неизвестная роль')
    result = await db_call('POST', '/db/v1/accounts', {'username': body.username, 'role': body.role, 'password_hash': hash_password(body.password)})
    await write_log(role, actor_name(x_actor, role), 'создание_пользователя', body.username)
    return business_ok(result, role)


@app.patch('/api/v1/accounts/{username}')
async def change_account(username: str, body: ChangeAccount, x_role: str | None = Header(default=None, alias='X-Role'), x_actor: str | None = Header(default=None, alias='X-Actor')):
    role = require_role(x_role)
    allow(role, {'admin'}, 'Пользователей изменяет администратор')
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,63}', username):
        raise HTTPException(422, 'Некорректное имя')
    if body.role is not None and body.role not in ROLES - {'system'}:
        raise HTTPException(422, 'Неизвестная роль')
    changes = body.model_dump(exclude_none=True)
    if 'password' in changes:
        changes['password_hash'] = hash_password(changes.pop('password'))
    if not changes:
        raise HTTPException(400, 'Не заданы изменения')
    result = await db_call('PATCH', f'/db/v1/accounts/{username}', changes)
    await write_log(role, actor_name(x_actor, role), 'изменение_пользователя', username)
    return business_ok(result, role)


class ServiceSetting(BaseModel):
    code: str = Field(pattern=r'^[a-z][a-z0-9_]{0,63}$')
    title: str = Field(min_length=1, max_length=200)


class TypeSetting(ServiceSetting):
    default_level: str


@app.put('/api/v1/services')
async def update_service(body: ServiceSetting, x_role: str | None = Header(default=None, alias='X-Role'), x_actor: str | None = Header(default=None, alias='X-Actor')):
    role = require_role(x_role)
    allow(role, {'admin'}, 'Справочники изменяет администратор')
    result = await db_call('PUT', '/db/v1/services', body.model_dump())
    await write_log(role, actor_name(x_actor, role), 'справочник_сервисов', body.code)
    return business_ok(result, role)


@app.put('/api/v1/incident-types')
async def update_incident_type(body: TypeSetting, x_role: str | None = Header(default=None, alias='X-Role'), x_actor: str | None = Header(default=None, alias='X-Actor')):
    role = require_role(x_role)
    allow(role, {'admin'}, 'Справочники изменяет администратор')
    if body.default_level not in LEVELS:
        raise HTTPException(422, 'Неизвестный уровень')
    result = await db_call('PUT', '/db/v1/incident-types', body.model_dump())
    await write_log(role, actor_name(x_actor, role), 'справочник_типов', body.code)
    return business_ok(result, role)
