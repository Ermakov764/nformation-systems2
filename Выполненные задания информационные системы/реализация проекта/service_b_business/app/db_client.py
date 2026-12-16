"""Обращения бизнес-сервиса к слою данных.

Сюда сходятся заголовок доступа, чтение карточки и записи журнала.
Ответ пользователю не содержит текста SQL и тела ответа базы.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import HTTPException

from .roles import MESSAGES, refuse

DB_BASE_URL = os.environ.get("DB_BASE_URL", "http://127.0.0.1:8300").rstrip("/")
LEVELS = ("L1", "L2", "L3", "L4")
OPEN_STATUSES = {"новый", "в_работе", "нужен_разбор"}
STATUSES = OPEN_STATUSES | {"закрыт", "ложная_тревога"}


def db_headers() -> dict[str, str]:
    token = os.environ.get("DB_API_TOKEN", "")
    return {"X-Db-Token": token} if token else {}


def business_ok(data: Any, role: str) -> dict[str, Any]:
    return {"ok": True, "layer": "business", "called_db": True, "role": role, "data": data}


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def as_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clock(value: str | None) -> datetime:
    if not value:
        return utcnow()
    try:
        parsed = parse_dt(value.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=MESSAGES[400]) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


async def db_call(method: str, path: str, json_body: dict | None = None) -> Any:
    """Вызов слоя данных. Код 5xx и обрыв связи становятся 503 без текста базы."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.request(method, f"{DB_BASE_URL}{path}", json=json_body, headers=db_headers())
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail=MESSAGES[503]) from exc
    if response.status_code >= 400:
        code = response.status_code if response.status_code in MESSAGES and response.status_code < 500 else 503
        if response.status_code == 404:
            code = 404
        elif 400 <= response.status_code < 500 and response.status_code not in MESSAGES:
            code = 400
        refuse(code)
    payload = response.json()
    return payload.get("data", payload)


async def find_code(path: str, code: str) -> dict[str, Any]:
    rows = await db_call("GET", path)
    found = next((row for row in rows if row.get("code") == code), None)
    if found is None:
        refuse(404, "Объект не найден")
    return found


async def load_incident(incident_id: int) -> dict[str, Any]:
    return await db_call("GET", f"/db/v1/incidents/{incident_id}")


async def write_log(role: str, actor: str, action: str, detail: str, incident_id: int | None = None) -> None:
    await db_call(
        "POST",
        "/db/v1/logs",
        {"role": role, "actor": actor, "action": action, "incident_id": incident_id, "detail": detail},
    )


async def write_history(incident_id: int, actor: str, old_level: str | None, new_level: str, source: str) -> None:
    await db_call(
        "POST",
        "/db/v1/level-history",
        {"incident_id": incident_id, "actor": actor, "old_level": old_level, "new_level": new_level, "source": source},
    )
