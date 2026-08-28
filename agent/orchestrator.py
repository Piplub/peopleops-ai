"""LLM Agent orchestrator — manual tool-use loop.

beta tool runner 대신 수동 루프를 쓰는 이유: beta 의존성을 피하고,
UI에 노출할 tool 호출 trace를 명시적으로 수집하기 위해서다.

API 규칙 (2026 기준, Claude Sonnet 5 / Opus 5):
  - thinking 파라미터는 생략한다 (adaptive가 기본).
  - temperature/top_p/top_k/budget_tokens/assistant prefill은 지원되지 않는다.
  - 최종 응답은 output_config.format(JSON schema)으로 강제한다.
  - 모든 custom tool은 strict: true — 입력 검증을 프롬프트에 의존하지 않는다.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from agent.config import MAX_TOKENS, effort_level, is_llm_available, model_name  # noqa: F401
from agent.prompts import RESPONSE_SCHEMA, SYSTEM_PROMPT
from agent.validators import check_forbidden_request, safe_fallback_response, validate_response
from analytics.calculate_metrics import TEAM_METRICS
from analytics.compare_cohort import ALLOWED_COHORTS
from analytics.pipeline import get_bundle
from tools import followup as followup_tool
from tools import hr_analytics
from tools.playbook_search import known_signal_types, search_investigation_playbook
from tools.policy_search import search_hr_policy

MAX_ITERATIONS = 8


# ─────────────────────────────────────────────────────────────────────────────
# Tool 정의 (strict) + dispatch
# ─────────────────────────────────────────────────────────────────────────────

TOOL_DISPATCH = {
    "validate_hr_data": hr_analytics.validate_hr_data,
    "scan_hr_signals": hr_analytics.scan_hr_signals,
    "analyze_team": hr_analytics.analyze_team,
    "compare_to_baseline": hr_analytics.compare_to_baseline,
    "compare_cohort": hr_analytics.compare_cohort,
    "search_hr_policy": search_hr_policy,
    "search_investigation_playbook": search_investigation_playbook,
    "create_followup": followup_tool.create_followup,
}


def _obj(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties,
            "required": required, "additionalProperties": False}


def build_tool_definitions() -> list[dict]:
    """strict tool 정의. 팀/시그널 타입 enum은 현재 데이터에서 파생한다."""
    teams = get_bundle().metrics.teams
    signal_types = known_signal_types()
    defs = [
        {"name": "validate_hr_data",
         "description": "Data Quality Gate 결과(오류 기록·제외 내역)를 조회한다. 데이터 신뢰성 질문에 사용.",
         "input_schema": _obj({}, [])},
        {"name": "scan_hr_signals",
         "description": "전체 HR 운영 신호를 검토 우선순위 순으로 조회한다. '확인할 신호' 류 질문에 반드시 먼저 호출.",
         "input_schema": _obj({}, [])},
        {"name": "analyze_team",
         "description": "특정 팀의 주별 지표(초과근무·연차 사용일 비율·재직 인원·지각)와 발화한 신호를 조회한다.",
         "input_schema": _obj({"team": {"type": "string", "enum": teams}}, ["team"])},
        {"name": "compare_to_baseline",
         "description": "지표의 최근 4주 평균을 이전 12주 baseline과 비교한다. segment가 null이면 전사 기준.",
         "input_schema": _obj({
             "metric": {"type": "string", "enum": list(TEAM_METRICS)},
             "segment": {"anyOf": [{"type": "string", "enum": teams}, {"type": "null"}],
                         "description": "팀 이름 또는 null(전사)"},
         }, ["metric", "segment"])},
        {"name": "compare_cohort",
         "description": "허용된 cohort 축으로 최근 4주 그룹 간 지표를 비교한다 (탐색 분석 — "
                        "결과는 candidate이며 원인 판단 불가).",
         "input_schema": _obj({
             "metric": {"type": "string", "enum": list(TEAM_METRICS)},
             "cohort": {"type": "string", "enum": list(ALLOWED_COHORTS)},
         }, ["metric", "cohort"])},
        {"name": "search_hr_policy",
         "description": "가상 사규(HR Policy)에서 관련 조항을 검색한다. 규정 인용 전 반드시 호출.",
         "input_schema": _obj({"query": {"type": "string"}}, ["query"])},
        {"name": "search_investigation_playbook",
         "description": "신호 유형별 '다음에 확인할 사항'(Investigation Playbook)을 조회한다.",
         "input_schema": _obj({"signal_type": {"type": "string", "enum": signal_types}},
                              ["signal_type"])},
        {"name": "create_followup",
         "description": "신호에 대한 follow-up 초안(AI Draft)을 생성한다. 자동 발송되지 않으며 "
                        "인사담당자 검토가 필요하다. 사용자가 명시적으로 요청한 경우에만 호출.",
         "input_schema": _obj({"signal_id": {"type": "string"}}, ["signal_id"])},
    ]
    for d in defs:
        d["strict"] = True
    return defs


def _execute_tool(name: str, tool_input: dict) -> tuple[str, bool]:
    """(직렬화된 결과, is_error). 예외도 LLM이 읽을 수 있는 문자열로 돌려준다."""
    fn = TOOL_DISPATCH.get(name)
    if fn is None:
        return f"알 수 없는 tool: {name}", True
    try:
        result = fn(**tool_input)
        return json.dumps(result, ensure_ascii=False, default=str), False
    except Exception as exc:  # tool 내부 오류 → LLM에게 교정 기회 제공
        return f"tool 실행 오류: {exc}", True


# ─────────────────────────────────────────────────────────────────────────────
# Agent 실행
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class AgentTurn:
    parsed: dict | None                       # RESPONSE_SCHEMA 형태의 최종 응답
    tool_calls: list[dict] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    error: str | None = None                  # API 오류 등 (한국어 안내)
    guardrail_triggered: str | None = None    # "pre" | "post" | None


def _info_response(summary: str, response_type: str = "info") -> dict:
    return {"response_type": response_type, "summary": summary,
            "observed_evidence": [], "interpretation": [], "unknowns": [],
            "recommended_investigation": [], "next_step": "",
            "policy_refs": [], "related_signal_ids": [], "followup_id": None}


def _final_text(response) -> str:
    return next((b.text for b in response.content if b.type == "text"), "")


def run_agent(user_message: str, history: list[dict] | None = None) -> AgentTurn:
    history = list(history or [])
    history.append({"role": "user", "content": user_message})

    # 1) deterministic pre-check — 명백한 금지 요청은 API 호출 없이 거절
    refusal = check_forbidden_request(user_message)
    if refusal is not None:
        history.append({"role": "assistant",
                        "content": json.dumps(refusal, ensure_ascii=False)})
        return AgentTurn(parsed=refusal, history=history, guardrail_triggered="pre")

    import anthropic  # 지연 import: API 키 없는 환경에서도 나머지 기능이 동작

    client = anthropic.Anthropic()
    tools = build_tool_definitions()
    tool_calls: list[dict] = []

    try:
        for _ in range(MAX_ITERATIONS):
            response = client.messages.create(
                model=model_name(),
                max_tokens=MAX_TOKENS,
                system=[{"type": "text", "text": SYSTEM_PROMPT,
                         "cache_control": {"type": "ephemeral"}}],
                tools=tools,
                output_config={"effort": effort_level(), "format": RESPONSE_SCHEMA},
                messages=history,
            )

            if response.stop_reason == "refusal":
                parsed = _info_response(
                    "안전상의 이유로 이 요청에는 응답이 제공되지 않았습니다. "
                    "질문을 바꾸어 다시 시도해 주세요.", response_type="refusal")
                history.append({"role": "assistant",
                                "content": json.dumps(parsed, ensure_ascii=False)})
                return AgentTurn(parsed=parsed, tool_calls=tool_calls, history=history)

            # history는 항상 JSON 직렬화 가능한 dict로 유지한다 (세션 파일 저장 대비).
            # thinking block의 signature 등 필드는 그대로 보존되어 재전송에 문제없다.
            content_dicts = [b.model_dump(mode="json", exclude_none=True)
                             for b in response.content]

            if response.stop_reason == "pause_turn":
                history.append({"role": "assistant", "content": content_dicts})
                continue

            if response.stop_reason == "tool_use":
                history.append({"role": "assistant", "content": content_dicts})
                results = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue
                    payload, is_error = _execute_tool(block.name, dict(block.input))
                    tool_calls.append({"name": block.name, "input": dict(block.input),
                                       "result_preview": payload[:400],
                                       "result_json": payload,
                                       "is_error": is_error})
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": payload, "is_error": is_error})
                history.append({"role": "user", "content": results})
                continue

            # end_turn (또는 max_tokens): 최종 structured 응답 파싱
            text = _final_text(response)
            if response.stop_reason == "max_tokens":
                parsed = _info_response("응답이 길이 제한으로 잘렸습니다. "
                                        "질문을 나누어 다시 시도해 주세요.")
            else:
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    parsed = _info_response(text.strip() or "응답을 생성하지 못했습니다.")

            # 2) deterministic post-check — 금지 확정 표현 발견 시 안전한 대체
            guardrail = None
            violations = validate_response(parsed)
            if violations:
                parsed = safe_fallback_response(parsed, violations)
                guardrail = "post"

            history.append({"role": "assistant",
                            "content": json.dumps(parsed, ensure_ascii=False)})
            return AgentTurn(parsed=parsed, tool_calls=tool_calls, history=history,
                             guardrail_triggered=guardrail)

        parsed = _info_response("요청 처리가 단계 제한을 초과했습니다. "
                                "질문을 더 구체적으로 나누어 주세요.")
        history.append({"role": "assistant",
                        "content": json.dumps(parsed, ensure_ascii=False)})
        return AgentTurn(parsed=parsed, tool_calls=tool_calls, history=history)

    except anthropic.AuthenticationError:
        return AgentTurn(parsed=None, tool_calls=tool_calls, history=history,
                         error="API 인증에 실패했습니다. ANTHROPIC_API_KEY 설정을 확인해 주세요.")
    except anthropic.RateLimitError:
        return AgentTurn(parsed=None, tool_calls=tool_calls, history=history,
                         error="API 요청 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.")
    except anthropic.APIStatusError as exc:
        try:
            detail = exc.body.get("error", {}).get("message", "")
        except Exception:
            detail = ""
        return AgentTurn(parsed=None, tool_calls=tool_calls, history=history,
                         error=(f"API 오류가 발생했습니다 (status {exc.status_code}). "
                                f"{detail or '잠시 후 다시 시도해 주세요.'}"))
    except anthropic.APIConnectionError:
        return AgentTurn(parsed=None, tool_calls=tool_calls, history=history,
                         error="API 서버에 연결할 수 없습니다. 네트워크 상태를 확인해 주세요.")
    except Exception as exc:  # 자격 증명 미해결(TypeError) 등 SDK 외 예외도 UI 안내로 변환
        return AgentTurn(parsed=None, tool_calls=tool_calls, history=history,
                         error=f"요청 처리 중 오류가 발생했습니다: {exc}")


# ─────────────────────────────────────────────────────────────────────────────
# 렌더링 (UI presentation은 model output contract와 분리)
# ─────────────────────────────────────────────────────────────────────────────

def render_response_markdown(parsed: dict) -> str:
    """Decision-ready summary 렌더링: 현재 판단 → 핵심 근거(≤4) → 확인되지 않은 것(≤3)
    → 우선 확인사항(≤3) → 다음 단계. 개수 제한은 여기서 한 번 더 강제한다."""

    def _clean(key: str, limit: int) -> list[str]:
        return [i.strip() for i in parsed.get(key, [])
                if isinstance(i, str) and i.strip()][:limit]

    lines = []
    summary = (parsed.get("summary") or "").strip()
    if summary:
        if parsed.get("response_type") == "analysis":
            lines.append(f"**현재 판단** — {summary}")
        else:
            lines.append(summary)
    for extra in _clean("interpretation", 2):     # 판단 보충 (가설 수준)
        lines.append(f"- {extra}")

    for key, label, limit in [("observed_evidence", "핵심 근거", 4),
                              ("unknowns", "확인되지 않은 것", 3),
                              ("recommended_investigation", "우선 확인사항", 3)]:
        items = _clean(key, limit)
        if items:
            lines.append("")
            lines.append(f"**{label}**")
            lines.extend(f"- {i}" for i in items)

    next_step = (parsed.get("next_step") or "").strip()
    if next_step:
        lines.append("")
        lines.append(f"**다음 단계** — {next_step}")

    refs = _clean("policy_refs", 5)
    if refs:
        lines.append("")
        lines.append("**관련 규정(가상 사규)**: " + ", ".join(refs))
    if parsed.get("followup_id"):
        lines.append("")
        lines.append(f"📝 Follow-up 초안 생성됨: `{parsed['followup_id']}` — "
                     f"자동 발송되지 않으며, 인사담당자의 검토가 필요합니다.")
    return "\n".join(lines).strip()
