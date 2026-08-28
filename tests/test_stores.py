"""프로필 / 캡션 / chat 세션 스토어 테스트 (경로 격리)."""
import json


def test_profiles_roundtrip(tmp_path, monkeypatch):
    from tools import profiles as pf
    monkeypatch.setattr(pf, "PROFILES_PATH", tmp_path / "profiles.json")
    monkeypatch.setattr(pf, "AVATAR_DIR", tmp_path / "avatars")

    items = pf.load_profiles()                       # 기본 프로필 시드
    assert len(items) >= 1 and items[0]["name"]

    created = pf.create_profile("배종성", "🙋")
    assert pf.display_name(created["profile_id"]) == "배종성"
    assert pf.avatar_of(created["profile_id"]) == "🙋"

    pf.update_profile(created["profile_id"], name="배종성(수정)",
                      avatar_image_bytes=b"\x89PNG-fake", avatar_image_suffix=".png")
    updated = pf.get_profile(created["profile_id"])
    assert updated["name"] == "배종성(수정)"
    assert updated["avatar_image"] and pf.avatar_of(created["profile_id"]) == updated["avatar_image"]
    assert pf.update_profile("P999") is None


def test_captions_roundtrip(tmp_path, monkeypatch):
    from tools import captions as cp
    monkeypatch.setattr(cp, "CAPTIONS_PATH", tmp_path / "captions.json")

    record = cp.add_caption("📊 오버뷰", "card_X", "테스트 카드",
                            "일정 요인 같습니다 — 확인 필요", "P001",
                            mentions=["P002"], quote="최근 4주 평균 8.9h")
    assert record["caption_id"] == "CAP-0001"
    found = cp.list_for_block("card_X")
    assert len(found) == 1
    assert found[0]["mentions"] == ["P002"] and found[0]["quote"]
    assert cp.list_for_block("card_Y") == []
    json.dumps(found, ensure_ascii=False)


def test_chat_sessions_roundtrip(tmp_path, monkeypatch):
    from tools import chat_sessions as cs
    monkeypatch.setattr(cs, "SESSIONS_PATH", tmp_path / "chat_sessions.json")

    s = cs.create_session()
    assert s["title"] == cs.DEFAULT_TITLE and s["display"] == []

    user = {"role": "user", "text": "8월에 확인할 신호 알려줘", "author_id": "P001"}
    assistant = {"role": "assistant", "parsed": {"summary": "..."},
                 "tool_calls": [], "error": None, "guardrail": None}
    history = [{"role": "user", "content": "8월에 확인할 신호 알려줘"},
               {"role": "assistant", "content": [{"type": "text", "text": "{}"}]}]
    saved = cs.save_turn(s["session_id"], user, assistant, history)
    assert saved["title"].startswith("8월에")            # 첫 질문이 세션 제목
    assert len(saved["display"]) == 2 and saved["history"] == history

    loaded = cs.get_session(s["session_id"])
    assert loaded["display"][0]["author_id"] == "P001"
    assert cs.save_turn("CS-9999", user, assistant, history) is None
    json.dumps(cs.list_sessions(), ensure_ascii=False)
