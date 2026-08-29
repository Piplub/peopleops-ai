"""Agent용 분석 tool 어댑터 — LLM이 보는 유일한 수치 창구.

모든 함수는 JSON 직렬화 가능한 dict를 반환한다. 수치는 전부 Python 파이프라인이
계산한 값이며, LLM은 이 값을 표현만 한다. 잘못된 입력은 예외 대신
{"error": ..., "valid_options": [...]} 형태로 돌려 LLM이 스스로 교정하게 한다.
"""
from __future__ import annotations

from analytics import compare_baseline, compare_cohort as compare_cohort_mod
from analytics.calculate_metrics import TEAM_METRICS
from analytics.pipeline import get_bundle


def validate_hr_data() -> dict:
    """Data Quality Gate 결과 리포트."""
    bundle = get_bundle()
    report = bundle.clean.dq_report.to_dict()
    report["note"] = ("데이터 품질 문제로 표시된 기록은 신호 계산에서 제외되거나 "
                     "경고 처리되었습니다. 데이터 오류를 HR 리스크로 해석하지 마십시오.")
    return report


def scan_hr_signals() -> dict:
    """전체 운영 신호 스캔 결과 (검토 우선순위 순 정렬)."""
    bundle = get_bundle()
    grid = bundle.metrics.week_grid
    ref = bundle.taxonomy["reference"]
    recent_weeks, baseline_weeks = ref["recent_weeks"], ref["baseline_weeks"]
    if len(grid) < baseline_weeks + recent_weeks:
        # 구간을 잘라서 정상인 척 답하지 않는다 — 틀린 기간을 반환하는 것보다 낫다.
        return {"error": (f"관측 구간이 부족해 비교(이전 {baseline_weeks}주 vs 최근 "
                          f"{recent_weeks}주)를 산출할 수 없습니다."),
                "weeks_available": int(len(grid))}
    recent_start = grid.iloc[-recent_weeks]["week_start"]
    return {
        "reference_period": {
            "data_start": grid.iloc[0]["week_start"].isoformat(),
            "data_end": grid.iloc[-1]["week_end"].isoformat(),
            "recent_window_start": recent_start.isoformat(),
        },
        "priority_note": ("priority는 위험도가 아니라 HR 검토 우선순위입니다: "
                          "HIGH=우선 확인, ATTENTION=확인 권장, CANDIDATE=탐색 신호, "
                          "DATA_QUALITY=데이터 검증 필요"),
        "signals": [s.to_dict() for s in bundle.signals],
        "teams_with_no_signal": bundle.teams_with_no_signal,
        "dq_summary": {
            "issue_count": len(bundle.clean.dq_report.issues),
            "counts": bundle.clean.dq_report.counts,
        },
    }


def analyze_team(team: str) -> dict:
    """특정 팀의 16주 지표 시계열 + 해당 팀에 발화한 신호."""
    bundle = get_bundle()
    metrics = bundle.metrics
    if team not in metrics.teams:
        return {"error": f"존재하지 않는 팀: {team}", "valid_options": metrics.teams}

    tw = metrics.team_week
    rows = tw[tw["team"] == team].sort_values("week_index")
    grid = metrics.week_grid.set_index("week_index")
    weekly = [{
        "week_index": int(r["week_index"]),
        "week_start": grid.loc[int(r["week_index"]), "week_start"].isoformat(),
        "headcount": int(r["headcount"]),
        "overtime_avg": round(float(r["overtime_avg"]), 2),
        "work_hours_avg": round(float(r["work_hours_avg"]), 2),
        "leave_day_rate": round(float(r["leave_day_rate"]), 4),
        "late_count": int(r["late_count"]),
    } for _, r in rows.iterrows()]

    team_ids = set(metrics.employees.loc[metrics.employees["team"] == team, "employee_id"])
    dq_issues = [i.to_dict() for i in bundle.clean.dq_report.issues_for(team_ids)]
    # DQ 언급 시 "탐지된 오류 없음"과 "원천 오류 완전 배제 불가"를 구분해 서술하기 위한 상태 문구
    if dq_issues:
        dq_status_ko = (f"Data Quality Gate에서 이 팀 기록의 품질 이슈 {len(dq_issues)}건이 "
                        f"탐지되어 집계에서 제외 또는 경고 처리되었습니다.")
    else:
        dq_status_ko = ("Data Quality Gate에서 이 팀 기록의 오류는 탐지되지 않았습니다. "
                        "(원천 데이터 오류의 완전한 배제를 의미하지는 않습니다)")

    return {
        "dq_status_ko": dq_status_ko,
        "team": team,
        "weekly_metrics": weekly,
        "metric_definitions": {
            "overtime_avg": "sum(overtime_hours) / 재직 headcount (주별, 시간)",
            "leave_day_rate": "승인 연차일수 / (재직 headcount × 5) — 연차 사용일 비율",
            "headcount": "재직자 명부 기준 (출근 기록 존재 여부와 무관)",
        },
        "signals": [s.to_dict() for s in bundle.signals if s.target == team],
        "dq_issues": dq_issues,
        "note": ("이 지표들은 관찰된 사실이며, 팀 상태나 원인에 대한 판단이 아닙니다."),
    }


def compare_to_baseline(metric: str, segment: str | None = None) -> dict:
    """metric의 최근 4주를 이전 12주 baseline과 비교 (segment=None이면 전사)."""
    bundle = get_bundle()
    return compare_baseline.compare_to_baseline(bundle.metrics, bundle.taxonomy,
                                                metric, segment)


def compare_cohort(metric: str, cohort: str) -> dict:
    """허용된 cohort 축(team/job_family/tenure_group/job_level)으로 그룹 간 비교."""
    bundle = get_bundle()
    return compare_cohort_mod.compare_cohort(bundle.metrics, bundle.taxonomy,
                                             metric, cohort)


def valid_metrics() -> list[str]:
    return list(TEAM_METRICS)
