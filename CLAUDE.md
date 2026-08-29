# PeopleOps AI — 프로젝트 지침

## 불변 원칙 (설계 결정 — 변경 금지)

- **AI는 사람을 판단하지 않는다**: AI = Detect→Explain→Investigate→Draft,
  사람 = Judge→Communicate→Decide. LLM은 수치 계산·정책 창작·인과 단정·개인 진단
  (번아웃/심리/성과) 금지 — 모든 숫자는 Python 분석 엔진이 계산한다.
- priority는 위험도가 아니라 **"HR 검토 우선순위"** (HIGH/ATTENTION/CANDIDATE/DATA_QUALITY).
  "위험/위기/심각" 표현 금지.
- 용어: "연차 사용일 비율(leave_day_rate)"만 사용. headcount는 roster(end_date) 기준.
- 기본 모델 claude-sonnet-5, `PEOPLEOPS_MODEL`/`PEOPLEOPS_EFFORT` env override, max_tokens 8192.
- 가드레일 이중화: pre-check(check_forbidden_request) + post-validator(agent/validators.py).
- 팔로업은 항상 AI_DRAFT로 시작, 발송 기능 없음.

## 명령

```bash
source .venv/bin/activate
python generate_data.py --check     # 커밋 CSV drift 검증 (seed 20260828 결정적)
scripts/test.sh                     # pytest — 실패 시에만 상세 출력 (토큰 절약)
streamlit run app.py                # 키 없으면 chat만 비활성, 나머지 전 기능 동작
```

## 작업 규율

- 구현·검증 전: **bug-check 스킬** 필수 (실전 버그에서 추출한 누적 규칙).
- 주요 라운드 커밋 전: **dual-review 스킬** (Codex 이중 리뷰) 필수.
- 버그 보고 형식: ①증상 ②기술적 원인 ③과정상 오류 ④수정 ⑤재발 방지 —
  새 계급의 교훈은 bug-check 스킬에 규칙으로 추가해 루프를 닫는다.

## 주의

- API 키는 .env에만 (gitignore됨) — 코드·커밋·채팅에 절대 노출 금지.
- data/*.json 런타임 store는 gitignore — 커밋 대상 아님.
- LLM 통합 테스트 3건은 ANTHROPIC_API_KEY 없으면 skip (정상).
