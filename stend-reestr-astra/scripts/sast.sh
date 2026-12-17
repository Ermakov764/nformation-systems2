#!/bin/sh
# Подготовка отдельного окружения и запуск анализа без обращения к сети.
set -eu
cd "$(dirname "$0")/.."
if [ -n "${STEND_SAST_PYTHON:-}" ]; then py=$STEND_SAST_PYTHON
elif [ -x .runtime/python/bin/python3.12 ]; then py=.runtime/python/bin/python3.12
else echo 'Нужен подготовленный Python 3.12; задайте STEND_SAST_PYTHON или разверните .runtime/python.' >&2; exit 2; fi
(cd offline/sast/wheels && sha256sum -c SHA256SUMS)
if [ ! -x .sast-venv/bin/python ]; then "$py" -m venv .sast-venv; fi
PIP_CONFIG_FILE=/dev/null PYTHONNOUSERSITE=1 .sast-venv/bin/python -m pip install --no-index --find-links=offline/sast/wheels -r offline/sast/requirements.txt
PYTHONNOUSERSITE=1 .sast-venv/bin/python scripts/run_sast.py "$@"
