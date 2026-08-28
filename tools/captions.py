"""캡션(코멘트) 스토어 — 화면의 특정 블록에 남기는 메모 + 멘션.

블록 단위(block_key)로 저장되며, 인용문(quote)에 사용자가 드래그·복사한 문구를
담을 수 있다. 알림 발송은 없다 (멘션은 표시용 — Human-in-the-loop 협업 기록).
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CAPTIONS_PATH = ROOT / "data" / "captions.json"


def _save(items: list[dict]) -> None:
    CAPTIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CAPTIONS_PATH.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CAPTIONS_PATH)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_captions() -> list[dict]:
    if not CAPTIONS_PATH.exists():
        return []
    try:
        return json.loads(CAPTIONS_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []


def list_for_block(block_key: str) -> list[dict]:
    return [c for c in load_captions() if c["block_key"] == block_key]


def add_caption(screen: str, block_key: str, block_label: str, text: str,
                author_id: str, mentions: list[str] | None = None,
                quote: str = "") -> dict:
    items = load_captions()
    record = {
        "caption_id": f"CAP-{len(items) + 1:04d}",
        "screen": screen,
        "block_key": block_key,
        "block_label": block_label,
        "quote": quote.strip(),
        "text": text.strip(),
        "author_id": author_id,
        "mentions": mentions or [],          # profile_id 목록
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    items.append(record)
    _save(items)
    return record
