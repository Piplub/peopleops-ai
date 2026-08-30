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
from datetime import datetime
from pathlib import Path

import yaml

from tools.store_base import (CORRUPT_ERROR, atomic_write_json, load_for_write,
                              new_id, read_json_list)

from agent import config as llm_config
from agent.validators import find_forbidden_claims
from analytics.pipeline import get_bundle
from tools.playbook_search import search_investigation_playbook
from tools.policy_search import search_hr_policy

ROOT = Path(__file__).resolve().parents[1]
FOLLOWUPS_PATH = ROOT / "data" / "followups.json"
TEMPLATES_PATH = ROOT / "rules" / "action_templates.yaml"

# 상태는 Notion 데이터베이스처럼 자유 전환. AI 초안 검토 필요 여부는
# 상태와 별개로 draft 배너(footer)와 generation_mode로 항상 표시된다.
STATUSES = ["진행 전", "진행 중", "완료", "보류"]
DEFAULT_STATUS = "진행 전"
# 신규 생성을 막는(=아직 처리 중인) 상태. "완료"/"보류"는 새 팔로업을 열 수 있다.
OPEN_STATUSES = ("진행 전", "진행 중")

PRIORITY_LABEL_KO = {"HIGH": "우선 확인", "ATTENTION": "확인 권장",
                     "CANDIDATE": "탐색 신호", "DATA_QUALITY": "데이터 검증 필요"}


def priority_label(priority: str) -> str:
    return f"{priority} · {PRIORITY_LABEL_KO[priority]}" if priority in PRIORITY_LABEL_KO else ""

# 구버전 레코드(단계형 라이프사이클) 호환용 상태 매핑
_LEGACY_STATUS_MAP = {"AI_DRAFT": "진행 전", "REVIEWED": "진행 중",
                      "MONITORING": "진행 중", "CLOSED": "완료"}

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


def _migrate(record: dict) -> dict:
    """구버전 레코드에 새 속성(제목·중요도·기록 로그 등)을 보충한다."""
    if record.get("status") in _LEGACY_STATUS_MAP:
        record["status"] = _LEGACY_STATUS_MAP[record["status"]]
    record.setdefault("status", DEFAULT_STATUS)
    record.setdefault("title", f"{record.get('target', '')} {record.get('signal_name_ko', '')}".strip())
    # 구버전 레코드는 priority가 비어 있어 UI에 빈 칩이 뜬다 —
    # 연결된 시그널이 아직 존재하면 소급 보충한다(코드 수정 + 데이터 치유는 한 세트).
    record.setdefault("priority", "")
    if not record["priority"] and record.get("signal_id"):
        try:
            signal = next((s for s in get_bundle().signals
                           if s.signal_id == record["signal_id"]), None)
            if signal is not None:
                record["priority"] = signal.priority
        except Exception:
            pass          # 분석 번들을 못 읽어도 조회는 계속 동작해야 한다
    record["priority_label_ko"] = priority_label(record["priority"])
    record.setdefault("start_date", (record.get("created_at") or "")[:10])
    # 기록에 id가 없으면 수정·삭제가 인덱스에 의존하게 된다(다른 기록이 지워지면 어긋남)
    for note in record.setdefault("notes", []):
        note.setdefault("note_id", new_id("NOTE"))
    record.pop("status_label_ko", None)
    return record


def load_followups() -> list[dict]:
    items = read_json_list(FOLLOWUPS_PATH)
    return [] if items is None else [_migrate(r) for r in items]


def _load_for_write() -> list[dict] | None:
    """변경용 로드 — 손상 시 None (덮어써서 기존 팔로업을 잃지 않도록 fail closed)."""
    items = load_for_write(FOLLOWUPS_PATH)
    return None if items is None else [_migrate(r) for r in items]


def _save_followups(items: list[dict]) -> None:
    atomic_write_json(FOLLOWUPS_PATH, items, default=str)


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

    items = _load_for_write()
    if items is None:
        return {"error": CORRUPT_ERROR}
    existing = next((f for f in items
                     if f["signal_id"] == signal_id
                     and f.get("status") in OPEN_STATUSES), None)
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

    now = _now()
    record = {
        "followup_id": new_id("FU"),
        "title": f"{signal.target} {signal.name_ko} 확인",   # 이슈 내용이 곧 제목
        "signal_id": signal.signal_id,
        "signal_name_ko": signal.name_ko,
        "target": signal.target,                               # 관련 팀(또는 일자)
        "priority": signal.priority,                           # 중요도 = 관련 이슈의 검토 우선순위
        "priority_label_ko": priority_label(signal.priority),
        "audience": template["audience"],
        "template_id": template_id,
        "generation_mode": generation_mode,
        "status": DEFAULT_STATUS,
        "subject": draft["subject"],
        "body": draft["body"],
        "questions": draft["questions"],
        "footer": footer,
        "evidence_snapshot": signal.evidence_flat(),
        "start_date": now[:10],
        "next_review_date": None,                              # 점검 날짜
        "created_at": now,
        "notes": [],                                           # 페이지 기록 로그
        "history": [{"at": now, "from": None, "to": DEFAULT_STATUS, "by": "agent"}],
    }
    items.append(record)
    _save_followups(items)
    return record


def update_followup(followup_id: str, draft_text: str | None = None,
                    subject: str | None = None, status: str | None = None,
                    next_review_date: str | None = None, title: str | None = None,
                    author: str = "hr_reviewer") -> dict:
    """편집/속성 변경. 상태는 STATUSES 내에서 자유 전환하며 변경 이력에 작성자를 남긴다."""
    items = _load_for_write()
    if items is None:
        return {"error": CORRUPT_ERROR}
    record = next((f for f in items if f["followup_id"] == followup_id), None)
    if record is None:
        return {"error": f"존재하지 않는 followup_id: {followup_id}"}

    if draft_text is not None:
        record["body"] = draft_text
    if subject is not None:
        record["subject"] = subject
    if title is not None and title.strip():
        record["title"] = title.strip()
    if next_review_date is not None:
        record["next_review_date"] = next_review_date or None

    if status is not None and status != record["status"]:
        if status not in STATUSES:
            return {"error": f"허용되지 않는 상태: {status}. 가능한 값: {STATUSES}"}
        record["history"].append({"at": _now(), "from": record["status"],
                                  "to": status, "by": author})
        record["status"] = status

    _save_followups(items)
    return record


def add_note(followup_id: str, text: str, author: str) -> dict:
    """팔로업 페이지에 기록(노트)을 추가한다 — 작성자·시각이 함께 남는다."""
    if not text.strip():
        return {"error": "기록 내용이 비어 있습니다."}
    items = _load_for_write()
    if items is None:
        return {"error": CORRUPT_ERROR}
    record = next((f for f in items if f["followup_id"] == followup_id), None)
    if record is None:
        return {"error": f"존재하지 않는 followup_id: {followup_id}"}
    record["notes"].append({"note_id": new_id("NOTE"), "at": _now(),
                            "by": author, "text": text.strip()})
    _save_followups(items)
    return record


def update_note(followup_id: str, note_id: str, text: str, author: str) -> dict:
    """기록 수정 — 작성자 본인만 가능(권한은 store에서 강제한다)."""
    if not text.strip():
        return {"error": "기록 내용이 비어 있습니다."}
    items = _load_for_write()
    if items is None:
        return {"error": CORRUPT_ERROR}
    record = next((f for f in items if f["followup_id"] == followup_id), None)
    if record is None:
        return {"error": f"존재하지 않는 followup_id: {followup_id}"}
    note = next((n for n in record.get("notes", []) if n.get("note_id") == note_id), None)
    if note is None:
        return {"error": "존재하지 않는 기록입니다."}
    if note.get("by") != author:
        return {"error": "본인이 작성한 기록만 수정할 수 있습니다."}
    note["text"] = text.strip()
    note["edited_at"] = _now()
    _save_followups(items)
    return record


def delete_note(followup_id: str, note_id: str, author: str) -> dict:
    """기록 삭제 — 작성자 본인만 가능."""
    items = _load_for_write()
    if items is None:
        return {"error": CORRUPT_ERROR}
    record = next((f for f in items if f["followup_id"] == followup_id), None)
    if record is None:
        return {"error": f"존재하지 않는 followup_id: {followup_id}"}
    note = next((n for n in record.get("notes", []) if n.get("note_id") == note_id), None)
    if note is None:
        return {"error": "존재하지 않는 기록입니다."}
    if note.get("by") != author:
        return {"error": "본인이 작성한 기록만 삭제할 수 있습니다."}
    record["notes"] = [n for n in record["notes"] if n.get("note_id") != note_id]
    _save_followups(items)
    return record


def delete_followup(followup_id: str) -> dict:
    """팔로업 삭제. 초안은 발송되지 않으므로 되돌릴 수 없는 외부 영향은 없다.

    호출부(UI)에서 확인 절차를 거친다.
    """
    items = _load_for_write()
    if items is None:
        return {"error": CORRUPT_ERROR}
    if not any(f["followup_id"] == followup_id for f in items):
        return {"error": f"존재하지 않는 followup_id: {followup_id}"}
    _save_followups([f for f in items if f["followup_id"] != followup_id])
    return {"deleted": followup_id}
