#!/bin/sh
# Подготовка и запуск локального стенда без сети.
set -eu
cd "$(dirname "$0")"
umask 077
python3 scripts/verify_astra_packages.py --os-only
if [ "$(id -u)" -eq 0 ]; then
  echo 'Запускайте приложение от обычного пользователя, не через sudo.' >&2
  exit 1
fi
if [ "$(uname -m)" != x86_64 ]; then
  echo 'Этот комплект рассчитан на архитектуру x86-64.' >&2
  exit 1
fi
if [ ! -x /usr/lib/postgresql/15/bin/initdb ]; then
  echo 'PostgreSQL 15 отсутствует: устанавливаю пакеты из архива. Может потребоваться пароль sudo.'
  sh scripts/install_offline_packages.sh
  if [ ! -x /usr/lib/postgresql/15/bin/initdb ]; then
    echo 'Установка PostgreSQL 15 не завершена. Проверьте сообщения выше.' >&2
    exit 1
  fi
fi
runtime_dir=.runtime/python-3.12.16
venv_dir=.runtime/venv-3.12.16
if [ ! -x "$runtime_dir/python/bin/python3.12" ]; then
  (cd offline/runtime && sha256sum -c SHA256SUMS)
  mkdir -p "$runtime_dir"
  tar -xzf offline/runtime/python312.tar.gz -C "$runtime_dir"
fi
if [ ! -x "$venv_dir/bin/python" ]; then
  "$runtime_dir/python/bin/python3.12" -m venv "$venv_dir"
fi
PIP_CONFIG_FILE=/dev/null PYTHONNOUSERSITE=1 "$venv_dir/bin/python" -m pip install --no-index --find-links=offline/wheels -r service_b_business/requirements.txt -r service_c_db/requirements.txt
export PYTHONNOUSERSITE=1
exec "$venv_dir/bin/python" scripts/run_native.py
