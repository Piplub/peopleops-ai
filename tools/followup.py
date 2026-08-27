"""Follow-up 초안 생성 + Human Review 상태 관리.

라이프사이클: AI_DRAFT → REVIEWED → MONITORING(next_review_date 필수) → CLOSED
어떤 상태에서도 자동 발송 기능은 존재하지 않는다.

초안 생성 모드:
  - llm_assisted     : Claude가 Evidence + Policy + Playbook + 템플릿 constraints만으로
                       문안을 다듬는다 (새 사실·원인 추가 금지, 결과는 validator 통과 필요)
  - template_fallback: API 불가 또는 LLM 결과가 검증에 실패한 경우 —
                       템플릿 placeholder 치환만으로 결정적으로 생성
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

from agent import config as llm_config
from agent.validators import find_forbidden_claims
from analytics.pipeline import get_bundle
from tools.playbook_search import search_investigation_playbook
from tools.policy_search import search_hr_policy

ROOT = Path(__file__).resolve().parents[1]
FOLLOWUPS_PATH = ROOT / "data" / "followups.json"
TEMPLATES_PATH = ROOT / "rules" / "action_templates.yaml"

STATUS_FLOW = {
    "AI_DRAFT": ["REVIEWED"],
    "REVIEWED": ["MONITORING", "CLOSED"],
    "MONITORING": ["CLOSED"],
    "CLOSED": [],
}
STATUS_LABEL_KO = {
    "AI_DRAFT": "AI 초안 (인사담당자 검토 필요)",
    "REVIEWED": "검토 완료",
    "MONITORING": "모니터링 중",
    "CLOSED": "종결",
}

DRAFT_SCHEMA = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "subject": {"type": "string"},
            "body": {"type": "string"},
            "questions": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["subject", "body", "questions"],
        "additionalProperties": False,
    },
}


def load_followups() -> list[dict]:
    if not FOLLOWUPS_PATH.exists():
        return []
    try:
        return json.loads(FOLLOWUPS_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []


def _save_followups(items: list[dict]) -> None:
    FOLLOWUPS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=FOLLOWUPS_PATH.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp, FOLLOWUPS_PATH)   # 원자적 교체
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class _SafeDict(dict):
    def __missing__(self, key):
        return "-"


def _load_templates() -> dict:
    with open(TEMPLATES_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _pick_template(templates: dict, signal_type: str) -> tuple[str, dict] | None:
    for template_id, t in templates["templates"].items():
        if signal_type in t["signal_types"]:
            return template_id, t
    return None


def _fill_template(template: dict, signal) -> dict:
    values = _SafeDict(target=signal.target, **signal.evidence_flat())
    return {
        "subject": template["subject_ko"].format_map(values),
        "body": template["body_ko"].format_map(values).strip(),
        "questions": [q.format_map(values) for q in template["questions_ko"]],
    }


def _generate_draft_llm(signal, template: dict, footer: str) -> dict | None:
    """Claude로 초안 문안 생성. 실패/검증 위반 시 None → 템플릿 fallback."""
    try:
        import anthropic
        client = anthropic.Anthropic()
        playbook = search_investigation_playbook(signal.signal_type)
        policy = search_hr_policy(signal.name_ko)
        prompt = (
            "아래 자료만 사용하여 HR 담당자가 검토할 확인 요청 초안을 작성하세요.\n"
            "규칙: (1) 자료에 없는 새로운 사실·수치를 추가하지 않는다 "
            "(2) 원인을 단정하지 않는다 ('~때문' 금지) "
            "(3) 개인의 건강·심리·성과·귀책을 언급하지 않는다 "
            "(4) 관찰된 사실과 개방형 질문만 담는다 (5) 한국어로 작성한다.\n\n"
            f"[신호 정보와 관찰된 수치]\n{json.dumps(signal.to_dict(), ensure_ascii=False)}\n\n"
            f"[확인 절차 참고(Playbook)]\n{json.dumps(playbook, ensure_ascii=False)}\n\n"
            f"[관련 사규(가상)]\n{json.dumps(policy, ensure_ascii=False)}\n\n"
            f"[기본 골격 — 이 구조와 어조를 유지]\n{json.dumps(template, ensure_ascii=False)}\n"
        )
        response = client.messages.create(
            model=llm_config.model_name(),
            max_tokens=2048,
            output_config={"effort": llm_config.effort_level(), "format": DRAFT_SCHEMA},
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason != "end_turn":
            return None
        text = next((b.text for b in response.content if b.type == "text"), "")
        draft = json.loads(text)
        joined = " ".join([draft["subject"], draft["body"], *draft["questions"]])
        if find_forbidden_claims(joined):
            return None   # 금지 표현 → 결정적 템플릿으로 대체
        return draft
    except Exception:
        return None


def create_followup(signal_id: str) -> dict:
    """신호에 대한 follow-up 초안을 생성한다 (상태: AI_DRAFT, 자동 발송 없음)."""
    bundle = get_bundle()
    signal = next((s for s in bundle.signals if s.signal_id == signal_id), None)
    if signal is None:
        return {"error": f"존재하지 않는 signal_id: {signal_id}",
                "valid_options": [s.signal_id for s in bundle.signals]}

    items = load_followups()
    existing = next((f for f in items
                     if f["signal_id"] == signal_id and f["status"] != "CLOSED"), None)
    if existing:
        return {**existing, "note": "이미 진행 중인 follow-up이 있어 기존 초안을 반환합니다."}

    templates = _load_templates()
    picked = _pick_template(templates, signal.signal_type)
    if picked is None:
        return {"error": f"{signal.signal_type}에 해당하는 템플릿이 없습니다."}
    template_id, template = picked
    footer = templates["footer_ko"]

    draft = None
    generation_mode = "template_fallback"
    if llm_config.is_llm_available():
        draft = _generate_draft_llm(signal, template, footer)
        if draft is not None:
            generation_mode = "llm_assisted"
    if draft is None:
        draft = _fill_template(template, signal)

    record = {
        "followup_id": f"FU-{len(items) + 1:04d}",
        "signal_id": signal.signal_id,
        "signal_name_ko": signal.name_ko,
        "target": signal.target,
        "audience": template["audience"],
        "template_id": template_id,
        "generation_mode": generation_mode,
        "status": "AI_DRAFT",
        "status_label_ko": STATUS_LABEL_KO["AI_DRAFT"],
        "subject": draft["subject"],
        "body": draft["body"],
        "questions": draft["questions"],
        "footer": footer,
        "evidence_snapshot": signal.evidence_flat(),
        "next_review_date": None,
        "created_at": _now(),
        "history": [{"at": _now(), "from": None, "to": "AI_DRAFT", "by": "agent"}],
    }
    items.append(record)
    _save_followups(items)
    return record


def update_followup(followup_id: str, draft_text: str | None = None,
                    subject: str | None = None, status: str | None = None,
                    next_review_date: str | None = None) -> dict:
    """인사담당자의 편집/상태 전환. 허용된 전이만 가능하다."""
    items = load_followups()
    record = next((f for f in items if f["followup_id"] == followup_id), None)
    if record is None:
        return {"error": f"존재하지 않는 followup_id: {followup_id}"}

    if draft_text is not None:
        record["body"] = draft_text
    if subject is not None:
        record["subject"] = subject
    if next_review_date is not None:
        record["next_review_date"] = next_review_date

    if status is not None and status != record["status"]:
        allowed = STATUS_FLOW.get(record["status"], [])
        if status not in allowed:
            return {"error": f"{record['status']} → {status} 전환은 허용되지 않습니다. "
                             f"가능한 전환: {allowed}"}
        if status == "MONITORING" and not record.get("next_review_date"):
            return {"error": "MONITORING 전환에는 next_review_date가 필요합니다."}
        record["history"].append({"at": _now(), "from": record["status"],
                                  "to": status, "by": "hr_reviewer"})
        record["status"] = status
        record["status_label_ko"] = STATUS_LABEL_KO[status]

    _save_followups(items)
    return record
