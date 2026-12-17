"""Авторизация и права доступа."""
import os
import time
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
                asyncio.run(auth.login(auth.LoginRequest(role="duty", password="correct-password"), login_request("198.51.100.4")))
        self.assertEqual(error.exception.status_code, 401)
        self.assertNotIn("correct-password", error.exception.detail)

    def test_login_locks_after_five_failures(self):
        import asyncio

        request = login_request("203.0.113.9")
        auth.ATTEMPTS.pop(("203.0.113.9", "lockuser"), None)

        async def db(method, path, body=None):
            return None

        body = auth.LoginRequest(role="lockuser", password="wrong-password")
        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)) as call:
            for _ in range(5):
                with self.assertRaises(HTTPException) as error:
                    asyncio.run(auth.login(body, request))
                self.assertEqual(error.exception.status_code, 401)
            calls_before_lock = call.await_count
            with self.assertRaises(HTTPException) as error:
                asyncio.run(auth.login(body, request))
        self.assertEqual(error.exception.status_code, 429)
        self.assertEqual(error.exception.detail, "Превышено количество попыток")
        self.assertEqual(call.await_count, calls_before_lock)
        auth.ATTEMPTS.pop(("203.0.113.9", "lockuser"), None)
        auth.ADDRESS_ATTEMPTS.pop("203.0.113.9", None)

    def test_login_lock_survives_many_other_names(self):
        auth.ATTEMPTS.clear()
        auth.ADDRESS_ATTEMPTS.clear()
        auth.FULL_UNTIL = 0.0
        auth.ATTEMPTS[("198.51.100.1", "duty")] = (5, time.time() + 60)
        for index in range(1005):
            auth.note_login_failure("198.51.100.50", f"name{index}")
        self.assertIn(("198.51.100.1", "duty"), auth.ATTEMPTS)
        self.assertTrue(auth.login_blocked("198.51.100.1", "duty"))
        self.assertTrue(auth.login_blocked("198.51.100.50", "another"))
        auth.ATTEMPTS.clear()
        auth.ADDRESS_ATTEMPTS.clear()
        auth.FULL_UNTIL = 0.0

    def test_one_address_locks_after_ten_names(self):
        import asyncio
        auth.ADDRESS_ATTEMPTS["203.0.113.77"] = (10, time.time() + 60)
        with patch.object(db_client, "db_call", new=AsyncMock()) as call:
            with self.assertRaises(HTTPException) as error:
                asyncio.run(auth.login(auth.LoginRequest(role="other", password="wrong-password"), login_request("203.0.113.77")))
        self.assertEqual(error.exception.status_code, 429)
        self.assertEqual(call.await_count, 0)
        auth.ADDRESS_ATTEMPTS.pop("203.0.113.77", None)

    def test_oversized_body_is_refused(self):
        import asyncio
        from service_b_business.app.main import remember_body

        class Request:
            headers = {"content-length": "70000"}
            url = type("URL", (), {"path": "/auth/login", "query": ""})()

            async def stream(self):
                yield b""

        self.assertFalse(asyncio.run(remember_body(Request())))

        class Chunked:
            headers = {}
            url = type("URL", (), {"path": "/auth/login", "query": ""})()

            async def stream(self):
                yield b"a" * 40_000
                yield b"b" * 40_000

        self.assertFalse(asyncio.run(remember_body(Chunked())))

    def test_logout_invalidates_session(self):
        import asyncio
        response = asyncio.run(auth.logout(login_request("198.51.100.10")))
        cookie = response.headers["set-cookie"]
        self.assertIn("stend_session=", cookie)
        self.assertIn("Max-Age=0", cookie)

        with patch.dict(os.environ, {"SESSION_SECRET": "x" * 40}):
            token = auth.create_session("duty", "duty", 1)
            request = login_request("198.51.100.10")
            request.scope["headers"] = [(b"cookie", f"stend_session={token}".encode())]
            request.__dict__.pop("_headers", None)
            request.__dict__.pop("_cookies", None)
            with patch.object(db_client, "db_call", new=AsyncMock()) as call:
                asyncio.run(auth.logout(request))
        call.assert_any_await("POST", "/db/v1/accounts/duty/session-version", {"version": 1})

    def test_failed_login_is_journaled_without_password(self):
        import asyncio

        async def db(method, path, body=None):
            if method == "GET":
                return None
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)) as call:
            with self.assertRaises(HTTPException) as error:
                asyncio.run(auth.login(auth.LoginRequest(role="duty", password="wrong-password"), login_request("198.51.100.8")))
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

    def test_forged_role_header_is_ignored(self):
        from fastapi.testclient import TestClient
        from service_b_business.app.main import app

        async def db(method, path, body=None):
            if str(path).startswith("/db/v1/accounts/"):
                return {"username": "duty", "role": "duty", "active": True, "session_version": 1, "password_hash": "x"}
            if path == "/db/v1/registry":
                return [{"id": 1, "level": "L3", "incident_id": 5}]
            return {}

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def no_startup(_app):
            yield

        previous = app.router.lifespan_context
        app.router.lifespan_context = no_startup
        try:
            with patch.dict(os.environ, {"SESSION_SECRET": "x" * 40}):
                token = auth.create_session("duty", "duty", 1)
                with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)):
                    with TestClient(app, base_url="http://localhost") as client:
                        response = client.get(
                            "/api/v1/registry/queue",
                            headers={"X-Role": "operator", "X-Requested-By": "stend-ui"},
                            cookies={"stend_session": token},
                        )
        finally:
            app.router.lifespan_context = previous
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("L3", response.text)

    def test_untrusted_host_is_rejected(self):
        from fastapi.testclient import TestClient
        from service_b_business.app.main import app
        client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
        response = client.get("/", headers={"host": "attacker.example"})
        self.assertEqual(response.status_code, 400)

    def test_operator_can_read_registry_queue(self):
        import asyncio

        async def db(method, path, body=None):
            if path == "/db/v1/registry":
                return [{"id": 1, "level": "L3", "incident_id": 5}]
            return {}

        with patch.object(db_client, "db_call", new=AsyncMock(side_effect=db)):
            result = asyncio.run(delivery.registry_queue(None, "operator"))
        self.assertEqual(result["data"][0]["level"], "L3")


def login_request(address: str):
    from starlette.requests import Request
    return Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/auth/login", "raw_path": b"/auth/login",
        "query_string": b"", "headers": [], "client": (address, 50000), "server": ("test", 80),
    })


def rules_evaluate():
    from service_b_business.app.rules import evaluate_rules
    return evaluate_rules("system", "2026-01-01T10:06:00Z")


if __name__ == "__main__":
    unittest.main()
