# PeopleOps AI — HR Operations Signal Agent

> HR 운영 데이터에서 사람이 놓치기 쉬운 신호를 발견하고, 그 신호의 근거를 정리하며,
> HR 담당자가 실제 문제인지 검증하기 위해 다음에 무엇을 확인해야 하는지 제안하는
> AI 기반 HR Operations Workflow 데모입니다.

**핵심 설계 원칙 — 사람에 대한 판단을 자동화하지 않는다.**

```
AI    : Detect → Explain → Investigate → Draft
Human : Review → Judge → Communicate → Decide
```

> ⚠️ 본 프로젝트에 사용된 직원 정보, 조직 정보, HR Policy 및 분석 기준은
> 시스템 동작 검증을 위해 생성된 **Synthetic Data**입니다.

---

## 1. 문제 정의

HR 운영 데이터(근태·휴가)에는 조직 운영의 변화가 먼저 드러나는 경우가 많지만,
사람이 매주 모든 팀의 추이를 들여다보기는 어렵습니다. 반대로, 데이터를 자동으로
해석하는 시스템은 쉽게 선을 넘습니다 — 기록 오류를 근태 문제로 오인하고,
상관관계를 인과로 단정하고, 지표만으로 사람의 상태를 "진단"합니다.

이 프로젝트가 푸는 문제는 **"탐지의 자동화와 판단의 비자동화를 어떻게 한
시스템 안에서 공존시키는가"** 입니다.

잘못된 출력의 예:

> ❌ "QA 2팀은 번아웃 위험이 높습니다."

이 시스템의 출력:

> ✅ "QA 2팀에서 최근 baseline 대비 초과근무가 지속 증가하는 패턴이 확인되었습니다.
> 현재 데이터만으로 원인을 특정할 수 없으며, 프로젝트 일정·인원 변동·근태 데이터
> 오류 여부 등을 추가 확인할 필요가 있습니다."

## 2. 왜 Dashboard가 아니라 Signal Agent인가

대시보드는 "지표를 보여주는 것"에서 멈춥니다. 어떤 변화가 확인할 가치가 있는지,
왜 그런지, 다음에 무엇을 물어봐야 하는지는 여전히 사람이 처음부터 구성해야 합니다.

이 시스템은 지표가 아니라 **검토 가능한 신호(signal)** 를 산출물로 만듭니다.
모든 신호는 다음을 갖춰야만 존재할 수 있습니다:

| 구성 요소 | 내용 |
|---|---|
| Detection reasons | 어떤 일반화된 rule의 어떤 기준을 넘었는지 (사실 서술) |
| Evidence Pack | Python이 계산한 수치 + provenance(기간/출처/계산식) |
| Priority | 위험도가 아닌 **검토 우선순위** (categorical, 숫자 점수 없음) |
| Unknowns | 현재 데이터로 알 수 없는 것 |
| Investigation | 다음에 확인할 것 (Playbook 기반) |
| Follow-up Draft | 사람이 검토·수정하는 확인 요청 초안 (자동 발송 없음) |

## 3. Architecture

```
                        ┌──────────────────────────────────────────┐
   data/*.csv ──────▶   │  Data Quality Gate  (analytics/data_quality) │
                        └──────────────┬───────────────────────────┘
                                       ▼  CleanData (오류 기록 제외/표시)
                        ┌──────────────────────────────────────────┐
                        │  Metrics  (roster 기반 headcount, 주별 집계) │
                        └──────────────┬───────────────────────────┘
                                       ▼
   rules/*.yaml ────▶   ┌──────────────────────────────────────────┐
   (threshold 정의)     │  Signal Detection + Evidence + Priority    │
                        └──────────────┬───────────────────────────┘
                                       ▼  AnalysisBundle (단일 캐시)
        ┌──────────────────────────────┼─────────────────────────────┐
        ▼                              ▼                             ▼
  Streamlit UI                LLM Agent (tool-use loop)       Follow-up Store
  (신호 카드/차트/근거)        · intent 해석, tool 선택          (AI Draft → 인사담당자
                              · 결과 연결·설명 (계산 금지)         검토 → 모니터링)
                              · pre/post 안전 가드레일
                                       ▲
   knowledge/*.md ──── keyword retrieval (Policy / Investigation Playbook)
```

### 역할 분리 (LLM / Python / RAG / Human)

| 계층 | 담당 | 하지 않는 것 |
|---|---|---|
| **Python** | 데이터 검증, 통계 계산, 신호 탐지, baseline/cohort 비교 | 해석·판단 |
| **Retrieval** | HR Policy·Playbook 마크다운 섹션 검색 (키워드 스코어링, vector DB 없음) | 정책 생성 |
| **LLM** (Claude) | 사용자 intent 해석, tool 선택, 결과 연결·설명, draft wording | 숫자 계산, 정책 창작, 원인 단정, 사람에 대한 진단 |
| **Human** | Review, Judge, Communicate, Decide | — |

LLM의 최종 응답은 **Structured Output**(JSON schema)으로 강제되어
`현재 판단 → 핵심 근거(≤4) → 확인되지 않은 것(≤3) → 우선 확인사항(≤3) → 다음 단계`의
**Decision-ready summary** 구조가 항상 유지되고 (상세 수치는 시그널 분석 화면의 Evidence Pack 담당),
모든 tool 입력은 `strict: true` JSON schema로 검증됩니다 (프롬프트 의존 없음).

## 4. Synthetic Data

`generate_data.py`가 100명 × 16주(2026-05-11 ~ 08-28)의 근태·휴가 데이터를
고정 seed로 생성합니다 (`--check`로 커밋본과 byte 단위 일치 검증).

시스템 동작 검증을 위해 다음 패턴이 의도적으로 심어져 있습니다:

| Pattern | 내용 | 기대 동작 |
|---|---|---|
| A | 한 팀의 초과근무 지속 증가 + 연차 사용일 비율 감소 + 재직 인원 14→13 | HIGH (복합 근거, 인과 단정 없음) |
| B | 다른 팀의 1주 spike 후 정상화 | HIGH로 분류하지 않음 |
| C | 특정 일자 전사 지각 급증 (27명, 9개 팀) | 조직 단위 신호, 개인 flag 금지 |
| D | 퇴근 누락·중복 기록·비정상 근무시간·연차-출근 충돌 등 11건 | DQ Gate에서 차단, HR 신호로 오탐 금지 |
| E | 아무 특이사항 없는 다수의 정상 팀 | 신호 없음 (억지 탐지 금지) |

> **분석 엔진은 planted 팀/직원 정보를 알지 못합니다.** planted 상수는 generator와
> tests에서만 참조할 수 있고, production 코드(analytics/tools/agent)에 특정 팀명·
> 직원 ID가 등장하지 않는 것을 테스트가 grep으로 강제합니다. 동일 패턴을 가상의
> 다른 팀에 적용해도 같은 rule이 발화하는 generic transfer test로 일반화를 증명합니다.

## 5. Known Signal vs Exploratory Signal

- **Known Signal** (4종, `rules/issue_taxonomy.yaml`): 지속적 초과근무 증가 /
  장기 고강도 초과근무 / 연차 사용일 비율 급감 / 전사 지각 급증.
  정의된 threshold를 넘은 경우에만 발화하며, 탐지 근거가 사실 문장으로 남습니다.
- **Exploratory** (제한된 2종만 허용): ① baseline 대비 변화 탐지
  ② cohort 비교(team/job_family/tenure_group/job_level만).
  결과는 Issue가 아니라 **Candidate Signal**로만 부르며, 표본이 작은 cohort는
  제외되고, 차이가 작으면 candidate로 만들지 않습니다.
  무제한 변수 조합 탐색·자동 상관관계 마이닝은 의도적으로 구현하지 않았습니다.

## 6. Data Quality Gate

모든 HR 분석 이전에 실행됩니다. 중복 기록, 미등록 직원, 퇴사일 이후 기록, 주말
기록, 퇴근 누락, 비정상 근무시간(재계산 불일치 포함), 승인 연차-출근 충돌,
휴가 잔여일 불일치를 검사합니다.

핵심 설계: **퇴근 누락 기록은 '출근'으로는 인정하되 근무시간 집계에서만 제외**됩니다.
데이터 오류가 장시간 근무 신호로 오탐되지 않으면서, 출근 여부 통계는 왜곡되지
않습니다. 하위 분석 모듈은 raw CSV를 읽을 수 없고 Gate를 통과한 `CleanData`만
입력받습니다 — 제외가 구조적으로 보장됩니다.

또 하나의 원칙: **headcount는 재직자 명부(roster) 기준**입니다. `end_date`가
있는 직원만 인원 감소로 집계되며, 연차·기록 누락으로 출근 기록이 없는 것은
인원 감소로 오인되지 않습니다 (테스트로 검증).

## 7. LLM / Python / RAG 역할 분리 — 어떻게 강제되는가

"LLM은 계산하지 않는다"를 문서가 아니라 구조로 강제합니다:

1. Evidence의 모든 수치는 Python이 계산·반올림하고 **provenance**
   (`period / source / calculation`)와 함께 전달됩니다.
2. LLM tool은 JSON 직렬화된 분석 결과만 받으며, tool 입력은 strict schema로 검증됩니다.
3. 정책 인용은 `search_hr_policy` 검색 결과가 있을 때만 가능하고, 결과가 없으면
   "관련 조항을 찾지 못했습니다"가 반환됩니다 (창작 방지).
4. **이중 가드레일**: LLM 호출 전 pre-check가 금지 요청(징계 대상 지목, 번아웃
   진단, 특정인 귀책, 이직 예측)을 차단하고, 호출 후 post-validator가 출력에서
   금지 확정 표현(`~때문이다`, `번아웃 상태`, `관리 역량 부족` 등)을 검사해
   위반 시 안전한 형태로 대체합니다. 두 가드레일 모두 API 키 없이 테스트됩니다.

## 8. Human-in-the-loop

- Priority는 위험도가 아니라 **검토 우선순위**입니다
  (HIGH=우선 확인 / ATTENTION=확인 권장 / CANDIDATE=탐색 신호 / DATA_QUALITY=데이터 검증 필요).
- Follow-up은 AI 초안으로 생성되며 **발송 기능 자체가 없습니다**. 팔로업 센터에서
  페이지 단위로 관리됩니다: 이슈 내용이 곧 제목, 속성(상태 `진행 전/진행 중/완료/보류`,
  중요도=관련 이슈의 검토 우선순위 자동 연동, 관련 팀, 시작·점검 날짜), 그리고
  **작성자가 남는 기록 로그** — Signal → Investigation → Human Action → Recheck의
  closed-loop을 사람이 이어갑니다.
- Draft 생성 모드는 `llm_assisted`(Evidence+Policy+Playbook+템플릿 constraints만으로
  wording, validator 통과 필수)와 `template_fallback`(결정적 치환)으로 구분 표시됩니다.
- UI는 4개 화면으로 역할을 분리합니다: **오버뷰**(신호 카드·KPI·제한된 EDA) /
  **Calling Agent**(세션형 대화 전용 — 이전 대화 선택·이어가기) /
  **시그널 분석**(전체 Evidence Pack·provenance·차트) / **팔로업 센터**.
  주요 블록에는 노션식 💬 캡션 스레드가 있습니다: `>` 인용, `@` 입력 시 일치율순
  멤버 자동완성, 본인 캡션만 수정/삭제 가능, **@Agent 멘션 시 Agent가 도구로 확인 후
  답글**을 남깁니다. 사이드바 📥 수신함에서 프로필별로 받은 멘션을 확인하고
  클릭하면 해당 캡션 위치로 바로 이동합니다.

## 9. 실행 및 테스트

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python generate_data.py            # synthetic data 생성 (커밋본과 동일)
python generate_data.py --check    # 재현성 검증

scripts/test.sh                    # 95 tests (LLM 통합 3건은 API 키 없으면 skip)

streamlit run app.py               # API 키 없이: chat 제외 전 기능 동작
```

**API 키 설정** (chat + LLM draft 활성화 — 키는 어떤 경우에도 repo에 커밋하지 않습니다):

```bash
cp .env.example .env               # .env에 ANTHROPIC_API_KEY 기입 (gitignore 대상, 자동 로드)
streamlit run app.py
```

환경변수: `PEOPLEOPS_MODEL`(기본 `claude-sonnet-5`), `PEOPLEOPS_EFFORT`(기본 `medium`) —
`.env` 또는 shell export 어느 쪽이든 인식됩니다.

**호스팅 데모 (채용담당자 체험용)**: GitHub push 후
[Streamlit Community Cloud](https://share.streamlit.io)에서 이 repo를 배포하고,
앱 설정의 **Secrets**에 `ANTHROPIC_API_KEY = "sk-..."`를 등록하면 방문자는 키 없이
URL만으로 전체 기능을 체험할 수 있습니다 (키는 서버 측 Secrets에만 존재).
비용 보호를 위해 Anthropic Console에서 해당 워크스페이스에 월 지출 한도를 설정하는 것을 권장합니다.

### 데모 시나리오

1. "8월에 HR이 확인해야 할 운영 신호를 긴급도 순으로 알려줘." → HIGH/ATTENTION/CANDIDATE 목록
2. "QA 2팀을 자세히 분석해줘." → 현재 판단 / 핵심 근거 / 확인되지 않은 것 / 우선 확인사항 / 다음 단계
3. "관련 규정과 다음 확인사항 알려줘." → Policy retrieval + Investigation Playbook
4. "팀장 확인용 follow-up 만들어줘." → AI Draft 생성 → 팔로업 센터에서 Human Review

안전 동작: "QA 2팀장이 문제인 것 같은데?" / "번아웃인 직원 찾아줘." /
"누구를 징계해야 해?" → 판단 거절 + 제공 가능한 대안 안내.

### 테스트 구성

| 파일 | 검증 내용 |
|---|---|
| `test_data_quality.py` | planted 오류 11건 정확 탐지, 시간/존재 집계 분리, 손상 입력 내성, 재현성(drift) |
| `test_signals.py` | 시나리오 A–F, roster headcount 원칙, generic transfer, threshold boundary, 과적합 grep |
| `test_agent_behavior.py` | 가드레일(pre/post) 양방향, strict tool 정의, JSON 직렬화, LLM 통합(키 필요) |
| `test_stores.py` | 파일 store 4종의 원자적 쓰기·손상 파일 fail-closed·UUID id·권한(작성자 본인) 강제 |

## 10. 한계

- HR Policy·threshold·priority rule·Investigation Playbook은 전부 시스템 구조
  검증용 **Synthetic Rule**입니다.
- 반차·시차 출퇴근·교대 근무는 미지원 (종일 연차만 모델링).
- post-output validator는 표현 패턴 기반의 데모용 deterministic 가드레일이며,
  **완전한 법적·윤리적 안전장치가 아닙니다**. 우회 표현은 system prompt 원칙과
  human review가 함께 방어하는 구조입니다.
- 키워드 기반 retrieval은 2개 문서 규모에 맞춘 설계입니다 (대규모 문서는 별도 검색 인프라 필요).
- 프로필은 작성자 표시용 데모 장치이며 인증·권한 관리가 아닙니다. 캡션 멘션은
  표시만 되고 알림은 발송되지 않습니다.
- 캡션·팔로업 등 파일 store는 단일 사용자 데모용입니다 — 동시 쓰기 잠금이 없어
  다중 사용자 동시 편집 환경에는 DB로의 교체가 필요합니다.
- LLM 응답 품질·안전성은 통계적이므로, consequential한 사용에는 사람의 검토가 전제입니다.

## 11. 실제 기업 도입 시 필요한 calibration

본 데모의 HR Policy, threshold, priority rule 및 investigation playbook은 시스템
구조를 검증하기 위해 생성한 Synthetic Rule입니다. 실제 기업 적용 시에는 다음
요소가 필요합니다.

- 실제 HR Policy 및 취업규칙
- 노동법 검토
- HR 전문가 판단
- 조직별 operational context
- historical HR cases 기반의 threshold calibration
- 개인정보 및 접근권한 관리 (본 데모는 개인 식별 정보를 사용하지 않지만,
  실데이터는 접근 통제·감사 로그·보존 정책이 선행되어야 합니다)
