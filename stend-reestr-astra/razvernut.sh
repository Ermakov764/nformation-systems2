#!/bin/sh
# Подготовка и запуск локального стенда без сети.
set -eu
cd "$(dirname "$0")"
umask 077
if [ "$(id -u)" -eq 0 ]; then
  echo 'Запускайте приложение от обычного пользователя, не через sudo.' >&2
  exit 1
fi
if [ "$(uname -m)" != x86_64 ]; then
  echo 'Этот комплект рассчитан на архитектуру x86-64.' >&2
  exit 1
fi
if [ ! -x /usr/lib/postgresql/11/bin/initdb ]; then
  echo 'PostgreSQL 11 отсутствует: устанавливаю пакеты из архива. Может потребоваться пароль sudo.'
  sh scripts/install_offline_packages.sh
  if [ ! -x /usr/lib/postgresql/11/bin/initdb ]; then
    echo 'Установка PostgreSQL 11 не завершена. Проверьте сообщения выше.' >&2
    exit 1
  fi
fi
if [ ! -x .runtime/python/bin/python3.12 ]; then
  (cd offline/runtime && sha256sum -c SHA256SUMS)
  mkdir -p .runtime
  tar -xzf offline/runtime/python312.tar.gz -C .runtime
fi
if [ ! -x .runtime/venv/bin/python ]; then
  .runtime/python/bin/python3.12 -m venv .runtime/venv
fi
PIP_CONFIG_FILE=/dev/null PYTHONNOUSERSITE=1 .runtime/venv/bin/python -m pip install --no-index --find-links=offline/wheels -r service_b_business/requirements.txt -r service_c_db/requirements.txt
export PYTHONNOUSERSITE=1
exec .runtime/venv/bin/python scripts/run_native.py
