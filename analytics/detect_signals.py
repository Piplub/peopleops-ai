"""Known Signal 탐지 + Evidence Pack + 검토 우선순위(priority) 부여.

원칙:
  - 탐지 규칙은 일반화된 rule이다. 특정 팀명/직원 ID를 알지 못하며,
    threshold는 전부 rules/issue_taxonomy.yaml에서 온다.
  - 탐지 결과는 "확정된 문제"가 아니라 "확인 가치가 있는 운영 신호"다.
    detection_reasons/priority_reasons는 사실 서술만 담고, 인과 단정이나
    위험도 표현을 쓰지 않는다.
  - Evidence의 모든 수치는 여기(Python)에서 계산·반올림된다. LLM은 이 값을
    표현만 한다. 각 evidence 항목에는 provenance(period/source/calculation)를
    남겨 값이 어디서 왔는지 추적 가능하게 한다.
  - Priority는 위험도가 아니라 HR "검토 우선순위"이며 categorical 4단계만 쓴다.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import yaml

from analytics.calculate_metrics import MetricsBundle

PRIORITY_LEVELS = ["HIGH", "ATTENTION", "CANDIDATE", "DATA_QUALITY"]
PRIORITY_LABEL_KO = {
    "HIGH": "우선 확인",
    "ATTENTION": "확인 권장",
    "CANDIDATE": "탐색 신호",
    "DATA_QUALITY": "데이터 검증 필요",
}

_TYPE_CODE = {
    "SUSTAINED_OVERTIME_INCREASE": "OTINC",
    "SUSTAINED_HIGH_OVERTIME": "OTHIGH",
    "LOW_LEAVE_USAGE": "LEAVE",
    "ORG_WIDE_LATENESS_SPIKE": "LATE",
}


@dataclass(frozen=True)
class EvidenceItem:
    key: str
    label_ko: str
    value: object            # 숫자, 문자열 또는 주별 값 리스트
    period: str
    source: str              # attendance | leave_records | employees(roster)
    calculation: str

    def to_dict(self) -> dict:
        return {"key": self.key, "label_ko": self.label_ko, "value": self.value,
                "period": self.period, "source": self.source,
                "calculation": self.calculation}


@dataclass
class Signal:
    signal_id: str
    signal_type: str
    name_ko: str
    unit: str                # "team" | "company"
    target: str              # 팀명 또는 날짜(YYYY-MM-DD)
    metric: str
    detection_reasons: list[str]
    evidence: list[EvidenceItem]
    priority: str = ""
    priority_reasons: list[str] = field(default_factory=list)
    related_signal_ids: list[str] = field(default_factory=list)
    dq_warnings: list[str] = field(default_factory=list)
    status: str = "OPEN"

    def evidence_flat(self) -> dict:
        return {e.key: e.value for e in self.evidence}

    def to_dict(self) -> dict:
        return {
            "signal_id": self.signal_id,
            "signal_type": self.signal_type,
            "name_ko": self.name_ko,
            "unit": self.unit,
            "target": self.target,
            "metric": self.metric,
            "priority": self.priority,
            "priority_label_ko": PRIORITY_LABEL_KO.get(self.priority, ""),
            "priority_reasons": self.priority_reasons,
            "detection_reasons": self.detection_reasons,
            "evidence": [e.to_dict() for e in self.evidence],
            "related_signal_ids": self.related_signal_ids,
            "dq_warnings": self.dq_warnings,
            "status": self.status,
        }


def load_yaml(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _slug(target: str) -> str:
    ascii_part = re.sub(r"[^A-Za-z0-9]", "", target)
    if ascii_part:
        return ascii_part
    return hashlib.md5(target.encode("utf-8")).hexdigest()[:6].upper()


def _signal_id(signal_type: str, target: str, last_week: int) -> str:
    return f"SIG-{_TYPE_CODE.get(signal_type, signal_type[:5])}-{_slug(target)}-W{last_week}"


def _window(last_week: int, recent_weeks: int, baseline_weeks: int) -> tuple[list[int], list[int]]:
    recent = list(range(last_week - recent_weeks + 1, last_week + 1))
    baseline = list(range(recent[0] - baseline_weeks, recent[0]))
    return baseline, recent


def _team_series(team_week: pd.DataFrame, team: str, metric: str) -> dict[int, float]:
    rows = team_week[team_week["team"] == team]
    return dict(zip(rows["week_index"].astype(int), rows[metric].astype(float)))


def _period_label(weeks: list[int]) -> str:
    return f"W{weeks[0]}~W{weeks[-1]}"


# ─────────────────────────────────────────────────────────────────────────────
# 개별 탐지 규칙 — metrics frame을 입력받는 순수 함수 (소형 fixture로 단위 테스트 가능)
# ─────────────────────────────────────────────────────────────────────────────

def detect_sustained_overtime_increase(team_week: pd.DataFrame, last_week: int,
                                       baseline_weeks: int, recent_weeks: int,
                                       params: dict) -> list[dict]:
    baseline, recent = _window(last_week, recent_weeks, baseline_weeks)
    out = []
    for team in sorted(team_week["team"].unique()):
        s = _team_series(team_week, team, "overtime_avg")
        if not all(w in s for w in baseline + recent):
            continue
        base_avg = sum(s[w] for w in baseline) / len(baseline)
        recent_avg = sum(s[w] for w in recent) / len(recent)
        rising = sum(1 for w in recent if s[w] > s[w - 1])
        increase_pct = recent_avg / base_avg - 1 if base_avg > 0 else 0.0
        if (rising >= params["min_rising_weeks"]
                and increase_pct >= params["min_increase_pct"]
                and s[last_week] >= params["min_last_week_hours"]):
            out.append({
                "team": team, "baseline_avg": base_avg, "recent_avg": recent_avg,
                "rising_weeks": rising, "increase_pct": increase_pct,
                "last_week_value": s[last_week],
                "reasons": [
                    f"최근 {recent_weeks}주 중 {rising}주에서 직전 주 대비 상승 "
                    f"(기준 {params['min_rising_weeks']}주 이상)",
                    f"최근 {recent_weeks}주 평균 {recent_avg:.1f}h — 이전 {baseline_weeks}주 "
                    f"평균 {base_avg:.1f}h 대비 +{increase_pct * 100:.0f}% "
                    f"(기준 +{params['min_increase_pct'] * 100:.0f}% 이상)",
                    f"마지막 주 팀 평균 초과근무 {s[last_week]:.1f}h "
                    f"(기준 {params['min_last_week_hours']:.1f}h 이상)",
                ],
            })
    return out


def detect_sustained_high_overtime(team_week: pd.DataFrame, last_week: int,
                                   params: dict) -> list[dict]:
    out = []
    for team in sorted(team_week["team"].unique()):
        s = _team_series(team_week, team, "overtime_avg")
        streak = 0
        w = last_week
        while w in s and s[w] >= params["high_threshold_hours"]:
            streak += 1
            w -= 1
        if streak >= params["min_consecutive_weeks"]:
            avg = sum(s[last_week - i] for i in range(streak)) / streak
            out.append({
                "team": team, "consecutive_weeks": streak, "streak_avg": avg,
                "reasons": [
                    f"팀 평균 주당 초과근무가 {streak}주 연속 "
                    f"{params['high_threshold_hours']:.1f}h 이상 유지 "
                    f"(기준 {params['min_consecutive_weeks']}주 이상, 해당 구간 평균 {avg:.1f}h)",
                ],
            })
    return out


def detect_low_leave_usage(team_week: pd.DataFrame, last_week: int,
                           baseline_weeks: int, recent_weeks: int,
                           params: dict) -> list[dict]:
    baseline, recent = _window(last_week, recent_weeks, baseline_weeks)
    out = []
    for team in sorted(team_week["team"].unique()):
        rows = team_week[team_week["team"] == team].set_index("week_index")
        if not all(w in rows.index for w in baseline + recent):
            continue
        base_rate = rows.loc[baseline, "leave_days_sum"].sum() / rows.loc[baseline, "person_days"].sum()
        recent_rate = rows.loc[recent, "leave_days_sum"].sum() / rows.loc[recent, "person_days"].sum()
        if base_rate >= params["baseline_min_rate"] and recent_rate <= params["max_recent_ratio"] * base_rate:
            out.append({
                "team": team, "baseline_rate": base_rate, "recent_rate": recent_rate,
                "ratio": recent_rate / base_rate if base_rate > 0 else 0.0,
                "reasons": [
                    f"최근 {recent_weeks}주 연차 사용일 비율 {recent_rate * 100:.1f}% — "
                    f"이전 {baseline_weeks}주 {base_rate * 100:.1f}%의 "
                    f"{recent_rate / base_rate * 100:.0f}% 수준 "
                    f"(기준: baseline의 {params['max_recent_ratio'] * 100:.0f}% 이하)",
                ],
            })
    return out


def detect_org_wide_lateness_spike(company_day: pd.DataFrame, last_week: int,
                                   baseline_weeks: int, recent_weeks: int,
                                   params: dict) -> list[dict]:
    baseline, recent = _window(last_week, recent_weeks, baseline_weeks)
    base_days = company_day[company_day["week_index"].isin(baseline)]
    if base_days.empty:
        return []
    daily_avg = float(base_days["late_count"].mean())
    threshold = max(params["min_late_count"], params["spike_multiplier"] * daily_avg)
    out = []
    for _, row in company_day[company_day["week_index"].isin(recent)].iterrows():
        if row["late_count"] >= threshold and row["teams_affected"] >= params["min_teams_affected"]:
            out.append({
                "date": row["date_dt"].isoformat(),
                "late_count": int(row["late_count"]),
                "teams_affected": int(row["teams_affected"]),
                "baseline_daily_avg": daily_avg,
                "reasons": [
                    f"{row['date_dt'].isoformat()} 지각 {int(row['late_count'])}명 — "
                    f"baseline 일평균 {daily_avg:.1f}명 대비 급증 "
                    f"(기준: {params['spike_multiplier']:.0f}배 이상이며 최소 {params['min_late_count']}명)",
                    f"{int(row['teams_affected'])}개 팀에서 동시 발생 "
                    f"(기준 {params['min_teams_affected']}개 팀 이상) — 여러 조직 동시 발생이므로 "
                    f"개인 단위가 아니라 공통 외부 요인 또는 시스템 이슈 가능성을 확인할 사안",
                ],
            })
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Evidence Pack
# ─────────────────────────────────────────────────────────────────────────────

def _team_evidence(metrics: MetricsBundle, team: str, detection: dict,
                   baseline: list[int], recent: list[int]) -> list[EvidenceItem]:
    tw = metrics.team_week
    rows = tw[tw["team"] == team].set_index("week_index").sort_index()
    cw = metrics.company_week.set_index("week_index")
    base_p, recent_p = _period_label(baseline), _period_label(recent)
    full_p = f"W{baseline[0]}~W{recent[-1]}"

    ot_calc = "sum(overtime_hours) / active_headcount (주별)"
    lv_calc = "승인 연차일수 / (active_headcount × 5)"
    hc_calc = "재직자 명부 기준: join_date <= 주 종료일 AND (end_date 없음 OR end_date >= 주 시작일)"

    base_hc = int(round(rows.loc[baseline, "headcount"].mean()))
    recent_hc_end = int(rows.loc[recent[-1], "headcount"])
    items = [
        EvidenceItem("weekly_overtime_avg", "주별 팀 평균 초과근무(h)",
                     [float(round(v, 2)) for v in rows.loc[baseline + recent, "overtime_avg"]],
                     full_p, "attendance", ot_calc),
        EvidenceItem("baseline_avg", "이전 12주 평균 초과근무(h)",
                     float(round(rows.loc[baseline, "overtime_avg"].mean(), 2)),
                     base_p, "attendance", ot_calc),
        EvidenceItem("recent_avg", "최근 4주 평균 초과근무(h)",
                     float(round(rows.loc[recent, "overtime_avg"].mean(), 2)),
                     recent_p, "attendance", ot_calc),
        EvidenceItem("increase_pct", "baseline 대비 증감(%)",
                     float(round((rows.loc[recent, "overtime_avg"].mean()
                                  / rows.loc[baseline, "overtime_avg"].mean() - 1) * 100, 1)),
                     recent_p, "attendance", "recent_avg / baseline_avg - 1"),
        EvidenceItem("company_recent_avg", "전사 최근 4주 평균 초과근무(h)",
                     float(round(cw.loc[recent, "overtime_avg"].mean(), 2)),
                     recent_p, "attendance", ot_calc + " — 전사 합산"),
        EvidenceItem("weekly_headcount", "주별 재직 인원",
                     [int(v) for v in rows.loc[baseline + recent, "headcount"]],
                     full_p, "employees(roster)", hc_calc),
        EvidenceItem("headcount_baseline", "baseline 평균 재직 인원", base_hc,
                     base_p, "employees(roster)", hc_calc),
        EvidenceItem("headcount_recent_end", "마지막 주 재직 인원", recent_hc_end,
                     f"W{recent[-1]}", "employees(roster)", hc_calc),
        EvidenceItem("headcount_delta", "재직 인원 변화", recent_hc_end - base_hc,
                     full_p, "employees(roster)", "headcount_recent_end - headcount_baseline"),
        EvidenceItem("leave_day_rate_baseline", "이전 12주 연차 사용일 비율(%)",
                     float(round(rows.loc[baseline, "leave_days_sum"].sum()
                                 / rows.loc[baseline, "person_days"].sum() * 100, 1)),
                     base_p, "leave_records", lv_calc),
        EvidenceItem("leave_day_rate_recent", "최근 4주 연차 사용일 비율(%)",
                     float(round(rows.loc[recent, "leave_days_sum"].sum()
                                 / rows.loc[recent, "person_days"].sum() * 100, 1)),
                     recent_p, "leave_records", lv_calc),
    ]
    return items


def _lateness_evidence(det: dict, recent: list[int], total_teams: int) -> list[EvidenceItem]:
    d = det["date"]
    return [
        EvidenceItem("late_count", "해당 일자 지각 인원(명)", det["late_count"],
                     d, "attendance", "count(late_minutes > 0)"),
        EvidenceItem("teams_affected", "영향 팀 수", det["teams_affected"],
                     d, "attendance", "지각자가 발생한 팀의 수"),
        EvidenceItem("total_teams", "전체 팀 수", total_teams,
                     d, "employees(roster)", "count(distinct team)"),
        EvidenceItem("baseline_daily_avg", "baseline 일평균 지각 인원(명)",
                     float(round(det["baseline_daily_avg"], 1)),
                     "baseline 구간", "attendance", "mean(daily late_count)"),
    ]


def _dq_warnings_for_team(metrics: MetricsBundle, dq_report, team: str) -> list[str]:
    team_ids = set(metrics.employees.loc[metrics.employees["team"] == team, "employee_id"])
    issues = dq_report.issues_for(team_ids)
    att_issues = [i for i in issues if i.check.startswith("ATT_")]
    if not att_issues:
        return []
    return [f"해당 팀 근태 기록 {len(att_issues)}건이 데이터 품질 문제로 집계에서 "
            f"제외되거나 보정되었습니다 (상세: Data Quality 리포트 참조)."]


# ─────────────────────────────────────────────────────────────────────────────
# 전체 스캔
# ─────────────────────────────────────────────────────────────────────────────

def scan_signals(metrics: MetricsBundle, taxonomy: dict, dq_report) -> list[Signal]:
    ref = taxonomy["reference"]
    baseline_w, recent_w = ref["baseline_weeks"], ref["recent_weeks"]
    min_team = ref["min_team_size"]
    last_week = metrics.last_week_index
    baseline, recent = _window(last_week, recent_w, baseline_w)

    tw = metrics.team_week
    # 표본이 작은 팀은 팀 단위 신호에서 제외 (recent 구간 최소 headcount 기준)
    recent_hc = tw[tw["week_index"].isin(recent)].groupby("team")["headcount"].min()
    eligible = set(recent_hc[recent_hc >= min_team].index)
    tw_eligible = tw[tw["team"].isin(eligible)]

    signals: list[Signal] = []
    defs = taxonomy["signals"]

    if "SUSTAINED_OVERTIME_INCREASE" in defs:
        cfg = defs["SUSTAINED_OVERTIME_INCREASE"]
        for det in detect_sustained_overtime_increase(
                tw_eligible, last_week, baseline_w, recent_w, cfg["detection"]):
            team = det["team"]
            signals.append(Signal(
                signal_id=_signal_id("SUSTAINED_OVERTIME_INCREASE", team, last_week),
                signal_type="SUSTAINED_OVERTIME_INCREASE", name_ko=cfg["name_ko"],
                unit="team", target=team, metric=cfg["metric"],
                detection_reasons=det["reasons"],
                evidence=_team_evidence(metrics, team, det, baseline, recent),
                dq_warnings=_dq_warnings_for_team(metrics, dq_report, team),
            ))

    if "SUSTAINED_HIGH_OVERTIME" in defs:
        cfg = defs["SUSTAINED_HIGH_OVERTIME"]
        for det in detect_sustained_high_overtime(tw_eligible, last_week, cfg["detection"]):
            team = det["team"]
            signals.append(Signal(
                signal_id=_signal_id("SUSTAINED_HIGH_OVERTIME", team, last_week),
                signal_type="SUSTAINED_HIGH_OVERTIME", name_ko=cfg["name_ko"],
                unit="team", target=team, metric=cfg["metric"],
                detection_reasons=det["reasons"],
                evidence=_team_evidence(metrics, team, det, baseline, recent),
                dq_warnings=_dq_warnings_for_team(metrics, dq_report, team),
            ))

    if "LOW_LEAVE_USAGE" in defs:
        cfg = defs["LOW_LEAVE_USAGE"]
        for det in detect_low_leave_usage(tw_eligible, last_week, baseline_w, recent_w,
                                          cfg["detection"]):
            team = det["team"]
            signals.append(Signal(
                signal_id=_signal_id("LOW_LEAVE_USAGE", team, last_week),
                signal_type="LOW_LEAVE_USAGE", name_ko=cfg["name_ko"],
                unit="team", target=team, metric=cfg["metric"],
                detection_reasons=det["reasons"],
                evidence=_team_evidence(metrics, team, det, baseline, recent),
                dq_warnings=_dq_warnings_for_team(metrics, dq_report, team),
            ))

    if "ORG_WIDE_LATENESS_SPIKE" in defs:
        cfg = defs["ORG_WIDE_LATENESS_SPIKE"]
        total_teams = len(metrics.teams)
        for det in detect_org_wide_lateness_spike(metrics.company_day, last_week,
                                                  baseline_w, recent_w, cfg["detection"]):
            signals.append(Signal(
                signal_id=_signal_id("ORG_WIDE_LATENESS_SPIKE", det["date"], last_week),
                signal_type="ORG_WIDE_LATENESS_SPIKE", name_ko=cfg["name_ko"],
                unit="company", target=det["date"], metric=cfg["metric"],
                detection_reasons=det["reasons"],
                evidence=_lateness_evidence(det, recent, total_teams),
            ))

    # 같은 대상(팀/날짜)에 동시 발화한 신호끼리 상호 연결
    by_target: dict[str, list[Signal]] = {}
    for s in signals:
        by_target.setdefault(s.target, []).append(s)
    for group in by_target.values():
        for s in group:
            s.related_signal_ids = [o.signal_id for o in group if o.signal_id != s.signal_id]
    return signals


# ─────────────────────────────────────────────────────────────────────────────
# 검토 우선순위 부여 (categorical only)
# ─────────────────────────────────────────────────────────────────────────────

_OPS = {"lt": lambda a, b: a < b, "lte": lambda a, b: a <= b,
        "gt": lambda a, b: a > b, "gte": lambda a, b: a >= b,
        "eq": lambda a, b: a == b}


def _rule_matches(when: dict, signal: Signal, types_by_target: dict[str, set[str]]) -> bool:
    if when.get("signal_type") and when["signal_type"] != signal.signal_type:
        return False
    for required in when.get("concurrent_same_target", []):
        others = types_by_target.get(signal.target, set()) - {signal.signal_type}
        if required not in others:
            return False
    flat = signal.evidence_flat()
    for cond, expected in when.get("evidence", {}).items():
        key, _, op = cond.rpartition("__")
        if op not in _OPS or key not in flat:
            return False
        value = flat[key]
        if not isinstance(value, (int, float)):
            return False
        if not _OPS[op](value, expected):
            return False
    return True


def assign_priorities(signals: list[Signal], priority_rules: dict) -> list[Signal]:
    types_by_target: dict[str, set[str]] = {}
    for s in signals:
        types_by_target.setdefault(s.target, set()).add(s.signal_type)

    for s in signals:
        matched = [r for r in priority_rules["rules"]
                   if _rule_matches(r.get("when", {}), s, types_by_target)]
        if matched:
            s.priority = matched[0]["priority"]
            s.priority_reasons = [r["reason_ko"] for r in matched]
        else:
            s.priority = priority_rules.get("default_priority", "CANDIDATE")
            s.priority_reasons = ["사전 정의된 우선순위 규칙에 해당하지 않아 탐색 신호로 분류"]
    order = {p: i for i, p in enumerate(PRIORITY_LEVELS)}
    signals.sort(key=lambda s: (order.get(s.priority, 99), s.signal_id))
    return signals
