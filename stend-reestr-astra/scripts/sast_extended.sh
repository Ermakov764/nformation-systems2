#!/bin/sh
# Дополнительные анализаторы должны быть заранее установлены доверенным способом.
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
if command -v semgrep >/dev/null 2>&1; then
  semgrep --version > "$out/semgrep-version.txt" || status=2
  SEMGREP_SEND_METRICS=off semgrep scan --error --disable-version-check --metrics=off --config offline/sast/rules/project.yml --json --output "$out/semgrep.json" --no-git-ignore service_b_business service_c_db scripts > "$out/semgrep.log" 2>&1 || status=1
  [ -s "$out/semgrep.json" ] || status=2
else
  echo 'Semgrep не установлен: проверка не выполнена.' >&2
  status=2
fi
exit "$status"
