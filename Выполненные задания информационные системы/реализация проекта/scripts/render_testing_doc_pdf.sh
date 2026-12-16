#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HTML="${ROOT}/../Документация БРПО/Матрица_переходов_и_покрытие_тестами.html"
PDF="${ROOT}/../Документация БРПО/Матрица_переходов_и_покрытие_тестами.pdf"
if [[ ! -f "$HTML" ]]; then
  echo "Не найден HTML: $HTML" >&2
  exit 1
fi
if [[ ! -d .venv-ci ]]; then
  python3 -m venv .venv-ci
fi
.venv-ci/bin/pip install -q weasyprint
.venv-ci/bin/weasyprint "$HTML" "$PDF"
echo "PDF: $PDF"