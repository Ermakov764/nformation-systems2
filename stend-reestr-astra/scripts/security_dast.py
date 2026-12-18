#!/usr/bin/env python3
"""Повторяемые HTTP-проверки изолированной копии: временная БД, случайные порты и секреты."""
import argparse
import json
import os
import random
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[1]

def port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pg-bin', required=True, help='Каталог с initdb и pg_ctl')
    parser.add_argument('--output', default='.ci-logs/dast.json')
    parser.add_argument('--fuzz-cases', type=int, default=0, help='Число дополнительных некорректных запросов (до 5000)')
    parser.add_argument('--fuzz-seed', type=int, default=569392024)
    parser.add_argument('--fuzz-multiroute', action='store_true', help='Дополнительно проверять разные API и виды ошибочного ввода')
    args = parser.parse_args()
    if not 0 <= args.fuzz_cases <= 5000:
        parser.error('--fuzz-cases должен быть от 0 до 5000')
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    results = []
    def check(name, actual, expected):
        ok = actual == expected
        results.append({'id': name, 'expected': expected, 'observed': actual, 'passed': ok})
        print(f'{name}: {actual}, ожидалось {expected}: {"OK" if ok else "FAIL"}', flush=True)
    pg = Path(args.pg_bin).resolve()
    problem = None
    if not (pg / 'initdb').is_file() or not (pg / 'pg_ctl').is_file():
        problem = 'Не найдены initdb и pg_ctl'
    elif os.geteuid() == 0:
        problem = 'Проверку следует запускать непривилегированным пользователем'
    if problem:
        output.write_text(json.dumps({'tool': 'targeted HTTP security checks', 'results': [{'id': 'infrastructure', 'expected': 'ready', 'observed': problem, 'passed': False}]}, ensure_ascii=False, indent=2) + '\n')
        print(problem, file=sys.stderr)
        return 1
    env = os.environ.copy()
    passwords = {r: secrets.token_urlsafe(24) for r in ('duty', 'senior', 'operator', 'admin')}
    dbport, regport, webport = [port() for _ in range(3)]
    if len({dbport, regport, webport}) != 3:
        raise RuntimeError('Не удалось выделить разные порты')
    env.update({**{'AUTH_PASSWORD_' + r.upper(): p for r, p in passwords.items()},
        'SESSION_SECRET': secrets.token_urlsafe(48), 'DB_API_TOKEN': secrets.token_urlsafe(48),
        'REGISTRY_TOKEN': secrets.token_urlsafe(48), 'DB_BASE_URL': f'http://127.0.0.1:{dbport}',
        'REGISTRY_URL': f'http://127.0.0.1:{regport}/v1/cards',
        'REGISTRY_ALLOWED_URL': f'http://127.0.0.1:{regport}/v1/cards',
        'RULE_SCHEDULER_ENABLED': 'false', 'NO_PROXY': '127.0.0.1,localhost',
        'no_proxy': '127.0.0.1,localhost', 'PYTHONPATH': str(ROOT)})
    children = []
    started = False
    try:
        with tempfile.TemporaryDirectory(prefix='stend-ci-') as tmp:
            tmp = Path(tmp); data = tmp / 'data'; sock = tmp / 'socket'; sock.mkdir()
            try:
                subprocess.run([str(pg / 'initdb'), '-D', str(data), '--auth-local=trust', '--auth-host=reject', '--encoding=UTF8'], check=True, stdout=subprocess.DEVNULL)
                opts = '-c listen_addresses= -c unix_socket_directories=' + shlex.quote(str(sock)) + ' -c unix_socket_permissions=0700'
                subprocess.run([str(pg / 'pg_ctl'), '-D', str(data), '-l', str(tmp / 'postgres.log'), '-o', opts, '-w', 'start'], check=True, stdout=subprocess.DEVNULL)
                started = True
                env['DATABASE_URL'] = make_conninfo(host=str(sock), dbname='postgres', user=__import__('pwd').getpwuid(os.getuid()).pw_name)
                def launch(module, p):
                    proc = subprocess.Popen([sys.executable, '-m', 'uvicorn', module, '--host', '127.0.0.1', '--port', str(p), '--log-level', 'warning'], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    children.append(proc)
                    for _ in range(150):
                        if proc.poll() is not None:
                            raise RuntimeError(f'Служба {module} завершилась при запуске')
                        try:
                            if httpx.get(f'http://127.0.0.1:{p}/health', timeout=1, trust_env=False).status_code == 200:
                                return
                        except httpx.RequestError:
                            pass
                        time.sleep(.2)
                    raise RuntimeError(f'Служба {module} не запустилась')
                launch('service_c_db.app.main:app', dbport)
                launch('service_b_business.app.registry:app', regport)
                launch('service_b_business.app.main:app', webport)
                base = f'http://127.0.0.1:{webport}'
                header = {'X-Requested-By': 'stend-ui'}
                clients = {}
                with httpx.Client(trust_env=False, timeout=15) as guest:
                    check('unauthenticated', guest.get(base + '/api/v1/incidents', headers=header).status_code, 401)
                    check('db_without_token', guest.get(f'http://127.0.0.1:{dbport}/db/v1/accounts').status_code, 401)
                    card = {'incident_id': 1, 'level': 'L3', 'service_title': 'test', 'type_title': 'test', 'description': 'test'}
                    check('registry_without_token', guest.post(f'http://127.0.0.1:{regport}/v1/cards', json=card).status_code, 401)
                    check('untrusted_host', guest.get(base + '/', headers={'Host':'untrusted.invalid'}).status_code, 400)
                    for endpoint in ('/api/v1/accounts', '/api/v1/rules', '/api/v1/handovers', '/api/v1/audit/summary'):
                        check('unauthenticated_' + endpoint.rsplit('/', 1)[-1], guest.get(base + endpoint, headers=header).status_code, 401)
                    check('malformed_login_json', guest.post(base + '/auth/login', content=b'{', headers={'Content-Type': 'application/json'}).status_code, 422)
                    check('invalid_registry_token', guest.post(f'http://127.0.0.1:{regport}/v1/cards', json=card, headers={'X-Registry-Token': 'x' * 40}).status_code, 401)
                    response = guest.get(base + '/')
                    for name in ('content-security-policy', 'x-frame-options', 'x-content-type-options', 'cache-control'):
                        check('header_' + name, name in response.headers, True)
                try:
                    for role in passwords:
                        client = httpx.Client(trust_env=False, timeout=15)
                        clients[role] = client
                        check('login_' + role, client.post(base + '/auth/login', json={'role': role, 'password': passwords[role]}).status_code, 200)
                    duty, operator, senior = (clients[r] for r in ('duty', 'operator', 'senior'))
                    incident = {'service_code': 'portal', 'type_code': 'outage', 'description': 'Тестовый инцидент'}
                    check('operator_create_denied', operator.post(base + '/api/v1/incidents', headers=header, json=incident).status_code, 403)
                    check('forged_admin_role_denied', duty.get(base + '/api/v1/accounts', headers={**header, 'X-Role':'admin'}).status_code, 403)
                    check('missing_csrf_header', duty.get(base + '/api/v1/incidents').status_code, 403)
                    check('duty_registry_denied', duty.get(base + '/api/v1/registry/queue', headers=header).status_code, 403)
                    for label, value in [('empty', ''), ('too_long', 'x' * 4001), ('wrong_type', [])]:
                        check('invalid_description_' + label, duty.post(base + '/api/v1/incidents', headers=header, json={**incident, 'description':value}).status_code, 422)
                    check('oversized_body', duty.post(base + '/api/v1/incidents', headers=header, content=b'x' * 65000).status_code, 400)
                    response = duty.post(base + '/api/v1/incidents', headers=header, json=incident)
                    check('incident_create', response.status_code, 201)
                    record = response.json().get('data', {})
                    check('rule_a_level', record.get('level'), 'L3')
                    check('registry_delivery', record.get('delivery_state'), 'отправлено')
                    if record.get('registry_id'):
                        response = operator.post(base + '/api/v1/registry/cards/' + str(record['registry_id']) + '/ack', headers=header)
                        check('registry_ack', response.json().get('data', {}).get('delivery_state'), 'принято')
                    else:
                        check('registry_ack', 'card_missing', 'принято')
                    check('senior_summary', senior.get(base + '/api/v1/audit/summary', headers=header).status_code, 200)
                    if args.fuzz_cases:
                        rng = random.Random(args.fuzz_seed)
                        failures = []
                        for index in range(args.fuzz_cases):
                            variant = index % 5
                            if variant == 0:
                                body = b'{' + bytes(rng.randrange(32, 127) for _ in range(rng.randrange(0, 100)))
                                response = duty.post(base + '/api/v1/incidents', headers={**header, 'Content-Type': 'application/json'}, content=body)
                            else:
                                invalid = [None, [], {}, 'x' * rng.randrange(4001, 4200)][variant - 1]
                                response = duty.post(base + '/api/v1/incidents', headers=header, json={**incident, 'description': invalid})
                            if response.status_code != 422:
                                failures.append({'case': index, 'variant': variant, 'status': response.status_code})
                        results.append({'id': 'fuzz_invalid_incidents', 'seed': args.fuzz_seed,
                                        'cases': args.fuzz_cases, 'expected': 422,
                                        'failures': failures, 'passed': not failures})
                        print(f'Фаззинг: {args.fuzz_cases} запросов; отклонений: {len(failures)}', flush=True)
                    if args.fuzz_multiroute:
                        rng = random.Random(args.fuzz_seed)
                        failures = []
                        started_at = time.monotonic()
                        ident = record['id']
                        # Значения гарантированно не проходят валидацию и не меняют данные.
                        cases = [
                            ('incident_service', duty, 'POST', '/api/v1/incidents', {**incident, 'service_code': None}),
                            ('incident_type', duty, 'POST', '/api/v1/incidents', {**incident, 'type_code': {}}),
                            ('incident_author', duty, 'POST', '/api/v1/incidents', {**incident, 'author': []}),
                            ('level', duty, 'POST', f'/api/v1/incidents/{ident}/level', {'level': []}),
                            ('status', duty, 'PATCH', f'/api/v1/incidents/{ident}', {'status': {}}),
                            ('comment', duty, 'POST', f'/api/v1/incidents/{ident}/comments', {'text': None}),
                            ('assignee', duty, 'POST', f'/api/v1/incidents/{ident}/assignee', {'assignee': []}),
                            ('rules', clients['admin'], 'PUT', '/api/v1/rules', {'n': -1, 't_minutes': 1, 't1_minutes': 1, 't2_minutes': 2, 'webhook_enabled': True}),
                            ('account', clients['admin'], 'POST', '/api/v1/accounts', {'username': '../invalid', 'role': 'duty', 'password': 'short'}),
                            ('identifier', duty, 'GET', '/api/v1/incidents/not-an-integer', None),
                        ]
                        per_case = max(1, args.fuzz_cases // len(cases))
                        for label, client, method, path, body in cases:
                            for index in range(per_case):
                                # Extra поле с Unicode, границами и управляющими символами.
                                payload = dict(body) if body is not None else None
                                if payload is not None:
                                    payload['fuzz_extra'] = ''.join(rng.choices('а中\\n\\t\"\\\\<>😀', k=rng.randrange(0, 100)))
                                response = client.request(method, base + path, headers=header, json=payload)
                                if response.status_code != 422 or 'Traceback' in response.text:
                                    failures.append({'group': label, 'case': index, 'status': response.status_code})
                        results.append({'id': 'fuzz_multiroute', 'seed': args.fuzz_seed,
                                        'cases': per_case * len(cases), 'groups': [x[0] for x in cases],
                                        'seconds': round(time.monotonic() - started_at, 3),
                                        'expected': 422, 'failures': failures, 'passed': not failures})
                        print(f'Фаззинг нескольких API: {per_case * len(cases)} запросов; отклонений: {len(failures)}', flush=True)
                        payloads = ["' OR 1=1 --", '<script>alert(1)</script>', '${7*7}',
                                    '../../etc/passwd', 'Кириллица 中文 😀', 'a\n\tb',
                                    '\" \\\\ / \u2028', '<img src=x onerror=alert(1)>']
                        failures = []
                        for index, value in enumerate(payloads):
                            response = duty.post(base + '/api/v1/incidents', headers=header,
                                                 json={**incident, 'description': value})
                            if response.status_code != 201:
                                failures.append({'case': index, 'step': 'create', 'status': response.status_code})
                                continue
                            stored = response.json().get('data', {})
                            fetched = duty.get(base + '/api/v1/incidents/' + str(stored.get('id')), headers=header)
                            if fetched.status_code != 200 or fetched.json().get('data', {}).get('description') != value:
                                failures.append({'case': index, 'step': 'roundtrip', 'status': fetched.status_code})
                        results.append({'id': 'fuzz_valid_roundtrip', 'cases': len(payloads),
                                        'expected': 'создание и точное чтение', 'failures': failures,
                                        'passed': not failures})
                        print(f'Граничные строки и полезные нагрузки: {len(payloads)}; отклонений: {len(failures)}', flush=True)
                finally:
                    for client in clients.values(): client.close()
            finally:
                for proc in children:
                    if proc.poll() is None: proc.terminate()
                for proc in children:
                    try: proc.wait(timeout=10)
                    except subprocess.TimeoutExpired: proc.kill(); proc.wait()
                if started:
                    subprocess.run([str(pg / 'pg_ctl'), '-D', str(data), '-m', 'fast', '-w', 'stop'], check=False, stdout=subprocess.DEVNULL)
    except Exception as exc:
        results.append({'id':'infrastructure', 'expected':'started', 'observed': str(exc), 'passed':False})
        print('Ошибка испытательного стенда:', exc, file=sys.stderr)
    output.write_text(json.dumps({'tool':'targeted HTTP security checks', 'results':results}, ensure_ascii=False, indent=2) + '\n')
    print('Отчёт:', output)
    return 0 if results and all(r['passed'] for r in results) else 1

if __name__ == '__main__':
    sys.exit(main())
