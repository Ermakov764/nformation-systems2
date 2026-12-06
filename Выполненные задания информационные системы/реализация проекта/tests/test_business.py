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
            return {}
        with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)) as call:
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

    def test_signed_sessions_and_passwords(self):
        from service_b_business.app.auth import create_session, read_session, verify_password
        with patch.dict(os.environ, {'SESSION_SECRET': 'x' * 40, 'AUTH_PASSWORD_DUTY': 'correct'}):
            token = create_session('duty')
            self.assertEqual(read_session(token), 'duty')
            self.assertIsNone(read_session(token + 'x'))
            self.assertTrue(verify_password('duty', 'correct'))
            self.assertFalse(verify_password('duty', 'wrong'))
            self.assertFalse(verify_password('system', 'correct'))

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
