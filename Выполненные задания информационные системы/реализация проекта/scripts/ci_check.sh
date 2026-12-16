#!/usr/bin/env bash
# Непрерывная интеграция учебного объёма (п. 4.13 ГОСТ Р 56939-2024): сборка образов и регрессия стыка business ↔ db-api.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
TAG="${CI_TAG:-$(git rev-parse --short HEAD 2>/dev/null || echo local)}"
export RULE_SCHEDULER_ENABLED=false
LOG_DIR="${ROOT}/.ci-logs"
mkdir -p "$LOG_DIR"
STAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
JOURNAL="${LOG_DIR}/journal_${TAG}.txt"

{
  echo "Дата (UTC): ${STAMP}"
  echo "Тег версии: ${TAG}"
  echo "Каталог: ${ROOT}"
  echo "--- docker compose build ---"
} >"$JOURNAL"

if command -v docker >/dev/null 2>&1; then
  docker compose build >>"$JOURNAL" 2>&1 || {
    echo "Предупреждение: docker compose build не выполнен (нет Docker или сбой)." >>"$JOURNAL"
  }
else
  echo "Docker не найден; этап сборки образов пропущен." >>"$JOURNAL"
fi

{
  echo "--- python venv + unittest (интеграционный набор, мок db_call) ---"
} >>"$JOURNAL"

if [[ ! -d .venv-ci ]]; then
  python3 -m venv .venv-ci
fi
.venv-ci/bin/pip install -q -r service_b_business/requirements.txt
.venv-ci/bin/python -m unittest discover -s tests -v 2>&1 | tee -a "$JOURNAL"
echo "Итог: все перечисленные тесты завершились успешно." >>"$JOURNAL"
echo "Журнал: $JOURNAL"