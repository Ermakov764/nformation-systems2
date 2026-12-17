"""Быстрые HTTP-проверки без PostgreSQL; интеграцию они не заменяют."""
import os
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

os.environ['RULE_SCHEDULER_ENABLED'] = 'false'
from fastapi.testclient import TestClient
from service_b_business.app import main, registry


@asynccontextmanager
async def no_startup(_app):
    yield


class HttpSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous = main.app.router.lifespan_context
        main.app.router.lifespan_context = no_startup
        cls.client = TestClient(main.app, base_url='http://localhost')
        cls.reg = TestClient(registry.app)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.reg.close()
        main.app.router.lifespan_context = cls.previous

    def test_interface_and_security_headers(self):
        r = self.client.get('/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('Инциденты стенда', r.text)
        for name in ('content-security-policy', 'x-frame-options', 'x-content-type-options', 'cache-control'):
            self.assertIn(name, r.headers)

    def test_static_assets_available(self):
        for path in ('/static/app.js', '/static/styles.css'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_protected_endpoints_without_session(self):
        for path in ('/api/v1/incidents', '/api/v1/handovers', '/api/v1/accounts', '/api/v1/rules'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, headers={'X-Requested-By': 'stend-ui'}).status_code, 401)

    def test_untrusted_host_is_rejected(self):
        self.assertEqual(self.client.get('/', headers={'host': 'evil.example'}).status_code, 400)

    def test_oversize_payload_is_rejected(self):
        r = self.client.post('/auth/login', content=b'x' * 64001)
        self.assertEqual(r.status_code, 400)

    def test_bad_login_payload_hides_validation_details(self):
        r = self.client.post('/auth/login', json={})
        self.assertEqual(r.status_code, 422)
        self.assertNotIn('Traceback', r.text)

    def test_registry_health(self):
        self.assertEqual(self.reg.get('/health').json(), {'ok': True})

    def test_registry_token_required(self):
        body = {'incident_id': 1, 'level': 'L3', 'service_title': 'A', 'type_title': 'B', 'description': 'C'}
        with patch.dict(os.environ, {'REGISTRY_TOKEN': 'a' * 32}):
            for token in ('', 'b' * 32, 'short'):
                with self.subTest(token=token):
                    r = self.reg.post('/v1/cards', json=body, headers={'X-Registry-Token': token})
                    self.assertEqual(r.status_code, 401)

    def test_registry_accepts_authorized_card(self):
        body = {'incident_id': 1, 'level': 'L3', 'service_title': 'A', 'type_title': 'B', 'description': 'C'}
        with patch.dict(os.environ, {'REGISTRY_TOKEN': 'a' * 32}), patch.object(registry, 'db', new=AsyncMock(return_value={'id': 42})) as db:
            r = self.reg.post('/v1/cards', json=body, headers={'X-Registry-Token': 'a' * 32})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['data']['id'], 42)
        db.assert_awaited_once()

    def test_registry_rejects_long_input(self):
        body = {'incident_id': 1, 'level': 'L3', 'service_title': 'A' * 201, 'type_title': 'B', 'description': 'C'}
        with patch.dict(os.environ, {'REGISTRY_TOKEN': 'a' * 32}), patch.object(registry, 'db', new=AsyncMock()) as db:
            r = self.reg.post('/v1/cards', json=body, headers={'X-Registry-Token': 'a' * 32})
        self.assertEqual(r.status_code, 422)
        db.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
