import os
import unittest
from unittest.mock import AsyncMock, patch

os.environ['RULE_SCHEDULER_ENABLED'] = 'false'
from service_b_business.app import main


class BusinessTests(unittest.TestCase):
    def test_interface_is_served(self):
        import asyncio
        from pathlib import Path
        response = asyncio.run(main.interface())
        self.assertIn('Инциденты стенда', Path(response.path).read_text())

    def test_rule_b_retries_and_escalates(self):
        incident = {'id': 7, 'level': 'L3', 'delivery_state': 'отправлено',
                    'delivery_sent_at': '2026-01-01T10:00:00Z', 'delivery_attempts': 1}
        async def db(method, path, body=None):
            if path == '/db/v1/rules':
                return {'t1_minutes': 5, 't2_minutes': 15}
            if path == '/db/v1/incidents':
                return [incident]
            if path == '/db/v1/incidents/7/escalate':
                return {'changed': True}
            return {}
        with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)) as call, patch.object(main, 'send_registry', new=AsyncMock(return_value=True)):
            import asyncio
            result = asyncio.run(main.evaluate_rules('system', '2026-01-01T10:06:00Z'))
            self.assertEqual(result['data'][0]['delivery'], 'повтор')
            call.assert_any_await('PATCH', '/db/v1/deliveries/7', {'state': 'повтор', 'attempt_count': 2})
            incident.update(delivery_state='повтор', delivery_attempts=2)
            result = asyncio.run(main.evaluate_rules('system', '2026-01-01T10:16:00Z'))
            self.assertEqual(result['data'][0]['delivery'], 'эскалация')

    def test_handover_captures_only_open_incidents(self):
        import asyncio
        rows = [dict(id=1, status='новый', service_title='Портал', type_title='Сбой', level='L3', delivery_state='отправлено', registry_ack='ожидает'),
                dict(id=2, status='закрыт')]
        async def db(method, path, body=None):
            if path == '/db/v1/incidents':
                return rows
            if path == '/db/v1/handovers':
                return {'id': 42, **body}
            return {}
        with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)):
            result = asyncio.run(main.create_handover(main.HandoverRequest(note='Смена'), 'duty', 'Иванов'))
        self.assertEqual([x['id'] for x in result['data']['incidents']], [1])
        self.assertEqual(result['data']['incidents'][0]['delivery_state'], 'отправлено')

    def test_only_senior_can_accept_handover(self):
        import asyncio
        with self.assertRaises(main.HTTPException) as error:
            asyncio.run(main.accept_handover(1, 'duty', 'Иванов'))
        self.assertEqual(error.exception.status_code, 403)

    def test_registry_send_checks_allowlist(self):
        import asyncio
        incident = dict(id=11, level='L3', service_title='Портал', type_title='Сбой', description='ошибка', accumulation_flag=False, accumulation_note='')
        with patch.dict(os.environ, {'REGISTRY_URL': 'http://other/path', 'REGISTRY_ALLOWED_URL': 'http://registry/path', 'REGISTRY_TOKEN': 'secret'}):
            with patch.object(main, 'db_call', new=AsyncMock()) as db:
                self.assertFalse(asyncio.run(main.send_registry(incident)))
                self.assertEqual(db.await_args.args[2]['result'], 'ValueError')

    def test_invalid_rule_threshold_rejected(self):
        import asyncio
        body = main.RuleSettings(n=3, t_minutes=60, t1_minutes=10, t2_minutes=5, webhook_enabled=True)
        with self.assertRaises(main.HTTPException) as error:
            asyncio.run(main.update_rules(body, 'admin', 'admin'))
        self.assertEqual(error.exception.status_code, 422)

    def test_escalation_webhook_failure_remains_pending(self):
        import asyncio
        import httpx
        async def db(method, path, body=None):
            if path == '/db/v1/rules':
                return {'webhook_enabled': True}
            if path == '/db/v1/escalation-outbox':
                return [{'id': 8, 'incident_id': 7}]
            return {}
        async def fail(*args, **kwargs):
            raise httpx.ConnectError('offline')
        with patch.dict(os.environ, {'REGISTRY_URL': 'http://registry/v1/cards', 'REGISTRY_ALLOWED_URL': 'http://registry/v1/cards', 'REGISTRY_TOKEN': 'token'}):
            with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)) as call, patch.object(httpx.AsyncClient, 'post', new=fail):
                asyncio.run(main.flush_escalation_outbox())
                call.assert_any_await('POST', '/db/v1/escalation-outbox/8', {'delivered': False})

    def test_signed_sessions_and_passwords(self):
        from service_b_business.app.auth import create_session, read_session, verify_password, hash_password
        with patch.dict(os.environ, {'SESSION_SECRET': 'x' * 40, 'AUTH_PASSWORD_DUTY': 'correct'}):
            token = create_session('ivanov', 'duty', 1)
            self.assertEqual(read_session(token)['username'], 'ivanov')
            self.assertIsNone(read_session(token + 'x'))
            stored = hash_password('correct')
            self.assertTrue(verify_password('correct', stored))
            self.assertFalse(verify_password('wrong', stored))

    def test_unavailable_database_returns_503(self):
        import asyncio
        import httpx
        async def fail(*args, **kwargs):
            raise httpx.ConnectError('offline')
        with patch.object(httpx.AsyncClient, 'request', new=fail):
            with self.assertRaises(main.HTTPException) as error:
                asyncio.run(main.db_call('GET', '/test'))
        self.assertEqual(error.exception.status_code, 503)


if __name__ == '__main__':
    unittest.main()
