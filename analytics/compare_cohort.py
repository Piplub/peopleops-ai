"""Cohort Comparison — 허용된 EDA ② : 허용된 4개 축으로만 그룹 비교.

허용 cohort: team / job_family / tenure_group / job_level (그 외 조합 탐색 금지).
- 표본이 작은 cohort는 제외한다 (min_cohort_size).
- 전사 평균 대비 차이가 기준 미만이면 candidate로 만들지 않는다.
- 결과는 "issue"가 아니라 candidate 라벨로만 표현하며, 인과 해석을 하지 않는다.
"""
from __future__ import annotations

import pandas as pd

from analytics.calculate_metrics import MetricsBundle
from analytics.detect_signals import _window

ALLOWED_COHORTS = ["team", "job_family", "tenure_group", "job_level"]

# person-week 단위 값 정의 (1인 주당 기준)
_PERSON_WEEK_VALUE = {
    "overtime_avg": ("overtime_sum", "주당 초과근무(h/인)"),
    "work_hours_avg": ("work_hours_sum", "주당 근무시간(h/인)"),
    "leave_day_rate": ("leave_days", "주당 연차 사용일(일/인)"),
    "late_count": ("late_count", "주당 지각 횟수(회/인)"),
}


def compare_cohort(metrics: MetricsBundle, taxonomy: dict,
                   metric: str, cohort: str) -> dict:
    if cohort not in ALLOWED_COHORTS:
        return {"error": f"허용되지 않는 cohort 축: {cohort}",
                "valid_options": ALLOWED_COHORTS}
    if metric not in _PERSON_WEEK_VALUE:
        return {"error": f"지원하지 않는 metric: {metric}",
                "valid_options": list(_PERSON_WEEK_VALUE)}

    ref = taxonomy["reference"]
    exp = taxonomy.get("exploratory", {})
    min_size = exp.get("min_cohort_size", 5)
    min_diff = exp.get("min_cohort_diff_pct", 0.30)
    _, recent = _window(metrics.last_week_index, ref["recent_weeks"], ref["baseline_weeks"])

    col, value_label = _PERSON_WEEK_VALUE[metric]
    pw = metrics.person_week
    pw = pw[pw["week_index"].isin(recent)]
    emp_cols = ["employee_id", "job_family", "tenure_group", "job_level"]
    pw = pw.merge(metrics.employees[emp_cols], on="employee_id", how="left")

    company_avg = float(pw[col].mean())
    groups, excluded = [], []
    for name, g in pw.groupby(cohort):
        n = int(g["employee_id"].nunique())
        if n < min_size:
            excluded.append({"group": str(name), "n": n,
                             "reason": f"표본 부족 (n<{min_size})"})
            continue
        avg = float(g[col].mean())
        diff_pct = (avg / company_avg - 1) if company_avg else 0.0
        groups.append({
            "group": str(name), "n": n, "avg": round(avg, 3),
            "diff_vs_company_pct": round(diff_pct * 100, 1),
            "label": "candidate_signal" if abs(diff_pct) >= min_diff else "no_notable_difference",
        })
    groups.sort(key=lambda x: -abs(x["diff_vs_company_pct"]))

    return {
        "metric": metric,
        "value_definition": value_label,
        "cohort": cohort,
        "period": f"W{recent[0]}~W{recent[-1]} (최근 {len(recent)}주)",
        "company_avg": round(company_avg, 3),
        "groups": groups,
        "excluded": excluded,
        "note": ("candidate_signal은 확정된 문제가 아니라 추가 확인 후보입니다. "
                 "그룹 간 차이만으로 원인이나 인과관계를 판단할 수 없습니다."),
    }
