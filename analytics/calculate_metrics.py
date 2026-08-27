"""주간 지표 계산 — CleanData만 입력받는다.

원칙:
  - headcount는 roster(재직자 명부) 기준이다. 출근 기록 존재 여부는
    headcount의 source of truth가 아니다 (연차/기록 누락이 인원 감소로
    오인되는 것을 방지).
  - 주 그리드와 기준일은 데이터에서 파생한다 (특정 날짜/팀 하드코딩 금지).
  - leave_day_rate = 승인 연차일수 / 재직자 인일수(headcount×5).
    전체 부여 연차 대비 소진을 뜻하는 "연차 사용률/소진율"과 다르므로
    그 표현은 사용하지 않는다. UI 명칭: "연차 사용일 비율".
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from analytics.data_quality import CleanData

WORKDAYS_PER_WEEK = 5

TENURE_GROUPS = ["1년 미만", "1~3년", "3년 이상"]

# tool/UI에서 참조 가능한 팀 단위 지표
TEAM_METRICS = ["overtime_avg", "work_hours_avg", "leave_day_rate", "late_count"]


@dataclass(frozen=True)
class MetricsBundle:
    week_grid: pd.DataFrame     # week_index, week_start, week_end
    roster_week: pd.DataFrame   # team, week_index, headcount
    person_week: pd.DataFrame   # employee_id, team, week_index, days_present,
                                #   work_hours_sum, overtime_sum, late_count, leave_days
    team_week: pd.DataFrame     # team, week_index, headcount, overtime_avg, work_hours_avg,
                                #   leave_days_sum, person_days, leave_day_rate,
                                #   leave_days_per_employee, late_count
    company_week: pd.DataFrame  # week_index, headcount, overtime_avg, leave_day_rate, late_count
    company_day: pd.DataFrame   # date_dt, week_index, present_count, late_count, teams_affected
    employees: pd.DataFrame     # + tenure_group
    reference_date: date        # 데이터 마지막 날짜 (파생)

    @property
    def last_week_index(self) -> int:
        return int(self.week_grid["week_index"].max())

    @property
    def teams(self) -> list[str]:
        return sorted(self.roster_week["team"].unique())


def build_week_grid(clean: CleanData) -> pd.DataFrame:
    dates = clean.attendance_present["date_dt"]
    first_monday = dates.min() - timedelta(days=dates.min().weekday())
    n_weeks = (dates.max() - first_monday).days // 7 + 1
    rows = [{"week_index": i + 1,
             "week_start": first_monday + timedelta(weeks=i),
             "week_end": first_monday + timedelta(weeks=i, days=WORKDAYS_PER_WEEK - 1)}
            for i in range(n_weeks)]
    return pd.DataFrame(rows)


def _week_index_for(dates: pd.Series, grid: pd.DataFrame) -> pd.Series:
    first_monday = grid["week_start"].iloc[0]
    return dates.map(lambda d: (d - first_monday).days // 7 + 1)


def build_roster_week(clean: CleanData, grid: pd.DataFrame) -> pd.DataFrame:
    """주별 재직 headcount: join_date <= week_end AND (end 없음 OR end >= week_start)."""
    rows = []
    emp = clean.employees
    for _, w in grid.iterrows():
        active = emp[(emp["join_dt"] <= w["week_end"])
                     & (emp["end_dt"].isna() | (emp["end_dt"] >= w["week_start"]))]
        for team, cnt in active.groupby("team").size().items():
            rows.append({"team": team, "week_index": int(w["week_index"]), "headcount": int(cnt)})
    return pd.DataFrame(rows)


def build_person_week(clean: CleanData, grid: pd.DataFrame) -> pd.DataFrame:
    team_of = clean.employees.set_index("employee_id")["team"]

    present = clean.attendance_present.copy()
    present["week_index"] = _week_index_for(present["date_dt"], grid)
    agg_p = present.groupby(["employee_id", "week_index"]).agg(
        days_present=("date_dt", "count"),
        late_count=("late_minutes", lambda s: int((s > 0).sum())),
    ).reset_index()

    hours = clean.attendance_hours.copy()
    hours["week_index"] = _week_index_for(hours["date_dt"], grid)
    agg_h = hours.groupby(["employee_id", "week_index"]).agg(
        work_hours_sum=("work_hours", "sum"),
        overtime_sum=("overtime_hours", "sum"),
    ).reset_index()

    lv = clean.leave_records[clean.leave_records["status"] == "승인"].copy()
    lv["week_index"] = _week_index_for(lv["date_dt"], grid)
    agg_l = lv.groupby(["employee_id", "week_index"]).size().rename("leave_days").reset_index()

    pw = agg_p.merge(agg_h, on=["employee_id", "week_index"], how="outer") \
              .merge(agg_l, on=["employee_id", "week_index"], how="outer")
    for col in ["days_present", "late_count", "work_hours_sum", "overtime_sum", "leave_days"]:
        pw[col] = pw[col].fillna(0)
    pw["team"] = pw["employee_id"].map(team_of)
    return pw


def build_team_week(person_week: pd.DataFrame, roster_week: pd.DataFrame) -> pd.DataFrame:
    sums = person_week.groupby(["team", "week_index"]).agg(
        work_hours_sum=("work_hours_sum", "sum"),
        overtime_sum=("overtime_sum", "sum"),
        leave_days_sum=("leave_days", "sum"),
        late_count=("late_count", "sum"),
    ).reset_index()
    tw = roster_week.merge(sums, on=["team", "week_index"], how="left").fillna(0)
    tw["person_days"] = tw["headcount"] * WORKDAYS_PER_WEEK
    tw["overtime_avg"] = tw["overtime_sum"] / tw["headcount"]
    tw["work_hours_avg"] = tw["work_hours_sum"] / tw["headcount"]
    tw["leave_day_rate"] = tw["leave_days_sum"] / tw["person_days"]
    tw["leave_days_per_employee"] = tw["leave_days_sum"] / tw["headcount"]
    return tw.sort_values(["team", "week_index"]).reset_index(drop=True)


def build_company_week(team_week: pd.DataFrame) -> pd.DataFrame:
    cw = team_week.groupby("week_index").agg(
        headcount=("headcount", "sum"),
        work_hours_sum=("work_hours_sum", "sum"),
        overtime_sum=("overtime_sum", "sum"),
        leave_days_sum=("leave_days_sum", "sum"),
        person_days=("person_days", "sum"),
        late_count=("late_count", "sum"),
    ).reset_index()
    cw["overtime_avg"] = cw["overtime_sum"] / cw["headcount"]
    cw["work_hours_avg"] = cw["work_hours_sum"] / cw["headcount"]
    cw["leave_day_rate"] = cw["leave_days_sum"] / cw["person_days"]
    return cw


def build_company_day(clean: CleanData, grid: pd.DataFrame) -> pd.DataFrame:
    present = clean.attendance_present.merge(
        clean.employees[["employee_id", "team"]], on="employee_id")
    late = present[present["late_minutes"] > 0]
    day = present.groupby("date_dt").agg(present_count=("employee_id", "count")).reset_index()
    late_agg = late.groupby("date_dt").agg(
        late_count=("employee_id", "count"),
        teams_affected=("team", "nunique"),
    ).reset_index()
    day = day.merge(late_agg, on="date_dt", how="left").fillna(0)
    day["late_count"] = day["late_count"].astype(int)
    day["teams_affected"] = day["teams_affected"].astype(int)
    day["week_index"] = _week_index_for(day["date_dt"], grid)
    return day


def add_tenure_group(employees: pd.DataFrame, reference_date: date) -> pd.DataFrame:
    emp = employees.copy()

    def group(join_dt: date) -> str:
        years = (reference_date - join_dt).days / 365.25
        if years < 1:
            return TENURE_GROUPS[0]
        if years < 3:
            return TENURE_GROUPS[1]
        return TENURE_GROUPS[2]

    emp["tenure_group"] = emp["join_dt"].map(group)
    return emp


def build_metrics(clean: CleanData) -> MetricsBundle:
    grid = build_week_grid(clean)
    roster = build_roster_week(clean, grid)
    pw = build_person_week(clean, grid)
    tw = build_team_week(pw, roster)
    reference_date = clean.attendance_present["date_dt"].max()
    return MetricsBundle(
        week_grid=grid,
        roster_week=roster,
        person_week=pw,
        team_week=tw,
        company_week=build_company_week(tw),
        company_day=build_company_day(clean, grid),
        employees=add_tenure_group(clean.employees, reference_date),
        reference_date=reference_date,
    )
