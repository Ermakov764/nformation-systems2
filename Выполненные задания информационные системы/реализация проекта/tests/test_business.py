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
