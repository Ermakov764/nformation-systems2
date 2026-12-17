#!/bin/sh
# Локальные модульные проверки без загрузки пакетов.
set -eu
cd "$(dirname "$0")/.."
if [ -x .runtime/venv/bin/python ]; then py=.runtime/venv/bin/python
elif [ -x .venv/bin/python ]; then py=.venv/bin/python
else echo 'Сначала подготовьте окружение Python из локального комплекта.' >&2; exit 1
fi
RULE_SCHEDULER_ENABLED=false "$py" -m unittest discover -s tests -v
