"""Авторизация и права доступа."""
import os
import unittest
from unittest.mock import AsyncMock, patch

os.environ["RULE_SCHEDULER_ENABLED"] = "false"

from fastapi import HTTPException

from service_b_business.app import auth, db_client, delivery, incidents
from service_b_business.app.roles import require_role


class SecurityTests(unittest.TestCase):
    def test_operator_cannot_create_incident(self):
        import asyncio
        body = incidents.IncidentIn(service_code="portal", type_code="outage", description="проверка роли")
        with patch.object(db_client, "db_call", new=AsyncMock()) as db:
            with self.assertRaises(HTTPException) as error:
                asyncio.run(incidents.create_incident(body, "operator", "Оператор реестра"))
        self.assertEqual(error.exception.status_code, 403)
        self.assertIsInstance(error.exception.detail, str)
        db.assert_any_await(
            "POST",
            "/db/v1/logs",
            {"role": "operator", "actor": "Оператор реестра", "action": "отказ", "incident_id": None, "detail": "создание инцидента запрещено"},
        )
        posted = [call.args[1] for call in db.await_args_list if call.args[0] == "POST"]
        self.assertNotIn("/db/v1/incidents", posted)

    def test_admin_cannot_confirm_incident(self):
        import asyncio
        with self.assertRaises(HTTPException) as error:
            asyncio.run(delivery.ack_card(1, None, "admin", "Администратор"))
        self.assertEqual(error.exception.status_code, 403)

    def test_disabled_user_cannot_login(self):
        import asyncio

        async def db(method, path, body=None):
            if method == "GET":
                return {"username": "duty", "role": "duty", "active": False, "password_hash": "x", "session_version": 1}
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)):
            with self.assertRaises(HTTPException) as error:
                asyncio.run(auth.login(auth.LoginRequest(role="duty", password="correct-password")))
        self.assertEqual(error.exception.status_code, 401)
        self.assertNotIn("correct-password", error.exception.detail)

    def test_logout_invalidates_session(self):
        import asyncio
        response = asyncio.run(auth.logout())
        cookie = response.headers["set-cookie"]
        self.assertIn("stend_session=", cookie)
        self.assertIn("Max-Age=0", cookie)

    def test_failed_login_is_journaled_without_password(self):
        import asyncio

        async def db(method, path, body=None):
            if method == "GET":
                return None
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)) as call:
            with self.assertRaises(HTTPException) as error:
                asyncio.run(auth.login(auth.LoginRequest(role="duty", password="wrong-password")))
        self.assertEqual(error.exception.status_code, 401)
        journal = call.await_args.args[2]
        self.assertEqual(journal["path"], "/auth/login")
        self.assertEqual(journal["detail"], "неудачный вход")
        self.assertNotIn("wrong-password", str(journal))

    def test_signed_sessions_and_passwords(self):
        with patch.dict(os.environ, {"SESSION_SECRET": "x" * 40}):
            token = auth.create_session("ivanov", "duty", 1)
            self.assertEqual(auth.read_session(token)["username"], "ivanov")
            self.assertIsNone(auth.read_session(token + "x"))
            stored = auth.hash_password("correct")
            self.assertTrue(auth.verify_password("correct", stored))
            self.assertFalse(auth.verify_password("wrong", stored))

    def test_missing_role_header_rejected(self):
        with self.assertRaises(HTTPException) as error:
            require_role(None)
        self.assertEqual(error.exception.status_code, 400)

    def test_only_senior_can_accept_handover(self):
        import asyncio
        with self.assertRaises(HTTPException) as error:
            asyncio.run(incidents.accept_handover(1, "duty", "Иванов"))
        self.assertEqual(error.exception.status_code, 403)

    def test_system_cannot_shift_clock(self):
        import asyncio
        with self.assertRaises(HTTPException) as error:
            asyncio.run(rules_evaluate())
        self.assertEqual(error.exception.status_code, 403)

    def test_unavailable_database_returns_503(self):
        import asyncio
        import httpx

        async def fail(*args, **kwargs):
            raise httpx.ConnectError("offline")

        with patch.object(httpx.AsyncClient, "request", new=fail):
            with self.assertRaises(HTTPException) as error:
                asyncio.run(db_client.db_call("GET", "/test"))
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(error.exception.detail, "Сервис временно недоступен")
        self.assertNotIn("offline", error.exception.detail)

    def test_operator_can_read_registry_queue(self):
        import asyncio

        async def db(method, path, body=None):
            if path == "/db/v1/registry":
                return [{"id": 1, "level": "L3", "incident_id": 5}]
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)):
            result = asyncio.run(delivery.registry_queue(None, "operator"))
        self.assertEqual(result["data"][0]["level"], "L3")


def rules_evaluate():
    from service_b_business.app.rules import evaluate_rules
    return evaluate_rules("system", "2026-01-01T10:06:00Z")


if __name__ == "__main__":
    unittest.main()
