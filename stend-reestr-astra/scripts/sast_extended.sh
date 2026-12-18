#!/bin/sh
# ShellCheck и локальный semgrep-core; не использует Python CLI Semgrep.
set -u
cd "$(dirname "$0")/.." || exit 2
out=${1:-.sast-reports-extended}
mkdir -p "$out" || exit 2
status=0
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck --version > "$out/shellcheck-version.txt"
  shellcheck -f json razvernut.sh scripts/*.sh > "$out/shellcheck.json" || status=1
else
  echo 'ShellCheck не установлен: проверка не выполнена.' >&2
  status=2
fi
if [ -n "${STEND_SEMGREP_CORE:-}" ] && [ -x "$STEND_SEMGREP_CORE" ]; then
  "${STEND_SAST_PYTHON:-python3}" scripts/run_semgrep_core.py --core "$STEND_SEMGREP_CORE" --output "$out/semgrep.json" > "$out/semgrep.log" 2>&1 || status=1
  [ -s "$out/semgrep.json" ] || status=2
else
  echo 'Не задан исполняемый STEND_SEMGREP_CORE: проверка не выполнена.' >&2
  status=2
fi
exit "$status"
