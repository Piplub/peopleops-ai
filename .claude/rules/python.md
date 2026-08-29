---
paths:
  - "**/*.py"
---

# Python 규칙 (이 프로젝트)

- CSV는 항상 `encoding="utf-8-sig"` 로 읽고 쓴다 (BOM 유지).
- 파일 store 쓰기는 tempfile + `os.replace` 원자적 패턴만 사용한다.
- JSON 직렬화 전 numpy 스칼라는 `float()`/`int()` 변환 필수.
- 신규 ID는 UUID 기반 (`PREFIX-{uuid4.hex[:8]}`) — 순번 증가 금지.
- 금지 용어: "연차 사용률/소진율" → 항상 "연차 사용일 비율(leave_day_rate)".
- production 코드(analytics/tools/agent/app.py)에 PLANTED 상수·특정 팀명·E017 참조 금지
  (generate_data.py와 tests만 예외 — grep 테스트로 강제됨).
- 전체 규칙은 bug-check 스킬 참조.
