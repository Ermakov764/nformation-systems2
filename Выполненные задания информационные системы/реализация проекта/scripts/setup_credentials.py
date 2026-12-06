"""Создаёт локальные секреты без вывода паролей в терминал."""
from pathlib import Path
import secrets

path = Path(__file__).resolve().parents[1] / '.env'
if path.exists():
    raise SystemExit('Файл .env уже существует; для сохранения учётных данных он не изменён.')
entries = {'SESSION_SECRET': secrets.token_urlsafe(48)}
for role in ('DUTY', 'SENIOR', 'OPERATOR', 'ADMIN', 'AUDITOR'):
    entries['AUTH_PASSWORD_' + role] = secrets.token_urlsafe(18)
with open(path, 'x', encoding='utf-8', opener=lambda p, flags: __import__('os').open(p, flags, 0o600)) as stream:
    stream.writelines(f'{key}={value}\n' for key, value in entries.items())
print('Создан .env с учётными данными. Откройте его локально для просмотра паролей.')
