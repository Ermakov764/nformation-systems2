"""Инциденты, сдача смены и отчёт старшего.

Создание карточки идёт в одном порядке: роль, входные данные,
правило A, правило C, доставка, журнал. Отказ в создании тоже пишется в журнал.
"""
from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from . import db_client, delivery, rules
from .roles import MESSAGES, PERMISSIONS, Role, actor_name, require_permission, known_role, refuse

router = APIRouter()


class IncidentIn(BaseModel):
    service_code: str = Field(min_length=1, max_length=64)
    type_code: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=4000)
    author: str | None = Field(default=None, max_length=200)


class LevelIn(BaseModel):
    level: str = Field(max_length=16)


class StatusIn(BaseModel):
    status: str = Field(max_length=64)


class HandoverRequest(BaseModel):
    note: str = Field(default="", max_length=4000)


class CommentRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class AssigneeRequest(BaseModel):
    assignee: str = Field(max_length=200)


@router.get("/api/v1/incident-types")
async def incident_types(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "incident.view", "settings.manage")
    return db_client.business_ok(await db_client.db_call("GET", "/db/v1/incident-types"), role)


@router.get("/api/v1/services")
async def services(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "incident.view", "settings.manage")
    return db_client.business_ok(await db_client.db_call("GET", "/db/v1/services"), role)


@router.get("/api/v1/incidents")
async def list_incidents(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "incident.view")
    return db_client.business_ok(await db_client.db_call("GET", "/db/v1/incidents"), role)


@router.get("/api/v1/incidents/{incident_id}")
async def get_incident(incident_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "incident.view")
    return db_client.business_ok(await db_client.load_incident(incident_id), role)


@router.post("/api/v1/incidents", status_code=201)
async def create_incident(
    body: IncidentIn,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = known_role(x_role)
    if "incident.create" not in PERMISSIONS[Role(role)]:
        await db_client.write_log(role, actor_name(x_actor, role), "отказ", "создание инцидента запрещено")
        refuse(403, MESSAGES[403])
    service = await db_client.find_code("/db/v1/services", body.service_code)
    incident_type = await db_client.find_code("/db/v1/incident-types", body.type_code)
    author = actor_name(x_actor, "Дежурный")
    created = await db_client.db_call(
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
    await db_client.write_history(created["id"], author, None, created["level"], "правило_A")
    await db_client.write_log(
        role,
        author,
        "создание",
        f"уровень {created['level']}, тип {body.type_code}, сервис {body.service_code}",
        created["id"],
    )
    rule_row = await db_client.db_call("GET", "/db/v1/rules")
    created = await rules.apply_rule_c(created, rule_row)
    if created["accumulation_flag"]:
        await db_client.write_log(role, "система", "правило_C", created["accumulation_note"], created["id"])
    await delivery.open_delivery(created, rule_row)
    created = await db_client.load_incident(created["id"])
    await db_client.write_log(role, "система", "доставка", f"состояние {created['delivery_state']}", created["id"])
    return db_client.business_ok(created, role)


@router.post("/api/v1/incidents/{incident_id}/level")
async def change_level(
    incident_id: int,
    body: LevelIn,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "incident.edit")
    if body.level not in db_client.LEVELS:
        refuse(400, MESSAGES[400])
    current = await db_client.load_incident(incident_id)
    if current["level"] != body.level:
        await db_client.db_call("PATCH", f"/db/v1/incidents/{incident_id}", {"level": body.level, "level_source": "вручную"})
        await db_client.write_history(incident_id, actor_name(x_actor, role), current["level"], body.level, "вручную")
        await db_client.write_log(role, actor_name(x_actor, role), "смена_уровня", f"{current['level']} → {body.level}", incident_id)
    updated = await db_client.load_incident(incident_id)
    if current["level"] == "L1" and updated["level"] != "L1" and updated["delivery_state"] == "не_требуется":
        rule_row = await db_client.db_call("GET", "/db/v1/rules")
        await db_client.db_call("PATCH", f"/db/v1/deliveries/{incident_id}", {"state": "отказ", "sent_at": db_client.as_iso(db_client.utcnow())})
        if rule_row["webhook_enabled"]:
            delivered = await delivery.send_registry(updated)
            await db_client.db_call(
                "PATCH",
                f"/db/v1/deliveries/{incident_id}",
                {"state": "отправлено" if delivered else "отказ", "attempt_count": 1},
            )
        await db_client.write_log(role, "система", "доставка", "маршрут после изменения уровня", incident_id)
    return db_client.business_ok(await db_client.load_incident(incident_id), role)


@router.patch("/api/v1/incidents/{incident_id}")
async def change_status(
    incident_id: int,
    body: StatusIn,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "incident.edit")
    if body.status not in db_client.STATUSES:
        refuse(400, MESSAGES[400])
    await db_client.load_incident(incident_id)
    await db_client.db_call("PATCH", f"/db/v1/incidents/{incident_id}", {"status": body.status})
    await db_client.write_log(role, actor_name(x_actor, role), "смена_статуса", f"статус {body.status}", incident_id)
    return db_client.business_ok(await db_client.load_incident(incident_id), role)


@router.get("/api/v1/incidents/{incident_id}/comments")
async def get_comments(incident_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "incident.view")
    await db_client.load_incident(incident_id)
    return db_client.business_ok(await db_client.db_call("GET", f"/db/v1/incidents/{incident_id}/comments"), role)


@router.post("/api/v1/incidents/{incident_id}/comments", status_code=201)
async def add_comment(
    incident_id: int,
    body: CommentRequest,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "incident.edit")
    await db_client.load_incident(incident_id)
    actor = actor_name(x_actor, role)
    result = await db_client.db_call("POST", "/db/v1/comments", {"incident_id": incident_id, "author": actor, "text": body.text})
    await db_client.write_log(role, actor, "комментарий", "Добавлен комментарий", incident_id)
    return db_client.business_ok(result, role)


@router.post("/api/v1/incidents/{incident_id}/assignee")
async def assign_incident(
    incident_id: int,
    body: AssigneeRequest,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "incident.edit")
    await db_client.load_incident(incident_id)
    await db_client.db_call("PATCH", f"/db/v1/incidents/{incident_id}", {"assignee": body.assignee})
    await db_client.write_log(role, actor_name(x_actor, role), "ответственный", body.assignee, incident_id)
    return db_client.business_ok(await db_client.load_incident(incident_id), role)


@router.get("/api/v1/handovers")
async def handovers(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "shift.create", "shift.accept")
    return db_client.business_ok(await db_client.db_call("GET", "/db/v1/handovers"), role)


@router.post("/api/v1/handovers", status_code=201)
async def create_handover(
    body: HandoverRequest,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "shift.create")
    actor = actor_name(x_actor, role)
    incidents = await db_client.db_call("GET", "/db/v1/incidents")
    snapshot = [
        {key: row.get(key) for key in ("id", "service_title", "type_title", "level", "status", "delivery_state", "registry_ack")}
        for row in incidents
        if row["status"] in db_client.OPEN_STATUSES
    ]
    result = await db_client.db_call("POST", "/db/v1/handovers", {"author": actor, "note": body.note, "incidents": snapshot})
    await db_client.write_log(role, actor, "сдача_смены", f"Сдача {result['id']}, открытых карточек: {len(snapshot)}")
    return db_client.business_ok(result, role)


@router.post("/api/v1/handovers/{handover_id}/accept")
async def accept_handover(
    handover_id: int,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "shift.accept")
    actor = actor_name(x_actor, role)
    result = await db_client.db_call("POST", f"/db/v1/handovers/{handover_id}/accept", {"actor": actor})
    await db_client.write_log(role, actor, "приём_смены", f"Сдача {handover_id}")
    return db_client.business_ok(result, role)


@router.get("/api/v1/notifications")
async def notifications(x_role: str | None = Header(default=None, alias="X-Role")):
    role = known_role(x_role)
    return db_client.business_ok(await db_client.db_call("GET", f"/db/v1/notifications/{role}"), role)


@router.post("/api/v1/notifications/{notification_id}/read")
async def read_notification(notification_id: int, x_role: str | None = Header(default=None, alias="X-Role")):
    role = known_role(x_role)
    return db_client.business_ok(await db_client.db_call("POST", f"/db/v1/notifications/{notification_id}/read?role={role}"), role)


@router.get("/api/v1/auth-logs")
async def auth_log(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "logs.view")
    return db_client.business_ok(await db_client.db_call("GET", "/db/v1/auth-logs"), role)


@router.get("/api/v1/logs")
async def action_log(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "logs.view")
    return db_client.business_ok(await db_client.db_call("GET", "/db/v1/logs"), role)


@router.get("/api/v1/external-calls")
async def external_calls(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "logs.view")
    return db_client.business_ok(await db_client.db_call("GET", "/db/v1/external-calls"), role)


@router.get("/api/v1/audit/summary")
async def audit_summary(x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "reports.view")
    incidents = await db_client.db_call("GET", "/db/v1/incidents")
    by_level = {level: 0 for level in db_client.LEVELS}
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
    return db_client.business_ok(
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


@router.get("/api/v1/audit/report")
async def audit_report(
    start: str | None = None,
    end: str | None = None,
    x_role: str | None = Header(default=None, alias="X-Role"),
):
    role = require_permission(x_role, "reports.view")
    try:
        start_dt = db_client.clock(start) if start else None
        end_dt = db_client.clock(end) if end else None
        if start_dt and end_dt and start_dt > end_dt:
            raise ValueError()
    except (ValueError, HTTPException) as exc:
        raise HTTPException(status_code=422, detail=MESSAGES[422]) from exc
    incidents = await db_client.db_call("GET", "/db/v1/incidents")
    cards = await db_client.db_call("GET", "/db/v1/registry")
    by_card = {card["incident_id"]: card for card in cards}
    handovers_rows = await db_client.db_call("GET", "/db/v1/handovers")
    handovers_rows = [
        row for row in handovers_rows
        if (not start_dt or db_client.parse_dt(row["created_at"]) >= start_dt)
        and (not end_dt or db_client.parse_dt(row["created_at"]) <= end_dt)
    ]
    selected = [
        row for row in incidents
        if (not start_dt or db_client.parse_dt(row["opened_at"]) >= start_dt)
        and (not end_dt or db_client.parse_dt(row["opened_at"]) <= end_dt)
    ]
    by_level = {level: 0 for level in db_client.LEVELS}
    by_service: dict[str, int] = {}
    by_type: dict[str, int] = {}
    by_author: dict[str, int] = {}
    durations = []
    for row in selected:
        by_level[row["level"]] += 1
        for bucket, key in ((by_service, "service_title"), (by_type, "type_title"), (by_author, "author")):
            label = row[key]
            bucket[label] = bucket.get(label, 0) + 1
        card = by_card.get(row["id"])
        if card and card.get("acked_at") and row.get("delivery_sent_at"):
            durations.append((db_client.parse_dt(card["acked_at"]) - db_client.parse_dt(row["delivery_sent_at"])).total_seconds())
    routed = [row for row in selected if row["delivery_state"] not in {None, "не_требуется"}]
    waiting = [row for row in routed if row["delivery_state"] != "принято"]
    return db_client.business_ok(
        {
            "total": len(selected),
            "by_level": by_level,
            "by_service": by_service,
            "by_type": by_type,
            "by_author": by_author,
            "handover_snapshots": [
                {"id": row["id"], "created_at": row["created_at"], "author": row["author"], "open_incidents": len(row["incidents"])}
                for row in handovers_rows
            ],
            "routed": len(routed),
            "accepted": len(routed) - len(waiting),
            "without_ack": len(waiting),
            "without_ack_percent": round(100 * len(waiting) / len(routed), 2) if routed else 0,
            "mean_ack_seconds": round(sum(durations) / len(durations), 1) if durations else None,
            "escalation": sum(row["delivery_state"] == "эскалация" for row in selected),
            "accumulation": sum(bool(row["accumulation_flag"]) for row in selected),
        },
        role,
    )
