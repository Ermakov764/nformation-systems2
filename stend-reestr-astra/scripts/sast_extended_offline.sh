#!/bin/sh
# Подготовка дополнительных анализаторов из архива, без системной установки и сети.
set -eu
cd "$(dirname "$0")/.."
if [ -n "${STEND_SAST_PYTHON:-}" ]; then py=$STEND_SAST_PYTHON
elif [ -x .runtime/python/bin/python3.12 ]; then py=.runtime/python/bin/python3.12
else echo 'Укажите STEND_SAST_PYTHON: нужен Python 3.12 с venv.' >&2; exit 2; fi
(cd offline/sast/extended && sha256sum -c SHA256SUMS)
mkdir -p .sast-extended/bin .sast-extended/shellcheck
if [ ! -x .sast-extended/venv/bin/python ]; then "$py" -m venv .sast-extended/venv; fi
PIP_CONFIG_FILE=/dev/null PYTHONNOUSERSITE=1 .sast-extended/venv/bin/python -m pip install --no-index --find-links=offline/sast/extended/wheels -r offline/sast/extended/requirements.txt
dpkg-deb -x offline/sast/extended/shellcheck_0.9.0-1_amd64.deb .sast-extended/shellcheck
ln -sf "$(pwd)/.sast-extended/shellcheck/usr/bin/shellcheck" .sast-extended/bin/shellcheck
PATH="$(pwd)/.sast-extended/bin:$(pwd)/.sast-extended/venv/bin:$PATH"; export PATH
exec sh scripts/sast_extended.sh "$@"
