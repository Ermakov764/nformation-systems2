"""Слой бизнес-логики. Проверяет роли и правила A, B, C. В базу ходит только через слой данных."""
from __future__ import annotations

import os
import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from .auth import verify_password, create_session, read_session
from pydantic import BaseModel, Field

DB_BASE_URL = os.environ.get("DB_BASE_URL", "http://127.0.0.1:8300").rstrip("/")
ROLES = {"duty", "senior", "operator", "admin", "auditor", "system"}
LEVELS = ("L1", "L2", "L3", "L4")
OPEN_STATUSES = {"новый", "в_работе"}
STATUSES = OPEN_STATUSES | {"закрыт", "ложная_тревога"}

logger = logging.getLogger(__name__)


async def rule_scheduler():
    interval = max(5, int(os.environ.get("RULE_CHECK_INTERVAL_SECONDS", "30")))
    while True:
        try:
            await evaluate_rules(x_role="system", x_now=None)
        except Exception:
            logger.exception("Не удалось проверить таймауты доставки")
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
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
    role: str
    password: str


@app.post("/auth/login")
async def login(body: LoginRequest):
    if not verify_password(body.role, body.password):
        raise HTTPException(status_code=401, detail="Неверная учётная запись или пароль")
    try:
        token = create_session(body.role)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="Сервер авторизации не настроен") from exc
    response = JSONResponse({"role": body.role})
    response.set_cookie("stend_session", token, httponly=True, samesite="strict", secure=os.environ.get("COOKIE_SECURE", "false").lower() == "true", max_age=28800)
    return response


@app.post("/auth/logout")
async def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie("stend_session")
    return response


@app.get("/auth/me")
async def whoami(request: Request):
    role = read_session(request.cookies.get("stend_session", ""))
    if not role:
        raise HTTPException(status_code=401, detail="Войдите в систему")
    return {"role": role}


@app.middleware("http")
async def authenticate(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        token = request.cookies.get("stend_session", "")
        role = read_session(token)
        if role is None:
            return JSONResponse({"detail": "Войдите в систему"}, status_code=401)
        if request.headers.get("x-requested-by") != "stend-ui":
            return JSONResponse({"detail": "Не указан заголовок X-Requested-By"}, status_code=403)
        headers = [(k, v) for k, v in request.scope["headers"] if k.lower() not in {b"x-role", b"x-actor"}]
        headers += [(b"x-role", role.encode()), (b"x-actor", role.encode())]
        request.scope["headers"] = headers
    return await call_next(request)


async def db_call(method: str, path: str, json_body: dict | None = None) -> Any:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.request(method, f"{DB_BASE_URL}{path}", json=json_body)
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


async def open_delivery(incident: dict[str, Any], rules: dict[str, Any]) -> None:
    level = incident["level"]
    if level == "L1" or not rules["webhook_enabled"]:
        state = "не_требуется" if level == "L1" else "отказ"
        await db_call(
            "POST",
            "/db/v1/deliveries",
            {"incident_id": incident["id"], "state": state, "sent_at": None, "attempt_count": 0},
        )
        return
    sent_at = as_iso(utcnow())
    await db_call(
        "POST",
        "/db/v1/deliveries",
        {"incident_id": incident["id"], "state": "отправлено", "sent_at": sent_at, "attempt_count": 1},
    )
    await db_call(
        "POST",
        "/db/v1/registry",
        {
            "incident_id": incident["id"],
            "level": level,
            "service_title": incident["service_title"],
            "type_title": incident["type_title"],
            "description": incident["description"],
            "accumulation_flag": incident["accumulation_flag"],
            "accumulation_note": incident["accumulation_note"],
        },
    )
    if level in {"L3", "L4"}:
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
            response = await client.get(f"{DB_BASE_URL}/health")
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
        if rules["webhook_enabled"]:
            await db_call(
                "PATCH",
                f"/db/v1/deliveries/{incident_id}",
                {"state": "отправлено", "sent_at": as_iso(utcnow()), "attempt_count": 1},
            )
            await db_call(
                "POST",
                "/db/v1/registry",
                {
                    "incident_id": incident_id,
                    "level": updated["level"],
                    "service_title": updated["service_title"],
                    "type_title": updated["type_title"],
                    "description": updated["description"],
                    "accumulation_flag": updated["accumulation_flag"],
                    "accumulation_note": updated["accumulation_note"],
                },
            )
            await write_log(role, "система", "доставка", "состояние отправлено", incident_id)
    return business_ok(await load_incident(incident_id), role)


@app.patch("/api/v1/incidents/{incident_id}")
async def change_status(
    incident_id: int,
    body: StatusIn,
    x_role: str | None = Header(default=None, alias="X-Role"),
):
    role = require_role(x_role)
    allow(role, {"duty", "senior"}, "Менять статус может дежурный или старший смены")
    if body.status not in STATUSES:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "business", "error": "Неизвестный статус"})
    await load_incident(incident_id)
    await db_call("PATCH", f"/db/v1/incidents/{incident_id}", {"status": body.status})
    await write_log(role, role, "смена_статуса", f"статус {body.status}", incident_id)
    return business_ok(await load_incident(incident_id), role)


@app.get("/api/v1/registry/queue")
async def registry_queue(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_role(x_role)
    if role not in {"operator", "auditor", "senior"}:
        forbid("Очередь реестра доступна оператору, старшему смены и аудитору")
    cards = await db_call("GET", "/db/v1/registry")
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
        await db_call(
            "PATCH",
            f"/db/v1/registry/{card_id}",
            {"ack_status": "принято", "acked_at": as_iso(utcnow()), "acked_by": acked_by},
        )
        await db_call("PATCH", f"/db/v1/deliveries/{card['incident_id']}", {"state": "принято"})
        await write_log(role, acked_by, "приём", "реестр подтвердил карточку", card["incident_id"])
    return business_ok(await load_incident(card["incident_id"]), role)


@app.post("/api/v1/rules/evaluate")
async def evaluate_rules(
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_now: str | None = Header(default=None, alias="X-Now"),
):
    role = require_role(x_role)
    allow(role, {"system", "senior"}, "Проверку таймаутов запускает система или старший смены")
    now = clock(x_now)
    rules = await db_call("GET", "/db/v1/rules")
    incidents = await db_call("GET", "/db/v1/incidents")
    changed: list[dict[str, Any]] = []
    for incident in incidents:
        if incident["level"] not in {"L3", "L4"}:
            continue
        if incident["delivery_state"] not in {"отправлено", "повтор"} or not incident["delivery_sent_at"]:
            continue
        sent_at = parse_dt(incident["delivery_sent_at"])
        if now >= sent_at + timedelta(minutes=rules["t2_minutes"]):
            new_state = "эскалация"
        elif incident["delivery_state"] == "отправлено" and now >= sent_at + timedelta(minutes=rules["t1_minutes"]):
            new_state = "повтор"
        else:
            continue
        attempt = incident["delivery_attempts"] + (1 if new_state == "повтор" else 0)
        await db_call(
            "PATCH",
            f"/db/v1/deliveries/{incident['id']}",
            {"state": new_state, "attempt_count": attempt},
        )
        if new_state == "эскалация":
            await db_call("POST", "/db/v1/notifications", {"role": "senior", "incident_id": incident["id"], "message": "Реестр не подтвердил приём инцидента"})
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
