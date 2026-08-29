"""Calling Agent 대화 세션 스토어.

세션 = {표시용 대화 목록(display), API 재전송용 messages 이력(history)}.
history는 orchestrator가 JSON 직렬화 가능한 dict로만 유지하므로 그대로 저장된다.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from tools.store_base import atomic_write_json, load_for_write, new_id, read_json_list

ROOT = Path(__file__).resolve().parents[1]
SESSIONS_PATH = ROOT / "data" / "chat_sessions.json"
DEFAULT_TITLE = "새 대화"


def _save(items: list[dict]) -> None:
    atomic_write_json(SESSIONS_PATH, items, indent=None, default=str)


def load_sessions() -> list[dict]:
    items = read_json_list(SESSIONS_PATH)
    return [] if items is None else items


def list_sessions() -> list[dict]:
    """최근 갱신 순."""
    return sorted(load_sessions(), key=lambda s: s.get("updated_at", ""), reverse=True)


def get_session(session_id: str) -> dict | None:
    return next((s for s in load_sessions() if s["session_id"] == session_id), None)


def create_session() -> dict | None:
    """손상 파일이면 None — 새 세션을 만들며 기존 대화를 날리지 않는다."""
    items = load_for_write(SESSIONS_PATH)
    if items is None:
        return None
    now = datetime.now().isoformat(timespec="seconds")
    record = {"session_id": new_id("CS"), "title": DEFAULT_TITLE,
              "created_at": now, "updated_at": now, "display": [], "history": []}
    items.append(record)
    _save(items)
    return record


def save_turn(session_id: str, user_entry: dict, assistant_entry: dict,
              history: list[dict]) -> dict | None:
    """한 턴(질문+응답)을 세션에 반영한다. 첫 질문이면 제목을 그 내용으로 설정."""
    items = load_for_write(SESSIONS_PATH)
    if items is None:
        return None            # 손상 파일: 덮어쓰지 않는다 (기존 대화 보호)
    s = next((x for x in items if x["session_id"] == session_id), None)
    if s is None:
        return None
    s["display"].extend([user_entry, assistant_entry])
    s["history"] = history
    if s["title"] == DEFAULT_TITLE and user_entry.get("text"):
        title = user_entry["text"].strip().replace("\n", " ")
        s["title"] = title[:30] + ("…" if len(title) > 30 else "")
    s["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _save(items)
    return s
