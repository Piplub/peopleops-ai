"""Calling Agent 대화 세션 스토어.

세션 = {표시용 대화 목록(display), API 재전송용 messages 이력(history)}.
history는 orchestrator가 JSON 직렬화 가능한 dict로만 유지하므로 그대로 저장된다.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SESSIONS_PATH = ROOT / "data" / "chat_sessions.json"
DEFAULT_TITLE = "새 대화"


def _save(items: list[dict]) -> None:
    SESSIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=SESSIONS_PATH.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, default=str)
        os.replace(tmp, SESSIONS_PATH)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_sessions() -> list[dict]:
    if not SESSIONS_PATH.exists():
        return []
    try:
        return json.loads(SESSIONS_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []


def list_sessions() -> list[dict]:
    """최근 갱신 순."""
    return sorted(load_sessions(), key=lambda s: s.get("updated_at", ""), reverse=True)


def get_session(session_id: str) -> dict | None:
    return next((s for s in load_sessions() if s["session_id"] == session_id), None)


def create_session() -> dict:
    items = load_sessions()
    now = datetime.now().isoformat(timespec="seconds")
    record = {"session_id": f"CS-{len(items) + 1:04d}", "title": DEFAULT_TITLE,
              "created_at": now, "updated_at": now, "display": [], "history": []}
    items.append(record)
    _save(items)
    return record


def save_turn(session_id: str, user_entry: dict, assistant_entry: dict,
              history: list[dict]) -> dict | None:
    """한 턴(질문+응답)을 세션에 반영한다. 첫 질문이면 제목을 그 내용으로 설정."""
    items = load_sessions()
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
