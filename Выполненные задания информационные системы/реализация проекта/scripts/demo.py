#!/usr/bin/env python3
"""Короткий прогон сценариев живой API. Запускать, когда оба сервиса уже подняты."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BUSINESS = "http://127.0.0.1:8200"
DATA = "http://127.0.0.1:8300"


def call(method: str, url: str, role: str | None = None, body: dict | None = None, extra: dict | None = None) -> tuple[int, dict]:
    headers = {"Content-Type": "application/json"}
    if role:
        headers["X-Role"] = role
    if extra:
        headers.update(extra)
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read().decode()
            if raw.startswith("{") or raw.startswith("["):
                return response.status, json.loads(raw)
            return response.status, {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"raw": raw}
        return exc.code, payload


def need(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)
    print("ok:", message)


def main() -> None:
    code, _ = call("GET", f"{DATA}/health")
    need(code == 200, "слой данных отвечает")
    code, _ = call("GET", f"{BUSINESS}/health")
    need(code == 200, "бизнес-слой ходит в слой данных")
    code, _ = call("GET", f"{BUSINESS}/docs")
    need(code == 200, "Swagger открывается")

    code, created = call(
        "POST",
        f"{BUSINESS}/api/v1/incidents",
        "duty",
        {"service_code": "portal", "type_code": "outage", "description": "Портал не отвечает", "author": "Иванов И.И."},
    )
    card = created.get("data", {})
    need(code == 201 and card.get("level") == "L3" and card.get("level_source") == "правило_A", "правило A ставит L3")
    need(card.get("delivery_state") == "отправлено" and card.get("registry_id"), "L3 ушёл в реестр")

    code, queue = call("GET", f"{BUSINESS}/api/v1/registry/queue", "operator")
    found = next((item for item in queue.get("data", []) if item["id"] == card["registry_id"]), None)
    need(code == 200 and found is not None, "оператор видит очередь")

    ack_url = f"{BUSINESS}/api/v1/registry/cards/{card['registry_id']}/ack?actor={urllib.parse.quote('Петров П.П.')}"
    code, acked = call("POST", ack_url, "operator")
    need(code == 200 and acked.get("data", {}).get("delivery_state") == "принято", "подтверждение приёма видно на стенде")

    third = None
    for number in (1, 2, 3):
        code, third = call(
            "POST",
            f"{BUSINESS}/api/v1/incidents",
            "duty",
            {"service_code": "auth", "type_code": "remark", "description": f"Краткий таймаут {number}"},
        )
        need(code == 201, f"создан слабый инцидент {number}")
    need(third["data"]["level"] == "L3" and third["data"]["accumulation_flag"] is True, "правило C усилило третий инцидент")
    need("правило C" in third["data"]["accumulation_note"], "в карточке есть пометка накопления")

    code, denied = call(
        "POST",
        f"{BUSINESS}/api/v1/incidents",
        "operator",
        {"service_code": "portal", "type_code": "outage", "description": "Оператор не должен записать инцидент"},
    )
    need(code == 403, "оператор не может создать инцидент")

    code, summary = call("GET", f"{BUSINESS}/api/v1/audit/summary", "senior")
    need(code == 200 and summary.get("data", {}).get("total", 0) >= 4, "старший читает сводку")

    code, late = call(
        "POST",
        f"{BUSINESS}/api/v1/incidents",
        "duty",
        {"service_code": "backup", "type_code": "outage", "description": "Канал молчит"},
    )
    sent_at = datetime.fromisoformat(late["data"]["delivery_sent_at"].replace("Z", "+00:00"))
    plus_6 = (sent_at + timedelta(minutes=6)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    plus_20 = (sent_at + timedelta(minutes=20)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    code, retry = call("POST", f"{BUSINESS}/api/v1/rules/evaluate", "system", extra={"X-Now": plus_6})
    retry_row = next((item for item in retry.get("data", []) if item["incident_id"] == late["data"]["id"]), None)
    need(code == 200 and retry_row and retry_row["delivery"] == "повтор", "правило B повторяет отправку после T1")
    code, escalated = call("POST", f"{BUSINESS}/api/v1/rules/evaluate", "system", extra={"X-Now": plus_20})
    escalated_row = next((item for item in escalated.get("data", []) if item["incident_id"] == late["data"]["id"]), None)
    need(code == 200 and escalated_row and escalated_row["delivery"] == "эскалация", "правило B эскалирует после T2")

    code, logs = call("GET", f"{BUSINESS}/api/v1/logs", "senior")
    actions = {row.get("action") for row in logs.get("data", [])}
    need(code == 200 and "создание" in actions and "правило_B" in actions, "журнал действий пишется в базу")
    print("Сценарии прошли")


if __name__ == "__main__":
    main()
