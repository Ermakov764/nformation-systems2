#!/usr/bin/env python3
"""Однократно создаёт настройки Compose и случайные пароли."""
import os
import secrets
from pathlib import Path

path = Path(__file__).resolve().parents[1] / '.env'
entries = {key: secrets.token_urlsafe(36) for key in (
    'POSTGRES_PASSWORD', 'DB_API_TOKEN', 'REGISTRY_TOKEN', 'SESSION_SECRET',
    'AUTH_PASSWORD_DUTY', 'AUTH_PASSWORD_SENIOR', 'AUTH_PASSWORD_OPERATOR', 'AUTH_PASSWORD_ADMIN',
)}
try:
    with open(path, 'x', encoding='utf-8', opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
        stream.writelines(f'{key}={value}\n' for key, value in entries.items())
except FileExistsError:
    raise SystemExit('Файл .env уже существует и не изменён. Проверьте его параметры Compose.')
print('Создан .env с паролями. Чтобы посмотреть пароли, выполните: cat .env')
