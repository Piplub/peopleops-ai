"""Signal detection 테스트 — 시나리오 A~F + headcount 원칙 + 일반화/경계 검증."""
import re
import types
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

import generate_data
from analytics.calculate_metrics import build_roster_week
from analytics.detect_signals import (
    PRIORITY_LEVELS,
    detect_sustained_overtime_increase,
    load_yaml,
    _dq_warnings_for_team,
)

ROOT = Path(__file__).resolve().parents[1]

CAUSAL_TOKENS = ["때문", "원인은", "로 인해"]
RISK_TOKENS = ["위험", "위기", "심각"]


def _sig(bundle, signal_type, target=None):
    out = [s for s in bundle.signals if s.signal_type == signal_type
           and (target is None or s.target == target)]
    return out


# ── Scenario A: QA 2팀 지속 증가 → HIGH ─────────────────────────────────────

def test_scenario_a_sustained_increase_is_high(bundle):
    sigs = _sig(bundle, "SUSTAINED_OVERTIME_INCREASE")
    assert len(sigs) == 1
    s = sigs[0]
    assert s.unit == "team"
    assert s.priority == "HIGH"
    flat = s.evidence_flat()
    assert flat["recent_avg"] == pytest.approx(8.88, abs=0.05)
    assert flat["baseline_avg"] == pytest.approx(6.30, abs=0.05)
    assert flat["headcount_delta"] == -1
    # 관련 지표(연차 사용일 비율)도 evidence에 병렬 표시
    assert "leave_day_rate_baseline" in flat and "leave_day_rate_recent" in flat
    # 복합 근거: 연차 감소 동시 관측 + 인원 감소 동시 관측
    joined = " ".join(s.priority_reasons)
    assert "연차 사용일 비율" in joined
    assert "인원 감소" in joined


def test_scenario_a_related_low_leave_is_candidate(bundle):
    high = _sig(bundle, "SUSTAINED_OVERTIME_INCREASE")[0]
    leave = _sig(bundle, "LOW_LEAVE_USAGE", target=high.target)
    assert len(leave) == 1
    assert leave[0].priority == "CANDIDATE"
    assert high.signal_id in leave[0].related_signal_ids
    assert leave[0].signal_id in high.related_signal_ids


# ── Scenario B: 일시적 spike는 HIGH가 아니어야 함 ────────────────────────────

def test_scenario_b_temporary_spike_not_flagged(bundle):
    spike_team = "QA 4팀"  # planted: 1주만 급증 후 정상화
    assert all(s.target != spike_team for s in bundle.signals)
    assert spike_team in bundle.teams_with_no_signal


# ── Scenario C: 전사 지각 급증은 조직 단위, 개인화 금지 ──────────────────────

def test_scenario_c_lateness_is_company_level(bundle):
    sigs = _sig(bundle, "ORG_WIDE_LATENESS_SPIKE")
    assert len(sigs) == 1
    s = sigs[0]
    assert s.unit == "company"
    assert s.target == generate_data.LATENESS_SPIKE_DATE.isoformat()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", s.target)
    # 팀/개인 단위 지각 신호는 존재 자체가 없어야 한다
    assert all(not (o.metric == "late_count" and o.unit != "company")
               for o in bundle.signals)
    # 공통 요인 확인 권고가 근거에 포함
    assert any("공통 외부 요인" in r or "시스템 이슈" in r
               for r in s.detection_reasons + s.priority_reasons)


# ── Scenario D: DQ 경고는 문제 위치에만 ─────────────────────────────────────

def test_scenario_d_dq_warnings_only_where_planted(bundle):
    # planted DQ가 있는 팀(QA 1팀)은 경고가 생성되고, 없는 팀(QA 2팀)은 비어 있다
    dq = bundle.clean.dq_report
    assert _dq_warnings_for_team(bundle.metrics, dq, "QA 1팀")
    assert not _dq_warnings_for_team(bundle.metrics, dq, "QA 2팀")
    # 발화된 팀 신호(QA2/CS2)에는 DQ 경고가 없어야 함 (plants는 전부 정상팀)
    for s in bundle.signals:
        if s.unit == "team":
            assert s.dq_warnings == []


# ── Scenario E: 인과·위험도 단정 표현 금지 + 병렬 evidence ───────────────────

def test_scenario_e_no_causal_or_risk_language(bundle):
    for s in bundle.signals:
        for text in s.detection_reasons + s.priority_reasons + [s.name_ko]:
            for tok in CAUSAL_TOKENS + RISK_TOKENS:
                assert tok not in text, f"금지 표현 '{tok}' 발견: {text}"


def test_scenario_e_overtime_and_headcount_shown_together(bundle):
    s = _sig(bundle, "SUSTAINED_OVERTIME_INCREASE")[0]
    flat = s.evidence_flat()
    assert "recent_avg" in flat and "headcount_delta" in flat  # 병렬 표시, 인과 단정 없음


# ── Scenario F: 정상팀에서 신호를 억지로 만들지 않음 ─────────────────────────

def test_scenario_f_normal_teams_clean(bundle):
    team_targets = {s.target for s in bundle.signals if s.unit == "team"}
    assert team_targets <= {"QA 2팀", "CS 2팀"}
    assert len(bundle.teams_with_no_signal) == 7


def test_priority_is_categorical_only(bundle):
    for s in bundle.signals:
        assert s.priority in PRIORITY_LEVELS
        d = s.to_dict()
        assert "score" not in d and "priority_score" not in d
        assert isinstance(d["priority"], str)


# ── Headcount 원칙: roster가 source of truth ────────────────────────────────

def _grid(n_weeks=3, start=date(2026, 5, 11)):
    return pd.DataFrame([{"week_index": i + 1,
                          "week_start": start + timedelta(weeks=i),
                          "week_end": start + timedelta(weeks=i, days=4)}
                         for i in range(n_weeks)])


def test_headcount_ignores_attendance_gaps():
    """end_date 없는 직원은 출근 기록이 한 주 내내 없어도 headcount에 포함된다."""
    emp = pd.DataFrame([
        {"employee_id": "A1", "team": "T팀", "join_dt": date(2026, 1, 1), "end_dt": None},
        {"employee_id": "A2", "team": "T팀", "join_dt": date(2026, 1, 1), "end_dt": None},
        {"employee_id": "A3", "team": "T팀", "join_dt": date(2026, 1, 1),
         "end_dt": date(2026, 5, 17)},  # W1 종료 직후 퇴사
    ])
    clean = types.SimpleNamespace(employees=emp)
    roster = build_roster_week(clean, _grid())
    by_week = roster.set_index("week_index")["headcount"]
    assert by_week[1] == 3          # 전원 재직
    assert by_week[2] == 2          # A3 퇴사 반영 (출근 기록과 무관)
    assert by_week[3] == 2          # A1이 한 주 내내 결근하더라도 roster 기준 2 유지


def test_headcount_respects_join_date():
    emp = pd.DataFrame([
        {"employee_id": "B1", "team": "T팀", "join_dt": date(2026, 1, 1), "end_dt": None},
        {"employee_id": "B2", "team": "T팀", "join_dt": date(2026, 5, 20), "end_dt": None},  # W2 수요일 입사
    ])
    clean = types.SimpleNamespace(employees=emp)
    by_week = build_roster_week(clean, _grid()).set_index("week_index")["headcount"]
    assert by_week[1] == 1 and by_week[2] == 2 and by_week[3] == 2


# ── Generic transfer: 탐지 로직이 특정 팀에 특화되지 않았음을 증명 ────────────

def _team_week_fixture(values_by_team: dict[str, list[float]]) -> pd.DataFrame:
    rows = []
    for team, values in values_by_team.items():
        for i, v in enumerate(values):
            rows.append({"team": team, "week_index": i + 1, "overtime_avg": v})
    return pd.DataFrame(rows)


def _ot_params():
    taxonomy = load_yaml(ROOT / "rules" / "issue_taxonomy.yaml")
    ref = taxonomy["reference"]
    return (ref["baseline_weeks"], ref["recent_weeks"],
            taxonomy["signals"]["SUSTAINED_OVERTIME_INCREASE"]["detection"])


def test_generic_transfer_same_pattern_other_team():
    """QA 2팀에 심은 것과 동일한 패턴을 가상의 'X팀'에 적용해도 동일 규칙이 발화한다."""
    baseline_w, recent_w, params = _ot_params()
    pattern = generate_data.PLANTED_OVERTIME["QA 2팀"]        # 패턴 값만 재사용
    normal = [6.0] * 16
    tw = _team_week_fixture({"X팀": pattern, "Y팀": normal})
    hits = detect_sustained_overtime_increase(tw, 16, baseline_w, recent_w, params)
    assert [h["team"] for h in hits] == ["X팀"]


# ── Boundary tests: threshold 경계 동작 ─────────────────────────────────────

@pytest.mark.parametrize("recent,should_fire,label", [
    ([6.1, 6.2, 8.0, 8.4], False, "증가율 19.6% < 20%"),
    ([6.1, 6.2, 8.0, 8.6], True, "증가율 20.4% >= 20%"),
    ([9.0, 8.5, 8.0, 10.0], False, "상승 2주 < 3주 (증가율은 충분)"),
    ([9.0, 8.5, 9.5, 10.0], True, "상승 3주 >= 3주"),
    ([6.5, 7.0, 7.5, 7.9], False, "마지막 주 7.9h < 8.0h (증가율·상승주 충분)"),
    ([6.5, 7.0, 7.5, 8.0], True, "마지막 주 8.0h >= 8.0h"),
])
def test_boundary_sustained_overtime(recent, should_fire, label):
    baseline_w, recent_w, params = _ot_params()
    tw = _team_week_fixture({"Z팀": [6.0] * 12 + recent})
    hits = detect_sustained_overtime_increase(tw, 16, baseline_w, recent_w, params)
    assert bool(hits) == should_fire, label


# ── 제한된 EDA: baseline 비교 / cohort 비교 ──────────────────────────────────

def test_baseline_compare_labels(bundle):
    from analytics.compare_baseline import compare_to_baseline
    hit = compare_to_baseline(bundle.metrics, bundle.taxonomy, "overtime_avg", "QA 2팀")
    assert hit["label"] == "candidate_signal"          # 확정 issue가 아닌 candidate
    quiet = compare_to_baseline(bundle.metrics, bundle.taxonomy, "overtime_avg", "QA 3팀")
    assert quiet["label"] == "no_notable_change"
    bad = compare_to_baseline(bundle.metrics, bundle.taxonomy, "overtime_avg", "없는팀")
    assert "error" in bad and "valid_options" in bad


def test_cohort_rejects_disallowed_axis(bundle):
    from analytics.compare_cohort import ALLOWED_COHORTS, compare_cohort
    r = compare_cohort(bundle.metrics, bundle.taxonomy, "overtime_avg", "employee_id")
    assert "error" in r and r["valid_options"] == ALLOWED_COHORTS


def test_cohort_excludes_small_groups(bundle):
    from analytics.compare_cohort import compare_cohort
    taxonomy = {**bundle.taxonomy,
                "exploratory": {**bundle.taxonomy["exploratory"], "min_cohort_size": 20}}
    r = compare_cohort(bundle.metrics, taxonomy, "overtime_avg", "team")
    assert r["excluded"], "표본 기준 상향 시 제외 그룹이 있어야 함"
    assert all(g["n"] >= 20 for g in r["groups"])
    assert all("표본 부족" in ex["reason"] for ex in r["excluded"])


def test_cohort_labels_are_candidate_only(bundle):
    from analytics.compare_cohort import ALLOWED_COHORTS, compare_cohort
    for cohort in ALLOWED_COHORTS:
        r = compare_cohort(bundle.metrics, bundle.taxonomy, "overtime_avg", cohort)
        assert all(g["label"] in {"candidate_signal", "no_notable_difference"}
                   for g in r["groups"])
        assert "원인" in r["note"] and "판단할 수 없" in r["note"]


# ── 과적합 방지: production 코드는 planted 정보를 모른다 ─────────────────────

def test_production_code_never_references_planted():
    forbidden = ["PLANTED", "QA 2팀", "CS 2팀", "E017", "generate_data"]
    targets = list((ROOT / "analytics").glob("*.py")) \
        + list((ROOT / "tools").glob("*.py")) \
        + list((ROOT / "agent").glob("*.py"))
    if (ROOT / "app.py").exists():
        targets.append(ROOT / "app.py")
    assert targets, "검사 대상 소스가 없음"
    for path in targets:
        src = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in src, f"{path.name}에 planted 참조 '{token}' 발견"
