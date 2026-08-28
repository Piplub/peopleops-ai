"""PeopleOps AI — HR Operations Signal Agent (Streamlit UI).

4개 화면: 오버뷰 / Calling Agent(세션형 chat) / 시그널 분석 / 팔로업 센터.
AI는 Detect→Explain→Investigate→Draft까지, Review→Judge→Communicate→Decide는
인사담당자가 수행한다. API 키가 없어도 chat을 제외한 모든 기능이 동작한다.
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import plotly.graph_objects as go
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
from tools.followup import STATUSES, add_note, load_followups, update_followup
from tools.hr_analytics import analyze_team, compare_cohort
from tools.playbook_search import search_investigation_playbook
from tools.policy_search import search_hr_policy
from tools.profiles import (AGENT_PROFILE, avatar_of, create_profile, display_name,
                            get_profile, load_profiles, update_profile)

# 노션식 '@' 멘션 자동완성 입력 컴포넌트 (components/mention_input/index.html)
_APP_ROOT = Path(__file__).resolve().parent
_mention_input = components.declare_component(
    "mention_input", path=str(_APP_ROOT / "components" / "mention_input"))

# 검증된 기본 팔레트 (dataviz reference palette, light mode)
C_SERIES1 = "#2a78d6"
C_SERIES2 = "#eb6834"
C_MUTED = "#52514e"
C_CRITICAL = "#d03b3b"
C_SERIOUS = "#ec835a"
C_GRID = "#e8e7e3"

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
    label = PRIORITY_LABEL_KO.get(priority, "")
    dot = PRIORITY_DOT.get(priority, C_MUTED)
    return (f'<span style="font-weight:600;">'
            f'<span style="color:{dot};">●</span> {priority} · {label}</span>')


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

def _mention_members() -> list[dict]:
    """멘션 드롭다운 대상: 모든 프로필 + Agent 가상 멤버."""
    members = [{"id": p["profile_id"], "name": p["name"], "avatar": p.get("avatar") or "🙂"}
               for p in load_profiles()]
    members.append({"id": AGENT_PROFILE["profile_id"], "name": AGENT_PROFILE["name"],
                    "avatar": AGENT_PROFILE["avatar"]})
    return members


def _mention_targets() -> list[dict]:
    return load_profiles() + [AGENT_PROFILE]


def _author_icon(profile_id: str) -> str:
    profile = get_profile(profile_id)
    return (profile or {}).get("avatar") or "🙂"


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
            if text.strip():
                update_caption(cid, me, text=text, quote=quote,
                               mentions=parse_mentions(raw, _mention_targets()))
            st.session_state.pop(f"edit_cap_{cid}", None)
            st.rerun()
        if cancel:
            st.session_state.pop(f"edit_cap_{cid}", None)
            st.rerun()
        return

    edited = " · 수정됨" if c.get("edited_at") else ""
    st.markdown(f"{_author_icon(c['author_id'])} **{display_name(c['author_id'])}** · "
                f"{c['created_at'][:16]}{edited}")
    if c.get("quote"):
        st.markdown("\n".join(f"> {line}" for line in c["quote"].splitlines()))
    st.markdown(c["text"])
    if c.get("mentions"):
        st.caption("멘션: " + ", ".join("@" + display_name(m) for m in c["mentions"]))
    if c["author_id"] == me:                     # 본인 작성분만 수정/삭제 가능
        col_edit, col_del, _ = st.columns([1, 1, 3])
        if col_edit.button("✏️ 수정", key=f"ce_{cid}"):
            st.session_state[f"edit_cap_{cid}"] = True
            st.rerun()
        if col_del.button("🗑 삭제", key=f"cd_{cid}"):
            delete_caption(cid, me)
            st.rerun()
    st.markdown("---")


def _handle_caption_save(screen: str, block_key: str, label: str, raw: str, me: str):
    quote, text = split_quote(raw)
    if not text.strip():
        st.toast("캡션 내용을 입력해 주세요 ('>' 인용만으로는 저장되지 않습니다).")
        return
    mentions = parse_mentions(raw, _mention_targets())
    add_caption(screen, block_key, label, text, me, mentions, quote)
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
    st.rerun()


def caption_widget(screen: str, block_key: str, label: str):
    """블록 단위 캡션 스레드 (노션식): '>' 인용, '@' 멘션 자동완성, @Agent 답글,
    본인 캡션 수정/삭제. 입력은 커스텀 컴포넌트라 popover blur race가 없다."""
    caps = list_for_block(block_key)
    me = _current_profile_id()
    # 수신함에서 이동해 올 때 스크롤할 앵커
    st.markdown(f'<span id="anchor-{block_key}"></span>', unsafe_allow_html=True)
    with st.popover(f"💬 {len(caps)}" if caps else "💬", help=f"'{label}'에 캡션 남기기"):
        st.caption(f"**{label}** 에 대한 캡션")
        for c in caps:
            _render_caption_item(c, me)
        value = _mention_input(
            members=_mention_members(),
            placeholder=("> 드래그한 문구를 붙여넣으면 인용이 됩니다.\n"
                         "@ 를 입력해 멘션하세요. @Agent 멘션 시 Agent가 확인 후 답글을 남깁니다."),
            hint="'>' 줄 = 인용 · '@' = 멘션 검색 · @Agent = 질문/요청",
            key=f"mc_{block_key}", default=None)
        if value and value.get("action") == "save":
            nonce_key = f"mc_nonce_{block_key}"
            if st.session_state.get(nonce_key) != value["nonce"]:
                st.session_state[nonce_key] = value["nonce"]
                _handle_caption_save(screen, block_key, label, value["text"], me)


# ─────────────────────────────────────────────────────────────────────────────
# 차트
# ─────────────────────────────────────────────────────────────────────────────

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

    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.75, 0.25],
                        vertical_spacing=0.08)
    fig.add_trace(go.Scatter(x=x, y=y, name=f"{team} {metric_label}", mode="lines",
                             line=dict(color=C_SERIES1, width=2.2)), row=1, col=1)
    fig.add_trace(go.Scatter(x=x, y=y_company, name="전사 평균", mode="lines",
                             line=dict(color=C_MUTED, width=1.4)), row=1, col=1)
    fig.add_hline(y=baseline_value * (100 if percent else 1), line_dash="dash",
                  line_color=C_MUTED, line_width=1,
                  annotation_text="이전 12주 평균", annotation_font_color=C_MUTED,
                  row=1, col=1)
    fig.add_vrect(x0=recent_start, x1=data_end, fillcolor="#52514e", opacity=0.07,
                  line_width=0, annotation_text="최근 4주",
                  annotation_position="top left", annotation_font_color=C_MUTED)
    fig.add_trace(go.Bar(x=x, y=rows["headcount"], name="재직 인원",
                         marker_color=C_SERIES2, opacity=0.9), row=2, col=1)
    fig.update_yaxes(title_text=metric_label, gridcolor=C_GRID, row=1, col=1)
    fig.update_yaxes(title_text="인원", gridcolor=C_GRID, row=2, col=1)
    fig.update_xaxes(gridcolor=C_GRID)
    fig.update_layout(template="plotly_white", height=430, hovermode="x unified",
                      margin=dict(l=10, r=10, t=30, b=10),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02))
    return fig


def lateness_chart(bundle, spike_date: str) -> go.Figure:
    day = bundle.metrics.company_day.sort_values("date_dt")
    colors = [C_CRITICAL if d.isoformat() == spike_date else C_SERIES1
              for d in day["date_dt"]]
    fig = go.Figure(go.Bar(x=day["date_dt"], y=day["late_count"],
                           marker_color=colors, name="일별 지각 인원"))
    fig.add_annotation(x=spike_date, y=int(day["late_count"].max()),
                       text="전사 지각 급증일", showarrow=True, arrowhead=2,
                       font=dict(color=C_CRITICAL))
    fig.update_yaxes(title_text="지각 인원(명)", gridcolor=C_GRID)
    fig.update_layout(template="plotly_white", height=380, hovermode="x",
                      margin=dict(l=10, r=10, t=30, b=10))
    return fig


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
    with st.container(border=True):
        st.caption(f"📝 AI 초안 ({record['generation_mode']}) — 자동 발송되지 않으며 "
                   f"인사담당자의 검토·수정이 필요합니다")
        st.markdown(f"**{record['subject']}**")
        st.markdown(record["body"])
        for i, q in enumerate(record["questions"], 1):
            st.markdown(f"{i}. {q}")
        st.caption(record["footer"])
        if st.button("📝 팔로업 센터에서 검토하기", key=f"{key_prefix}_gofu"):
            st.session_state["selected_followup_id"] = fid
            st.session_state["nav_target"] = SCREEN_FOLLOWUP
            st.rerun()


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
        policy = search_hr_policy(signal.name_ko)
        if policy["results"]:
            for r in policy["results"]:
                st.markdown(f"**{r['title']}**")
                st.markdown(r["content"])
        else:
            st.caption(policy.get("note", ""))


def render_assistant_entry(bundle, entry: dict, key_prefix: str):
    if entry.get("error"):
        st.error(entry["error"])
        return
    parsed = entry.get("parsed") or {}
    st.markdown(render_response_markdown(parsed))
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

    kpi_head, kpi_cap = st.columns([6, 1])
    with kpi_cap:
        caption_widget(SCREEN_OVERVIEW, "overview_kpi", "KPI 지표")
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
            st.session_state["nav_target"] = SCREEN_AGENT
            st.rerun()
    st.caption("priority는 위험도가 아니라 **HR 검토 우선순위**입니다.")

    for s in bundle.signals:
        with st.container(border=True):
            left, right = st.columns([5, 1])
            with left:
                st.markdown(f"{priority_chip(s.priority)} — **{s.target} · {s.name_ko}**",
                            unsafe_allow_html=True)
                for reason in s.detection_reasons[:2]:
                    st.caption(f"· {reason}")
            with right:
                if st.button("상세 분석", key=f"detail_{s.signal_id}"):
                    st.session_state["selected_signal_id"] = s.signal_id
                    st.session_state["nav_target"] = SCREEN_SIGNAL
                    st.rerun()
                caption_widget(SCREEN_OVERVIEW, f"card_{s.signal_id}",
                               f"{s.target} {s.name_ko} 카드")

    dq = bundle.clean.dq_report
    if dq.issues:
        with st.container(border=True):
            left, right = st.columns([5, 1])
            with left:
                st.markdown(f"{priority_chip('DATA_QUALITY')} — **데이터 품질 이슈 {len(dq.issues)}건**",
                            unsafe_allow_html=True)
                st.caption("오류 가능성이 있는 기록은 신호 계산에서 제외되었습니다. "
                           "데이터 오류는 HR 리스크로 해석하지 않습니다.")
            with right:
                caption_widget(SCREEN_OVERVIEW, "dq_card", "데이터 품질 이슈")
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
        col_m, col_c, col_cap = st.columns([3, 3, 1])
        metric = col_m.selectbox("지표", list(metric_labels), format_func=metric_labels.get)
        cohort = col_c.selectbox("비교 축", ALLOWED_COHORTS, format_func=cohort_labels.get)
        with col_cap:
            caption_widget(SCREEN_OVERVIEW, "eda_block", "탐색 분석(Cohort 비교)")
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
        save_turn(chosen, user_entry, assistant_entry, history)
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

    reason_l, reason_r = st.columns([6, 1])
    with reason_r:
        caption_widget(SCREEN_SIGNAL, f"reasons_{signal.signal_id}",
                       f"{signal.target} 탐지·우선순위 근거")
    with reason_l:
        st.markdown("**탐지 근거** (일반화된 rule 기준, threshold는 synthetic demo 가정)")
        for r in signal.detection_reasons:
            st.markdown(f"- {r}")
        st.markdown("**검토 우선순위 근거**")
        for r in signal.priority_reasons:
            st.markdown(f"- {r}")
    if signal.dq_warnings:
        for w in signal.dq_warnings:
            st.warning(w)

    flat = signal.evidence_flat()
    chart_l, chart_r = st.columns([6, 1])
    with chart_r:
        caption_widget(SCREEN_SIGNAL, f"chart_{signal.signal_id}",
                       f"{signal.target} 추이 차트")
    with chart_l:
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

    ev_l, ev_r = st.columns([6, 1])
    with ev_r:
        caption_widget(SCREEN_SIGNAL, f"evidence_{signal.signal_id}",
                       f"{signal.target} Evidence Pack")
    with ev_l:
        st.markdown("**Evidence Pack** (모든 수치는 Python 분석 엔진이 계산)")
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

    st.markdown("**확인되지 않은 것** — 현재 데이터만으로 판단할 수 없는 영역")
    for u in UNKNOWNS_BY_TYPE.get(signal.signal_type, []):
        st.markdown(f"- {u}")

    with st.expander("관련 규정 (가상 사규)"):
        policy = search_hr_policy(signal.name_ko)
        if policy["results"]:
            for r in policy["results"]:
                st.markdown(f"**{r['title']}**")
                st.markdown(r["content"])
        else:
            st.caption(policy.get("note", ""))

    with st.expander("권장 확인 절차 (Investigation Playbook)"):
        pb = search_investigation_playbook(signal.signal_type)
        for r in pb["results"]:
            st.markdown(f"**{r['title']}**")
            st.markdown(r["content"])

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


# ─────────────────────────────────────────────────────────────────────────────
# 화면 4 — 팔로업 센터 (페이지형)
# ─────────────────────────────────────────────────────────────────────────────

def render_followup_center(bundle):
    st.subheader("Follow-up / Action Center")
    st.info("이 초안들은 **자동 발송되지 않습니다.** 인사담당자의 검토·수정 후에만 사용됩니다.")
    items = load_followups()
    if not items:
        st.caption("생성된 follow-up이 없습니다. 시그널 분석 화면 또는 Calling Agent에서 "
                   "초안을 생성해 보세요.")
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

    # ── 페이지 헤더 + 속성 (Notion 데이터베이스식) ──────────────────────────
    title_l, title_r = st.columns([6, 1])
    with title_l:
        title = st.text_input("제목", value=record["title"], key=f"title_{fid}")
    with title_r:
        caption_widget(SCREEN_FOLLOWUP, f"fu_{fid}", record["title"])

    p1, p2, p3 = st.columns(3)
    status = p1.selectbox("상태", STATUSES, index=STATUSES.index(record["status"]),
                          key=f"status_{fid}")
    p2.markdown(f"중요도 (관련 이슈의 검토 우선순위)  \n"
                f"{priority_chip(record.get('priority', ''))}", unsafe_allow_html=True)
    p3.markdown(f"관련 팀  \n**{record['target']}**")
    p4, p5, p6 = st.columns(3)
    p4.markdown(f"시작 날짜  \n**{record.get('start_date', '-')}**")
    current_review = record.get("next_review_date")
    review_date = p5.date_input(
        "점검 날짜", value=date.fromisoformat(current_review) if current_review else None,
        key=f"review_{fid}")
    p6.markdown(f"관련 이슈  \n**{record['signal_name_ko']}**")

    # ── AI 초안 본문 ────────────────────────────────────────────────────────
    mode_label = {"llm_assisted": "LLM-assisted",
                  "template_fallback": "Template fallback"}.get(
        record.get("generation_mode"), "-")
    st.caption(f"AI 초안 ({mode_label}) · 수신 대상: {record['audience']} · "
               f"생성: {record['created_at']}")
    subject = st.text_input("메일 제목", value=record["subject"], key=f"subj_{fid}")
    body = st.text_area("본문 (검토·수정 가능)", value=record["body"], height=180,
                        key=f"body_{fid}")
    st.markdown("**확인 질문**")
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

    # ── 기록 로그 (작성자 표시) ─────────────────────────────────────────────
    st.markdown("#### 기록")
    for note in record.get("notes", []):
        with st.container(border=True):
            st.markdown(f"**{note['by']}** · {note['at'][:16]}")
            st.markdown(note["text"])
    with st.form(key=f"note_form_{fid}", clear_on_submit=True):
        note_text = st.text_area("기록 추가 (확인 결과, 협의 내용 등)", height=80)
        if st.form_submit_button("기록 추가") and note_text.strip():
            add_note(fid, note_text, author=author_name)
            st.rerun()

    with st.expander("상태 변경 이력"):
        for h in record["history"]:
            st.caption(f"{h['at']} — {h['from'] or '생성'} → {h['to']} ({h['by']})")


# ─────────────────────────────────────────────────────────────────────────────
# 사이드바 + 메인
# ─────────────────────────────────────────────────────────────────────────────

def _navigate_to_caption(c: dict):
    """수신함 항목 클릭 → 캡션이 달린 화면·블록으로 이동 (선택 상태 복원 + 스크롤)."""
    key = c["block_key"]
    if key.startswith("card_"):
        st.session_state["selected_signal_id"] = key[len("card_"):]
    elif key.startswith(("reasons_", "chart_", "evidence_")):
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
    title = f"📥 수신함 · 안 읽음 {unread}" if unread else "📥 수신함"
    with st.expander(title, expanded=bool(unread)):
        if not items:
            st.caption("받은 멘션이 없습니다.")
        for c in items[:15]:
            is_unread = me not in c.get("read_by", [])
            marker = "🔵" if is_unread else "⚪"
            st.caption(f"{marker} **{display_name(c['author_id'])}** → "
                       f"{c['block_label']} · {c['created_at'][5:16]}")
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
    name = st.text_input("이름", value=profile["name"])
    avatar = st.text_input("아바타 이모지", value=profile.get("avatar") or "🙂")
    image = st.file_uploader("프로필 사진 (선택)", type=["png", "jpg", "jpeg"])
    if st.button("저장", key="profile_save"):
        suffix = "." + image.name.rsplit(".", 1)[-1].lower() if image else ".png"
        update_profile(target, name=name, avatar=avatar,
                       avatar_image_bytes=image.getvalue() if image else None,
                       avatar_image_suffix=suffix)
        st.rerun()
    st.divider()
    st.markdown("**새 프로필 추가**")
    new_name = st.text_input("이름", key="profile_new_name")
    new_avatar = st.text_input("이모지", value="🙂", key="profile_new_avatar")
    if st.button("＋ 추가", key="profile_add") and new_name.strip():
        # widget-keyed 상태(profile_id)는 위젯 생성 후 수정하면 예외가 나므로
        # 직접 바꾸지 않는다 — 추가 후 사이드바에서 선택하면 된다.
        create_profile(new_name, new_avatar)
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
        st.markdown("**데이터 상태**")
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

        st.divider()
        render_inbox()

        st.divider()
        profiles = load_profiles()
        ids = [p["profile_id"] for p in profiles]
        # 프로필 선택도 URL에 고정 — 세션 재생성 시 첫 번째 프로필로 되돌아가지 않도록
        if "profile_id" not in st.session_state:
            saved = st.query_params.get("profile")
            st.session_state["profile_id"] = saved if saved in ids else ids[0]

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


def main():
    st.set_page_config(page_title="PeopleOps AI", page_icon="📊", layout="wide")
    _load_hosted_secrets()

    if "nav_target" in st.session_state:
        set_screen(st.session_state.pop("nav_target"))
    restore_screen()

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
