#!/bin/sh
# Локально извлекает только semgrep-core и ShellCheck; Python CLI Semgrep не устанавливается.
set -eu
cd "$(dirname "$0")/.."
if [ -n "${STEND_SAST_PYTHON:-}" ]; then py=$STEND_SAST_PYTHON
elif [ -x .runtime/python-3.12.16/python/bin/python3.12 ]; then py=.runtime/python-3.12.16/python/bin/python3.12
else echo 'Укажите STEND_SAST_PYTHON: нужен Python 3.12.' >&2; exit 2; fi
(cd offline/sast/extended && sha256sum -c SHA256SUMS)
mkdir -p .sast-extended/bin .sast-extended/shellcheck .sast-extended/core
"$py" scripts/extract_semgrep_core.py offline/sast/extended/wheels/semgrep-1.189.0-cp312-none-manylinux_2_34_x86_64.whl .sast-extended/core
dpkg-deb -x offline/sast/extended/shellcheck_0.9.0-1_amd64.deb .sast-extended/shellcheck
ln -sf "$(pwd)/.sast-extended/shellcheck/usr/bin/shellcheck" .sast-extended/bin/shellcheck
PATH="$(pwd)/.sast-extended/bin:$PATH"; export PATH
STEND_SEMGREP_CORE="$(pwd)/.sast-extended/core/semgrep-core"; export STEND_SEMGREP_CORE
STEND_SAST_PYTHON=$py; export STEND_SAST_PYTHON
exec sh scripts/sast_extended.sh "$@"
