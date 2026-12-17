"""Доставка карточки в реестр и подтверждение приёма.

Адрес реестра берётся только из разрешённого значения окружения.
Пользователь видит итог операции, а не адрес и не текст исключения.
"""
from __future__ import annotations

import os
from typing import Any

import httpx
from fastapi import APIRouter, Header, HTTPException

from . import db_client
from .roles import MESSAGES, actor_name, require_permission, refuse

router = APIRouter()


def registry_channel() -> tuple[str, str, str]:
    return (
        os.environ.get("REGISTRY_URL", "http://registry:8400/v1/cards"),
        os.environ.get("REGISTRY_ALLOWED_URL", "http://registry:8400/v1/cards"),
        os.environ.get("REGISTRY_TOKEN", ""),
    )


async def post_registry(url: str, token: str, payload: dict[str, Any]) -> int:
    async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
        response = await client.post(url, headers={"X-Registry-Token": token}, json=payload)
    response.raise_for_status()
    return response.status_code


async def note_external(incident_id: int, url: str, status: int | None, result: str) -> None:
    await db_client.db_call(
        "POST",
        "/db/v1/external-calls",
        {"incident_id": incident_id, "url": url, "http_status": status, "result": result},
    )


async def send_registry(incident: dict[str, Any]) -> bool:
    """Отправляет карточку, только если адрес совпал с разрешённым."""
    url, allowed, token = registry_channel()
    status = None
    result = ""
    try:
        if not token or url != allowed:
            raise ValueError("Адрес не разрешён или токен не настроен")
        payload = {key: incident[key] for key in ("id", "level", "service_title", "type_title", "description", "accumulation_flag", "accumulation_note")}
        payload["incident_id"] = payload.pop("id")
        status = await post_registry(url, token, payload)
        result = "принято HTTP"
    except (httpx.HTTPError, ValueError) as exc:
        result = type(exc).__name__
    await note_external(incident["id"], url, status, result)
    return result == "принято HTTP"


async def flush_escalation_outbox() -> None:
    rules = await db_client.db_call("GET", "/db/v1/rules")
    if not rules["webhook_enabled"]:
        return
    target, allowed, token = registry_channel()
    for event in await db_client.db_call("GET", "/db/v1/escalation-outbox"):
        status = None
        delivered = False
        event_url = target.removesuffix("/cards") + "/escalations"
        try:
            if target != allowed or not target.endswith("/v1/cards") or not token:
                raise ValueError("Адрес webhook не разрешён")
            status = await post_registry(event_url, token, {"event_id": event["id"], "incident_id": event["incident_id"]})
            delivered = True
            result = "эскалация принята HTTP"
        except (httpx.HTTPError, ValueError) as exc:
            result = type(exc).__name__
        await note_external(event["incident_id"], event_url, status, result)
        await db_client.db_call("POST", f"/db/v1/escalation-outbox/{event['id']}", {"delivered": delivered})


async def open_delivery(incident: dict[str, Any], rules: dict[str, Any]) -> None:
    """L1 остаётся на стенде. L2–L4 уходят в реестр, если отправка включена."""
    level = incident["level"]
    state = "не_требуется" if level == "L1" else "отказ"
    sent_at = db_client.as_iso(db_client.utcnow()) if level != "L1" else None
    await db_client.db_call(
        "POST",
        "/db/v1/deliveries",
        {"incident_id": incident["id"], "state": state, "sent_at": sent_at, "attempt_count": 0},
    )
    if level == "L1" or not rules["webhook_enabled"]:
        return
    delivered = await send_registry(incident)
    await db_client.db_call(
        "PATCH",
        f"/db/v1/deliveries/{incident['id']}",
        {"state": "отправлено" if delivered else "отказ", "attempt_count": 1},
    )
    if delivered and level in {"L3", "L4"}:
        await db_client.db_call(
            "POST",
            "/db/v1/notifications",
            {"role": "operator", "incident_id": incident["id"], "message": f"Новый инцидент {level}: {incident['service_title']}"},
        )


@router.get("/api/v1/registry/queue")
async def registry_queue(level: str | None = None, x_role: str | None = Header(default=None, alias="X-Role")):
    role = require_permission(x_role, "registry.view")
    cards = await db_client.db_call("GET", "/db/v1/registry")
    if level is not None:
        if level not in db_client.LEVELS:
            refuse(422, MESSAGES[422])
        cards = [card for card in cards if card["level"] == level]
    order = {"L4": 0, "L3": 1, "L2": 2, "L1": 3}
    cards.sort(key=lambda card: (order.get(card["level"], 9), card["id"]))
    return db_client.business_ok(cards, role)


@router.post("/api/v1/registry/cards/{card_id}/ack")
async def ack_card(
    card_id: int,
    actor: str | None = None,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "registry.confirm")
    cards = await db_client.db_call("GET", "/db/v1/registry")
    card = next((item for item in cards if item["id"] == card_id), None)
    if card is None:
        refuse(404)
    if card["ack_status"] != "принято":
        acked_by = actor_name(x_actor, "Оператор реестра")
        target, allowed, token = registry_channel()
        if target != allowed or not token:
            refuse(503, MESSAGES[503])
        ack_url = f"{target}/{card_id}/ack"
        status = None
        try:
            status = await post_registry(ack_url, token, {"actor": acked_by})
        except httpx.HTTPError as exc:
            await note_external(card["incident_id"], ack_url, status, type(exc).__name__)
            raise HTTPException(status_code=503, detail=MESSAGES[503]) from exc
        await note_external(card["incident_id"], ack_url, status, "подтверждение принято HTTP")
        await db_client.write_log(role, acked_by, "приём", "реестр подтвердил карточку", card["incident_id"])
    return db_client.business_ok(await db_client.load_incident(card["incident_id"]), role)


@router.post("/api/v1/incidents/{incident_id}/send")
async def retry_delivery(
    incident_id: int,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "delivery.retry")
    incident = await db_client.load_incident(incident_id)
    if incident["level"] == "L1" or incident["delivery_state"] == "принято":
        refuse(409, MESSAGES[409])
    rules = await db_client.db_call("GET", "/db/v1/rules")
    if not rules["webhook_enabled"]:
        refuse(409, MESSAGES[409])
    sent = await send_registry(incident)
    state = incident["delivery_state"] if incident["delivery_state"] == "эскалация" else ("повтор" if sent else "отказ")
    await db_client.db_call(
        "PATCH",
        f"/db/v1/deliveries/{incident_id}",
        {
            "state": state,
            "sent_at": incident.get("delivery_sent_at") or db_client.as_iso(db_client.utcnow()),
            "attempt_count": (incident.get("delivery_attempts") or 0) + 1,
        },
    )
    await db_client.write_log(role, actor_name(x_actor, role), "ручная_отправка", "успех" if sent else "ошибка", incident_id)
    return db_client.business_ok(await db_client.load_incident(incident_id), role)


@router.post("/api/v1/incidents/{incident_id}/escalate")
async def escalate_incident(
    incident_id: int,
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
):
    role = require_permission(x_role, "delivery.retry")
    incident = await db_client.load_incident(incident_id)
    if incident["delivery_state"] in {"принято", "не_требуется", "эскалация"}:
        refuse(409, MESSAGES[409])
    result = await db_client.db_call("POST", f"/db/v1/incidents/{incident_id}/escalate", {})
    if not result["changed"]:
        refuse(409, MESSAGES[409])
    await db_client.write_log(role, actor_name(x_actor, role), "ручная_эскалация", "Доставка требует внимания", incident_id)
    return db_client.business_ok(await db_client.load_incident(incident_id), role)
