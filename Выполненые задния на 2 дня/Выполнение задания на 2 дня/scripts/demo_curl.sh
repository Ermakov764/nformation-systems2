#!/usr/bin/env bash
set -euo pipefail
B="http://127.0.0.1:8200"
C="http://127.0.0.1:8300"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
[[ -x "$PY" ]] || PY=python3

echo_http() {
  local label="$1" code="$2"
  echo "$label → HTTP $code"
}

echo "=== directories: subjects / teachers / groups / students ==="
curl -s -H "X-Role: methodist" "$B/api/v1/subjects" | "$PY" -m json.tool | head -n 25
curl -s -H "X-Role: methodist" "$B/api/v1/subjects/1" | "$PY" -m json.tool
curl -s -H "X-Role: methodist" "$B/api/v1/teachers" | "$PY" -m json.tool | head -n 25
curl -s -H "X-Role: methodist" "$B/api/v1/teachers/1" | "$PY" -m json.tool
curl -s -H "X-Role: director" "$B/api/v1/groups" | "$PY" -m json.tool | head -n 25
curl -s -H "X-Role: director" "$B/api/v1/groups/1" | "$PY" -m json.tool
curl -s -H "X-Role: auditor" "$B/api/v1/students" | "$PY" -m json.tool | head -n 35
curl -s -H "X-Role: auditor" "$B/api/v1/students/1" | "$PY" -m json.tool
curl -s -G -H "X-Role: auditor" --data-urlencode "group=ИВТ-101" \
  "$B/api/v1/students" | "$PY" -m json.tool | head -n 25

echo "=== methodist adds subject ==="
curl -s -X POST "$B/api/v1/subjects" \
  -H "Content-Type: application/json; charset=utf-8" \
  -H "X-Role: methodist" \
  -d '{"title":"Теория информации"}' | "$PY" -m json.tool

echo "=== health ==="
curl -s "$B/health" | "$PY" -m json.tool
curl -s "$C/health" | "$PY" -m json.tool

echo "=== list via business (calls DB) ==="
curl -s -H "X-Role: methodist" "$B/api/v1/assignments" | "$PY" -m json.tool | head -n 40

echo "=== create draft (approve path) ==="
CREATE=$(curl -s -X POST "$B/api/v1/assignments" \
  -H "Content-Type: application/json; charset=utf-8" \
  -H "X-Role: methodist" \
  -d '{"subject":"Тестовая дисциплина","teacher":"Иванов И.И.","group":"ИВТ-101","hours":18}')
echo "$CREATE" | "$PY" -m json.tool
ID=$(echo "$CREATE" | "$PY" -c "import sys,json; print(json.load(sys.stdin)['data']['id'])")

echo "=== patch draft $ID ==="
curl -s -X PATCH "$B/api/v1/assignments/$ID" \
  -H "Content-Type: application/json; charset=utf-8" \
  -H "X-Role: methodist" \
  -d '{"hours":24}' | "$PY" -m json.tool

echo "=== submit $ID ==="
curl -s -X POST -H "X-Role: methodist" "$B/api/v1/assignments/$ID/submit" | "$PY" -m json.tool

echo "=== approve $ID ==="
curl -s -X POST -H "X-Role: director" "$B/api/v1/assignments/$ID/approve" | "$PY" -m json.tool

echo "=== create draft (reject path) ==="
CREATE2=$(curl -s -X POST "$B/api/v1/assignments" \
  -H "Content-Type: application/json; charset=utf-8" \
  -H "X-Role: methodist" \
  -d '{"subject":"Дисциплина на отклонение","teacher":"Петрова А.С.","group":"ИВТ-102","hours":12}')
echo "$CREATE2" | "$PY" -m json.tool
ID2=$(echo "$CREATE2" | "$PY" -c "import sys,json; print(json.load(sys.stdin)['data']['id'])")

echo "=== submit $ID2 ==="
curl -s -X POST -H "X-Role: methodist" "$B/api/v1/assignments/$ID2/submit" | "$PY" -m json.tool

echo "=== reject $ID2 (director → отклонено) ==="
curl -s -X POST -H "X-Role: director" "$B/api/v1/assignments/$ID2/reject" | "$PY" -m json.tool

echo "=== teacher my / student my ==="
curl -s -G -H "X-Role: teacher" \
  --data-urlencode "teacher=Иванов И.И." \
  "$B/api/v1/teachers/me/assignments" | "$PY" -m json.tool | head -n 40
echo "---"
curl -s -G -H "X-Role: student" \
  --data-urlencode "group=ИВТ-101" \
  "$B/api/v1/students/me/assignments" | "$PY" -m json.tool | head -n 40

echo "=== auditor read ==="
curl -s -H "X-Role: auditor" "$B/api/v1/audit/assignments" | "$PY" -m json.tool | head -n 30

echo "=== denials 403 ==="
code=$(curl -s -o /tmp/aud.json -w "%{http_code}" -X POST "$B/api/v1/assignments" \
  -H "Content-Type: application/json" \
  -H "X-Role: auditor" \
  -d '{"subject":"X","teacher":"Y","group":"Z","hours":1}')
echo_http "auditor create" "$code"
"$PY" -m json.tool </tmp/aud.json

code=$(curl -s -o /tmp/stu.json -w "%{http_code}" -X POST "$B/api/v1/assignments" \
  -H "Content-Type: application/json" \
  -H "X-Role: student" \
  -d '{"subject":"X","teacher":"Y","group":"Z","hours":1}')
echo_http "student create" "$code"
"$PY" -m json.tool </tmp/stu.json

code=$(curl -s -o /tmp/tea.json -w "%{http_code}" -X POST \
  -H "X-Role: teacher" "$B/api/v1/assignments/$ID/approve")
echo_http "teacher approve" "$code"
"$PY" -m json.tool </tmp/tea.json

code=$(curl -s -o /tmp/met.json -w "%{http_code}" -X POST \
  -H "X-Role: methodist" "$B/api/v1/assignments/$ID/reject")
echo_http "methodist reject" "$code"
"$PY" -m json.tool </tmp/met.json

code=$(curl -s -o /tmp/wrong.json -w "%{http_code}" \
  -H "X-Role: methodist" "$B/api/v1/teachers/me/assignments")
echo_http "methodist on teacher/me" "$code"
"$PY" -m json.tool </tmp/wrong.json

code=$(curl -s -o /tmp/badstat.json -w "%{http_code}" -X POST \
  -H "X-Role: director" "$B/api/v1/assignments/$ID/approve")
echo_http "approve already approved" "$code"
"$PY" -m json.tool </tmp/badstat.json

echo "=== DB layer direct list ==="
curl -s "$C/db/v1/assignments" | "$PY" -m json.tool | head -n 25

echo "DONE"
