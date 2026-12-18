#!/bin/sh
# Локальные проверки без загрузки пакетов. Интеграционный режим запускает временный PostgreSQL.
set -eu
cd "$(dirname "$0")/.."
mode=${1:---unit}
case "$mode" in --smoke|--unit|--integration) ;; *) echo 'Использование: sh scripts/test_suite.sh [--smoke|--unit|--integration] [каталог PostgreSQL]' >&2; exit 2;; esac
if [ -n "${STEND_TEST_PYTHON:-}" ]; then py=$STEND_TEST_PYTHON
elif [ -x .runtime/venv-3.12.16/bin/python ]; then py=.runtime/venv-3.12.16/bin/python
elif [ -x .venv/bin/python ]; then py=.venv/bin/python
else echo 'Не найдено окружение. Подготовьте зависимости локально или задайте STEND_TEST_PYTHON.' >&2; exit 2; fi
export RULE_SCHEDULER_ENABLED=false PYTHONNOUSERSITE=1 PIP_NO_INDEX=1
case "$mode" in
 --smoke) "$py" -m unittest discover -s tests -p test_http_smoke.py -v ;;
 --unit) "$py" -m unittest discover -s tests -v ;;
 --integration)
  pg=${2:-/usr/lib/postgresql/15/bin}
  if [ ! -x "$pg/initdb" ] || [ ! -x "$pg/pg_ctl" ]; then echo "Нет initdb или pg_ctl в $pg; интеграционные проверки не выполнены." >&2; exit 2; fi
  "$py" scripts/security_dast.py --pg-bin "$pg" --output "${STEND_DAST_OUTPUT:-.ci-logs/dast.json}" ;;
esac
