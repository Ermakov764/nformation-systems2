#!/usr/bin/env python3
"""Локальный запуск без контейнеров; остановка и очистка по Ctrl+C."""
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / '.stend-data'
ENV_FILE = ROOT / '.env'


def postgres_bin():
    candidates = [p for p in ['/usr/lib/postgresql/15/bin/initdb'] if Path(p).is_file()]
    if not candidates:
        raise RuntimeError('Не найден сервер PostgreSQL (initdb). Установите пакеты из комплекта.')
    return Path(candidates[0]).parent


def wait_http(url, proc, seconds=45):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(seconds * 5):
        if proc.poll() is not None:
            raise RuntimeError(f'Процесс завершился с кодом {proc.returncode}; проверьте сообщения выше')
        try:
            with opener.open(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError):
            time.sleep(.2)
    raise RuntimeError(f'Сервис не запустился: {url}')


def main():
    if os.geteuid() == 0:
        raise RuntimeError('Запускайте приложение от обычного пользователя, не от root.')
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True)
    if STATE.is_symlink() or STATE.stat().st_uid != os.getuid():
        raise RuntimeError('Каталог данных должен принадлежать текущему пользователю.')
    os.chmod(STATE, 0o700)
    if not ENV_FILE.exists():
        subprocess.run([sys.executable, str(ROOT / 'scripts/setup_credentials.py')], check=True)
    if ENV_FILE.is_symlink() or ENV_FILE.stat().st_uid != os.getuid() or ENV_FILE.stat().st_mode & 0o077:
        raise RuntimeError('Файл .env должен принадлежать текущему пользователю и иметь права 600.')
    entries = dict(line.strip().split('=', 1) for line in ENV_FILE.read_text().splitlines() if '=' in line)
    for key in ('SESSION_SECRET', 'AUTH_PASSWORD_DUTY', 'AUTH_PASSWORD_SENIOR', 'AUTH_PASSWORD_OPERATOR', 'AUTH_PASSWORD_ADMIN'):
        if not entries.get(key):
            raise RuntimeError(f'В .env отсутствует {key}')
    import secrets
    from psycopg.conninfo import make_conninfo
    env = os.environ.copy()
    env.update(entries)
    env.update(DB_API_TOKEN=secrets.token_urlsafe(48), REGISTRY_TOKEN=secrets.token_urlsafe(48),
               DB_BASE_URL='http://127.0.0.1:8300', REGISTRY_URL='http://127.0.0.1:8400/v1/cards',
               REGISTRY_ALLOWED_URL='http://127.0.0.1:8400/v1/cards', NO_PROXY='127.0.0.1,localhost', no_proxy='127.0.0.1,localhost')
    env['PYTHONPATH'] = str(ROOT)
    pg = postgres_bin()
    pgdata = STATE / 'postgres'
    children = []
    started_pg = False
    with tempfile.TemporaryDirectory(prefix='stend-socket-') as sock:
        try:
            if not (pgdata / 'PG_VERSION').exists():
                if pgdata.exists():
                    raise RuntimeError('Обнаружен неполный каталог PostgreSQL; проверьте его вручную.')
                subprocess.run([str(pg / 'initdb'), '-D', str(pgdata), '--auth-local=trust', '--auth-host=reject', '--encoding=UTF8'], check=True)
            # Сервер доступен только через сокет в закрытом каталоге текущего пользователя.
            options = '-c listen_addresses= -c unix_socket_directories=' + shlex.quote(sock) + ' -c unix_socket_permissions=0700'
            subprocess.run([str(pg / 'pg_ctl'), '-D', str(pgdata), '-l', str(STATE / 'postgres.log'), '-o', options, '-w', 'start'], check=True)
            started_pg = True
            env['DATABASE_URL'] = make_conninfo(host=sock, dbname='postgres', user=os.environ.get('USER') or str(os.getuid()))
            def launch(module, port):
                p = subprocess.Popen([sys.executable, '-m', 'uvicorn', module, '--host', '127.0.0.1', '--port', str(port)], cwd=ROOT, env=env)
                children.append(p)
                return p
            db = launch('service_c_db.app.main:app', 8300)
            wait_http('http://127.0.0.1:8300/health', db)
            registry = launch('service_b_business.app.registry:app', 8400)
            wait_http('http://127.0.0.1:8400/health', registry)
            business = launch('service_b_business.app.main:app', 8200)
            wait_http('http://127.0.0.1:8200/health', business)
            print('\nСтенд готов: http://127.0.0.1:8200/', flush=True)
            print('Начальные пароли находятся в файле .env с правами 600. Для остановки нажмите Ctrl+C.', flush=True)
            while all(p.poll() is None for p in children):
                time.sleep(1)
            raise RuntimeError('Один из сервисов завершился; стенд остановлен.')
        finally:
            for p in children:
                if p.poll() is None:
                    p.terminate()
            for p in children:
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            if started_pg:
                subprocess.run([str(pg / 'pg_ctl'), '-D', str(pgdata), '-m', 'fast', '-w', 'stop'], check=False)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nСтенд остановлен.')
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'Ошибка запуска: {exc}', file=sys.stderr)
        sys.exit(1)
