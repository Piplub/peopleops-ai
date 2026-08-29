---
paths:
  - "app.py"
  - "components/**"
---

# Streamlit·컴포넌트 규칙 (이 프로젝트)

- session_state는 휘발성 — 화면/선택 내비 상태는 URL query param에 고정한다.
- 커스텀 컴포넌트(iframe)가 parent window에 남긴 리스너는 realm과 함께 죽는다 —
  매 실행 재소유(.onclick 재할당, 저장된 핸들러 제거 후 재바인딩), bind-once 가드 금지.
- DOM testid는 라이브 DOM을 덤프해 확인 후 사용 (버전마다 바뀜 — 1.62 기준 stLayoutWrapper).
- 폼 안 입력+버튼은 st.form으로 배칭 (blur-rerun race 방지).
- 테마 의존 색은 CSS light-dark() 사용, 서버에서 추측 금지.
- UI 변경 검증은 Playwright E2E로 상태 전환 경계(화면 전환·rerun·새로고침)를 넘어서 수행.
- 전체 규칙과 근거는 bug-check 스킬 참조.
