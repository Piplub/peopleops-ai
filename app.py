"""PeopleOps AI — HR Operations Signal Agent (Streamlit UI).

4개 화면: 오버뷰 / Calling Agent(세션형 chat) / 시그널 분석 / 팔로업 센터.
AI는 Detect→Explain→Investigate→Draft까지, Review→Judge→Communicate→Decide는
인사담당자가 수행한다. API 키가 없어도 chat을 제외한 모든 기능이 동작한다.
"""
from __future__ import annotations

import html
import os
from datetime import date
from pathlib import Path

import plotly.graph_objects as go
import unicodedata

import streamlit as st
import streamlit.components.v1 as components
from plotly.subplots import make_subplots

from agent.config import is_llm_available, model_name
from agent.orchestrator import render_response_markdown, run_agent
from analytics.compare_cohort import ALLOWED_COHORTS
from analytics.detect_signals import PRIORITY_LABEL_KO
from analytics.pipeline import get_bundle, refresh_bundle
from tools import followup as followup_tool
from tools.captions import (add_caption, delete_caption, list_for_block,
                            list_mentions_for, mark_read, parse_mentions,
                            split_quote, update_caption)
from tools.chat_sessions import create_session, get_session, list_sessions, save_turn
from tools.followup import (STATUSES, add_note, delete_followup, delete_note,
                            load_followups, update_followup, update_note)
from tools.hr_analytics import analyze_team, compare_cohort
from tools.playbook_search import search_investigation_playbook
from tools.policy_search import search_hr_policy
from tools.profiles import (AGENT_PROFILE, avatar_of, create_profile, display_name,
                            get_profile, load_profiles, update_profile)

# 노션식 '@' 멘션 자동완성 입력 컴포넌트 (components/mention_input/index.html)
_APP_ROOT = Path(__file__).resolve().parent
_mention_input = components.declare_component(
    "mention_input", path=str(_APP_ROOT / "components" / "mention_input"))
_history_sync = components.declare_component(
    "history_sync", path=str(_APP_ROOT / "components" / "history_sync"))

# 차트 색 — assets/theme.css의 디자인 토큰과 같은 값을 쓴다.
# Plotly는 Streamlit 테마를 상속하지 않으므로 여기서 한 번 더 정의해야 하며,
# 두 곳이 갈라지면 화면 안에서 같은 의미가 다른 색으로 보인다.
C_SERIES1 = "#4F46E5"          # accent-600
C_SERIES2 = "#A5B4FC"          # accent-300 (보조 계열 — 인원 bar)
C_MUTED = "#737373"            # neutral-500
C_CRITICAL = "#DC2626"
C_SERIOUS = "#EA580C"
C_GRID = "#F0F0F0"             # 거의 보이지 않는 가로 격자
C_BORDER = "#E5E5E5"
C_TEXT_TERTIARY = "#525252"
C_TEXT_QUATERNARY = "#737373"

# iframe 컴포넌트는 부모 CSS·테마를 상속하지 않는다 — 토큰을 값으로 넘겨야
# 다크 모드에서 캡션 입력만 흰색으로 남는 사고가 나지 않는다.
_COMPONENT_TOKENS_LIGHT = {
    "bg": "#FFFFFF", "fg": "#171717", "muted": C_TEXT_QUATERNARY,
    "border": C_BORDER, "accent": C_SERIES1, "radius": "8px",
}
_COMPONENT_TOKENS_DARK = {
    "bg": "#171717", "fg": "#FAFAFA", "muted": "#A3A3A3",
    "border": "rgba(255,255,255,0.14)", "accent": "#818CF8", "radius": "8px",
}


def component_tokens() -> dict:
    """활성 테마에 맞는 컴포넌트 토큰. 테마를 못 읽으면 라이트로 폴백한다."""
    try:
        return (_COMPONENT_TOKENS_DARK if st.context.theme.type == "dark"
                else _COMPONENT_TOKENS_LIGHT)
    except Exception:
        return _COMPONENT_TOKENS_LIGHT

PRIORITY_DOT = {"HIGH": C_CRITICAL, "ATTENTION": C_SERIOUS,
                "CANDIDATE": "#8a8984", "DATA_QUALITY": C_SERIES1}

DISCLAIMER = ("본 프로젝트에 사용된 직원 정보, 조직 정보, HR Policy 및 분석 기준은 "
              "시스템 동작 검증을 위해 생성된 Synthetic Data입니다. "
              "AI는 사람에 대한 판단을 수행하지 않으며, 모든 결론은 인사담당자의 검토를 거칩니다.")

UNKNOWNS_BY_TYPE = {
    "SUSTAINED_OVERTIME_INCREASE": [
        "실제 업무량·일정 변화가 있었는지", "인원 변동이 업무 배분에 영향을 주는지",
        "일시적 peak인지 지속될 상황인지",
        "DQ Gate 미탐지 원천 기록 오류의 가능성 (탐지된 오류는 별도 경고로 표시)"],
    "SUSTAINED_HIGH_OVERTIME": [
        "업무량 대비 인력 규모의 적정성", "초과근무가 특정 인원·업무에 집중되는지",
        "지속 기간에 대한 전망"],
    "LOW_LEAVE_USAGE": [
        "일정상 제약으로 사용을 미루고 있는지", "향후 사용 계획이 있는지",
        "휴가 신청 기록 누락 여부"],
    "ORG_WIDE_LATENESS_SPIKE": [
        "교통·기상 등 외부 공통 요인 여부", "출입/근태 시스템 장애 여부",
        "사내 일정(행사·공지) 요인 여부"],
}

SCREEN_OVERVIEW = "📊 오버뷰"
SCREEN_AGENT = "🤖 Calling Agent"
SCREEN_SIGNAL = "🔍 시그널 분석"
SCREEN_FOLLOWUP = "📝 팔로업 센터"
SCREENS = [SCREEN_AGENT, SCREEN_OVERVIEW, SCREEN_SIGNAL, SCREEN_FOLLOWUP]

# 화면/프로필 선택은 URL 쿼리 파라미터에 고정한다.
# session_state에만 두면 Streamlit 세션 재생성(웹소켓 재연결·소스 리로드·새로고침)
# 시점에 조용히 초기화되어 "오버뷰로 튕기는" 현상이 생긴다.
_SLUG_BY_SCREEN = {SCREEN_OVERVIEW: "overview", SCREEN_AGENT: "agent",
                   SCREEN_SIGNAL: "signal", SCREEN_FOLLOWUP: "followup"}
_SCREEN_BY_SLUG = {v: k for k, v in _SLUG_BY_SCREEN.items()}


def set_screen(name: str):
    st.session_state["screen"] = name
    st.query_params["screen"] = _SLUG_BY_SCREEN.get(name, "overview")


def restore_screen():
    """세션에 screen이 없으면(새 세션/재연결) URL에서 복원한다."""
    if "screen" not in st.session_state:
        slug = st.query_params.get("screen")
        st.session_state["screen"] = _SCREEN_BY_SLUG.get(slug, SCREEN_OVERVIEW)


def priority_chip(priority: str) -> str:
    """우선순위 칩 — 배경/텍스트/링을 같은 색 계열 3단계로 (bg-50 / text-700 / ring-200)."""
    label = PRIORITY_LABEL_KO.get(priority, "")
    return (f'<span class="po-chip" data-priority="{html.escape(priority)}">'
            f'{html.escape(priority)} · {html.escape(label)}</span>')


def _current_profile_id() -> str:
    """현재 프로필 id. widget-keyed state를 여기서 쓰지 않는다 (본문 렌더 중
    widget 상태를 수정하면 StreamlitAPIException이 나므로 읽기 전용 fallback)."""
    profiles = load_profiles()
    pid = st.session_state.get("profile_id")
    return pid if pid in {p["profile_id"] for p in profiles} else profiles[0]["profile_id"]


def _window_bounds(bundle):
    grid = bundle.metrics.week_grid
    recent_weeks = bundle.taxonomy["reference"]["recent_weeks"]
    return grid.iloc[-recent_weeks]["week_start"], grid.iloc[-1]["week_end"]


# ─────────────────────────────────────────────────────────────────────────────
# 캡션(💬) + 부분 질문(우측 패널)
# ─────────────────────────────────────────────────────────────────────────────

# 캡션 레이어 JS — parent DOM에서 카드 배치/접기/호버 아이콘/겹침을 제어한다.
_CAPTION_LAYER_JS = r"""
(function () {
  const P = window.parent, D = P.document;
  P.__capState = P.__capState || {};   // key -> "expanded" | "collapsed" | (없음=닫힘)
  if (CFG.focus) { P.__capState[CFG.focus] = "expanded"; P.__lastOpen = CFG.focus; }

  // 구버전 잔재 정리 (본문 우측의 별도 호버 아이콘은 폐지 — 인디케이터로 통합)
  D.querySelectorAll(".cap-hover-icon").forEach((el) => el.remove());
  const legacy = D.getElementById("cap-layer-style");
  if (legacy) legacy.remove();
  {
    let s = D.getElementById("cap-layer-style-v2");
    if (!s) { s = D.createElement("style"); s.id = "cap-layer-style-v2"; D.head.appendChild(s); }
    s.textContent = [
      ".cap-bottom{position:absolute;left:1px;right:1px;bottom:1px;display:flex;align-items:center;",
      "justify-content:center;gap:10px;height:24px;z-index:8;border-radius:0 0 8px 8px;}",
      ".cap-ell{color:#8a8984;font-size:14px;letter-spacing:2px;line-height:1;}",
      ".cap-chev{cursor:pointer;color:#8a8984;font-size:14px;line-height:1;padding:0 8px;user-select:none;}",
      ".cap-chev:hover{color:#555;}",
      ".cap-min{position:absolute;top:4px;right:8px;cursor:pointer;color:#8a8984;",
      "font-size:13px;font-weight:600;padding:2px 6px;user-select:none;z-index:9;}",
      ".cap-min:hover{color:#555;}",
      // 블록당 단일 인디케이터 — DB 기준: 캡션 있으면 채운 말풍선+개수 상시,
      // 없으면 빈 말풍선을 블록 호버 시에만 표시
      ".cap-ind{position:absolute;left:0;display:flex;align-items:center;gap:6px;",
      "color:#8a8984;cursor:pointer;padding:3px 9px;border-radius:12px;font-size:12.5px;z-index:8;}",
      ".cap-ind:hover{background:rgba(128,128,128,.15);color:#555;}",
      ".cap-ind.empty{opacity:0;pointer-events:none;transition:opacity .18s ease;}",
      ".cap-ind.empty.show{opacity:1;pointer-events:auto;}",
      ".cap-abs{transition:top .2s ease;}",
    ].join("");
  }

  const railMarker = D.querySelector(".caption-rail-marker");
  if (!railMarker) return;
  const railCol = railMarker.closest('[data-testid="stColumn"]');
  const mainCol = railCol.parentElement.querySelector('[data-testid="stColumn"]');
  railCol.style.position = "relative";
  const H_COLLAPSED = 150;

  const wrapOf = (k) => {
    const m = D.querySelector('.cap-wrap-marker[data-key="' + k + '"]');
    return m ? m.closest('[data-testid="stLayoutWrapper"]') : null;
  };
  const anchorOf = (k) => D.getElementById("anchor-" + k);
  const boxOf = (wrap) => {
    const bw = (el) => parseFloat(getComputedStyle(el).borderTopWidth) || 0;
    if (bw(wrap) > 0) return wrap;
    const inner = wrap.querySelector('[data-testid="stVerticalBlock"]');
    if (inner && bw(inner) > 0) return inner;
    return inner || wrap;
  };

  const FILLED = '<svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor">'
    + '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';
  const OUTLINE = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" '
    + 'stroke="currentColor" stroke-width="2" stroke-linejoin="round">'
    + '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';

  function indicatorOf(key, count) {
    let b = D.getElementById("cap-ind-" + key);
    if (!b) {
      b = D.createElement("div");
      b.id = "cap-ind-" + key;
      b.className = "cap-ind";
      b.title = "캡션";
      railCol.appendChild(b);
    }
    // 표시는 항상 실제 DB(count) 기준으로 다시 그린다 — UI 잔존 상태로 그리지 않는다
    if (count > 0) {
      b.classList.remove("empty");
      b.innerHTML = FILLED + '<span class="cap-cnt">' + count + "</span>";
    } else {
      b.classList.add("empty");
      b.innerHTML = OUTLINE;   // 개수 미표시 — 존재하지 않는 캡션을 암시하지 않는다
    }
    b.onclick = () => {
      P.__capState[key] = "expanded";
      P.__lastOpen = key;
      layout();
    };
    return b;
  }

  function ensureBits(wrap, key) {
    const box = boxOf(wrap);
    box.style.position = "relative";
    let bar = box.querySelector(".cap-bottom");
    if (!bar) {
      bar = D.createElement("div");
      bar.className = "cap-bottom";
      bar.innerHTML = '<span class="cap-ell">⋯</span><span class="cap-chev"></span>';
      box.appendChild(bar);
    }
    bar.querySelector(".cap-chev").onclick = (ev) => {
      ev.stopPropagation();
      if (P.__capState[key] === "expanded") {
        P.__capState[key] = "collapsed";
        if (P.__lastOpen === key) P.__lastOpen = null;
      } else { P.__capState[key] = "expanded"; P.__lastOpen = key; }
      layout();
    };
    let minBtn = box.querySelector(".cap-min");
    if (!minBtn) {
      minBtn = D.createElement("div");
      minBtn.className = "cap-min";
      minBtn.textContent = "<";
      minBtn.title = "완전 접기";
      box.appendChild(minBtn);
    }
    minBtn.onclick = (ev) => {
      ev.stopPropagation();
      delete P.__capState[key];          // 닫힘 = 인디케이터만 (DB 기준 표시)
      if (P.__lastOpen === key) P.__lastOpen = null;
      layout();
    };
    return { box, bar };
  }

  function prep(entry) {
    const { wrap, key, state, top, count } = entry;
    wrap.classList.add("cap-abs");
    wrap.style.position = "absolute";
    wrap.style.left = "0";
    wrap.style.right = "6px";
    wrap.style.top = top + "px";
    wrap.style.zIndex = state === "expanded" ? "20" : "15";   // 카드가 인디케이터(z8)보다 위
    const ind = indicatorOf(key, count);
    ind.style.top = top + "px";
    if (state !== "expanded" && state !== "collapsed") {   // 닫힘: 카드 숨김 + 인디케이터
      wrap.style.display = "none";
      ind.style.display = "flex";
      return;
    }
    ind.style.display = "none";
    wrap.style.display = "block";
    wrap.style.maxHeight = "none";
    wrap.style.overflow = "visible";
    const { box, bar } = ensureBits(wrap, key);
    bar.style.background = getComputedStyle(D.body).backgroundColor;
    box.style.overflow = "hidden";
    box.style.paddingBottom = "28px";
    const chev = bar.querySelector(".cap-chev"), ell = bar.querySelector(".cap-ell");
    if (state === "expanded") {
      box.style.maxHeight = "none";
      ell.style.display = "none";
      chev.textContent = "︿";
    } else {
      box.style.maxHeight = H_COLLAPSED + "px";
      const overflowing = box.scrollHeight > H_COLLAPSED + 2;
      ell.style.display = overflowing ? "inline" : "none";
      chev.textContent = "﹀";
    }
  }

  function layout() {
    // 키가 바뀐(다른 신호) 잔존 인디케이터 정리
    D.querySelectorAll(".cap-ind").forEach((el) => {
      const k = el.id.replace("cap-ind-", "");
      if (!CFG.blocks.some((b) => b.key === k)) el.remove();
    });
    D.querySelectorAll(".cap-mini-badge").forEach((el) => el.remove());  // 구버전 배지 제거

    // 인디케이터는 wrap/anchor 준비 여부와 무관하게 항상 먼저 갱신한다
    // (skip되면 count·onclick이 이전 realm의 것으로 남는다). .show도 초기화.
    for (const b of CFG.blocks) {
      const ind = indicatorOf(b.key, b.count);
      ind.classList.remove("show");
      if (!anchorOf(b.key)) ind.style.display = "none";
    }

    const railTop = railCol.getBoundingClientRect().top + P.scrollY;
    const entries = [];
    for (const b of CFG.blocks) {
      const wrap = wrapOf(b.key), anchor = anchorOf(b.key);
      if (!wrap || !anchor) continue;
      let state = P.__capState[b.key] || "closed";
      if (state === "expanded" && P.__lastOpen !== b.key) {
        // 렌더 상태와 저장 상태가 갈라지면 chevron이 첫 클릭에 무반응이 된다 —
        // 강등 시 저장 상태도 함께 정규화한다
        state = "collapsed";
        P.__capState[b.key] = "collapsed";
      }
      const top = Math.max(0, anchor.getBoundingClientRect().top + P.scrollY - railTop);
      entries.push({ key: b.key, wrap, top, state, count: b.count });
    }

    // 충돌 sweep: 위에서 아래로, 펼친 카드가 우선권. 이미 점유된 구간과 겹치는
    // 카드는 닫힘(인디케이터만)으로 강등한다 — collapsed끼리의 겹침도 처리.
    const open = entries.find((e) => e.state === "expanded");
    let openBottom = null, openTop = null;
    if (open) {
      prep(open);
      openTop = open.top;
      openBottom = open.top + open.wrap.offsetHeight;
    }
    const cardH = (e) => e.state === "expanded" ? (openBottom - openTop) : H_COLLAPSED + 30;
    let lastBottom = -1;
    for (const e of entries.slice().sort((a, b) => a.top - b.top)) {
      if (e.state !== "collapsed" && e.state !== "expanded") continue;
      if (e === open) { lastBottom = Math.max(lastBottom, openBottom); continue; }
      const h = H_COLLAPSED + 30;
      const clashesOpen = open && e.top < openBottom && e.top + h > openTop;
      const clashesPrev = e.top < lastBottom;
      if (clashesOpen || clashesPrev) { e.state = "closed"; continue; }
      lastBottom = Math.max(lastBottom, e.top + h);
    }
    for (const e of entries) prep(e);
  }

  // 빈 블록의 인디케이터는 블록 호버 시에만 표시 — 존은 매번 라이브 계산
  P.__capComputeZones = () => {
    const mainRect = mainCol.getBoundingClientRect();
    const railRect = railCol.getBoundingClientRect();
    const anchors = CFG.blocks
      .map((b) => ({ key: b.key, el: anchorOf(b.key) }))
      .filter((a) => a.el)
      .sort((a, b) => a.el.getBoundingClientRect().top - b.el.getBoundingClientRect().top);
    return anchors.map((a, i) => {
      const top = a.el.getBoundingClientRect().top + P.scrollY;
      const bottom = i + 1 < anchors.length
        ? anchors[i + 1].el.getBoundingClientRect().top + P.scrollY
        : mainRect.bottom + P.scrollY;
      return { top, bottom,
               left: mainRect.left + P.scrollX,
               right: railRect.left + P.scrollX + 60,   // 인디케이터 위까지 hover 유지
               ind: D.getElementById("cap-ind-" + a.key) };
    });
  };
  if (P.__capMoveHandler) {
    try { P.removeEventListener("mousemove", P.__capMoveHandler); } catch (e) {}
  }
  P.__capMoveHandler = (ev) => {
    const zones = P.__capComputeZones ? P.__capComputeZones() : [];
    for (const z of zones) {
      if (!z.ind || !z.ind.classList.contains("empty")) continue;
      const inside = ev.pageY >= z.top && ev.pageY < z.bottom
        && ev.pageX >= z.left && ev.pageX <= z.right;
      z.ind.classList.toggle("show", inside);
    }
  };
  P.addEventListener("mousemove", P.__capMoveHandler);

  function run() {
    layout();
    if (CFG.focus) {
      const el = anchorOf(CFG.focus);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }
  setTimeout(run, 350);
  setTimeout(run, 1300);
  if (P.__capResizeObserver) {
    try { P.__capResizeObserver.disconnect(); } catch (e) {}
  }
  try {
    P.__capResizeObserver = new P.ResizeObserver(() => layout());
    P.__capResizeObserver.observe(mainCol);
    P.__capResizeObserver.observe(railCol);
  } catch (e) {}
  if (P.__capResizeHandler) {
    try { P.removeEventListener("resize", P.__capResizeHandler); } catch (e) {}
  }
  P.__capResizeHandler = () => layout();
  P.addEventListener("resize", P.__capResizeHandler);
})();
"""


def _mention_members() -> list[dict]:
    """멘션 드롭다운 대상: 모든 프로필 + Agent 가상 멤버."""
    members = [{"id": p["profile_id"], "name": p["name"], "avatar": p.get("avatar") or "🙂"}
               for p in load_profiles()]
    members.append({"id": AGENT_PROFILE["profile_id"], "name": AGENT_PROFILE["name"],
                    "avatar": AGENT_PROFILE["avatar"]})
    return members


def _mention_targets() -> list[dict]:
    return load_profiles() + [AGENT_PROFILE]


def render_search_results(result: dict) -> None:
    """policy/playbook 검색 결과 렌더 — 결과 없으면 note를 표시한다."""
    if result.get("results"):
        for r in result["results"]:
            st.markdown(f"**{r['title']}**")
            st.markdown(r["content"])
    else:
        st.caption(result.get("note", "관련 조항을 찾지 못했습니다."))


def go_to(screen: str, **selection) -> None:
    """화면 이동 — 선택 상태를 먼저 세팅한 뒤 이동 대상을 남기고 rerun한다.

    세 줄이 흩어져 있으면 선택 상태만 세팅하고 이동을 빠뜨리는 실수가 난다.
    """
    for key, value in selection.items():
        st.session_state[key] = value
    st.session_state["nav_target"] = screen
    st.rerun()


@st.cache_data(show_spinner=False)
def _theme_css(mtime: float) -> str:
    """디자인 토큰·컴포넌트 CSS.

    mtime을 캐시 키로 받는다 — 내용만 캐시하면 파일을 고쳐도 반영되지 않는다.
    인자명에 언더스코어를 붙이면 Streamlit이 해싱에서 제외해 캐시가 영원히
    무효화되지 않으므로(실제로 그렇게 만들었다가 CSS 수정이 반영되지 않았다)
    반드시 언더스코어 없는 이름을 쓴다.
    """
    return (_APP_ROOT / "assets" / "theme.css").read_text(encoding="utf-8")


def _is_dark() -> bool:
    """활성 테마. 읽지 못하면 라이트로 폴백한다 (색을 추측하지 않는다)."""
    try:
        return st.context.theme.type == "dark"
    except Exception:
        return False


def inject_theme() -> None:
    """매 실행 단일 <style> 블록으로 주입 (skip-if-exists 금지 — 수정이 반영되어야 한다).

    라이트/다크는 CSS light-dark()가 .stApp의 color-scheme을 보고 고른다 —
    서버에서 판정해 다른 CSS를 내려보내면 안 된다. 앱 메뉴의 테마 전환은 rerun을
    일으키지 않아 서버 값이 갱신되지 않고, 우리 카드만 라이트로 남는다(실제 버그).

    st.html()은 이 버전에서 <style>을 DOM에 남기지 않아 markdown 경로를 쓴다.
    """
    base = _APP_ROOT / "assets" / "theme.css"
    st.markdown(f"<style>{_theme_css(base.stat().st_mtime)}</style>",
                unsafe_allow_html=True)


def field(label: str, value: str, muted: bool = False) -> str:
    """읽기 전용 필드 — 라벨/값 스타일을 한 곳에서 고정한다.

    같은 층위(제목·라벨·값)가 화면마다 다른 크기로 렌더되는 것을 막기 위해
    모든 읽기 전용 속성은 이 함수를 거친다.
    """
    cls = "po-field-value po-field-value--muted" if muted else "po-field-value"
    return (f'<div class="po-field"><span class="po-field-label">{html.escape(label)}</span>'
            f'<span class="{cls}">{value}</span></div>')


def empty_state(icon: str, title: str, desc: str) -> None:
    """빈 화면은 막다른 길이 아니라 다음 행동의 안내여야 한다."""
    st.markdown(
        f'<div class="po-empty">'
        f'  <div class="po-empty-icon">{icon}</div>'
        f'  <p class="po-empty-title">{html.escape(title)}</p>'
        f'  <p class="po-empty-desc">{html.escape(desc)}</p>'
        f'</div>', unsafe_allow_html=True)


def section(title: str) -> None:
    st.markdown(f'<p class="po-section">{html.escape(title)}</p>', unsafe_allow_html=True)


def _card_metric(signal, flat: dict) -> str:
    """카드 하단 지표 — 지표 종류에 따라 표시할 값이 다르다. 없으면 생략."""
    if signal.metric == "overtime_avg" and "recent_avg" in flat:
        delta = flat.get("increase_pct")
        delta_txt = (f'<span class="po-metric-label">vs 이전 12주 '
                     f'{"+" if isinstance(delta, (int, float)) and delta >= 0 else ""}'
                     f'{delta}%</span>') if isinstance(delta, (int, float)) else ""
        return (f'<div class="po-card-metrics">'
                f'<span class="po-metric-value">{flat["recent_avg"]}h</span> {delta_txt}</div>')
    if signal.metric == "leave_day_rate" and "leave_day_rate_recent" in flat:
        return (f'<div class="po-card-metrics">'
                f'<span class="po-metric-value">{flat["leave_day_rate_recent"]}%</span> '
                f'<span class="po-metric-label">최근 4주 연차 사용일 비율</span></div>')
    if signal.metric == "late_count" and "late_count" in flat:
        return (f'<div class="po-card-metrics">'
                f'<span class="po-metric-value">{flat["late_count"]}명</span> '
                f'<span class="po-metric-label">해당 일자 지각</span></div>')
    return ""


def first_render() -> str:
    """진입 애니메이션 게이트. rerun마다 재생되면 필터 한 번에 화면이 뿌옇게 다시 뜬다."""
    seen = st.session_state.get("_entered", False)
    st.session_state["_entered"] = True
    return "0" if seen else "1"


def _sanitize_avatar(value: str, fallback: str) -> str:
    """아바타는 st.chat_message에 그대로 전달되므로 이모지 1자만 허용한다.

    임의 문자열을 넣으면 Calling Agent 화면이 StreamlitAPIException으로 깨진다.
    """
    def is_emoji(text: str) -> bool:
        chars = [c for c in (text or "").strip() if c not in "\u200d\ufe0f"]
        if not chars or len(chars) > 3:
            return False
        # 이모지 코드포인트 범위 (구두점·기호 문자는 st.chat_message가 거부한다)
        return all(unicodedata.category(c) == "So" or ord(c) >= 0x1F000 for c in chars)

    for candidate in ((value or "").strip(), (fallback or "").strip(), "🙂"):
        if is_emoji(candidate):
            return candidate
    return "🙂"


def _author_icon(profile_id: str) -> str:
    profile = get_profile(profile_id)
    return (profile or {}).get("avatar") or "🙂"


def _chipify(text: str) -> str:
    """멘션된 '@이름'을 코드 칩으로 감싸 멘션이 확정됐음을 표시한다.
    (긴 이름 우선 + 토큰 치환으로 중첩 감싸기 방지)"""
    targets = sorted(_mention_targets(), key=lambda p: -len(p["name"]))
    tokens = {}
    for i, p in enumerate(targets):
        marker = f"\x00{i}\x00"
        if f"@{p['name']}" in text:
            text = text.replace(f"@{p['name']}", marker)
            tokens[marker] = f"`@{p['name']}`"
    for marker, chip in tokens.items():
        text = text.replace(marker, chip)
    return text


def _agent_reply_to_caption(label: str, quote: str, text: str) -> str:
    prompt = (f"[화면 블록: {label}]\n"
              + (f"인용: \"{quote}\"\n" if quote else "")
              + f"@Agent 멘션 캡션: {text}\n"
              "위 캡션의 질문/요청을 확인하고, 필요한 도구를 사용해 캡션 답글로 쓸 "
              "내용을 작성하세요. 답글은 간결하게 작성합니다.")
    turn = run_agent(prompt)
    if turn.error:
        return f"⚠️ 응답 생성에 실패했습니다: {turn.error}"
    return render_response_markdown(turn.parsed)


def _render_caption_item(c: dict, me: str):
    cid = c["caption_id"]
    if st.session_state.get(f"edit_cap_{cid}"):
        raw0 = ("\n".join(f"> {line}" for line in c["quote"].splitlines()) + "\n"
                if c.get("quote") else "") + c["text"]
        with st.form(key=f"ef_{cid}", border=False):
            raw = st.text_area("캡션 수정", value=raw0, height=90)
            col_ok, col_cancel = st.columns(2)
            ok = col_ok.form_submit_button("저장")
            cancel = col_cancel.form_submit_button("취소")
        if ok:
            quote, text = split_quote(raw)
            if not text.strip():
                st.toast("캡션 내용을 입력해 주세요 — 수정 상태를 유지합니다.")
            else:
                result = update_caption(cid, me, text=text, quote=quote,
                                        mentions=parse_mentions(raw, _mention_targets()))
                if "error" in result:
                    st.toast(f"수정 실패: {result['error']}")
                else:
                    st.session_state.pop(f"edit_cap_{cid}", None)
                    st.rerun()
        if cancel:
            st.session_state.pop(f"edit_cap_{cid}", None)
            st.rerun()
        return

    edited = " · 수정됨" if c.get("edited_at") else ""
    st.markdown(
        f'<div class="po-note-meta">{_author_icon(c["author_id"])} '
        f'<span class="po-note-author">{html.escape(display_name(c["author_id"]))}</span>'
        f' · {html.escape(c["created_at"][:16])}{edited}</div>', unsafe_allow_html=True)
    if c.get("quote"):
        st.markdown("\n".join(f"> {line}" for line in c["quote"].splitlines()))
    st.markdown(_chipify(c["text"]))
    if c.get("mentions"):
        st.caption("멘션: " + ", ".join("@" + display_name(m) for m in c["mentions"]))
    # 본인 작성분은 수정/삭제, Agent 답글은 그 답글을 받은 사람이 삭제할 수 있다
    # (아무도 못 지우면 API 키 없이 남은 안내 캡션이 화면에 영구히 박힌다).
    agent_reply_to_me = (c["author_id"] == AGENT_PROFILE["profile_id"]
                         and me in c.get("mentions", []))
    if agent_reply_to_me:
        if st.button("🗑 삭제", key=f"cd_{cid}", width="stretch"):
            result = delete_caption(cid, me)
            if "error" in result:
                st.toast(f"삭제 실패: {result['error']}")
            else:
                st.rerun()
    elif c["author_id"] == me:                   # 본인 작성분만 수정/삭제 가능
        col_edit, col_del = st.columns(2)        # 좁은 레일에서 버튼이 잘리지 않도록 균등 2열
        if col_edit.button("✏️ 수정", key=f"ce_{cid}", width="stretch"):
            st.session_state[f"edit_cap_{cid}"] = True
            st.rerun()
        if col_del.button("🗑 삭제", key=f"cd_{cid}", width="stretch"):
            result = delete_caption(cid, me)
            if "error" in result:
                st.toast(f"삭제 실패: {result['error']}")
            else:
                st.rerun()
    st.markdown("---")


def _handle_caption_save(screen: str, block_key: str, label: str, raw: str,
                         me: str) -> bool:
    """저장 성공 여부를 반환한다. 실패 시 컴포넌트에 ack가 가지 않아 입력이 보존된다."""
    quote, text = split_quote(raw)
    if not text.strip():
        st.toast("캡션 내용을 입력해 주세요 ('>' 인용만으로는 저장되지 않습니다).")
        return False
    # 인용문(quote)이 아니라 본문(text)에서만 멘션을 인식한다 —
    # 남의 글을 인용하기만 해도 그 사람이 멘션되고 @Agent가 호출되는 것을 막는다.
    mentions = parse_mentions(text, _mention_targets())
    saved = add_caption(screen, block_key, label, text, me, mentions, quote)
    if saved.get("error"):
        st.error(saved["error"])   # 저장 실패 → ack 없음(입력 보존), Agent도 호출하지 않는다
        return False
    if AGENT_PROFILE["profile_id"] in mentions:
        if is_llm_available():
            with st.spinner("🤖 Agent가 캡션을 확인하고 있습니다..."):
                reply = _agent_reply_to_caption(label, quote, text)
            add_caption(screen, block_key, label, reply,
                        AGENT_PROFILE["profile_id"], [me], quote)
            st.toast("🤖 Agent가 답글을 남겼습니다 — 💬에서 확인하세요.")
        else:
            add_caption(screen, block_key, label,
                        "API 키가 설정되지 않아 응답할 수 없습니다.",
                        AGENT_PROFILE["profile_id"], [me], "")
    else:
        st.toast("캡션이 저장되었습니다.")
    return True


def caption_anchor(block_key: str):
    """캡션을 달 수 있는 블록의 위치 표식 (레일 정렬·호버 아이콘·스크롤 기준)."""
    st.markdown(f'<span id="anchor-{block_key}" class="cap-anchor" '
                f'data-key="{block_key}"></span>', unsafe_allow_html=True)


def caption_rail(screen: str, blocks: list[tuple[str, str]]):
    """우측 캡션 레일: 블록별 스레드 카드. 위치·접기/펼치기·겹침은 JS 레이어가 제어."""
    me = _current_profile_id()
    st.markdown('<span class="caption-rail-marker"></span>', unsafe_allow_html=True)
    for key, label in blocks:
        caps = list_for_block(key)
        with st.container(border=True):
            st.markdown(f'<span class="cap-wrap-marker" data-key="{key}"></span>'
                        f'<div class="cap-head">💬 <b>{html.escape(label)}</b> · {len(caps)}</div>',
                        unsafe_allow_html=True)
            for c in caps:
                _render_caption_item(c, me)
            value = _mention_input(
                tokens=component_tokens(),
                members=_mention_members(),
                placeholder=("> 인용문 붙여넣기 · @ 멘션 검색\n"
                             "@Agent 멘션 시 Agent가 확인 후 답글을 남깁니다."),
                hint="'>' 줄 = 인용 · '@' = 멘션 · @Agent = 질문/요청",
                ack_nonce=st.session_state.get(f"mc_ack_{key}"),
                key=f"mc_{key}", default=None)
            if value and value.get("action") == "save":
                # seen: 재처리 방지 / ack: 저장 '성공' 시에만 — 컴포넌트는 ack를 받아야
                # 입력을 비우므로, 검증 실패나 예외 시 사용자의 입력이 유실되지 않는다
                if st.session_state.get(f"mc_seen_{key}") != value["nonce"]:
                    st.session_state[f"mc_seen_{key}"] = value["nonce"]
                    saved = _handle_caption_save(screen, key, label, value["text"], me)
                    if saved:
                        st.session_state[f"mc_ack_{key}"] = value["nonce"]
                        st.rerun()


def caption_layer(blocks: list[tuple[str, str]]):
    """parent DOM을 제어하는 캡션 레이어:
    - 스레드 카드를 해당 블록 앵커의 y 위치에 절대 배치 (내용만큼만 공간 차지)
    - 블록 호버 시 단색 캡션 아이콘 표시, 클릭으로 스레드 열기
    - 접기(150px)/펼치기 chevron(︿/﹀), 완전 접기(헤더만)
    - 겹침: 가장 최근에 연 캡션을 펼치고, 접기 높이로도 겹치는 캡션은 완전 접기"""
    import json as _json
    st.session_state["_cap_render_nonce"] = st.session_state.get("_cap_render_nonce", 0) + 1
    config = {
        "blocks": [{"key": k, "count": len(list_for_block(k))} for k, _ in blocks],
        "focus": st.session_state.get("goto_block"),
        # rerun마다 값이 달라져 iframe srcdoc이 교체되고 스크립트가 반드시 재실행된다
        # (blocks/focus가 같으면 재실행이 보장되지 않아 편집 진입 후 스타일이 유실됨)
        "nonce": st.session_state["_cap_render_nonce"],
    }
    components.html("<script>const CFG = " + _json.dumps(config) + ";\n" + _CAPTION_LAYER_JS
                    + "</script>", height=0)


# ─────────────────────────────────────────────────────────────────────────────
# 차트
# ─────────────────────────────────────────────────────────────────────────────

def _series_colors() -> tuple[str, str, str]:
    """(주 시리즈, 보조 bar, 회사 평균) — 다크에서는 한 단계 밝은 톤을 쓴다."""
    if _is_dark():
        return "#818CF8", "#4338CA", "#A3A3A3"
    return C_SERIES1, C_SERIES2, C_MUTED


def team_trend_chart(bundle, team: str, metric: str, metric_label: str,
                     baseline_value: float, percent: bool = False) -> go.Figure:
    tw = bundle.metrics.team_week
    rows = tw[tw["team"] == team].sort_values("week_index")
    cw = bundle.metrics.company_week.sort_values("week_index")
    grid = bundle.metrics.week_grid.set_index("week_index")
    x = [grid.loc[int(w), "week_start"] for w in rows["week_index"]]
    y = rows[metric] * (100 if percent else 1)
    y_company = cw[metric] * (100 if percent else 1)
    recent_start, data_end = _window_bounds(bundle)
    c_series, c_bar, c_company = _series_colors()
    muted_text = "#A3A3A3" if _is_dark() else C_TEXT_QUATERNARY

    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.75, 0.25],
                        vertical_spacing=0.08)
    fig.add_trace(go.Scatter(x=x, y=y, name=f"{team} {metric_label}", mode="lines",
                             line=dict(color=c_series, width=2.2)), row=1, col=1)
    fig.add_trace(go.Scatter(x=x, y=y_company, name="전사 평균", mode="lines",
                             line=dict(color=c_company, width=1.4)), row=1, col=1)
    # 주석을 선 위·음영 안에 두면 겹쳐서 읽히지 않는다 — 왼쪽 바깥, 선 위쪽으로 뺀다
    fig.add_hline(y=baseline_value * (100 if percent else 1), line_dash="dash",
                  line_color=c_company, line_width=1,
                  annotation_text="이전 12주 평균", annotation_font_color=muted_text,
                  annotation_position="top left", annotation_font_size=10,
                  annotation_yshift=4, row=1, col=1)
    fig.add_vrect(x0=recent_start, x1=data_end, fillcolor="#52514e", opacity=0.07,
                  line_width=0, annotation_text="최근 4주",
                  annotation_position="top left", annotation_font_color=C_MUTED)
    fig.add_trace(go.Bar(x=x, y=rows["headcount"], name="재직 인원",
                         marker_color=c_bar, opacity=0.9), row=2, col=1)
    fig.update_yaxes(title_text=metric_label, row=1, col=1)
    fig.update_yaxes(title_text="인원", row=2, col=1)
    return apply_chart_theme(fig, height=430)


def apply_chart_theme(fig: go.Figure, height: int) -> go.Figure:
    """모든 차트가 통과하는 단일 스타일.

    Plotly는 Streamlit 테마(config.toml)를 상속하지 않으므로 폰트·색을 직접 지정한다.
    다크 모드에서 축 글자가 배경에 묻히지 않도록 활성 테마를 읽어 색을 바꾼다.
    격자는 가로만 아주 옅게, 축선·틱은 제거 — 데이터가 아닌 것은 그리지 않는다.
    """
    dark = _is_dark()
    text = "#D4D4D4" if dark else C_TEXT_TERTIARY
    muted = "#A3A3A3" if dark else C_TEXT_QUATERNARY
    grid = "rgba(255,255,255,0.07)" if dark else C_GRID
    hover_bg = "#262626" if dark else "#FFFFFF"
    hover_border = "rgba(255,255,255,0.14)" if dark else C_BORDER

    fig.update_layout(
        template="plotly_dark" if dark else "plotly_white",
        height=height, hovermode="x unified",
        margin=dict(l=8, r=8, t=28, b=8),
        font=dict(family="Pretendard, -apple-system, sans-serif", size=12, color=text),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0,
                    bgcolor="rgba(0,0,0,0)", font=dict(size=11, color=muted)),
        hoverlabel=dict(bgcolor=hover_bg, bordercolor=hover_border,
                        font=dict(family="Pretendard, sans-serif", size=12, color=text)),
    )
    fig.update_yaxes(gridcolor=grid, zeroline=False, showline=False,
                     ticks="", title_font=dict(size=11, color=muted))
    fig.update_xaxes(showgrid=False, showline=False, ticks="", showspikes=False)
    return fig


def lateness_chart(bundle, spike_date: str) -> go.Figure:
    day = bundle.metrics.company_day.sort_values("date_dt")
    c_series, _, _ = _series_colors()
    colors = [C_CRITICAL if d.isoformat() == spike_date else c_series
              for d in day["date_dt"]]
    fig = go.Figure(go.Bar(x=day["date_dt"], y=day["late_count"],
                           marker_color=colors, name="일별 지각 인원"))
    fig.add_annotation(x=spike_date, y=int(day["late_count"].max()),
                       text="전사 지각 급증일", showarrow=True, arrowhead=2,
                       font=dict(color=C_CRITICAL))
    fig.update_yaxes(title_text="지각 인원(명)")
    return apply_chart_theme(fig, height=380)


# ─────────────────────────────────────────────────────────────────────────────
# Agent 응답 표시 (Calling Agent / 부분 질문 공용)
# ─────────────────────────────────────────────────────────────────────────────

def _draft_box(parsed: dict, key_prefix: str):
    """초안 요청 턴: 저장된 팔로업 레코드의 초안 원문을 그대로 보여준다."""
    fid = parsed.get("followup_id")
    if not fid:
        return
    record = next((f for f in load_followups() if f["followup_id"] == fid), None)
    if record is None:
        return
    mode = {"llm_assisted": "LLM-assisted",
            "template_fallback": "Template fallback"}.get(record["generation_mode"],
                                                          record["generation_mode"])
    # 메일 초안의 하드 개행을 문단 분리로 취급하면 한 문장이 세 문단으로 쪼개진다 —
    # 빈 줄만 문단 경계로 보고, 문단 안의 개행은 <br>로 유지한다.
    paragraphs = [blk.strip() for blk in record["body"].split("\n\n") if blk.strip()]
    body_html = "".join(
        "<p>" + "<br>".join(html.escape(line) for line in blk.splitlines()) + "</p>"
        for blk in paragraphs)
    questions_html = "".join(f"<li>{html.escape(q)}</li>" for q in record["questions"])
    st.markdown(
        f'<div class="po-draft">'
        f'  <span class="po-draft-tag">AI 초안 · {html.escape(mode)}</span>'
        f'  <p class="po-draft-subject">{html.escape(record["subject"])}</p>'
        f'  <div class="po-answer">{body_html}<ul>{questions_html}</ul></div>'
        f'  <p class="po-field-label">{html.escape(record["footer"])}</p>'
        f'</div>', unsafe_allow_html=True)
    if st.button("📝 팔로업 센터에서 검토하기", key=f"{key_prefix}_gofu"):
        go_to(SCREEN_FOLLOWUP, selected_followup_id=fid)


def _chat_signal_actions(bundle, parsed: dict, key_prefix: str):
    ids = [s for s in parsed.get("related_signal_ids", []) if isinstance(s, str)]
    signal = next((s for s in bundle.signals if s.signal_id in ids), None)
    if signal is None:
        return
    col1, col2 = st.columns(2)
    if col1.button("🔍 상세 분석 보기 (전체 Evidence)", key=f"{key_prefix}_detail"):
        st.session_state["selected_signal_id"] = signal.signal_id
        st.session_state["nav_target"] = SCREEN_SIGNAL
        st.rerun()
    if not parsed.get("followup_id"):
        if col2.button("📝 Follow-up 초안 생성", key=f"{key_prefix}_fu"):
            result = followup_tool.create_followup(signal.signal_id)
            if "error" in result:
                st.error(result["error"])
            elif result.get("note"):
                st.info(f"{result['note']} ({result['followup_id']})")
            else:
                st.success(f"{result['followup_id']} 초안이 생성되었습니다 — "
                           f"'{SCREEN_FOLLOWUP}'에서 검토가 필요합니다.")
    with st.expander("📄 관련 정책 보기 (가상 사규)"):
        render_search_results(search_hr_policy(signal.name_ko))


def render_assistant_entry(bundle, entry: dict, key_prefix: str):
    if entry.get("error"):
        st.error(entry["error"])
        return
    parsed = entry.get("parsed") or {}
    st.markdown(f'<div class="po-answer">\n\n{render_response_markdown(parsed)}\n\n</div>',
                unsafe_allow_html=True)
    if entry.get("guardrail"):
        st.caption("🛡️ 안전 가드레일이 작동해 응답이 조정되었습니다.")
    _draft_box(parsed, key_prefix)
    _chat_signal_actions(bundle, parsed, key_prefix)
    if entry.get("tool_calls"):
        with st.expander("도구 호출 내역"):
            for call in entry["tool_calls"]:
                st.markdown(f"**`{call['name']}`** — 입력: `{call['input']}`")
                st.code(call["result_preview"], language="json")


# ─────────────────────────────────────────────────────────────────────────────
# 화면 1 — 오버뷰
# ─────────────────────────────────────────────────────────────────────────────

def render_overview(bundle):
    st.subheader("HR Operations Overview")
    metrics = bundle.metrics
    ref = bundle.taxonomy["reference"]
    cw = metrics.company_week.sort_values("week_index")
    recent = cw.tail(ref["recent_weeks"])
    base = cw.head(ref["baseline_weeks"])

    ot_recent, ot_base = recent["overtime_avg"].mean(), base["overtime_avg"].mean()
    lv_recent = recent["leave_days_sum"].sum() / recent["person_days"].sum() * 100
    lv_base = base["leave_days_sum"].sum() / base["person_days"].sum() * 100

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("재직 인원 (마지막 주)", f"{int(cw.iloc[-1]['headcount'])}명")
    c2.metric("주당 평균 초과근무 (최근 4주)", f"{ot_recent:.1f}h",
              delta=f"{ot_recent - ot_base:+.1f}h vs 이전 12주", delta_color="inverse")
    c3.metric("연차 사용일 비율 (최근 4주)", f"{lv_recent:.1f}%",
              delta=f"{lv_recent - lv_base:+.1f}%p vs 이전 12주")
    c4.metric("검토 대기 신호", f"{len(bundle.signals)}건")

    head_l, head_r = st.columns([4, 2])
    head_l.markdown("#### 확인이 필요한 운영 신호")
    with head_r:
        if st.button("🤖 Agent에게 질문하기", width="stretch"):
            go_to(SCREEN_AGENT)
    st.caption("priority는 위험도가 아니라 **HR 검토 우선순위**입니다.")

    # 카드 전체가 클릭 대상: 안의 버튼을 투명 오버레이로 늘려 덮는다.
    # hover 시각효과는 po-card(theme.css)가 담당한다.
    # 주의: 이 Streamlit 버전은 bordered container가 stLayoutWrapper로 렌더된다.
    # :has()를 직계 자식 체인으로 한정해 조상 wrapper가 함께 매칭되는 것을 막는다.
    card_sel = ('div[data-testid="stLayoutWrapper"]:has(> div[data-testid="stVerticalBlock"] '
                '> div[data-testid="stElementContainer"] > div[data-testid="stMarkdown"] '
                '.signal-card-marker)')
    st.markdown(f"""<style>
    {card_sel} {{ position: relative; cursor: pointer; }}
    /* absolute의 기준이 되는 positioned 조상이 stElementContainer(자체 relative)라서
       stButton이 아니라 그 컨테이너를 카드 전체로 늘려야 오버레이가 된다 */
    {card_sel} div[data-testid="stElementContainer"]:has(> div[data-testid="stButton"]) {{
        position: absolute; inset: 0; z-index: 5; margin: 0;
        width: 100% !important; height: 100% !important;   /* inline width 지정을 무력화 */
    }}
    {card_sel} div[data-testid="stElementContainer"]:has(> div[data-testid="stButton"])
        :is(div, button) {{
        width: 100%; height: 100%;
    }}
    {card_sel} div[data-testid="stButton"] button {{
        opacity: 0; display: block;
    }}
    </style>""", unsafe_allow_html=True)

    # 시그니처 요소: border beam은 최우선 신호 한 건에만 (화면당 1개 제한).
    beam_id = next((x.signal_id for x in bundle.signals if x.priority == "HIGH"), None)
    entered = first_render()

    for idx, s in enumerate(bundle.signals):
        flat = s.evidence_flat()
        with st.container(border=True):
            st.markdown(
                f'<span class="signal-card-marker"></span>'
                f'<span id="anchor-card_{s.signal_id}"></span>'
                f'<div class="po-stagger" data-first="{entered}" style="--i:{idx}">'
                f'  <div class="po-card" data-beam="{1 if s.signal_id == beam_id else 0}">'
                f'    <div class="po-card-head">{priority_chip(s.priority)}</div>'
                f'    <p class="po-card-title">{html.escape(s.target)} · {html.escape(s.name_ko)}</p>'
                f'    <p class="po-card-sub">{html.escape(s.detection_reasons[0]) if s.detection_reasons else ""}</p>'
                f'    {_card_metric(s, flat)}'
                f'  </div>'
                f'</div>',
                unsafe_allow_html=True)
            if st.button("상세 분석", key=f"detail_{s.signal_id}"):
                go_to(SCREEN_SIGNAL, selected_signal_id=s.signal_id)

    dq = bundle.clean.dq_report
    if dq.issues:
        st.markdown(
            f'<div class="po-card po-card--muted">'
            f'  <div class="po-card-head">{priority_chip("DATA_QUALITY")}</div>'
            f'  <p class="po-card-title">데이터 품질 이슈</p>'
            f'  <p class="po-card-sub">오류 가능성이 있는 기록은 신호 계산에서 제외되었습니다. '
            f'데이터 오류는 HR 리스크로 해석하지 않습니다.</p>'
            f'  <div class="po-card-metrics"><span class="po-metric-value">{len(dq.issues)}건</span>'
            f'  <span class="po-metric-label">집계에서 제외된 기록</span></div>'
            f'</div>', unsafe_allow_html=True)
        with st.expander("이슈 목록"):
            st.dataframe([i.to_dict() for i in dq.issues], width="stretch")

    if bundle.teams_with_no_signal:
        st.caption("이상 신호가 없는 팀: " + ", ".join(bundle.teams_with_no_signal))

    with st.expander("🔎 탐색 분석 (제한된 EDA — Cohort 비교)"):
        st.caption("허용된 4개 축으로만 비교하며, 결과는 확정 결론이 아닌 "
                   "**Candidate Signal**입니다. 그룹 간 차이만으로 원인을 판단할 수 없습니다.")
        metric_labels = {"overtime_avg": "초과근무", "work_hours_avg": "근무시간",
                         "leave_day_rate": "연차 사용일", "late_count": "지각"}
        cohort_labels = {"team": "팀", "job_family": "직군",
                         "tenure_group": "재직기간", "job_level": "직급"}
        col_m, col_c = st.columns(2)
        metric = col_m.selectbox("지표", list(metric_labels), format_func=metric_labels.get)
        cohort = col_c.selectbox("비교 축", ALLOWED_COHORTS, format_func=cohort_labels.get)
        result = compare_cohort(metric, cohort)
        st.caption(f"{result['period']} · {result['value_definition']} · "
                   f"전사 평균 {result['company_avg']}")
        st.dataframe([{
            "그룹": g["group"], "인원(n)": g["n"], "평균": g["avg"],
            "전사 대비(%)": g["diff_vs_company_pct"],
            "구분": "🔎 candidate" if g["label"] == "candidate_signal" else "—",
        } for g in result["groups"]], width="stretch")
        for ex in result["excluded"]:
            st.caption(f"제외: {ex['group']} — {ex['reason']}")


# ─────────────────────────────────────────────────────────────────────────────
# 화면 2 — Calling Agent (세션형 chat 전용)
# ─────────────────────────────────────────────────────────────────────────────

def render_calling_agent(bundle):
    st.subheader("Calling Agent")

    sessions = list_sessions()
    if not sessions:
        record = create_session()
        if record is None:            # 손상된 세션 파일 — 덮어쓰지 않고 안내만 한다
            st.error("대화 기록 파일이 손상되어 새 대화를 시작할 수 없습니다. "
                     "data/chat_sessions.json을 확인해 주세요.")
            return
        st.session_state["current_session_id"] = record["session_id"]
        sessions = [record]

    ids = [s["session_id"] for s in sessions]
    current = st.session_state.get("current_session_id", ids[0])
    if current not in ids:
        current = ids[0]

    col_sel, col_new = st.columns([5, 1])
    with col_sel:
        chosen = st.selectbox(
            "대화 세션", ids, index=ids.index(current), label_visibility="collapsed",
            format_func=lambda sid: next(
                f"{s['title']}  ·  {s['updated_at'][:10]}" for s in sessions
                if s["session_id"] == sid))
    with col_new:
        if st.button("＋ 새 대화", width="stretch"):
            record = create_session()
            if record is None:
                st.error("대화 기록 파일이 손상되어 새 대화를 만들 수 없습니다.")
            else:
                st.session_state["current_session_id"] = record["session_id"]
                st.rerun()
    st.session_state["current_session_id"] = chosen
    record = get_session(chosen)

    for idx, entry in enumerate(record["display"]):
        if entry["role"] == "user":
            with st.chat_message("user", avatar=avatar_of(entry.get("author_id", ""))):
                st.markdown(entry["text"])
                st.caption(display_name(entry.get("author_id", "")))
        else:
            with st.chat_message("assistant"):
                render_assistant_entry(bundle, entry, key_prefix=f"{chosen}_{idx}")

    if not is_llm_available():
        st.info("ANTHROPIC_API_KEY가 설정되지 않아 대화 기능이 비활성화되어 있습니다. "
                "신호 탐지·근거·플레이북·팔로업 템플릿은 모두 Python 분석으로 동작합니다.")
        st.chat_input("API 키 설정 후 사용할 수 있습니다", disabled=True)
        return

    if prompt := st.chat_input("예: 8월에 확인할 운영 신호 알려줘 · 팀장님께 보낼 확인 메일 초안 써줘"):
        with st.spinner("분석 중..."):
            turn = run_agent(prompt, record["history"])
        user_entry = {"role": "user", "text": prompt,
                      "author_id": _current_profile_id()}
        assistant_entry = {
            "role": "assistant", "parsed": turn.parsed, "error": turn.error,
            "guardrail": turn.guardrail_triggered,
            "tool_calls": [{"name": c["name"], "input": c["input"],
                            "result_preview": c["result_preview"],
                            "is_error": c["is_error"]} for c in turn.tool_calls],
        }
        # 오류 턴은 API 이력을 진행시키지 않는다 (다음 질문이 깨끗한 이력에서 시작)
        history = turn.history if turn.error is None else record["history"]
        if save_turn(chosen, user_entry, assistant_entry, history) is None:
            # 응답을 받고도 저장이 안 되면 대화가 조용히 사라진다 — 화면에 남긴다
            st.error("대화 저장에 실패했습니다 (기록 파일 확인 필요). "
                     "아래 응답은 이 화면에서만 확인할 수 있습니다.")
        else:
            st.rerun()


# ─────────────────────────────────────────────────────────────────────────────
# 화면 3 — 시그널 분석
# ─────────────────────────────────────────────────────────────────────────────

def render_signal_analysis(bundle):
    st.subheader("Signal Analysis")
    if not bundle.signals:
        st.info("탐지된 신호가 없습니다.")
        return

    ids = [s.signal_id for s in bundle.signals]
    default = st.session_state.get("selected_signal_id", ids[0])
    choice = st.selectbox(
        "신호 선택", ids,
        index=ids.index(default) if default in ids else 0,
        format_func=lambda sid: next(
            f"[{s.priority}] {s.target} · {s.name_ko}"
            for s in bundle.signals if s.signal_id == sid))
    st.session_state["selected_signal_id"] = choice
    signal = next(s for s in bundle.signals if s.signal_id == choice)

    st.markdown(f"{priority_chip(signal.priority)} — **{signal.target} · {signal.name_ko}** "
                f"(`{signal.signal_id}`)", unsafe_allow_html=True)

    # 본문(좌) + 캡션 레일(우) — 캡션은 블록 옆 빈 공간에 뜬다 (노션식)
    blocks = [
        (f"reasons_{signal.signal_id}", f"{signal.target} 탐지·우선순위 근거"),
        (f"chart_{signal.signal_id}", f"{signal.target} 추이 차트"),
        (f"evidence_{signal.signal_id}", f"{signal.target} Evidence Pack"),
        (f"unknowns_{signal.signal_id}", f"{signal.target} 확인되지 않은 것"),
        (f"policy_{signal.signal_id}", f"{signal.target} 관련 규정"),
        (f"playbook_{signal.signal_id}", f"{signal.target} 권장 확인 절차"),
    ]
    main_col, rail_col = st.columns([0.68, 0.32], gap="medium")

    with main_col:
        caption_anchor(blocks[0][0])
        section("탐지 근거")
        st.caption("일반화된 rule 기준이며, threshold는 synthetic demo 가정입니다.")
        for r in signal.detection_reasons:
            st.markdown(f"- {r}")
        section("검토 우선순위 근거")
        for r in signal.priority_reasons:
            st.markdown(f"- {r}")
        if signal.dq_warnings:
            for w in signal.dq_warnings:
                st.warning(w)

        flat = signal.evidence_flat()
        caption_anchor(blocks[1][0])
        if signal.unit == "team" and signal.metric == "overtime_avg":
            st.plotly_chart(team_trend_chart(bundle, signal.target, "overtime_avg",
                                             "주당 초과근무(h)", flat["baseline_avg"]),
                            width="stretch")
        elif signal.unit == "team" and signal.metric == "leave_day_rate":
            st.plotly_chart(team_trend_chart(bundle, signal.target, "leave_day_rate",
                                             "연차 사용일 비율(%)",
                                             flat["leave_day_rate_baseline"] / 100,
                                             percent=True),
                            width="stretch")
        elif signal.metric == "late_count":
            st.plotly_chart(lateness_chart(bundle, signal.target), width="stretch")

        caption_anchor(blocks[2][0])
        section("Evidence Pack")
        st.caption("모든 수치는 Python 분석 엔진이 계산했습니다.")
        scalar_items = [e for e in signal.evidence if not isinstance(e.value, list)]
        st.dataframe([{"항목": e.label_ko, "값": e.value, "기간": e.period}
                      for e in scalar_items], width="stretch")
        with st.expander("분석 근거 보기 (provenance)"):
            st.dataframe([{"key": e.key, "항목": e.label_ko, "값": str(e.value),
                           "기간": e.period, "출처": e.source, "계산식": e.calculation}
                          for e in signal.evidence], width="stretch")
        with st.expander("주별 지표 표 (table view)"):
            if signal.unit == "team":
                st.dataframe(analyze_team(signal.target)["weekly_metrics"], width="stretch")
            else:
                day = bundle.metrics.company_day
                st.dataframe(day.assign(date=day["date_dt"].astype(str))
                             [["date", "present_count", "late_count", "teams_affected"]],
                             width="stretch")

        caption_anchor(blocks[3][0])
        section("확인되지 않은 것")
        st.caption("현재 데이터만으로 판단할 수 없는 영역입니다.")
        for u in UNKNOWNS_BY_TYPE.get(signal.signal_type, []):
            st.markdown(f"- {u}")

        caption_anchor(blocks[4][0])
        with st.expander("관련 규정 (가상 사규)"):
            render_search_results(search_hr_policy(signal.name_ko))

        caption_anchor(blocks[5][0])
        with st.expander("권장 확인 절차 (Investigation Playbook)"):
            render_search_results(search_investigation_playbook(signal.signal_type))

        st.divider()
        if st.button("📝 이 신호에 대한 Follow-up 초안 생성"):
            with st.spinner("초안 생성 중..."):
                result = followup_tool.create_followup(signal.signal_id)
            if "error" in result:
                st.error(result["error"])
            elif result.get("note"):
                st.info(f"{result['note']} ({result['followup_id']})")
            else:
                st.success(f"AI 초안이 생성되었습니다: {result['followup_id']} "
                           f"(모드: {result['generation_mode']}) — 자동 발송되지 않으며, "
                           f"사이드바의 '{SCREEN_FOLLOWUP}'에서 인사담당자 검토가 필요합니다.")

    with rail_col:
        caption_rail(SCREEN_SIGNAL, blocks)
    caption_layer(blocks)


# ─────────────────────────────────────────────────────────────────────────────
# 화면 4 — 팔로업 센터 (페이지형)
# ─────────────────────────────────────────────────────────────────────────────

def _render_note(fid: str, note: dict, me: str) -> None:
    """기록 한 건 — 본인 작성분은 수정·삭제할 수 있다 (권한 판정은 store에서)."""
    nid = note.get("note_id", "")
    edit_key = f"edit_note_{nid}"

    if st.session_state.get(edit_key):
        with st.form(key=f"note_edit_form_{nid}"):
            text = st.text_area("기록 수정", value=note["text"], height=90,
                                key=f"note_edit_text_{nid}")
            c1, c2 = st.columns(2)
            save = c1.form_submit_button("저장", width="stretch")
            cancel = c2.form_submit_button("취소", width="stretch")
        if save:
            result = update_note(fid, nid, text, author=me)
            if result.get("error"):
                st.error(result["error"])
            else:
                st.session_state.pop(edit_key, None)
                st.rerun()
        if cancel:
            st.session_state.pop(edit_key, None)
            st.rerun()
        return

    edited = " · 수정됨" if note.get("edited_at") else ""
    st.markdown(
        f'<div class="po-note">'
        f'  <div class="po-note-meta"><span class="po-note-author">{html.escape(note["by"])}</span>'
        f'  · {html.escape(note["at"][:16])}{edited}</div>'
        f'  <div class="po-note-text">{html.escape(note["text"])}</div>'
        f'</div>', unsafe_allow_html=True)

    if note.get("by") == me and nid:
        c1, c2, _ = st.columns([1, 1, 4])
        if c1.button("수정", key=f"ne_{nid}", width="stretch"):
            st.session_state[edit_key] = True
            st.rerun()
        if c2.button("삭제", key=f"nd_{nid}", width="stretch"):
            result = delete_note(fid, nid, author=me)
            if result.get("error"):
                st.error(result["error"])
            else:
                st.rerun()


def render_followup_center(bundle):
    st.subheader("Follow-up / Action Center")
    st.info("이 초안들은 **자동 발송되지 않습니다.** 인사담당자의 검토·수정 후에만 사용됩니다.")
    items = load_followups()
    if not items:
        empty_state("📝", "아직 생성된 팔로업이 없습니다",
                    "시그널 분석 화면에서 신호를 열고 '확인 요청 초안 생성'을 누르면 "
                    "여기에 검토 대기 항목으로 쌓입니다.")
        if st.button("🔍 시그널 분석으로 이동", key="empty_go_signal"):
            go_to(SCREEN_SIGNAL)
        return

    st.dataframe([{
        "제목": f["title"], "상태": f["status"],
        "중요도": f.get("priority_label_ko") or f.get("priority", "-"),
        "관련 팀": f["target"],
        "시작 날짜": f.get("start_date", "-"),
        "점검 날짜": f.get("next_review_date") or "-",
    } for f in items], width="stretch")

    ids = [f["followup_id"] for f in items]
    default = st.session_state.get("selected_followup_id", ids[0])
    fid = st.selectbox("페이지 열기", ids,
                       index=ids.index(default) if default in ids else 0,
                       format_func=lambda i: next(
                           f["title"] for f in items if f["followup_id"] == i))
    st.session_state["selected_followup_id"] = fid
    record = next(f for f in items if f["followup_id"] == fid)
    author_name = display_name(_current_profile_id())

    # ── 페이지(좌) + 캡션 레일(우) — Notion 데이터베이스식 ──────────────────
    blocks = [(f"fu_{fid}", record["title"])]
    main_col, rail_col = st.columns([0.68, 0.32], gap="medium")

    with main_col:
        caption_anchor(blocks[0][0])
        title = st.text_input("제목", value=record["title"], key=f"title_{fid}")

        p1, p2, p3 = st.columns(3)
        status = p1.selectbox("상태", STATUSES, index=STATUSES.index(record["status"]),
                              key=f"status_{fid}")
        priority = record.get("priority", "")
        p2.markdown(field("검토 우선순위",
                          priority_chip(priority) if priority else "—"),
                    unsafe_allow_html=True)
        p3.markdown(field("관련 팀", html.escape(record["target"])), unsafe_allow_html=True)

        p4, p5, p6 = st.columns(3)
        p4.markdown(field("시작 날짜", html.escape(record.get("start_date") or "—")),
                    unsafe_allow_html=True)
        current_review = record.get("next_review_date")
        review_date = p5.date_input(
            "점검 날짜", value=date.fromisoformat(current_review) if current_review else None,
            key=f"review_{fid}")
        p6.markdown(field("관련 이슈", html.escape(record["signal_name_ko"])),
                    unsafe_allow_html=True)

        mode_label = {"llm_assisted": "LLM-assisted",
                      "template_fallback": "Template fallback"}.get(
            record.get("generation_mode"), "-")
        st.caption(f"AI 초안 ({mode_label}) · 수신 대상: {record['audience']} · "
                   f"생성: {record['created_at']}")
        subject = st.text_input("메일 제목", value=record["subject"], key=f"subj_{fid}")
        body = st.text_area("본문 (검토·수정 가능)", value=record["body"], height=180,
                            key=f"body_{fid}")
        section("확인 질문")
        for i, q in enumerate(record["questions"], 1):
            st.markdown(f"{i}. {q}")
        st.caption(record["footer"])

        if st.button("💾 변경사항 저장", key=f"save_{fid}"):
            result = update_followup(
                fid, draft_text=body, subject=subject, title=title,
                status=status if status != record["status"] else None,
                next_review_date=review_date.isoformat() if review_date else "",
                author=author_name)
            if "error" in result:
                st.error(result["error"])
            else:
                st.success("저장되었습니다.")
                st.rerun()

        section("기록")
        for note in record.get("notes", []):
            _render_note(fid, note, author_name)
        with st.form(key=f"note_form_{fid}", clear_on_submit=True):
            note_text = st.text_area("기록 추가 (확인 결과, 협의 내용 등)", height=80)
            if st.form_submit_button("기록 추가") and note_text.strip():
                result = add_note(fid, note_text, author=author_name)
                if result.get("error"):
                    st.error(result["error"])   # 저장 실패를 조용히 삼키지 않는다
                else:
                    st.rerun()

        with st.expander("상태 변경 이력"):
            for h in record["history"]:
                st.caption(f"{h['at']} — {h['from'] or '생성'} → {h['to']} ({h['by']})")

        with st.expander("팔로업 삭제"):
            st.caption("이 팔로업과 기록이 모두 삭제됩니다. 발송된 적이 없는 초안이므로 "
                       "외부에 미치는 영향은 없지만, 되돌릴 수 없습니다.")
            confirm = st.checkbox("삭제를 확인합니다", key=f"del_ok_{fid}")
            if st.button("🗑 팔로업 삭제", key=f"del_fu_{fid}", disabled=not confirm):
                result = delete_followup(fid)
                if result.get("error"):
                    st.error(result["error"])
                else:
                    st.session_state.pop("selected_followup_id", None)
                    st.rerun()

    with rail_col:
        caption_rail(SCREEN_FOLLOWUP, blocks)
    caption_layer(blocks)


# ─────────────────────────────────────────────────────────────────────────────
# 사이드바 + 메인
# ─────────────────────────────────────────────────────────────────────────────

def _navigate_to_caption(c: dict):
    """수신함 항목 클릭 → 캡션이 달린 화면·블록으로 이동 (선택 상태 복원 + 스크롤)."""
    key = c["block_key"]
    if key.startswith("card_"):
        st.session_state["selected_signal_id"] = key[len("card_"):]
    elif key.startswith(("reasons_", "chart_", "evidence_",
                         "unknowns_", "policy_", "playbook_")):
        st.session_state["selected_signal_id"] = key.split("_", 1)[1]
    elif key.startswith("fu_"):
        st.session_state["selected_followup_id"] = key[len("fu_"):]
    st.session_state["goto_block"] = key
    st.session_state["nav_target"] = c["screen"]
    st.rerun()


def render_inbox():
    """사이드바 수신함: 현재 프로필이 멘션된 캡션 목록 + 클릭 시 해당 위치로 이동."""
    me = _current_profile_id()
    items = list_mentions_for(me)
    unread = sum(1 for c in items if me not in c.get("read_by", []))
    title = f"📥 수신함 · {unread}" if unread else "📥 수신함"
    with st.expander(title, expanded=bool(unread)):
        if not items:
            st.markdown('<p class="po-field-label">받은 멘션이 없습니다.</p>',
                        unsafe_allow_html=True)
        for c in items[:15]:
            is_unread = me not in c.get("read_by", [])
            st.markdown(
                f'<div class="po-inbox-meta{" po-inbox-meta--unread" if is_unread else ""}">'
                f'<span class="po-note-author">{html.escape(display_name(c["author_id"]))}</span>'
                f' → {html.escape(c["block_label"])} · {html.escape(c["created_at"][5:16])}</div>',
                unsafe_allow_html=True)
            preview = c["text"].replace("\n", " ")
            preview = preview[:34] + ("…" if len(preview) > 34 else "")
            if st.button(preview or "(내용 없음)", key=f"inbox_{c['caption_id']}",
                         width="stretch"):
                mark_read(c["caption_id"], me)
                _navigate_to_caption(c)


@st.dialog("프로필 설정")
def _profile_dialog():
    profiles = load_profiles()
    ids = [p["profile_id"] for p in profiles]
    current = st.session_state.get("profile_id", ids[0])
    target = st.selectbox("편집할 프로필", ids,
                          index=ids.index(current) if current in ids else 0,
                          format_func=display_name)
    profile = get_profile(target)
    st.markdown(
        f'<div class="po-profile-preview"><span class="po-profile-avatar">'
        f'{profile.get("avatar") or "🙂"}</span>'
        f'<span class="po-field-value">{html.escape(profile["name"])}</span></div>',
        unsafe_allow_html=True)

    name = st.text_input("표시 이름", value=profile["name"], key="profile_edit_name")
    avatar = st.text_input("아바타 이모지", value=profile.get("avatar") or "🙂",
                           key="profile_edit_avatar",
                           help="이모지 1자만 사용됩니다. 다른 문자는 기존 값으로 유지됩니다.")
    image = st.file_uploader("프로필 사진 (선택)", type=["png", "jpg", "jpeg"])
    if st.button("저장", key="profile_save"):
        avatar = _sanitize_avatar(avatar, profile.get("avatar") or "🙂")
        suffix = "." + image.name.rsplit(".", 1)[-1].lower() if image else ".png"
        result = update_profile(target, name=name, avatar=avatar,
                                avatar_image_bytes=image.getvalue() if image else None,
                                avatar_image_suffix=suffix)
        if result is None:      # store 반환값을 무시하면 실패가 성공처럼 보인다
            st.error("프로필 파일이 손상되어 저장할 수 없습니다.")
        else:
            st.toast("프로필이 저장되었습니다.")
            st.rerun()

    st.divider()
    section("새 프로필 추가")
    new_name = st.text_input("표시 이름", key="profile_new_name")
    new_avatar = st.text_input("아바타 이모지", value="🙂", key="profile_new_avatar")
    if st.button("＋ 추가", key="profile_add") and new_name.strip():
        new_avatar = _sanitize_avatar(new_avatar, "🙂")
        # widget-keyed 상태(profile_id)는 위젯 생성 후 수정하면 예외가 나므로
        # 직접 바꾸지 않는다 — 추가 후 사이드바에서 선택하면 된다.
        if create_profile(new_name, new_avatar) is None:
            st.error("프로필 파일이 손상되어 추가할 수 없습니다.")
        else:
            st.rerun()


def render_sidebar(bundle):
    with st.sidebar:
        st.title("PeopleOps AI")

        st.caption("HR Operations Signal Agent")

        current_screen = st.session_state.get("screen", SCREEN_OVERVIEW)
        for name in SCREENS:
            if st.button(name, key=f"nav_{name}", width="stretch",
                         type="primary" if name == current_screen else "secondary"):
                set_screen(name)
                st.rerun()

        st.divider()
        section("데이터 상태")
        grid = bundle.metrics.week_grid
        st.caption(f"데이터 기간: {grid.iloc[0]['week_start'].isoformat()} ~ "
                   f"{bundle.metrics.reference_date.isoformat()} ({len(grid)}주)")
        st.caption(f"분석 갱신: {bundle.generated_at.replace('T', ' ')}")
        st.caption(f"데이터 품질 이슈: {len(bundle.clean.dq_report.issues)}건")
        llm_status = "🟢 사용 가능" if is_llm_available() else "⚪ 미설정 (chat 비활성)"
        st.caption(f"LLM: `{model_name()}` · {llm_status}")
        if st.button("🔄 데이터 새로고침"):
            refresh_bundle()
            st.rerun()

        # 프로필 선택도 URL에 고정 — 세션 재생성 시 첫 번째 프로필로 되돌아가지 않도록.
        # 수신함보다 먼저 초기화해야 한다: 새로고침 직후 첫 실행에서 profile_id가
        # 비어 있으면 수신함이 '첫 번째 프로필'의 것으로 잘못 렌더된다.
        profiles = load_profiles()
        ids = [p["profile_id"] for p in profiles]
        if "profile_id" not in st.session_state:
            saved = st.query_params.get("profile")
            st.session_state["profile_id"] = saved if saved in ids else ids[0]

        st.divider()
        render_inbox()

        st.divider()

        def _persist_profile():
            st.query_params["profile"] = st.session_state["profile_id"]

        col_profile, col_gear = st.columns([4, 1])
        with col_profile:
            st.selectbox("프로필", ids, format_func=display_name, key="profile_id",
                         on_change=_persist_profile)
        with col_gear:
            st.markdown("<div style='height:1.8em'></div>", unsafe_allow_html=True)
            if st.button("⚙️", key="profile_settings", help="프로필 이름·사진 변경"):
                _profile_dialog()


def _apply_browser_navigation():
    """브라우저 뒤로/앞으로 가기 동기화.

    Streamlit은 query param 변경 시 history entry를 push하지만 popstate에는
    스크립트를 재실행하지 않아 '주소만 바뀌고 화면은 그대로'가 된다.
    history_sync 컴포넌트가 popstate에서 URL을 보내 rerun을 일으키면
    여기서 그 URL을 세션 상태에 적용한다."""
    value = _history_sync(key="history_sync", default=None)
    if not value or st.session_state.get("_hist_nonce") == value.get("nonce"):
        return
    st.session_state["_hist_nonce"] = value["nonce"]
    from urllib.parse import parse_qs
    qs = parse_qs((value.get("search") or "").lstrip("?"))
    slug = (qs.get("screen") or ["overview"])[0]
    st.session_state["screen"] = _SCREEN_BY_SLUG.get(slug, SCREEN_OVERVIEW)
    profile = (qs.get("profile") or [None])[0]
    if profile:
        st.session_state["profile_id"] = profile   # 사이드바 위젯 생성 전이라 안전


def main():
    st.set_page_config(page_title="PeopleOps AI", page_icon="📊", layout="wide")
    inject_theme()
    _load_hosted_secrets()

    if "nav_target" in st.session_state:
        set_screen(st.session_state.pop("nav_target"))
    restore_screen()
    _apply_browser_navigation()

    bundle = get_bundle()
    render_sidebar(bundle)
    screen = st.session_state.get("screen", SCREEN_OVERVIEW)

    renderers = {
        SCREEN_OVERVIEW: render_overview,
        SCREEN_AGENT: render_calling_agent,
        SCREEN_SIGNAL: render_signal_analysis,
        SCREEN_FOLLOWUP: render_followup_center,
    }
    render_screen = renderers.get(screen, render_overview)

    render_screen(bundle)

    # 수신함에서 이동해 온 경우: 해당 캡션 블록으로 스크롤
    goto = st.session_state.pop("goto_block", None)
    if goto:
        components.html(
            f"""<script>
            const el = window.parent.document.getElementById("anchor-{goto}");
            if (el) el.scrollIntoView({{behavior: "smooth", block: "center"}});
            </script>""", height=0)

    st.divider()
    st.caption(f"ℹ️ {DISCLAIMER}")


def _load_hosted_secrets():
    """Streamlit Cloud 배포 시 Secrets에 넣은 키를 환경변수로 반영한다.
    (로컬에서 secrets.toml이 없으면 조용히 넘어간다. 키는 repo에 커밋하지 않는다.)"""
    try:
        for name in ("ANTHROPIC_API_KEY", "PEOPLEOPS_MODEL", "PEOPLEOPS_EFFORT"):
            if not os.getenv(name) and name in st.secrets:
                os.environ[name] = str(st.secrets[name])
    except Exception:
        pass


if __name__ == "__main__":
    main()
