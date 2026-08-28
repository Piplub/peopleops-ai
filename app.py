"""PeopleOps AI — HR Operations Signal Agent (Streamlit UI).

3개 화면: 오버뷰(신호 카드 + chat) / 시그널 분석 / 팔로업 센터.
AI는 Detect→Explain→Investigate→Draft까지, Review→Judge→Communicate→Decide는
인사담당자가 수행한다. API 키가 없어도 chat을 제외한 모든 기능이 동작한다.
"""
from __future__ import annotations

import os

import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from agent.config import is_llm_available, model_name
from agent.orchestrator import render_response_markdown, run_agent
from analytics.detect_signals import PRIORITY_LABEL_KO
from analytics.pipeline import get_bundle, refresh_bundle
from tools.followup import STATUS_FLOW, STATUS_LABEL_KO, load_followups, update_followup
from analytics.compare_cohort import ALLOWED_COHORTS
from tools.hr_analytics import analyze_team, compare_cohort
from tools.playbook_search import search_investigation_playbook
from tools.policy_search import search_hr_policy
from tools import followup as followup_tool

# 검증된 기본 팔레트 (dataviz reference palette, light mode)
C_SERIES1 = "#2a78d6"   # 주 시계열
C_SERIES2 = "#eb6834"   # 두 번째 시계열 (재직 인원)
C_MUTED = "#52514e"     # 참조선/보조 텍스트
C_CRITICAL = "#d03b3b"  # status: HIGH 칩, 급증일 강조
C_SERIOUS = "#ec835a"   # status: ATTENTION 칩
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
SCREEN_SIGNAL = "🔍 시그널 분석"
SCREEN_FOLLOWUP = "📝 팔로업 센터"


def priority_chip(priority: str) -> str:
    label = PRIORITY_LABEL_KO.get(priority, "")
    dot = PRIORITY_DOT.get(priority, C_MUTED)
    return (f'<span style="font-weight:600;">'
            f'<span style="color:{dot};">●</span> {priority} · {label}</span>')


def _window_bounds(bundle):
    grid = bundle.metrics.week_grid
    recent_weeks = bundle.taxonomy["reference"]["recent_weeks"]
    return grid.iloc[-recent_weeks]["week_start"], grid.iloc[-1]["week_end"]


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
    fig.add_trace(go.Scatter(x=x, y=y_company, name=f"전사 평균", mode="lines",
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

    st.markdown("#### 확인이 필요한 운영 신호")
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

    dq = bundle.clean.dq_report
    if dq.issues:
        with st.container(border=True):
            st.markdown(f"{priority_chip('DATA_QUALITY')} — **데이터 품질 이슈 {len(dq.issues)}건**",
                        unsafe_allow_html=True)
            st.caption("오류 가능성이 있는 기록은 신호 계산에서 제외되었습니다. "
                       "데이터 오류는 HR 리스크로 해석하지 않습니다.")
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
        metric = col_m.selectbox("지표", list(metric_labels),
                                 format_func=metric_labels.get)
        cohort = col_c.selectbox("비교 축", ALLOWED_COHORTS,
                                 format_func=cohort_labels.get)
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

    st.divider()
    render_chat(bundle)


def _chat_signal_actions(bundle, parsed: dict, idx: int):
    """Agent 답변 아래에서 분석 화면·정책·팔로업으로 연결 (Chat과 분석 화면의 역할 분리)."""
    ids = [s for s in parsed.get("related_signal_ids", []) if isinstance(s, str)]
    signal = next((s for s in bundle.signals if s.signal_id in ids), None)
    if signal is None:
        return
    col1, col2 = st.columns(2)
    if col1.button("🔍 상세 분석 보기 (전체 Evidence)", key=f"chat_detail_{idx}"):
        st.session_state["selected_signal_id"] = signal.signal_id
        st.session_state["nav_target"] = SCREEN_SIGNAL
        st.rerun()
    if col2.button("📝 Follow-up 초안 생성", key=f"chat_fu_{idx}"):
        result = followup_tool.create_followup(signal.signal_id)
        if "error" in result:
            st.error(result["error"])
        elif result.get("note"):
            st.info(f"{result['note']} ({result['followup_id']})")
        else:
            st.success(f"{result['followup_id']} 초안이 생성되었습니다 — "
                       f"'{SCREEN_FOLLOWUP}'에서 인사담당자 검토가 필요합니다.")
    with st.expander("📄 관련 정책 보기 (가상 사규)"):
        policy = search_hr_policy(signal.name_ko)
        if policy["results"]:
            for r in policy["results"]:
                st.markdown(f"**{r['title']}**")
                st.markdown(r["content"])
        else:
            st.caption(policy.get("note", ""))


def render_chat(bundle):
    st.markdown("#### AI 어시스턴트에게 질문")
    st.caption("예: \"8월에 HR이 확인해야 할 운영 신호를 긴급도 순으로 알려줘\" · "
               "\"우선순위가 가장 높은 팀을 자세히 분석해줘\" · \"관련 규정과 다음 확인사항 알려줘\" · "
               "\"팀장 확인용 follow-up 만들어줘\"")

    for idx, entry in enumerate(st.session_state.get("chat_display", [])):
        with st.chat_message(entry["role"]):
            if entry["role"] == "user":
                st.markdown(entry["text"])
                continue
            if entry.get("error"):
                st.error(entry["error"])
                continue
            st.markdown(render_response_markdown(entry["parsed"]))
            if entry.get("guardrail"):
                st.caption("🛡️ 안전 가드레일이 작동해 응답이 조정되었습니다.")
            _chat_signal_actions(bundle, entry["parsed"], idx)
            if entry.get("tool_calls"):
                with st.expander("도구 호출 내역"):
                    for call in entry["tool_calls"]:
                        st.markdown(f"**`{call['name']}`** — 입력: `{call['input']}`")
                        st.code(call["result_preview"], language="json")

    if not is_llm_available():
        st.info("ANTHROPIC_API_KEY가 설정되지 않아 대화 기능이 비활성화되어 있습니다. "
                "신호 탐지·근거·플레이북·팔로업 템플릿은 모두 Python 분석으로 동작합니다.")
        st.chat_input("API 키 설정 후 사용할 수 있습니다", disabled=True)
        return

    if prompt := st.chat_input("HR 운영 신호에 대해 질문하세요"):
        st.session_state.setdefault("chat_display", []).append(
            {"role": "user", "text": prompt})
        with st.spinner("분석 중..."):
            turn = run_agent(prompt, st.session_state.get("agent_history", []))
        st.session_state["agent_history"] = turn.history
        st.session_state["chat_display"].append({
            "role": "assistant", "parsed": turn.parsed,
            "tool_calls": turn.tool_calls, "error": turn.error,
            "guardrail": turn.guardrail_triggered,
        })
        st.rerun()


# ─────────────────────────────────────────────────────────────────────────────
# 화면 2 — 시그널 분석
# ─────────────────────────────────────────────────────────────────────────────

def render_signal_analysis(bundle):
    st.subheader("Signal Analysis")
    if not bundle.signals:
        st.info("탐지된 신호가 없습니다.")
        return

    ids = [s.signal_id for s in bundle.signals]
    default = st.session_state.get("selected_signal_id", ids[0])
    signal = None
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

    st.markdown("**탐지 근거** (일반화된 rule 기준, threshold는 synthetic demo 가정)")
    for r in signal.detection_reasons:
        st.markdown(f"- {r}")
    st.markdown("**검토 우선순위 근거**")
    for r in signal.priority_reasons:
        st.markdown(f"- {r}")
    if signal.dq_warnings:
        for w in signal.dq_warnings:
            st.warning(w)

    # 추이 차트
    flat = signal.evidence_flat()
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

    # Evidence 표 + provenance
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
            st.dataframe(analyze_team(signal.target)["weekly_metrics"],
                         width="stretch")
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
        else:
            note = result.get("note")
            if note:
                st.info(f"{note} ({result['followup_id']})")
            else:
                st.success(f"AI 초안이 생성되었습니다: {result['followup_id']} "
                           f"(모드: {result['generation_mode']}) — 자동 발송되지 않으며, "
                           f"사이드바의 '{SCREEN_FOLLOWUP}'에서 인사담당자 검토가 필요합니다.")


# ─────────────────────────────────────────────────────────────────────────────
# 화면 3 — 팔로업 센터
# ─────────────────────────────────────────────────────────────────────────────

def render_followup_center():
    st.subheader("Follow-up / Action Center")
    st.info("이 초안들은 **자동 발송되지 않습니다.** 인사담당자의 검토·수정 후에만 사용됩니다.")
    items = load_followups()
    if not items:
        st.caption("생성된 follow-up이 없습니다. 시그널 분석 화면 또는 chat에서 초안을 생성해 보세요.")
        return

    st.dataframe([{
        "ID": f["followup_id"], "대상": f["target"], "신호": f["signal_name_ko"],
        "상태": f["status_label_ko"],
        "생성 모드": {"llm_assisted": "LLM-assisted",
                    "template_fallback": "Template fallback"}[f["generation_mode"]],
        "다음 확인일": f.get("next_review_date") or "-",
    } for f in items], width="stretch")

    fid = st.selectbox("상세 보기", [f["followup_id"] for f in items])
    record = next(f for f in items if f["followup_id"] == fid)

    st.markdown(f"**{record['subject']}**")
    st.caption(f"수신 대상: {record['audience']} · 신호: `{record['signal_id']}` · "
               f"생성: {record['created_at']} · 모드: {record['generation_mode']}")

    subject = st.text_input("제목", value=record["subject"], key=f"subj_{fid}")
    body = st.text_area("본문 (검토·수정 가능)", value=record["body"], height=200,
                        key=f"body_{fid}")
    st.markdown("**확인 질문**")
    for i, q in enumerate(record["questions"], 1):
        st.markdown(f"{i}. {q}")
    st.caption(record["footer"])

    col_save, col_status, col_date = st.columns([1, 1, 1])
    with col_save:
        if st.button("💾 수정 내용 저장"):
            update_followup(fid, draft_text=body, subject=subject)
            st.success("저장되었습니다.")
            st.rerun()
    with col_date:
        next_date = st.date_input("다음 확인일 (모니터링용)", value=None, key=f"date_{fid}")
    with col_status:
        allowed = STATUS_FLOW.get(record["status"], [])
        for target_status in allowed:
            if st.button(f"→ {STATUS_LABEL_KO[target_status]}", key=f"st_{fid}_{target_status}"):
                result = update_followup(
                    fid, draft_text=body, subject=subject, status=target_status,
                    next_review_date=next_date.isoformat() if next_date else None)
                if "error" in result:
                    st.error(result["error"])
                else:
                    st.success(f"상태가 '{STATUS_LABEL_KO[target_status]}'(으)로 변경되었습니다.")
                    st.rerun()

    st.markdown("**이력**")
    for h in record["history"]:
        st.caption(f"{h['at']} — {h['from'] or '생성'} → {h['to']} ({h['by']})")


# ─────────────────────────────────────────────────────────────────────────────
# 메인
# ─────────────────────────────────────────────────────────────────────────────

def _load_hosted_secrets():
    """Streamlit Cloud 배포 시 Secrets에 넣은 키를 환경변수로 반영한다.
    (로컬에서 secrets.toml이 없으면 조용히 넘어간다. 키는 repo에 커밋하지 않는다.)"""
    try:
        for name in ("ANTHROPIC_API_KEY", "PEOPLEOPS_MODEL", "PEOPLEOPS_EFFORT"):
            if not os.getenv(name) and name in st.secrets:
                os.environ[name] = str(st.secrets[name])
    except Exception:
        pass


def main():
    st.set_page_config(page_title="PeopleOps AI", page_icon="📊", layout="wide")
    _load_hosted_secrets()

    if "nav_target" in st.session_state:
        st.session_state["screen"] = st.session_state.pop("nav_target")

    with st.sidebar:
        st.title("PeopleOps AI")
        st.caption("HR Operations Signal Agent")
        screen = st.radio("화면", [SCREEN_OVERVIEW, SCREEN_SIGNAL, SCREEN_FOLLOWUP],
                          key="screen")
        st.divider()
        st.markdown("**역할 분리**")
        st.caption("AI — Detect → Explain → Investigate → Draft")
        st.caption("**Human — Review → Judge → Communicate → Decide**")
        st.divider()
        llm_status = "🟢 사용 가능" if is_llm_available() else "⚪ 미설정 (chat 비활성)"
        st.caption(f"LLM: `{model_name()}` · {llm_status}")
        if st.button("🔄 데이터 새로고침"):
            refresh_bundle()
            st.rerun()

    bundle = get_bundle()
    if screen == SCREEN_OVERVIEW:
        render_overview(bundle)
    elif screen == SCREEN_SIGNAL:
        render_signal_analysis(bundle)
    else:
        render_followup_center()

    st.divider()
    st.caption(f"ℹ️ {DISCLAIMER}")


if __name__ == "__main__":
    main()
