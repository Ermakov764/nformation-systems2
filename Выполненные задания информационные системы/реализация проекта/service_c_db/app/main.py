"""Слой данных. Хранит PostgreSQL и не проверяет роли."""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
from fastapi import FastAPI, HTTPException
from psycopg.rows import dict_row
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[1]
SQL_DIR = ROOT / "sql"
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://stend:stend@127.0.0.1:5432/stend_reestr",
)

INCIDENT_PATCH = {
    "level",
    "level_source",
    "status",
    "description",
    "assignee",
    "accumulation_flag",
    "accumulation_note",
}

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
    description="PostgreSQL. Роли здесь не проверяются: это делает слой бизнес-логики.",
    version="1.0.0",
)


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
    statements: list[str] = []
    chunk: list[str] = []
    for line in text.splitlines():
        if line.strip().startswith("--"):
            continue
        chunk.append(line)
        if line.strip().endswith(";"):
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
    author: str
    service_id: int
    type_id: int
    description: str
    level: str
    level_source: str
    status: str = "новый"
    accumulation_flag: bool = False
    accumulation_note: str = ""


class IncidentPatch(BaseModel):
    level: str | None = None
    level_source: str | None = None
    status: str | None = None
    description: str | None = None
    assignee: str | None = None
    accumulation_flag: bool | None = None
    accumulation_note: str | None = None


class HistoryIn(BaseModel):
    incident_id: int
    actor: str
    old_level: str | None = None
    new_level: str
    source: str


class DeliveryIn(BaseModel):
    incident_id: int
    state: str
    sent_at: str | None = None
    attempt_count: int = 0


class DeliveryPatch(BaseModel):
    state: str | None = None
    sent_at: str | None = None
    attempt_count: int | None = None


class RegistryIn(BaseModel):
    incident_id: int
    level: str
    service_title: str
    type_title: str
    description: str
    accumulation_flag: bool = False
    accumulation_note: str = ""


class RegistryPatch(BaseModel):
    ack_status: str | None = None
    acked_at: str | None = None
    acked_by: str | None = None
    level: str | None = None
    accumulation_flag: bool | None = None
    accumulation_note: str | None = None


class LogIn(BaseModel):
    role: str
    actor: str
    action: str
    incident_id: int | None = None
    detail: str = ""


class AuthLogIn(BaseModel):
    role_code: str
    user_name: str = ""
    method: str
    path: str
    http_status: int
    detail: str = ""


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
    fields = {k: v for k, v in body.model_dump().items() if v is not None and k in INCIDENT_PATCH}
    if not fields:
        return get_incident(incident_id)
    sets = ", ".join(f"{name} = %s" for name in fields)
    with connect() as conn:
        cur = conn.execute(
            f"UPDATE stand_incident SET {sets} WHERE id = %s",
            (*fields.values(), incident_id),
        )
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
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if not fields:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "database", "error": "Пустое обновление"})
    sets = ", ".join(f"{name} = %s" for name in fields)
    with connect() as conn:
        guard = " AND state <> 'принято'" if fields.get("state") != "принято" else ""
        cur = conn.execute(
            f"UPDATE stand_delivery SET {sets} WHERE incident_id = %s{guard} RETURNING *",
            (*fields.values(), incident_id),
        )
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
        SELECT a.id, a.happened_at, r.code AS role_code, u.full_name AS user_name,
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
            INSERT INTO stand_auth_log (role_id, user_id, method, path, http_status, detail)
            SELECT r.id,
                   (SELECT id FROM stand_user WHERE full_name = %s LIMIT 1),
                   %s, %s, %s, %s
            FROM stand_role r
            WHERE r.code = %s
            RETURNING id
            """,
            (body.user_name, body.method, body.path, body.http_status, body.detail, body.role_code),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=400, detail={"ok": False, "layer": "database", "error": "Неизвестная роль журнала доступа"})
    return ok(one(
        """
        SELECT a.id, a.happened_at, r.code AS role_code, u.full_name AS user_name,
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
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if not fields:
        raise HTTPException(status_code=400, detail={"ok": False, "layer": "database", "error": "Пустое обновление"})
    sets = ", ".join(f"{name} = %s" for name in fields)
    with connect() as conn:
        cur = conn.execute(
            f"UPDATE registry_card SET {sets} WHERE id = %s RETURNING *",
            (*fields.values(), card_id),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail={"ok": False, "layer": "database", "error": "Карточка реестра не найдена"})
    return ok(row_to_dict(row))


class HandoverIn(BaseModel):
    author: str
    note: str = ""
    incidents: list[dict[str, Any]]


class HandoverAccept(BaseModel):
    actor: str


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
    role: str
    incident_id: int
    message: str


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
    url: str
    http_status: int | None = None
    result: str


@app.post('/db/v1/external-calls', status_code=201)
def external_call(body: ExternalCallIn):
    return ok(one('INSERT INTO stand_external_call (incident_id, url, http_status, result) VALUES (%s, %s, %s, %s) RETURNING *', (body.incident_id, body.url, body.http_status, body.result)))


@app.get('/db/v1/external-calls')
def external_calls():
    return ok(many('SELECT * FROM stand_external_call ORDER BY id DESC'))


class CommentIn(BaseModel):
    incident_id: int
    author: str
    text: str


@app.get('/db/v1/incidents/{incident_id}/comments')
def get_comments(incident_id: int):
    return ok(many('SELECT * FROM stand_comment WHERE incident_id=%s ORDER BY id', (incident_id,)))


@app.post('/db/v1/comments', status_code=201)
def add_comment(body: CommentIn):
    return ok(one('INSERT INTO stand_comment (incident_id, author, text) VALUES (%s, %s, %s) RETURNING *', (body.incident_id, body.author, body.text)))


class RuleSettings(BaseModel):
    n: int
    t_minutes: int
    t1_minutes: int
    t2_minutes: int
    webhook_enabled: bool


@app.patch('/db/v1/rules')
def update_rules(body: RuleSettings):
    return ok(one('UPDATE stand_rule_params SET n=%s, t_minutes=%s, t1_minutes=%s, t2_minutes=%s, webhook_enabled=%s WHERE id=1 RETURNING *', (body.n, body.t_minutes, body.t1_minutes, body.t2_minutes, body.webhook_enabled)))
