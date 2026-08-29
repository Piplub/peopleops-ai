"""캡션(코멘트) 스토어 — 화면의 특정 블록에 남기는 메모 + 멘션.

블록 단위(block_key)로 저장되며, 인용문(quote)에 사용자가 드래그·복사한 문구를
담을 수 있다. 알림 발송은 없다 (멘션은 표시용 — Human-in-the-loop 협업 기록).
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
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


def _new_caption_id() -> str:
    """번호 증가 방식은 삭제 후 재사용될 수 있다(최고 번호 삭제 → 같은 번호 재발급
    → 이전 참조가 새 캡션을 가리킴). UUID로 재사용 가능성을 원천 제거한다."""
    return f"CAP-{uuid.uuid4().hex[:8]}"


def _repair_duplicate_ids(items: list[dict]) -> list[dict]:
    """구버전 len+1 ID 생성이 만든 중복/누락 caption_id를 치유한다.

    중복 ID가 있으면 ID 기반 수정/삭제가 엉뚱한(먼저 발견되는) 캡션을 대상으로
    삼는다. 뒤에 온 중복과 ID가 없는 레코드에 새 UUID ID를 부여한다.
    저장 실패(읽기 전용 배포 등)해도 조회는 메모리 치유본으로 계속 동작한다."""
    seen, changed = set(), False
    for c in items:
        cid = c.get("caption_id")
        if not isinstance(cid, str) or not cid or cid in seen:
            c["caption_id"] = _new_caption_id()
            changed = True
        seen.add(c["caption_id"])
    if changed:
        try:
            _save(items)
        except OSError:
            pass   # 읽기 전용 환경: 영구 저장은 못 해도 조회는 치유본으로 동작
    return items


def load_captions() -> list[dict]:
    if not CAPTIONS_PATH.exists():
        return []
    try:
        items = json.loads(CAPTIONS_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    if not isinstance(items, list):
        return []
    return _repair_duplicate_ids([c for c in items if isinstance(c, dict)])


def list_for_block(block_key: str) -> list[dict]:
    return [c for c in load_captions() if c["block_key"] == block_key]


def split_quote(raw: str) -> tuple[str, str]:
    """마크다운 인용 문법 분리: '>'로 시작하는 줄은 인용, 나머지는 본문."""
    quote_lines, body_lines = [], []
    for line in raw.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(">"):
            quote_lines.append(stripped[1:].strip())
        else:
            body_lines.append(line)
    return "\n".join(quote_lines).strip(), "\n".join(body_lines).strip()


def parse_mentions(raw: str, profiles: list[dict]) -> list[str]:
    """본문 안의 '@이름'을 프로필과 매칭한다.

    긴 이름부터 매칭하고, 매칭된 토큰은 제거해 짧은 이름이 접두 부분에
    오탐되지 않게 한다 (예: '@HR 팀장'이 '@HR'로도 잡히는 문제 방지)."""
    mentions = []
    remaining = raw
    for p in sorted(profiles, key=lambda x: -len(x["name"])):
        token = f"@{p['name']}"
        if token in remaining:
            mentions.append(p["profile_id"])
            remaining = remaining.replace(token, "")
    return mentions


def add_caption(screen: str, block_key: str, block_label: str, text: str,
                author_id: str, mentions: list[str] | None = None,
                quote: str = "") -> dict:
    items = load_captions()
    record = {
        "caption_id": _new_caption_id(),
        "screen": screen,
        "block_key": block_key,
        "block_label": block_label,
        "quote": quote.strip(),
        "text": text.strip(),
        "author_id": author_id,
        "mentions": mentions or [],          # profile_id 목록 ("AGENT" 포함 가능)
        "read_by": [],                       # 수신함 읽음 처리 (멘션된 프로필 기준)
        "edited_at": None,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    items.append(record)
    _save(items)
    return record


def update_caption(caption_id: str, author_id: str, text: str | None = None,
                   quote: str | None = None, mentions: list[str] | None = None) -> dict:
    """캡션 수정 — 작성자 본인만 가능하다 (store 계층에서 강제)."""
    items = load_captions()
    c = next((x for x in items if x["caption_id"] == caption_id), None)
    if c is None:
        return {"error": f"존재하지 않는 캡션: {caption_id}"}
    if c["author_id"] != author_id:
        return {"error": "본인이 작성한 캡션만 수정할 수 있습니다."}
    if text is not None:
        c["text"] = text.strip()
    if quote is not None:
        c["quote"] = quote.strip()
    if mentions is not None:
        c["mentions"] = mentions
        c["read_by"] = [r for r in c.get("read_by", []) if r in mentions]
    c["edited_at"] = datetime.now().isoformat(timespec="seconds")
    _save(items)
    return c


def delete_caption(caption_id: str, author_id: str) -> dict:
    """캡션 삭제 — 작성자 본인만 가능하다."""
    items = load_captions()
    c = next((x for x in items if x["caption_id"] == caption_id), None)
    if c is None:
        return {"error": f"존재하지 않는 캡션: {caption_id}"}
    if c["author_id"] != author_id:
        return {"error": "본인이 작성한 캡션만 삭제할 수 있습니다."}
    _save([x for x in items if x["caption_id"] != caption_id])
    return {"deleted": caption_id}


def list_mentions_for(profile_id: str) -> list[dict]:
    """수신함: 해당 프로필이 멘션된 캡션 (최신순)."""
    items = [c for c in load_captions() if profile_id in c.get("mentions", [])]
    return sorted(items, key=lambda c: c["created_at"], reverse=True)


def unread_count(profile_id: str) -> int:
    return sum(1 for c in list_mentions_for(profile_id)
               if profile_id not in c.get("read_by", []))


def mark_read(caption_id: str, profile_id: str) -> None:
    items = load_captions()
    c = next((x for x in items if x["caption_id"] == caption_id), None)
    if c is not None and profile_id not in c.setdefault("read_by", []):
        c["read_by"].append(profile_id)
        _save(items)
