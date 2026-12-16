import os
import unittest
from unittest.mock import ANY, AsyncMock, patch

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
            result = asyncio.run(main.evaluate_rules('senior', '2026-01-01T10:06:00Z'))
            self.assertEqual(result['data'][0]['delivery'], 'повтор')
            call.assert_any_await('PATCH', '/db/v1/deliveries/7', {'state': 'повтор', 'attempt_count': 2})
            incident.update(delivery_state='повтор', delivery_attempts=2)
            result = asyncio.run(main.evaluate_rules('senior', '2026-01-01T10:16:00Z'))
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

    def test_missing_role_header_rejected(self):
        import asyncio
        with self.assertRaises(main.HTTPException) as error:
            asyncio.run(main.require_role(None))
        self.assertEqual(error.exception.status_code, 400)

    def test_operator_cannot_create_incident(self):
        import asyncio
        body = main.IncidentIn(service_code='portal', type_code='outage', description='проверка роли')
        with patch.object(main, 'db_call', new=AsyncMock()) as db:
            with self.assertRaises(main.HTTPException) as error:
                asyncio.run(main.create_incident(body, 'operator', 'Оператор реестра'))
        self.assertEqual(error.exception.status_code, 403)
        db.assert_any_await('POST', '/db/v1/logs', {'role': 'operator', 'actor': 'Оператор реестра', 'action': 'отказ', 'incident_id': None, 'detail': 'создание инцидента запрещено'})
        posted = [call.args[1] for call in db.await_args_list if call.args[0] == 'POST']
        self.assertNotIn('/db/v1/incidents', posted)

    def test_operator_can_read_registry_queue(self):
        import asyncio
        async def db(method, path, body=None):
            if path == '/db/v1/registry':
                return [{'id': 1, 'level': 'L3', 'incident_id': 5}]
            return {}
        with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)):
            result = asyncio.run(main.registry_queue(None, 'operator'))
        self.assertEqual(result['data'][0]['level'], 'L3')

    def test_open_delivery_l1_skips_registry(self):
        import asyncio
        incident = {'id': 3, 'level': 'L1', 'service_title': 'Портал', 'type_title': 'Сбой'}
        rules = {'webhook_enabled': True}
        with patch.object(main, 'db_call', new=AsyncMock()) as db, patch.object(main, 'send_registry', new=AsyncMock()) as send:
            asyncio.run(main.open_delivery(incident, rules))
            db.assert_any_await('POST', '/db/v1/deliveries', {'incident_id': 3, 'state': 'не_требуется', 'sent_at': None, 'attempt_count': 0})
            send.assert_not_called()

    def test_open_delivery_l3_records_sent_when_registry_accepts(self):
        import asyncio
        incident = {'id': 4, 'level': 'L3', 'service_title': 'Портал', 'type_title': 'Сбой',
                    'description': 'сбой', 'accumulation_flag': False, 'accumulation_note': ''}
        rules = {'webhook_enabled': True}
        with patch.object(main, 'db_call', new=AsyncMock()) as db, patch.object(main, 'send_registry', new=AsyncMock(return_value=True)) as send:
            asyncio.run(main.open_delivery(incident, rules))
            send.assert_called_once()
            db.assert_any_await('PATCH', '/db/v1/deliveries/4', {'state': 'отправлено', 'attempt_count': 1})

    def test_rule_c_raises_level_when_threshold_met(self):
        import asyncio
        now = main.utcnow()
        opened = main.as_iso(now)
        incident = {'id': 10, 'service_id': 1, 'status': 'новый', 'opened_at': opened, 'level': 'L2'}
        peer = {'id': 9, 'service_id': 1, 'status': 'в_работе', 'opened_at': opened, 'level': 'L2'}
        rules = {'n': 2, 't_minutes': 60}

        async def db(method, path, body=None):
            if path == '/db/v1/incidents' and method == 'GET':
                return [incident, peer]
            if path.endswith('/10') and method == 'PATCH':
                return {}
            if path == '/db/v1/incidents/10' and method == 'GET':
                return {**incident, 'accumulation_flag': True, 'accumulation_note': 'x', 'level': 'L3'}
            if path == '/db/v1/level-history' and method == 'POST':
                return {}
            return {}

        with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)) as call:
            result = asyncio.run(main.apply_rule_c(incident, rules))
        self.assertEqual(result['level'], 'L3')
        call.assert_any_await('PATCH', '/db/v1/incidents/10', {'accumulation_flag': True, 'accumulation_note': ANY, 'level': 'L3', 'level_source': 'правило_C'})

    def test_evaluate_rules_retries_from_otkaz(self):
        import asyncio
        incident = {'id': 12, 'level': 'L3', 'delivery_state': 'отказ', 'delivery_sent_at': '2026-01-01T10:00:00Z', 'delivery_attempts': 1}

        async def db(method, path, body=None):
            if path == '/db/v1/rules':
                return {'t1_minutes': 5, 't2_minutes': 15, 'webhook_enabled': True}
            if path == '/db/v1/incidents':
                return [incident]
            return {}

        with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)), patch.object(main, 'send_registry', new=AsyncMock(return_value=True)):
            result = asyncio.run(main.evaluate_rules('senior', '2026-01-01T10:01:00Z'))
        self.assertEqual(result['data'][0]['delivery'], 'отправлено')

    def test_rule_b_before_t1_does_not_change_delivery(self):
        import asyncio
        incident = {'id': 7, 'level': 'L3', 'delivery_state': 'отправлено',
                    'delivery_sent_at': '2026-01-01T10:00:00Z', 'delivery_attempts': 1}

        async def db(method, path, body=None):
            if path == '/db/v1/rules':
                return {'t1_minutes': 5, 't2_minutes': 15, 'webhook_enabled': True}
            if path == '/db/v1/incidents':
                return [incident]
            return {}

        with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)) as call:
            result = asyncio.run(main.evaluate_rules('senior', '2026-01-01T10:04:59Z'))
        self.assertEqual(result['data'], [])
        self.assertFalse(any(item.args[0] == 'PATCH' for item in call.await_args_list))

    def test_rule_c_below_threshold_keeps_level(self):
        import asyncio
        now = main.utcnow()
        incident = {'id': 10, 'service_id': 1, 'status': 'новый', 'opened_at': main.as_iso(now), 'level': 'L2'}

        async def db(method, path, body=None):
            if path == '/db/v1/incidents' and method == 'GET':
                return [incident]
            return {}

        with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)) as call:
            result = asyncio.run(main.apply_rule_c(incident, {'n': 3, 't_minutes': 60}))
        self.assertEqual(result['level'], 'L2')
        self.assertFalse(any(item.args[0] == 'PATCH' for item in call.await_args_list))

    def test_system_cannot_shift_clock(self):
        import asyncio
        with self.assertRaises(main.HTTPException) as error:
            asyncio.run(main.evaluate_rules('system', '2026-01-01T10:06:00Z'))
        self.assertEqual(error.exception.status_code, 403)

    def test_failed_login_is_journaled_without_password(self):
        import asyncio

        async def db(method, path, body=None):
            if method == 'GET':
                return None
            return {}

        with patch.object(main, 'db_call', new=AsyncMock(side_effect=db)) as call:
            with self.assertRaises(main.HTTPException) as error:
                asyncio.run(main.login(main.LoginRequest(role='duty', password='wrong-password')))
        self.assertEqual(error.exception.status_code, 401)
        journal = call.await_args.args[2]
        self.assertEqual(journal['path'], '/auth/login')
        self.assertEqual(journal['detail'], 'неудачный вход')
        self.assertNotIn('wrong-password', str(journal))


if __name__ == '__main__':
    unittest.main()
