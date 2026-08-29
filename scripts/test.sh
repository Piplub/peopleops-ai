#!/usr/bin/env bash
# pytest 실행 — 통과 시 요약 한 줄, 실패 시에만 상세 출력.
# (AI 협업 시 전체 pytest 출력이 매번 컨텍스트에 들어가는 것을 막는다)
set -uo pipefail
cd "$(dirname "$0")/.."

OUT=$(.venv/bin/python -m pytest -q "$@" 2>&1)
CODE=$?
if [ $CODE -eq 0 ]; then
  echo "$OUT" | tail -1
else
  echo "$OUT" | grep -B 2 -A 12 -E "FAILED|ERROR|assert" | head -120
  echo "---"
  echo "$OUT" | tail -3
fi
exit $CODE
