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
    assert record["caption_id"].startswith("CAP-") and len(record["caption_id"]) > 8
    found = cp.list_for_block("card_X")
    assert len(found) == 1
    assert found[0]["mentions"] == ["P002"] and found[0]["quote"]
    assert cp.list_for_block("card_Y") == []
    json.dumps(found, ensure_ascii=False)


def test_caption_edit_delete_author_only(tmp_path, monkeypatch):
    from tools import captions as cp
    monkeypatch.setattr(cp, "CAPTIONS_PATH", tmp_path / "captions.json")

    c = cp.add_caption("📊 오버뷰", "card_X", "테스트 카드", "원본 내용", "P001")
    cid = c["caption_id"]

    # 타인은 수정/삭제 불가 (store 계층에서 강제)
    assert "error" in cp.update_caption(cid, "P002", text="변조 시도")
    assert "error" in cp.delete_caption(cid, "P002")
    assert cp.list_for_block("card_X")[0]["text"] == "원본 내용"

    # 본인은 수정 가능 + 수정 표시
    updated = cp.update_caption(cid, "P001", text="수정된 내용", quote="인용문")
    assert updated["text"] == "수정된 내용" and updated["edited_at"]

    # 본인은 삭제 가능
    assert cp.delete_caption(cid, "P001") == {"deleted": cid}
    assert cp.list_for_block("card_X") == []
    assert "error" in cp.update_caption("CAP-9999", "P001", text="없음")


def test_caption_ids_unique_after_delete(tmp_path, monkeypatch):
    """len+1 방식의 ID 재사용 버그 회귀 방지: 삭제 후 추가해도 ID가 중복되지 않는다."""
    from tools import captions as cp
    monkeypatch.setattr(cp, "CAPTIONS_PATH", tmp_path / "captions.json")
    a = cp.add_caption("s", "b", "l", "첫번째", "P001")
    b = cp.add_caption("s", "b", "l", "두번째", "P001")
    cp.delete_caption(a["caption_id"], "P001")
    c = cp.add_caption("s", "b", "l", "세번째", "P001")
    ids = [x["caption_id"] for x in cp.load_captions()]
    assert len(ids) == len(set(ids)), ids
    assert c["caption_id"] not in (a["caption_id"], b["caption_id"])


def test_repair_is_idempotent_and_tolerates_malformed(tmp_path, monkeypatch):
    """두 번째 로드는 재저장하지 않고(idempotent), caption_id 누락/비문자 레코드도
    전체 로드를 중단시키지 않고 새 ID를 받는다."""
    import json as _json
    from tools import captions as cp
    path = tmp_path / "captions.json"
    monkeypatch.setattr(cp, "CAPTIONS_PATH", path)
    path.write_text(_json.dumps([
        {"caption_id": None, "screen": "s", "block_key": "a", "block_label": "l",
         "quote": "", "text": "ID 없음", "author_id": "P001", "mentions": [],
         "read_by": [], "edited_at": None, "created_at": "2026-08-29T01:00:00"},
        {"screen": "s", "block_key": "b", "block_label": "l", "quote": "",
         "text": "ID 키 자체가 없음", "author_id": "P001", "mentions": [],
         "read_by": [], "edited_at": None, "created_at": "2026-08-29T01:01:00"},
    ], ensure_ascii=False), encoding="utf-8")

    items = cp.load_captions()
    assert all(isinstance(c["caption_id"], str) and c["caption_id"] for c in items)
    mtime1 = path.stat().st_mtime_ns
    cp.load_captions()                       # 치유할 게 없으면 재저장하지 않아야
    assert path.stat().st_mtime_ns == mtime1


def test_caption_id_not_reused_after_deleting_latest(tmp_path, monkeypatch):
    """최신(최고) 캡션 삭제 후 새로 추가해도 이전 ID가 재발급되지 않는다 (UUID)."""
    from tools import captions as cp
    monkeypatch.setattr(cp, "CAPTIONS_PATH", tmp_path / "captions.json")
    a = cp.add_caption("s", "b", "l", "하나", "P001")
    cp.delete_caption(a["caption_id"], "P001")
    b = cp.add_caption("s", "b", "l", "둘", "P001")
    assert b["caption_id"] != a["caption_id"]


def test_duplicate_caption_ids_repaired_on_load(tmp_path, monkeypatch):
    """구코드(len+1)가 만든 중복 ID는 로드 시 자동 치유되어, 본인 캡션의
    수정/삭제가 엉뚱한 캡션을 대상으로 삼지 않아야 한다 (실사용 발생 버그)."""
    import json as _json
    from tools import captions as cp
    path = tmp_path / "captions.json"
    monkeypatch.setattr(cp, "CAPTIONS_PATH", path)
    path.write_text(_json.dumps([
        {"caption_id": "CAP-0003", "screen": "s", "block_key": "a", "block_label": "l",
         "quote": "", "text": "팀장 캡션", "author_id": "P002", "mentions": [],
         "read_by": [], "edited_at": None, "created_at": "2026-08-28T17:20:55"},
        {"caption_id": "CAP-0003", "screen": "s", "block_key": "b", "block_label": "l",
         "quote": "", "text": "담당자 캡션", "author_id": "P001", "mentions": [],
         "read_by": [], "edited_at": None, "created_at": "2026-08-29T01:39:00"},
    ], ensure_ascii=False), encoding="utf-8")

    items = cp.load_captions()
    ids = [c["caption_id"] for c in items]
    assert len(ids) == len(set(ids)), ids                 # 치유됨 + 파일에도 저장됨
    assert _json.loads(path.read_text())[1]["caption_id"] != "CAP-0003"

    mine = next(c for c in items if c["author_id"] == "P001")
    assert cp.delete_caption(mine["caption_id"], "P001") == {"deleted": mine["caption_id"]}
    remaining = cp.load_captions()
    assert len(remaining) == 1 and remaining[0]["author_id"] == "P002"  # 남의 캡션은 무사


def test_mention_inbox_flow(tmp_path, monkeypatch):
    from tools import captions as cp
    monkeypatch.setattr(cp, "CAPTIONS_PATH", tmp_path / "captions.json")

    cp.add_caption("📊 오버뷰", "card_X", "카드", "@HR 팀장 확인 부탁", "P001",
                   mentions=["P002"])
    cp.add_caption("🔍 시그널 분석", "chart_Y", "차트", "답글입니다", "AGENT",
                   mentions=["P001"])

    inbox_p2 = cp.list_mentions_for("P002")
    assert len(inbox_p2) == 1 and inbox_p2[0]["author_id"] == "P001"
    assert cp.unread_count("P002") == 1

    cp.mark_read(inbox_p2[0]["caption_id"], "P002")
    assert cp.unread_count("P002") == 0
    assert cp.unread_count("P001") == 1          # Agent 답글 멘션은 아직 안 읽음
    assert cp.list_mentions_for("P003") == []


def test_agent_profile_is_mentionable():
    from tools.captions import parse_mentions
    from tools.profiles import AGENT_PROFILE, get_profile, display_name
    profiles = [{"profile_id": "P001", "name": "HR 담당자"}, AGENT_PROFILE]
    assert parse_mentions("@Agent 이 지표 배경 설명해줘", profiles) == ["AGENT"]
    assert get_profile("AGENT")["name"] == "Agent"
    assert display_name("AGENT") == "Agent"


def test_split_quote_markdown_syntax():
    from tools.captions import split_quote
    raw = "> 최근 4주 평균 8.9h\n> 인원 14 → 13\n이 변화 배경 확인 필요\n@HR 팀장 확인 부탁드립니다"
    quote, text = split_quote(raw)
    assert quote == "최근 4주 평균 8.9h\n인원 14 → 13"
    assert "이 변화 배경 확인 필요" in text and ">" not in text
    assert split_quote("인용 없는 본문") == ("", "인용 없는 본문")
    assert split_quote("> 인용만 있음") == ("인용만 있음", "")


def test_parse_mentions_at_syntax():
    from tools.captions import parse_mentions
    profiles = [{"profile_id": "P001", "name": "HR 담당자"},
                {"profile_id": "P002", "name": "HR 팀장"},
                {"profile_id": "P003", "name": "HR"}]        # 짧은 이름과 겹침
    raw = "@HR 팀장 확인 부탁드립니다. @HR 담당자 참고."
    found = parse_mentions(raw, profiles)
    assert set(found) == {"P001", "P002"}
    assert "P003" not in found            # 접두 이름('HR') 오탐 방지
    assert parse_mentions("멘션 없는 텍스트", profiles) == []
    assert parse_mentions("@HR 팀장", profiles) == ["P002"]
    assert parse_mentions("@HR 단독 멘션", profiles) == ["P003"]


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


# ── 손상 파일 내성 (감사 2026-08-29: captions만 방어되어 있던 계급을 전 store로 확장) ──

def test_corrupt_followups_does_not_wipe_data(tmp_path, monkeypatch):
    """손상 파일을 빈 목록으로 착각해 덮어쓰면 기존 팔로업이 통째로 사라진다."""
    from tools import followup as fu
    path = tmp_path / "followups.json"
    monkeypatch.setattr(fu, "FOLLOWUPS_PATH", path)

    for broken in ('{"not": "a list"}', '[{"followup_id": "FU-1"'):
        path.write_text(broken, encoding="utf-8")
        assert fu.load_followups() == []                      # 조회는 죽지 않는다
        result = fu.add_note("FU-1", "기록", author="tester")
        assert "error" in result                              # 쓰기는 거부한다
        assert path.read_text(encoding="utf-8") == broken     # 원본 보존


def test_corrupt_chat_sessions_is_not_overwritten(tmp_path, monkeypatch):
    from tools import chat_sessions as cs
    path = tmp_path / "chat_sessions.json"
    monkeypatch.setattr(cs, "SESSIONS_PATH", path)
    path.write_text('{"broken": true}', encoding="utf-8")

    assert cs.load_sessions() == []
    assert cs.save_turn("CS-x", {"text": "q"}, {"text": "a"}, []) is None
    assert path.read_text(encoding="utf-8") == '{"broken": true}'


def test_store_ids_are_uuid_based_not_sequential(tmp_path, monkeypatch):
    """번호 증가(len+1) ID는 삭제 후 재사용되어 이전 참조가 새 레코드를 가리킨다."""
    from tools import chat_sessions as cs
    from tools import profiles as pf
    monkeypatch.setattr(cs, "SESSIONS_PATH", tmp_path / "chat_sessions.json")
    monkeypatch.setattr(pf, "PROFILES_PATH", tmp_path / "profiles.json")
    monkeypatch.setattr(pf, "AVATAR_DIR", tmp_path / "avatars")

    session_ids = {cs.create_session()["session_id"] for _ in range(3)}
    assert len(session_ids) == 3                      # 순번이면 재사용 위험이 남는다
    assert all(sid.startswith("CS-") and sid != "CS-0001" for sid in session_ids)

    profile_ids = {pf.create_profile(f"P{i}")["profile_id"] for i in range(3)}
    assert len(profile_ids) == 3
    assert all(pid.startswith("P-") for pid in profile_ids)


def test_corrupt_stores_refuse_all_writes(tmp_path, monkeypatch):
    """손상 파일에서는 생성·수정 모두 거부해야 한다 (조회 fallback과 쓰기를 분리)."""
    from tools import chat_sessions as cs
    from tools import profiles as pf
    monkeypatch.setattr(cs, "SESSIONS_PATH", tmp_path / "chat_sessions.json")
    monkeypatch.setattr(pf, "PROFILES_PATH", tmp_path / "profiles.json")
    monkeypatch.setattr(pf, "AVATAR_DIR", tmp_path / "avatars")

    broken = '[{"session_id": "CS-1"}, "not-a-dict"]'
    (tmp_path / "chat_sessions.json").write_text(broken, encoding="utf-8")
    assert cs.create_session() is None                     # 새 세션이 기존 파일을 날리지 않는다
    assert (tmp_path / "chat_sessions.json").read_text(encoding="utf-8") == broken

    broken_p = '{"profiles": []}'
    (tmp_path / "profiles.json").write_text(broken_p, encoding="utf-8")
    assert pf.create_profile("새 사람") is None            # 기본 프로필로 덮어쓰지 않는다
    assert pf.update_profile("P001", name="변경") is None
    assert (tmp_path / "profiles.json").read_text(encoding="utf-8") == broken_p


def test_agent_reply_deletable_only_by_mentioned_user(tmp_path, monkeypatch):
    """삭제 권한은 store가 강제한다 — UI가 작성자를 가장해 우회할 수 없어야 한다."""
    from tools import captions as cp
    monkeypatch.setattr(cp, "CAPTIONS_PATH", tmp_path / "captions.json")

    reply = cp.add_caption("s", "b", "L", "에이전트 답글", cp.AGENT_AUTHOR_ID,
                           mentions=["P001"])
    cid = reply["caption_id"]
    assert "error" in cp.delete_caption(cid, "P002")       # 멘션되지 않은 사람은 불가
    assert cp.delete_caption(cid, "P001") == {"deleted": cid}

    mine = cp.add_caption("s", "b", "L", "내 캡션", "P001", mentions=["P002"])
    assert "error" in cp.delete_caption(mine["caption_id"], "P002")   # 멘션돼도 남의 글은 불가


def test_note_edit_delete_is_author_only(tmp_path, monkeypatch):
    """기록 수정·삭제 권한은 store가 강제한다 (UI가 우회할 수 없어야 한다)."""
    from tools import followup as fu
    monkeypatch.setattr(fu, "FOLLOWUPS_PATH", tmp_path / "followups.json")
    fu._save_followups([{
        "followup_id": "FU-x", "signal_id": "SIG-x", "status": "진행 전",
        "title": "t", "target": "T팀", "signal_name_ko": "이슈", "priority": "HIGH",
        "notes": [{"note_id": "NOTE-1", "at": "2026-08-30T00:00:00",
                   "by": "작성자", "text": "원본"}],
        "history": [], "created_at": "2026-08-30T00:00:00",
    }])

    assert "error" in fu.update_note("FU-x", "NOTE-1", "수정", author="남")
    assert "error" in fu.delete_note("FU-x", "NOTE-1", author="남")
    assert fu.load_followups()[0]["notes"][0]["text"] == "원본"   # 남의 수정은 반영 안 됨

    ok = fu.update_note("FU-x", "NOTE-1", "수정본", author="작성자")
    assert ok["notes"][0]["text"] == "수정본" and ok["notes"][0]["edited_at"]
    assert "error" in fu.update_note("FU-x", "NOTE-없음", "x", author="작성자")

    fu.delete_note("FU-x", "NOTE-1", author="작성자")
    assert fu.load_followups()[0]["notes"] == []


def test_legacy_followup_priority_is_backfilled(tmp_path, monkeypatch):
    """구버전 레코드의 빈 priority는 연결된 시그널에서 소급 보충된다(빈 칩 방지)."""
    from analytics.pipeline import get_bundle
    from tools import followup as fu
    monkeypatch.setattr(fu, "FOLLOWUPS_PATH", tmp_path / "followups.json")
    signal = get_bundle().signals[0]
    fu._save_followups([{
        "followup_id": "FU-legacy", "signal_id": signal.signal_id, "status": "진행 전",
        "title": "t", "target": signal.target, "signal_name_ko": signal.name_ko,
        "history": [], "created_at": "2026-08-30T00:00:00",
    }])
    loaded = fu.load_followups()[0]
    assert loaded["priority"] == signal.priority
    assert loaded["priority_label_ko"].startswith(signal.priority)
