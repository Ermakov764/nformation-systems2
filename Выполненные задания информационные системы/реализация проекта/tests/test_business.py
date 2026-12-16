"""Инциденты, доставка и смены."""
import os
import unittest
from unittest.mock import AsyncMock, patch

os.environ["RULE_SCHEDULER_ENABLED"] = "false"

from service_b_business.app import db_client, delivery, incidents
from service_b_business.app.main import interface


class BusinessTests(unittest.TestCase):
    def test_interface_is_served(self):
        import asyncio
        from pathlib import Path
        response = asyncio.run(interface())
        self.assertIn("Инциденты стенда", Path(response.path).read_text())

    def test_handover_captures_only_open_incidents(self):
        import asyncio
        rows = [
            dict(id=1, status="новый", service_title="Портал", type_title="Сбой", level="L3", delivery_state="отправлено", registry_ack="ожидает"),
            dict(id=2, status="закрыт"),
        ]

        async def db(method, path, body=None):
            if path == "/db/v1/incidents":
                return rows
            if path == "/db/v1/handovers":
                return {"id": 42, **body}
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)):
            result = asyncio.run(incidents.create_handover(incidents.HandoverRequest(note="Смена"), "duty", "Иванов"))
        self.assertEqual([item["id"] for item in result["data"]["incidents"]], [1])
        self.assertEqual(result["data"]["incidents"][0]["delivery_state"], "отправлено")

    def test_registry_send_checks_allowlist(self):
        import asyncio
        incident = dict(id=11, level="L3", service_title="Портал", type_title="Сбой", description="ошибка", accumulation_flag=False, accumulation_note="")
        with patch.dict(os.environ, {"REGISTRY_URL": "http://other/path", "REGISTRY_ALLOWED_URL": "http://registry/path", "REGISTRY_TOKEN": "secret"}):
            with patch.object(db_client, "db_call", new=AsyncMock()) as db:
                self.assertFalse(asyncio.run(delivery.send_registry(incident)))
                self.assertEqual(db.await_args.args[2]["result"], "ValueError")

    def test_escalation_webhook_failure_remains_pending(self):
        import asyncio
        import httpx

        async def db(method, path, body=None):
            if path == "/db/v1/rules":
                return {"webhook_enabled": True}
            if path == "/db/v1/escalation-outbox":
                return [{"id": 8, "incident_id": 7}]
            return {}

        async def fail(*args, **kwargs):
            raise httpx.ConnectError("offline")

        with patch.dict(os.environ, {"REGISTRY_URL": "http://registry/v1/cards", "REGISTRY_ALLOWED_URL": "http://registry/v1/cards", "REGISTRY_TOKEN": "token"}):
            with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)) as call, patch.object(httpx.AsyncClient, "post", new=fail):
                asyncio.run(delivery.flush_escalation_outbox())
                call.assert_any_await("POST", "/db/v1/escalation-outbox/8", {"delivered": False})

    def test_open_delivery_l1_skips_registry(self):
        import asyncio
        incident = {"id": 3, "level": "L1", "service_title": "Портал", "type_title": "Сбой"}
        with patch.object(db_client, "db_call", new=AsyncMock()) as db, patch.object(delivery, "send_registry", new=AsyncMock()) as send:
            asyncio.run(delivery.open_delivery(incident, {"webhook_enabled": True}))
            db.assert_any_await("POST", "/db/v1/deliveries", {"incident_id": 3, "state": "не_требуется", "sent_at": None, "attempt_count": 0})
            send.assert_not_called()

    def test_open_delivery_l3_records_sent_when_registry_accepts(self):
        import asyncio
        incident = {
            "id": 4,
            "level": "L3",
            "service_title": "Портал",
            "type_title": "Сбой",
            "description": "сбой",
            "accumulation_flag": False,
            "accumulation_note": "",
        }
        with patch.object(db_client, "db_call", new=AsyncMock()) as db, patch.object(delivery, "send_registry", new=AsyncMock(return_value=True)) as send:
            asyncio.run(delivery.open_delivery(incident, {"webhook_enabled": True}))
            send.assert_called_once()
            db.assert_any_await("PATCH", "/db/v1/deliveries/4", {"state": "отправлено", "attempt_count": 1})


if __name__ == "__main__":
    unittest.main()
