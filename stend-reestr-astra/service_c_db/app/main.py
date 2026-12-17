"""Слой данных. Хранит PostgreSQL и не проверяет роли."""
from __future__ import annotations

import hmac
import logging
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
SQL_DIR = ROOT / "sql"
DATABASE_URL = os.environ.get("DATABASE_URL", "")
logger = logging.getLogger(__name__)

INCIDENT_ASSIGN = {
    "level": "level = %s",
    "level_source": "level_source = %s",
    "status": "status = %s",
    "description": "description = %s",
    "assignee": "assignee = %s",
    "accumulation_flag": "accumulation_flag = %s",
    "accumulation_note": "accumulation_note = %s",
}
DELIVERY_ASSIGN = {
    "state": "state = %s",
    "sent_at": "sent_at = %s",
    "attempt_count": "attempt_count = %s",
}
REGISTRY_ASSIGN = {
    "ack_status": "ack_status = %s",
    "acked_at": "acked_at = %s",
    "acked_by": "acked_by = %s",
}
ACCOUNT_ASSIGN = {
    "role": "role = %s",
    "active": "active = %s",
    "password_hash": "password_hash = %s",
}


def update_statement(prefix: str, allowed: dict[str, str], fields: dict[str, Any], suffix: str) -> tuple[str, tuple[Any, ...]]:
    """Колонки подставляются только из словаря фиксированных фрагментов."""
    unknown = set(fields) - set(allowed)
    if unknown:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "database", "error": "Неизвестное поле"})
    names = list(fields)
    clause = ", ".join(allowed[name] for name in names)
    return prefix + clause + suffix, tuple(fields[name] for name in names)  # nosec B608

INCIDENT_SELECT = """
SELECT i.id, i.opened_at, i.author, i.service_id, i.type_id, i.description,
       i.level, i.level_source, i.status, i.assignee, i.accumulation_flag, i.accumulation_note,
       s.code AS service_code, s.title AS service_title,
       t.code AS type_code, t.title AS type_title,
       d.state AS delivery_state, d.sent_at AS delivery_sent_at,
       d.attempt_count AS delivery_attempts,
       r.id AS registry_id, r.ack_status AS registry_ack
FROM stand_incident i
JOIN stand_service s ON s.id = i.service_id
JOIN stand_incident_type t ON t.id = i.type_id
LEFT JOIN stand_delivery d ON d.incident_id = i.id
LEFT JOIN registry_card r ON r.incident_id = i.id
"""

app = FastAPI(
    title="Стенд → Реестр — слой данных",
    description="PostgreSQL. Роли здесь не проверяются: это делает слой бизнес-логики. Если задан DB_API_TOKEN, вызовы /db/ принимает только служба с этим секретом.",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
DB_API_TOKEN = os.environ.get("DB_API_TOKEN", "")


@app.exception_handler(Exception)
async def hide_database_error(request: Request, exc: Exception):
    """Наружу не отдаём текст PostgreSQL: имя таблицы и ограничение остаются в журнале процесса."""
    if isinstance(exc, HTTPException):
        detail = exc.detail if isinstance(exc.detail, (str, dict)) else "Ошибка слоя данных"
        body = {"detail": detail} if isinstance(detail, str) else detail
        return JSONResponse(body, status_code=exc.status_code)
    logger.exception("Ошибка слоя данных")
    return JSONResponse({"ok": False, "layer": "database", "error": "Ошибка слоя данных"}, status_code=500)


@app.middleware("http")
async def require_service_token(request: Request, call_next):
    if request.url.path.startswith("/db/"):
        given = request.headers.get("x-db-token", "")
        if len(DB_API_TOKEN) < 32 or len(given) != len(DB_API_TOKEN) or not hmac.compare_digest(given, DB_API_TOKEN):
            return JSONResponse({"ok": False, "layer": "database", "error": "Нет доступа к слою данных"}, status_code=401)
    return await call_next(request)


def ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "layer": "database", "data": data}


def row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    for key, value in data.items():
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            data[key] = value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return data


@contextmanager
def connect():
    conn = psycopg.connect(DATABASE_URL, row_factory=dict_row)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def script_statements(text: str) -> list[str]:
    """Режет файл по ; в конце строки. Точка с запятой внутри кавычек команду не заканчивает.

    Функции PL/pgSQL с $$ в схеме не используются.
    """
    statements: list[str] = []
    chunk: list[str] = []
    quoted = False
    for line in text.splitlines():
        if not quoted and line.strip().startswith("--"):
            continue
        chunk.append(line)
        for char in line:
            if char == "'":
                quoted = not quoted
        if not quoted and line.strip().endswith(";"):
            statement = "\n".join(chunk).strip()
            if statement:
                statements.append(statement)
            chunk = []
    return statements


def init_db() -> None:
    schema = (SQL_DIR / "001_schema.sql").read_text(encoding="utf-8")
    seed = (SQL_DIR / "002_seed.sql").read_text(encoding="utf-8")
    with connect() as conn:
        for statement in script_statements(schema):
            conn.execute(statement)
        count = conn.execute("SELECT COUNT(*) AS n FROM stand_incident_type").fetchone()["n"]
        if count == 0:
            for statement in script_statements(seed):
                conn.execute(statement)


@app.on_event("startup")
def startup() -> None:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL не задан")
    if len(DB_API_TOKEN) < 32:
        raise RuntimeError("DB_API_TOKEN должен содержать не менее 32 символов")
    last_error: Exception | None = None
    for _ in range(20):
        try:
            init_db()
            return
        except psycopg.OperationalError as exc:
            last_error = exc
            time.sleep(1)
    raise RuntimeError("PostgreSQL недоступен") from last_error


def one(query: str, params: tuple = ()) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(query, params).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"ok": False, "layer": "database", "error": "Запись не найдена"})
    return row_to_dict(row)


def many(query: str, params: tuple = ()) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    return [row_to_dict(row) for row in rows]


class IncidentIn(BaseModel):
    author: str = Field(max_length=200)
    service_id: int
    type_id: int
    description: str = Field(max_length=4000)
    level: str = Field(max_length=16)
    level_source: str = Field(max_length=64)
    status: str = Field(default="новый", max_length=64)
    accumulation_flag: bool = False
    accumulation_note: str = Field(default="", max_length=8000)


class IncidentPatch(BaseModel):
    level: str | None = Field(default=None, max_length=16)
    level_source: str | None = Field(default=None, max_length=64)
    status: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=4000)
    assignee: str | None = Field(default=None, max_length=200)
    accumulation_flag: bool | None = None
    accumulation_note: str | None = Field(default=None, max_length=8000)


class HistoryIn(BaseModel):
    incident_id: int
    actor: str = Field(max_length=200)
    old_level: str | None = Field(default=None, max_length=16)
    new_level: str = Field(max_length=16)
    source: str = Field(max_length=64)


class DeliveryIn(BaseModel):
    incident_id: int
    state: str = Field(max_length=64)
    sent_at: str | None = Field(default=None, max_length=40)
    attempt_count: int = Field(default=0, ge=0, le=10000)


class DeliveryPatch(BaseModel):
    state: str | None = Field(default=None, max_length=64)
    sent_at: str | None = Field(default=None, max_length=40)
    attempt_count: int | None = Field(default=None, ge=0, le=10000)


class RegistryIn(BaseModel):
    incident_id: int
    level: str = Field(max_length=16)
    service_title: str = Field(max_length=200)
    type_title: str = Field(max_length=200)
    description: str = Field(max_length=4000)
    accumulation_flag: bool = False
    accumulation_note: str = Field(default="", max_length=8000)


class RegistryPatch(BaseModel):
    ack_status: str | None = Field(default=None, max_length=64)
    acked_at: str | None = Field(default=None, max_length=40)
    acked_by: str | None = Field(default=None, max_length=200)
    level: str | None = Field(default=None, max_length=16)
    accumulation_flag: bool | None = None
    accumulation_note: str | None = Field(default=None, max_length=8000)


class LogIn(BaseModel):
    role: str = Field(max_length=64)
    actor: str = Field(max_length=200)
    action: str = Field(max_length=64)
    incident_id: int | None = None
    detail: str = Field(default="", max_length=4000)


class AuthLogIn(BaseModel):
    role_code: str = Field(max_length=64)
    user_name: str = Field(default="", max_length=200)
    method: str = Field(max_length=16)
    path: str = Field(max_length=200)
    http_status: int = Field(ge=100, le=599)
    detail: str = Field(default="", max_length=4000)


@app.get("/health")
def health():
    with connect() as conn:
        conn.execute("SELECT 1").fetchone()
    return {"ok": True, "layer": "database"}


@app.get("/db/v1/incident-types")
def incident_types():
    return ok(many("SELECT id, code, title, default_level FROM stand_incident_type ORDER BY id"))


@app.get("/db/v1/services")
def services():
    return ok(many("SELECT id, code, title FROM stand_service ORDER BY id"))


@app.get("/db/v1/rules")
def rules():
    return ok(one("SELECT id, n, t_minutes, t1_minutes, t2_minutes, webhook_enabled, target_url FROM stand_rule_params WHERE id = 1"))


@app.get("/db/v1/incidents")
def list_incidents():
    return ok(many(INCIDENT_SELECT + " ORDER BY i.id"))


@app.get("/db/v1/incidents/{incident_id}")
def get_incident(incident_id: int):
    return ok(one(INCIDENT_SELECT + " WHERE i.id = %s", (incident_id,)))


@app.post("/db/v1/incidents", status_code=201)
def create_incident(body: IncidentIn):
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO stand_incident (
              author, service_id, type_id, description, level, level_id, level_source,
              status, status_id, accumulation_flag, accumulation_note
            ) VALUES (
              %s, %s, %s, %s, %s, (SELECT id FROM stand_level WHERE code = %s), %s,
              %s, (SELECT id FROM stand_status WHERE code = %s), %s, %s
            )
            RETURNING id
            """,
            (
                body.author,
                body.service_id,
                body.type_id,
                body.description,
                body.level,
                body.level,
                body.level_source,
                body.status,
                body.status,
                body.accumulation_flag,
                body.accumulation_note,
            ),
        ).fetchone()
        new_id = row["id"]
    return ok(one(INCIDENT_SELECT + " WHERE i.id = %s", (new_id,)))


@app.patch("/db/v1/incidents/{incident_id}")
def patch_incident(incident_id: int, body: IncidentPatch):
    fields = {k: v for k, v in body.model_dump().items() if v is not None and k in INCIDENT_ASSIGN}
    if not fields:
        return get_incident(incident_id)
    statement, values = update_statement("UPDATE stand_incident SET ", INCIDENT_ASSIGN, fields, " WHERE id = %s")
    with connect() as conn:
        cur = conn.execute(statement, (*values, incident_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail={"ok": False, "layer": "database", "error": "Запись не найдена"})
        if "level" in fields:
            conn.execute(
                "UPDATE stand_incident SET level_id = (SELECT id FROM stand_level WHERE code = %s) WHERE id = %s",
                (fields["level"], incident_id),
            )
        if "status" in fields:
            conn.execute(
                "UPDATE stand_incident SET status_id = (SELECT id FROM stand_status WHERE code = %s) WHERE id = %s",
                (fields["status"], incident_id),
            )
    return get_incident(incident_id)


@app.post("/db/v1/level-history", status_code=201)
def add_history(body: HistoryIn):
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO stand_level_history (incident_id, actor, old_level, new_level, source)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING *
            """,
            (body.incident_id, body.actor, body.old_level, body.new_level, body.source),
        ).fetchone()
    return ok(row_to_dict(row))


@app.post("/db/v1/deliveries", status_code=201)
def create_delivery(body: DeliveryIn):
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO stand_delivery (incident_id, state, state_id, sent_at, attempt_count)
            VALUES (%s, %s, (SELECT id FROM stand_delivery_state WHERE code = %s), %s, %s)
            RETURNING *
            """,
            (body.incident_id, body.state, body.state, body.sent_at, body.attempt_count),
        ).fetchone()
    return ok(row_to_dict(row))


@app.patch("/db/v1/deliveries/{incident_id}")
def patch_delivery(incident_id: int, body: DeliveryPatch):
    fields = {k: v for k, v in body.model_dump().items() if v is not None and k in DELIVERY_ASSIGN}
    if not fields:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "database", "error": "Пустое обновление"})
    suffix = " WHERE incident_id = %s RETURNING *" if fields.get("state") == "принято" else " WHERE incident_id = %s AND state <> 'принято' RETURNING *"
    statement, values = update_statement("UPDATE stand_delivery SET ", DELIVERY_ASSIGN, fields, suffix)
    with connect() as conn:
        cur = conn.execute(statement, (*values, incident_id))
        row = cur.fetchone()
        if row is None:
            row = conn.execute("SELECT * FROM stand_delivery WHERE incident_id = %s", (incident_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail={"ok": False, "layer": "database", "error": "Доставка не найдена"})
            return ok(row_to_dict(row))
        if "state" in fields:
            conn.execute(
                """
                UPDATE stand_delivery
                SET state_id = (SELECT id FROM stand_delivery_state WHERE code = %s)
                WHERE incident_id = %s
                """,
                (fields["state"], incident_id),
            )
            row = conn.execute(
                "SELECT * FROM stand_delivery WHERE incident_id = %s",
                (incident_id,),
            ).fetchone()
    return ok(row_to_dict(row))


@app.get("/db/v1/registry")
def list_registry():
    return ok(many("SELECT * FROM registry_card ORDER BY id"))


@app.post("/db/v1/registry", status_code=201)
def create_registry(body: RegistryIn):
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO registry_card (
              incident_id, level, service_title, type_title, description,
              accumulation_flag, accumulation_note
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (incident_id) DO UPDATE SET incident_id = EXCLUDED.incident_id
            RETURNING *
            """,
            (
                body.incident_id,
                body.level,
                body.service_title,
                body.type_title,
                body.description,
                body.accumulation_flag,
                body.accumulation_note,
            ),
        ).fetchone()
    return ok(row_to_dict(row))


@app.get("/db/v1/logs")
def list_logs():
    return ok(many("SELECT id, happened_at, role, actor, action, incident_id, detail FROM stand_action_log ORDER BY id"))


@app.post("/db/v1/logs", status_code=201)
def add_log(body: LogIn):
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO stand_action_log (role, actor, action, incident_id, detail)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING *
            """,
            (body.role, body.actor, body.action, body.incident_id, body.detail),
        ).fetchone()
    return ok(row_to_dict(row))


@app.get("/db/v1/auth-logs")
def list_auth_logs():
    return ok(many(
        """
        SELECT a.id, a.happened_at, r.code AS role_code, COALESCE(NULLIF(a.actor_name, ''), u.full_name) AS user_name,
               a.method, a.path, a.http_status, a.detail
        FROM stand_auth_log a
        JOIN stand_role r ON r.id = a.role_id
        LEFT JOIN stand_user u ON u.id = a.user_id
        ORDER BY a.id
        """
    ))


@app.post("/db/v1/auth-logs", status_code=201)
def add_auth_log(body: AuthLogIn):
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO stand_auth_log (role_id, user_id, method, path, http_status, detail, actor_name)
            SELECT r.id,
                   (SELECT id FROM stand_user WHERE full_name = %s LIMIT 1),
                   %s, %s, %s, %s, %s
            FROM stand_role r
            WHERE r.code = %s
            RETURNING id
            """,
            (body.user_name, body.method, body.path, body.http_status, body.detail, body.user_name, body.role_code),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=400, detail={"ok": False, "layer": "database", "error": "Неизвестная роль журнала доступа"})
    return ok(one(
        """
        SELECT a.id, a.happened_at, r.code AS role_code, COALESCE(NULLIF(a.actor_name, ''), u.full_name) AS user_name,
               a.method, a.path, a.http_status, a.detail
        FROM stand_auth_log a
        JOIN stand_role r ON r.id = a.role_id
        LEFT JOIN stand_user u ON u.id = a.user_id
        WHERE a.id = %s
        """,
        (row["id"],),
    ))


@app.patch("/db/v1/registry/{card_id}")
def patch_registry(card_id: int, body: RegistryPatch):
    fields = {k: v for k, v in body.model_dump().items() if v is not None and k in REGISTRY_ASSIGN}
    if not fields:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "database", "error": "Пустое обновление"})
    statement, values = update_statement("UPDATE registry_card SET ", REGISTRY_ASSIGN, fields, " WHERE id = %s RETURNING *")
    with connect() as conn:
        cur = conn.execute(statement, (*values, card_id))
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"ok": False, "layer": "database", "error": "Карточка реестра не найдена"})
    return ok(row_to_dict(row))


class HandoverIn(BaseModel):
    author: str = Field(max_length=200)
    note: str = Field(default="", max_length=4000)
    incidents: list[dict[str, Any]] = Field(max_length=500)


class HandoverAccept(BaseModel):
    actor: str = Field(max_length=200)


@app.get("/db/v1/handovers")
def list_handovers():
    return ok(many("SELECT * FROM stand_handover ORDER BY id DESC"))


@app.post("/db/v1/handovers", status_code=201)
def create_handover(body: HandoverIn):
    from psycopg.types.json import Jsonb
    return ok(one("INSERT INTO stand_handover (author, note, incidents) VALUES (%s, %s, %s) RETURNING *", (body.author, body.note, Jsonb(body.incidents))))


@app.post("/db/v1/handovers/{handover_id}/accept")
def accept_handover(handover_id: int, body: HandoverAccept):
    with connect() as conn:
        row = conn.execute("UPDATE stand_handover SET accepted_at=now(), accepted_by=%s WHERE id=%s AND accepted_at IS NULL RETURNING *", (body.actor, handover_id)).fetchone()
        if row is None:
            exists = conn.execute("SELECT id FROM stand_handover WHERE id=%s", (handover_id,)).fetchone()
            raise HTTPException(status_code=409 if exists else 404, detail="Сдача уже принята" if exists else "Сдача не найдена")
    return ok(row_to_dict(row))


class NotificationIn(BaseModel):
    role: str = Field(max_length=64)
    incident_id: int
    message: str = Field(max_length=500)


@app.get("/db/v1/notifications/{role}")
def list_notifications(role: str):
    return ok(many("SELECT * FROM stand_notification WHERE role=%s ORDER BY id DESC", (role,)))


@app.post("/db/v1/notifications", status_code=201)
def create_notification(body: NotificationIn):
    return ok(one("INSERT INTO stand_notification (role, incident_id, message) VALUES (%s, %s, %s) RETURNING *", (body.role, body.incident_id, body.message)))


@app.post("/db/v1/notifications/{notification_id}/read")
def read_notification(notification_id: int, role: str):
    return ok(one("UPDATE stand_notification SET read_at=COALESCE(read_at,now()) WHERE id=%s AND role=%s RETURNING *", (notification_id, role)))


class ExternalCallIn(BaseModel):
    incident_id: int
    url: str = Field(max_length=500)
    http_status: int | None = Field(default=None, ge=100, le=599)
    result: str = Field(max_length=200)


@app.post('/db/v1/external-calls', status_code=201)
def external_call(body: ExternalCallIn):
    return ok(one('INSERT INTO stand_external_call (incident_id, url, http_status, result) VALUES (%s, %s, %s, %s) RETURNING *', (body.incident_id, body.url, body.http_status, body.result)))


@app.get('/db/v1/external-calls')
def external_calls():
    return ok(many('SELECT * FROM stand_external_call ORDER BY id DESC'))


class CommentIn(BaseModel):
    incident_id: int
    author: str = Field(max_length=200)
    text: str = Field(min_length=1, max_length=4000)


@app.get('/db/v1/incidents/{incident_id}/comments')
def get_comments(incident_id: int):
    return ok(many('SELECT * FROM stand_comment WHERE incident_id=%s ORDER BY id', (incident_id,)))


@app.post('/db/v1/comments', status_code=201)
def add_comment(body: CommentIn):
    return ok(one('INSERT INTO stand_comment (incident_id, author, text) VALUES (%s, %s, %s) RETURNING *', (body.incident_id, body.author, body.text)))


class RuleSettings(BaseModel):
    n: int = Field(ge=2, le=1000)
    t_minutes: int = Field(ge=1, le=10080)
    t1_minutes: int = Field(ge=1, le=10080)
    t2_minutes: int = Field(ge=2, le=20160)
    webhook_enabled: bool


@app.patch('/db/v1/rules')
def update_rules(body: RuleSettings):
    return ok(one('UPDATE stand_rule_params SET n=%s, t_minutes=%s, t1_minutes=%s, t2_minutes=%s, webhook_enabled=%s WHERE id=1 RETURNING *', (body.n, body.t_minutes, body.t1_minutes, body.t2_minutes, body.webhook_enabled)))


class AccountCreate(BaseModel):
    username: str = Field(max_length=64)
    role: str = Field(max_length=64)
    password_hash: str = Field(max_length=500)


class AccountPatch(BaseModel):
    role: str | None = Field(default=None, max_length=64)
    active: bool | None = None
    password_hash: str | None = Field(default=None, max_length=500)


@app.get('/db/v1/accounts')
def accounts():
    return ok(many('SELECT username, role, active, created_at FROM app_account ORDER BY username'))


@app.get('/db/v1/accounts/{username}')
def account(username: str):
    return ok(one('SELECT * FROM app_account WHERE username = %s', (username,)))


@app.post('/db/v1/accounts', status_code=201)
def create_account(body: AccountCreate):
    with connect() as conn:
        row = conn.execute('INSERT INTO app_account (username, role, password_hash) VALUES (%s, %s, %s) ON CONFLICT (username) DO NOTHING RETURNING username, role, active, created_at', (body.username, body.role, body.password_hash)).fetchone()
        if row is None:
            raise HTTPException(409, 'Пользователь уже существует')
    return ok(row_to_dict(row))


class SessionVersionIn(BaseModel):
    version: int = Field(ge=0)


@app.post('/db/v1/accounts/{username}/session-version')
def advance_session_version(username: str, body: SessionVersionIn):
    # Проверка версии и отзыв выполняются одной атомарной операцией.
    with connect() as conn:
        row = conn.execute(
            "UPDATE app_account SET session_version=session_version+1 "
            "WHERE username=%s AND session_version=%s AND active "
            "RETURNING username, role, session_version", (username, body.version)
        ).fetchone()
        if row is None:
            raise HTTPException(409, 'Сессия устарела')
    return ok(row_to_dict(row))


@app.patch('/db/v1/accounts/{username}')
def update_account(username: str, body: AccountPatch):
    fields = {k: v for k, v in body.model_dump(exclude_none=True).items() if k in ACCOUNT_ASSIGN}
    if not fields:
        raise HTTPException(400, 'Не заданы изменения')
    with connect() as conn:
        # Сериализуем изменения прав, чтобы нельзя было отключить последнего администратора.
        conn.execute('LOCK TABLE app_account IN EXCLUSIVE MODE')
        current = conn.execute('SELECT * FROM app_account WHERE username=%s', (username,)).fetchone()
        if not current:
            raise HTTPException(404, 'Пользователь не найден')
        if current['role'] == 'admin' and current['active'] and (fields.get('role', 'admin') != 'admin' or fields.get('active') is False):
            count = conn.execute("SELECT count(*) AS n FROM app_account WHERE role='admin' AND active").fetchone()['n']
            if count <= 1:
                raise HTTPException(409, 'Нельзя отключить последнего администратора')
        statement, values = update_statement(
            "UPDATE app_account SET ",
            ACCOUNT_ASSIGN,
            fields,
            ", session_version=session_version+1 WHERE username=%s RETURNING username, role, active, created_at",
        )
        row = conn.execute(statement, (*values, username)).fetchone()
    return ok(row_to_dict(row))


@app.post('/db/v1/incidents/{incident_id}/escalate')
def escalate_delivery(incident_id: int):
    with connect() as conn:
        row = conn.execute("UPDATE stand_delivery SET state='эскалация', state_id=(SELECT id FROM stand_delivery_state WHERE code='эскалация') WHERE incident_id=%s AND state NOT IN ('принято','не_требуется','эскалация') RETURNING *", (incident_id,)).fetchone()
        if row is None:
            return ok({'changed': False})
        conn.execute("INSERT INTO stand_escalation_outbox (incident_id) VALUES (%s) ON CONFLICT (incident_id) DO NOTHING", (incident_id,))
        conn.execute("INSERT INTO stand_notification (role, incident_id, message) VALUES ('senior', %s, 'Доставка требует внимания старшего смены')", (incident_id,))
    return ok({'changed': True})


@app.get('/db/v1/escalation-outbox')
def pending_escalations():
    return ok(many('SELECT * FROM stand_escalation_outbox WHERE delivered_at IS NULL ORDER BY id LIMIT 100'))


class OutboxResult(BaseModel):
    delivered: bool


@app.post('/db/v1/escalation-outbox/{event_id}')
def mark_escalation(event_id: int, body: OutboxResult):
    return ok(one('UPDATE stand_escalation_outbox SET attempts=attempts+1, delivered_at=CASE WHEN %s THEN now() ELSE delivered_at END WHERE id=%s RETURNING *', (body.delivered, event_id)))


class RegistryEscalation(BaseModel):
    event_id: int
    incident_id: int


@app.post('/db/v1/registry-escalations', status_code=201)
def receive_escalation(body: RegistryEscalation):
    with connect() as conn:
        row = conn.execute('INSERT INTO registry_escalation_event (event_id, incident_id) VALUES (%s, %s) ON CONFLICT (event_id) DO NOTHING RETURNING *', (body.event_id, body.incident_id)).fetchone()
        if row is not None:
            conn.execute("INSERT INTO stand_notification (role, incident_id, message) VALUES ('operator', %s, 'Получено сообщение об эскалации')", (body.incident_id,))
        else:
            row = conn.execute('SELECT * FROM registry_escalation_event WHERE event_id=%s', (body.event_id,)).fetchone()
    return ok(row_to_dict(row))


class RegistryAck(BaseModel):
    actor: str = Field(max_length=200)


@app.post('/db/v1/registry/{card_id}/ack')
def atomic_registry_ack(card_id: int, body: RegistryAck):
    with connect() as conn:
        row = conn.execute('SELECT * FROM registry_card WHERE id=%s FOR UPDATE', (card_id,)).fetchone()
        if row is None:
            raise HTTPException(404, 'Карточка реестра не найдена')
        if row['ack_status'] != 'принято':
            row = conn.execute("UPDATE registry_card SET ack_status='принято', acked_at=now(), acked_by=%s WHERE id=%s RETURNING *", (body.actor, card_id)).fetchone()
            conn.execute("UPDATE stand_delivery SET state='принято', state_id=(SELECT id FROM stand_delivery_state WHERE code='принято') WHERE incident_id=%s", (row['incident_id'],))
    return ok(row_to_dict(row))


class ServiceSetting(BaseModel):
    code: str = Field(max_length=64)
    title: str = Field(max_length=200)


class TypeSetting(BaseModel):
    code: str = Field(max_length=64)
    title: str = Field(max_length=200)
    default_level: str = Field(max_length=16)


@app.put('/db/v1/services')
def put_service(body: ServiceSetting):
    return ok(one('INSERT INTO stand_service (code, title) VALUES (%s, %s) ON CONFLICT (code) DO UPDATE SET title=EXCLUDED.title RETURNING *', (body.code, body.title)))


@app.put('/db/v1/incident-types')
def put_incident_type(body: TypeSetting):
    return ok(one('INSERT INTO stand_incident_type (code, title, default_level, default_level_id) VALUES (%s, %s, %s, (SELECT id FROM stand_level WHERE code=%s)) ON CONFLICT (code) DO UPDATE SET title=EXCLUDED.title, default_level=EXCLUDED.default_level, default_level_id=EXCLUDED.default_level_id RETURNING *', (body.code, body.title, body.default_level, body.default_level)))
