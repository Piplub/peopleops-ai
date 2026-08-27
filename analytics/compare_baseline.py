"""Change/Trend Detection — 허용된 EDA ① : 최근 4주 vs 이전 12주 baseline.

결과는 절대 "issue"라고 부르지 않는다. 의미 있는 변화면 "candidate_signal",
아니면 "no_notable_change"로만 라벨링한다. 인과 해석은 하지 않는다.
"""
from __future__ import annotations

import pandas as pd

from analytics.calculate_metrics import MetricsBundle, TEAM_METRICS
from analytics.detect_signals import _window


def compare_to_baseline(metrics: MetricsBundle, taxonomy: dict,
                        metric: str, segment: str | None = None) -> dict:
    """metric의 최근 4주 평균을 이전 12주 baseline과 비교한다.

    segment: 팀 이름 또는 None(전사).
    """
    if metric not in TEAM_METRICS:
        return {"error": f"지원하지 않는 metric: {metric}", "valid_options": TEAM_METRICS}
    if segment is not None and segment not in metrics.teams:
        return {"error": f"존재하지 않는 팀: {segment}", "valid_options": metrics.teams}

    ref = taxonomy["reference"]
    exp = taxonomy.get("exploratory", {})
    min_change_pct = exp.get("min_change_pct", 0.15)
    baseline, recent = _window(metrics.last_week_index,
                               ref["recent_weeks"], ref["baseline_weeks"])

    if segment is None:
        frame = metrics.company_week.set_index("week_index")
        scope = "전사"
    else:
        tw = metrics.team_week
        frame = tw[tw["team"] == segment].set_index("week_index")
        scope = segment

    if not all(w in frame.index for w in baseline + recent):
        return {"error": f"{scope}의 관측 구간이 부족해 baseline 비교를 할 수 없습니다."}

    baseline_avg = float(frame.loc[baseline, metric].mean())
    recent_avg = float(frame.loc[recent, metric].mean())
    diff_abs = recent_avg - baseline_avg
    diff_pct = (recent_avg / baseline_avg - 1) if baseline_avg else None
    notable = diff_pct is not None and abs(diff_pct) >= min_change_pct

    grid = metrics.week_grid.set_index("week_index")
    return {
        "metric": metric,
        "segment": scope,
        "baseline_period": f"W{baseline[0]}~W{baseline[-1]}",
        "recent_period": f"W{recent[0]}~W{recent[-1]}",
        "baseline_avg": round(baseline_avg, 3),
        "recent_avg": round(recent_avg, 3),
        "recent_weeks": [
            {"week_index": w,
             "week_start": grid.loc[w, "week_start"].isoformat(),
             "value": round(float(frame.loc[w, metric]), 3)}
            for w in recent
        ],
        "diff_abs": round(diff_abs, 3),
        "diff_pct": round(diff_pct * 100, 1) if diff_pct is not None else None,
        "label": "candidate_signal" if notable else "no_notable_change",
        "note": ("baseline 대비 변화가 관찰되었습니다. 원인은 현재 데이터만으로 판단할 수 없습니다."
                 if notable else "baseline 대비 주목할 만한 변화가 없습니다."),
    }
