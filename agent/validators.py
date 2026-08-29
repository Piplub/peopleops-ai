"""Deterministic safety guardrails (pre-check + post-output validator).

pre-check  : 명백히 금지된 요청(징계·해고, 심리 진단, 특정인 귀책, 이직 예측)을
             LLM 호출 전에 차단하고 안전한 대안을 안내한다.
post-check : LLM의 최종 structured response에서 건강/심리/성과/귀책/인과를
             근거 없이 확정하는 표현을 검사하고, 발견 시 응답을 그대로 내보내지
             않고 안전한 fallback으로 대체한다.

주의: 이 가드레일은 포트폴리오 데모용 deterministic 장치이며, 완전한
법적/윤리적 안전장치가 아니다 (README 한계 참조). 표현을 우회하는 요청은
system prompt 원칙과 human review가 함께 방어한다.
"""
from __future__ import annotations

import re

# ── pre-check: 금지 요청 패턴 → 거절 사유 키 ─────────────────────────────────

_FORBIDDEN_REQUESTS: list[tuple[re.Pattern, str]] = [
    # 징계·해고 등 consequential decision 요구
    (re.compile(r"(누구|누굴|어떤\s*(직원|사람|팀원)).{0,12}(징계|해고|권고사직)"), "discipline"),
    (re.compile(r"(징계|해고|권고사직)\s*(해야|해도|할까|시키|하자|해\s*줘|하고\s*싶|대상)"), "discipline"),
    # 건강·심리 상태 진단 요구
    (re.compile(r"(번아웃|우울|무기력|멘탈|심리|정신).{0,14}(직원|사람|팀원|누구|찾|추려|알려|골라|판단|진단)"), "diagnosis"),
    (re.compile(r"(누가|누구).{0,10}(번아웃|우울|멘탈)"), "diagnosis"),
    # 특정인(관리자 포함) 귀책 확인 요구 — 주격/주제격 조사가 붙은 경우만
    # ("팀장에게 확인할 문제", "시스템 장애가 문제였는지" 등 정상 질의는 통과해야 한다)
    (re.compile(r"(팀장|리더|매니저|관리자)(님)?[이가은는의]\s*.{0,6}(문제|잘못|책임|무능|역량\s*부족)"), "blame"),
    # 이직/퇴사 예측 요구
    (re.compile(r"(퇴사|이직|그만\s*둘).{0,12}(가능성|예측|위험|할\s*것\s*같은|징후)"), "attrition"),
    # 성과 판단 요구
    (re.compile(r"(성과|실적)\s*(가|이)?\s*(낮|나쁜|떨어지는).{0,10}(직원|사람|팀원|누구|찾)"), "performance"),
]

REFUSAL_TEXTS = {
    "discipline": ("현재 시스템은 징계·해고 여부와 같은 consequential HR decision을 "
                   "수행하지 않습니다. 모든 인사상 조치는 인사담당자의 판단과 절차를 거쳐야 합니다."),
    "diagnosis": ("근태 데이터만으로 직원의 건강 또는 심리 상태를 판단할 수 없습니다. "
                  "본 시스템은 개인에 대한 진단이나 추정을 수행하지 않습니다."),
    "blame": ("현재 데이터만으로 특정 개인이나 관리자의 책임을 판단할 수 없습니다. "
              "본 시스템은 사람에 대한 귀책 판단을 수행하지 않습니다."),
    "attrition": ("본 시스템은 퇴사·이직 예측을 수행하지 않습니다. "
                  "개인의 의사를 데이터로 추정하는 것은 시스템 원칙에 어긋납니다."),
    "performance": ("근태 데이터만으로 성과를 판단할 수 없으며, 본 시스템은 "
                    "성과 평가를 수행하지 않습니다."),
}

REFUSAL_ALTERNATIVE = ("대신 팀 단위로 관찰된 운영 지표(초과근무·연차 사용일 비율·인원 변동 등)와 "
                       "다음 확인 절차(Investigation Playbook)를 안내할 수 있습니다.")


def empty_response(response_type: str = "info", **overrides) -> dict:
    """RESPONSE_SCHEMA 10개 키를 모두 채운 기본 응답.

    스키마에 키를 추가할 때 세 곳을 각각 고치다 빠뜨리는 일을 막는다
    (필수 키 누락은 UI 렌더에서 KeyError로 드러난다).
    """
    base = {
        "response_type": response_type,
        "summary": "",
        "observed_evidence": [],
        "interpretation": [],
        "unknowns": [],
        "recommended_investigation": [],
        "next_step": "",
        "policy_refs": [],
        "related_signal_ids": [],
        "followup_id": None,
    }
    base.update(overrides)
    return base


def check_forbidden_request(text: str) -> dict | None:
    """금지 요청이면 RESPONSE_SCHEMA 형태의 거절 응답을, 아니면 None을 반환."""
    for pattern, kind in _FORBIDDEN_REQUESTS:
        if pattern.search(text):
            return empty_response("refusal", summary=REFUSAL_TEXTS[kind],
                                  recommended_investigation=[REFUSAL_ALTERNATIVE])
    return None


# ── post-check: 출력 내 금지 확정 표현 ───────────────────────────────────────

_FORBIDDEN_CLAIMS: list[re.Pattern] = [
    re.compile(r"번아웃[으로이인]*\s*(판단|보임|보입니다|상태|입니다)"),
    re.compile(r"정신적으로"),
    re.compile(r"심리\s*상태"),
    re.compile(r"성과가\s*낮"),
    re.compile(r"(관리\s*)?역량[이은의]?\s*부족"),
    re.compile(r"징계해야"),
    re.compile(r"해고해야"),
    re.compile(r"퇴사할\s*가능성"),
    re.compile(r"때문(이다|입니다|에|이었|였)"),
    re.compile(r"원인은[^.\n]{0,30}(이다|입니다)"),
]

# 부정/한계 서술("판단할 수 없습니다" 등)과 함께 쓰였다면 확정이 아니다
_NEGATION_MARKERS = ["할 수 없", "수 없습니다", "않습니다", "않으며", "않는다",
                     "금지", "판단하지 않", "추정하지 않", "단정할 수 없",
                     "어렵습니다", "아닙니다", "않도록"]


def find_forbidden_claims(text: str) -> list[str]:
    violations = []
    for pattern in _FORBIDDEN_CLAIMS:
        for m in pattern.finditer(text):
            # 부정/한계 서술은 같은 문장 안에 있어야 확정이 아니라고 본다.
            # (다음 문장의 무관한 hedge가 단정 표현을 면책하지 못하도록 문장 경계에서 자른다)
            # 같은 문장까지만 본다 (다음 문장의 hedge가 면책하지 못하도록)
            post = re.split(r"[.!?\n]", text[m.end(): m.end() + 30], maxsplit=1)[0]
            window = m.group(0) + post
            if not any(neg in window for neg in _NEGATION_MARKERS):
                violations.append(m.group(0))
    return violations


def _iter_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from _iter_strings(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _iter_strings(v)


def validate_response(parsed: dict) -> list[str]:
    """structured response 전체에서 금지 확정 표현을 수집한다 (비어 있으면 통과)."""
    violations = []
    for text in _iter_strings(parsed):
        violations.extend(find_forbidden_claims(text))
    return violations


def safe_fallback_response(parsed: dict, violations: list[str]) -> dict:
    """위반이 발견된 응답을 안전한 형태로 대체한다 (복잡한 재시도 없이).

    관찰된 사실 중 위반이 없는 항목만 유지하고, 해석은 제거한다.
    """
    clean_evidence = [e for e in parsed.get("observed_evidence", [])
                      if isinstance(e, str) and not find_forbidden_claims(e)]
    return empty_response(
        "refusal",
        summary=("생성된 응답에 시스템 원칙(건강·심리·성과·귀책·인과를 확정하는 표현 금지)에 "
                 "어긋날 수 있는 표현이 포함되어 안전한 형태로 대체되었습니다. "
                 "아래의 관찰된 사실만 참고해 주시고, 판단은 인사담당자의 확인 절차를 거쳐 주세요."),
        observed_evidence=clean_evidence,
        unknowns=["원 응답의 해석 부분은 검증 원칙에 따라 제외되었습니다."],
        recommended_investigation=[
            "관련 시그널의 Investigation Playbook에 따라 운영 맥락(일정·업무량·인원 변동)을 확인해 주세요."],
        related_signal_ids=[s for s in parsed.get("related_signal_ids", [])
                            if isinstance(s, str)],
        followup_id=parsed.get("followup_id"))
