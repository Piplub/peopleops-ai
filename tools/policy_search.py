"""HR Policy 검색 — 마크다운 섹션 분리 + 키워드 스코어링 (vector DB 불필요).

검색 결과가 없으면 "관련 조항을 찾지 못했습니다"를 명시해 LLM이 정책을
창작하지 않도록 한다. LLM은 여기서 반환된 조항만 인용할 수 있다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "knowledge" / "hr_policy.md"
NOT_FOUND_NOTE = "관련 조항을 찾지 못했습니다. 정책을 추정하거나 창작하지 마십시오."

_TOKEN_RE = re.compile(r"[가-힣a-zA-Z0-9]+")
_TAG_RE = re.compile(r"\[([A-Z_]+)\]")


@dataclass(frozen=True)
class Section:
    title: str
    body: str
    source: str
    tags: tuple[str, ...]


def split_sections(path: Path) -> list[Section]:
    text = path.read_text(encoding="utf-8")
    source = str(path.relative_to(ROOT))
    sections: list[Section] = []
    current_title, current_lines = None, []
    for line in text.splitlines():
        if line.startswith("## "):
            if current_title is not None:
                sections.append(_make_section(current_title, current_lines, source))
            current_title, current_lines = line[3:].strip(), []
        elif current_title is not None:
            current_lines.append(line)
    if current_title is not None:
        sections.append(_make_section(current_title, current_lines, source))
    return sections


def _make_section(title: str, lines: list[str], source: str) -> Section:
    return Section(title=title, body="\n".join(lines).strip(), source=source,
                   tags=tuple(_TAG_RE.findall(title)))


def _match_count(text: str, token: str) -> float:
    """토큰의 가장 긴 접두 부분과의 출현 횟수. 한국어 조사가 붙은 토큰
    ("연차를"→"연차")도 매칭되도록 접두를 줄여가며 시도하고, 짧아진 만큼
    가중치를 축소한다."""
    for cut in range(len(token), 1, -1):
        count = text.count(token[:cut])
        if count:
            return count * (cut / len(token))
    return 0.0


def score_section(query: str, section: Section) -> float:
    """단순 term-frequency 기반: 본문 매칭 ×1, 제목 매칭 ×3, 태그 일치 ×5."""
    score = 0.0
    body_lower = section.body.lower()
    title_lower = section.title.lower()
    for token in set(_TOKEN_RE.findall(query.lower())):
        if len(token) < 2:
            continue
        score += _match_count(body_lower, token)
        score += _match_count(title_lower, token) * 3
        if token.upper() in section.tags:
            score += 5
    return score


MIN_SCORE = 2.0   # 단어 1개가 본문에 한 번 스친 수준(score 1)은 무관 질의로 간주


def search_sections(path: Path, query: str, top_k: int) -> list[dict]:
    scored = [(score_section(query, s), s) for s in split_sections(path)]
    scored = [(sc, s) for sc, s in scored if sc >= MIN_SCORE]
    scored.sort(key=lambda x: (-x[0], x[1].title))
    return [{"title": s.title, "content": s.body, "source": s.source, "score": round(sc, 1)}
            for sc, s in scored[:top_k]]


def search_hr_policy(query: str, top_k: int = 3) -> dict:
    """가상 사규에서 query와 관련된 조항을 검색한다."""
    results = search_sections(POLICY_PATH, query, top_k)
    out = {
        "query": query,
        "source": str(POLICY_PATH.relative_to(ROOT)),
        "disclaimer": "본 정책은 데모용 가상 사규입니다.",
        "results": results,
    }
    if not results:
        out["note"] = NOT_FOUND_NOTE
    return out
