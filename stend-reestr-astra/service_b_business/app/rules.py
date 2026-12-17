"""Правила A, B и C.

Правило A задаёт начальный уровень по типу карточки при создании.
Правило B следит за таймаутами доставки. Правило C поднимает уровень при накоплении.
Планировщик вызывает проверку от имени system и не может сдвигать учебные часы.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Header

from . import db_client, delivery
from .roles import MESSAGES, require_permission, refuse

router = APIRouter()


async def apply_rule_c(incident: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    """Поднимает L1 или L2 до L3, если за окно T набралось N открытых карточек сервиса."""
    rows = await db_client.db_call("GET", "/db/v1/incidents")
    cutoff = db_client.utcnow() - timedelta(minutes=rules["t_minutes"])
    same = []
    for row in rows:
        if row["service_id"] != incident["service_id"]:
            continue
        if row["status"] not in db_client.OPEN_STATUSES:
            continue
        if db_client.parse_dt(row["opened_at"]) >= cutoff:
            same.append(row)
    if len(same) < rules["n"]:
        return incident
    note = "правило C: инциденты " + ", ".join(str(row["id"]) for row in same)
    patch: dict[str, Any] = {"accumulation_flag": True, "accumulation_note": note}
    if incident["level"] in ("L1", "L2"):
        patch["level"] = "L3"
        patch["level_source"] = "правило_C"
        await db_client.write_history(incident["id"], "система", incident["level"], "L3", "правило_C")
    await db_client.db_call("PATCH", f"/db/v1/incidents/{incident['id']}", patch)
    return await db_client.load_incident(incident["id"])


@router.post("/api/v1/rules/evaluate")
async def evaluate_rules(
    x_role: str | None = Header(default=None, alias="X-Role"),
    x_now: str | None = Header(default=None, alias="X-Now"),
):
    """Повтор после T1 и эскалация после T2. Часы X-Now доступны только старшему."""
    role = require_permission(x_role, "reports.view", allow_system=True)
    if role not in {"system", "senior"}:
        refuse(403, MESSAGES[403])
    if x_now and role != "senior":
        refuse(403, MESSAGES[403])
    now = db_client.clock(x_now)
    rules = await db_client.db_call("GET", "/db/v1/rules")
    incidents = await db_client.db_call("GET", "/db/v1/incidents")
    changed: list[dict[str, Any]] = []
    for incident in incidents:
        if incident["delivery_state"] == "эскалация" and not incident.get("registry_ack") and rules["webhook_enabled"]:
            delivered = await delivery.send_registry(incident)
            if delivered:
                await db_client.db_call(
                    "POST",
                    "/db/v1/notifications",
                    {"role": "operator", "incident_id": incident["id"], "message": "В реестр поступил инцидент после эскалации"},
                )
            await db_client.db_call(
                "PATCH",
                f"/db/v1/deliveries/{incident['id']}",
                {"state": "эскалация", "attempt_count": incident["delivery_attempts"] + 1},
            )
            continue
        if incident["delivery_state"] not in {"отправлено", "повтор", "отказ"} or not incident["delivery_sent_at"]:
            continue
        sent_at = db_client.parse_dt(incident["delivery_sent_at"])
        state = incident["delivery_state"]
        elapsed = now - sent_at
        if incident["level"] in {"L3", "L4"} and elapsed >= timedelta(minutes=rules["t2_minutes"]):
            new_state = "эскалация"
        elif state == "отказ" and rules["webhook_enabled"]:
            delivered = await delivery.send_registry(incident)
            await db_client.db_call(
                "PATCH",
                f"/db/v1/deliveries/{incident['id']}",
                {"state": "отправлено" if delivered else "отказ", "attempt_count": incident["delivery_attempts"] + 1},
            )
            if delivered:
                if incident["level"] in {"L3", "L4"}:
                    await db_client.db_call(
                        "POST",
                        "/db/v1/notifications",
                        {"role": "operator", "incident_id": incident["id"], "message": "В реестр поступил инцидент после повторной отправки"},
                    )
                changed.append({"incident_id": incident["id"], "delivery": "отправлено"})
            continue
        elif incident["level"] in {"L3", "L4"} and state == "отправлено" and elapsed >= timedelta(minutes=rules["t1_minutes"]):
            delivered = await delivery.send_registry(incident)
            new_state = "повтор" if delivered else "отказ"
        else:
            continue
        attempt = incident["delivery_attempts"] + (1 if new_state in {"повтор", "отказ"} else 0)
        if new_state == "эскалация":
            result = await db_client.db_call("POST", f"/db/v1/incidents/{incident['id']}/escalate", {})
            if not result.get("changed"):
                continue
        else:
            await db_client.db_call("PATCH", f"/db/v1/deliveries/{incident['id']}", {"state": new_state, "attempt_count": attempt})
        changed.append({"incident_id": incident["id"], "delivery": new_state})
        await db_client.write_log(role, "система", "правило_B", f"доставка {new_state}", incident["id"])
    return db_client.business_ok(changed, role)
