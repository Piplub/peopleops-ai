"""Investigation Playbook 검색 — signal_type 태그 정확 매칭 우선, 키워드 fallback.

Playbook은 해결책이 아니라 "다음에 무엇을 확인해야 하는지"를 제공한다.
"""
from __future__ import annotations

from pathlib import Path

from tools.policy_search import ROOT, NOT_FOUND_NOTE, search_sections, split_sections

PLAYBOOK_PATH = ROOT / "knowledge" / "hr_investigation_playbook.md"


def known_signal_types() -> list[str]:
    return [tag for s in split_sections(PLAYBOOK_PATH) for tag in s.tags]


def search_investigation_playbook(signal_type: str) -> dict:
    """signal_type(예: SUSTAINED_OVERTIME_INCREASE)에 해당하는 확인 절차를 반환한다."""
    key = signal_type.strip().upper()
    out = {
        "signal_type": key,
        "source": str(PLAYBOOK_PATH.relative_to(ROOT)),
        "disclaimer": "본 절차서는 데모용 가상 문서입니다.",
        "results": [],
    }
    # 1) 섹션 제목의 [TAG] 정확 매칭
    for s in split_sections(PLAYBOOK_PATH):
        if key in s.tags:
            out["results"] = [{"title": s.title, "content": s.body,
                               "source": out["source"], "score": None}]
            return out
    # 2) 키워드 fallback (사용자가 자연어로 물어본 경우).
    #    등록된 signal_type 형식(대문자+언더스코어)인데 1)에서 못 찾았다면 오타이거나
    #    미등록 타입이다 — 이때 키워드로 아무 절차서나 돌려주면 '다른 신호의 절차'를
    #    맞는 답인 것처럼 제시하게 되므로, 명시적으로 not-found를 반환한다.
    looks_like_type = key.replace("_", "").isalpha() and key == signal_type.strip().upper() \
        and "_" in key
    if not looks_like_type:
        out["results"] = search_sections(PLAYBOOK_PATH, signal_type, top_k=1)
    if not out["results"]:
        out["note"] = NOT_FOUND_NOTE
        out["known_signal_types"] = known_signal_types()
    return out
