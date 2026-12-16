"""Правила A, B и C."""
import os
import unittest
from unittest.mock import ANY, AsyncMock, patch

os.environ["RULE_SCHEDULER_ENABLED"] = "false"

from fastapi import HTTPException

from service_b_business.app import admin, db_client, delivery, rules


class RuleTests(unittest.TestCase):
    def test_rule_b_escalates_after_timeout(self):
        import asyncio
        incident = {
            "id": 7,
            "level": "L3",
            "delivery_state": "отправлено",
            "delivery_sent_at": "2026-01-01T10:00:00Z",
            "delivery_attempts": 1,
        }

        async def db(method, path, body=None):
            if path == "/db/v1/rules":
                return {"t1_minutes": 5, "t2_minutes": 15}
            if path == "/db/v1/incidents":
                return [incident]
            if path == "/db/v1/incidents/7/escalate":
                return {"changed": True}
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)) as call, patch.object(delivery, "send_registry", new=AsyncMock(return_value=True)):
            result = asyncio.run(rules.evaluate_rules("senior", "2026-01-01T10:06:00Z"))
            self.assertEqual(result["data"][0]["delivery"], "повтор")
            call.assert_any_await("PATCH", "/db/v1/deliveries/7", {"state": "повтор", "attempt_count": 2})
            incident.update(delivery_state="повтор", delivery_attempts=2)
            result = asyncio.run(rules.evaluate_rules("senior", "2026-01-01T10:16:00Z"))
            self.assertEqual(result["data"][0]["delivery"], "эскалация")

    def test_rule_b_before_t1_does_not_change_delivery(self):
        import asyncio
        incident = {
            "id": 7,
            "level": "L3",
            "delivery_state": "отправлено",
            "delivery_sent_at": "2026-01-01T10:00:00Z",
            "delivery_attempts": 1,
        }

        async def db(method, path, body=None):
            if path == "/db/v1/rules":
                return {"t1_minutes": 5, "t2_minutes": 15, "webhook_enabled": True}
            if path == "/db/v1/incidents":
                return [incident]
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)) as call:
            result = asyncio.run(rules.evaluate_rules("senior", "2026-01-01T10:04:59Z"))
        self.assertEqual(result["data"], [])
        self.assertFalse(any(item.args[0] == "PATCH" for item in call.await_args_list))

    def test_evaluate_rules_retries_from_otkaz(self):
        import asyncio
        incident = {"id": 12, "level": "L3", "delivery_state": "отказ", "delivery_sent_at": "2026-01-01T10:00:00Z", "delivery_attempts": 1}

        async def db(method, path, body=None):
            if path == "/db/v1/rules":
                return {"t1_minutes": 5, "t2_minutes": 15, "webhook_enabled": True}
            if path == "/db/v1/incidents":
                return [incident]
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)), patch.object(delivery, "send_registry", new=AsyncMock(return_value=True)):
            result = asyncio.run(rules.evaluate_rules("senior", "2026-01-01T10:01:00Z"))
        self.assertEqual(result["data"][0]["delivery"], "отправлено")

    def test_rule_c_raises_level_when_threshold_met(self):
        import asyncio
        now = db_client.utcnow()
        opened = db_client.as_iso(now)
        incident = {"id": 10, "service_id": 1, "status": "новый", "opened_at": opened, "level": "L2"}
        peer = {"id": 9, "service_id": 1, "status": "в_работе", "opened_at": opened, "level": "L2"}

        async def db(method, path, body=None):
            if path == "/db/v1/incidents" and method == "GET":
                return [incident, peer]
            if path.endswith("/10") and method == "PATCH":
                return {}
            if path == "/db/v1/incidents/10" and method == "GET":
                return {**incident, "accumulation_flag": True, "accumulation_note": "x", "level": "L3"}
            if path == "/db/v1/level-history" and method == "POST":
                return {}
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)) as call:
            result = asyncio.run(rules.apply_rule_c(incident, {"n": 2, "t_minutes": 60}))
        self.assertEqual(result["level"], "L3")
        call.assert_any_await(
            "PATCH",
            "/db/v1/incidents/10",
            {"accumulation_flag": True, "accumulation_note": ANY, "level": "L3", "level_source": "правило_C"},
        )

    def test_rule_c_below_threshold_keeps_level(self):
        import asyncio
        now = db_client.utcnow()
        incident = {"id": 10, "service_id": 1, "status": "новый", "opened_at": db_client.as_iso(now), "level": "L2"}

        async def db(method, path, body=None):
            if path == "/db/v1/incidents" and method == "GET":
                return [incident]
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)) as call:
            result = asyncio.run(rules.apply_rule_c(incident, {"n": 3, "t_minutes": 60}))
        self.assertEqual(result["level"], "L2")
        self.assertFalse(any(item.args[0] == "PATCH" for item in call.await_args_list))

    def test_invalid_rule_threshold_rejected(self):
        import asyncio
        body = admin.RuleSettings(n=3, t_minutes=60, t1_minutes=10, t2_minutes=5, webhook_enabled=True)
        with self.assertRaises(HTTPException) as error:
            asyncio.run(admin.update_rules(body, "admin", "admin"))
        self.assertEqual(error.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
