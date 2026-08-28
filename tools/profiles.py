"""프로필 스토어 — 로그인 없이 '누가 남겼는지'를 기록하기 위한 로컬 프로필.

팔로업 기록·캡션·Agent 질문의 작성자 표시에 사용된다. 실제 인증이 아니므로
README 한계에 명시된 데모용 장치다. 아바타는 이모지 또는 업로드 이미지 경로.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILES_PATH = ROOT / "data" / "profiles.json"
AVATAR_DIR = ROOT / "data" / "avatars"

DEFAULT_PROFILES = [
    {"profile_id": "P001", "name": "HR 담당자", "avatar": "🧑‍💼", "avatar_image": None},
    {"profile_id": "P002", "name": "HR 팀장", "avatar": "👩‍💼", "avatar_image": None},
]

# '@Agent' 멘션용 가상 멤버 — 프로필 목록에는 없지만 표시/멘션 대상이 된다.
AGENT_PROFILE = {"profile_id": "AGENT", "name": "Agent", "avatar": "🤖", "avatar_image": None}


def _save(items: list[dict]) -> None:
    PROFILES_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=PROFILES_PATH.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        os.replace(tmp, PROFILES_PATH)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_profiles() -> list[dict]:
    if not PROFILES_PATH.exists():
        _save(list(DEFAULT_PROFILES))
        return list(DEFAULT_PROFILES)
    try:
        items = json.loads(PROFILES_PATH.read_text(encoding="utf-8"))
        return items if items else list(DEFAULT_PROFILES)
    except (json.JSONDecodeError, OSError):
        return list(DEFAULT_PROFILES)


def get_profile(profile_id: str) -> dict | None:
    if profile_id == AGENT_PROFILE["profile_id"]:
        return dict(AGENT_PROFILE)
    return next((p for p in load_profiles() if p["profile_id"] == profile_id), None)


def display_name(profile_id: str) -> str:
    p = get_profile(profile_id)
    return p["name"] if p else profile_id


def avatar_of(profile_id: str):
    """st.chat_message avatar 인자용: 이미지 경로(존재 시) 또는 이모지."""
    p = get_profile(profile_id)
    if not p:
        return "🙂"
    if p.get("avatar_image") and Path(p["avatar_image"]).exists():
        return p["avatar_image"]
    return p.get("avatar") or "🙂"


def create_profile(name: str, avatar: str = "🙂") -> dict:
    items = load_profiles()
    new = {"profile_id": f"P{len(items) + 1:03d}", "name": name.strip() or "이름 없음",
           "avatar": avatar or "🙂", "avatar_image": None}
    items.append(new)
    _save(items)
    return new


def update_profile(profile_id: str, name: str | None = None, avatar: str | None = None,
                   avatar_image_bytes: bytes | None = None,
                   avatar_image_suffix: str = ".png") -> dict | None:
    items = load_profiles()
    p = next((x for x in items if x["profile_id"] == profile_id), None)
    if p is None:
        return None
    if name is not None and name.strip():
        p["name"] = name.strip()
    if avatar is not None and avatar.strip():
        p["avatar"] = avatar.strip()
    if avatar_image_bytes:
        AVATAR_DIR.mkdir(parents=True, exist_ok=True)
        path = AVATAR_DIR / f"{profile_id}{avatar_image_suffix}"
        path.write_bytes(avatar_image_bytes)
        p["avatar_image"] = str(path)
    p["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _save(items)
    return p
