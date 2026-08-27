"""Synthetic HR data generator for PeopleOps AI.

본 스크립트가 생성하는 직원 정보, 조직 정보, 근태/휴가 기록은 전부
시스템 동작 검증을 위한 Synthetic Data이며 실제 인물·조직과 무관합니다.

이 파일은 planted pattern 상수(PLANTED_*)의 유일한 정의처다.
production 분석 코드(analytics/, tools/, agent/)는 이 모듈을 절대 import하지
않으며, 오직 generator 자신과 tests만 참조할 수 있다.

Usage:
    python generate_data.py            # data/ 에 CSV 4종 생성
    python generate_data.py --check    # 재생성본과 커밋본 byte 비교 (drift 검증)
"""
from __future__ import annotations

import argparse
import csv
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import numpy as np

SEED = 20260828
REFERENCE_DATE = date(2026, 8, 28)   # 데이터 마지막 금요일. date.today() 사용 금지.
W1_MONDAY = date(2026, 5, 11)        # W1 월요일
NUM_WEEKS = 16                       # W1-W12 baseline, W13-W16 recent (8월 4주)

# (team, size) — 순서 고정. E001부터 팀 순서대로 부여된다.
TEAMS = [
    ("QA 1팀", 14),      # 정상 + DQ plant
    ("QA 2팀", 14),      # Pattern A: 지속적 초과근무 증가 + 연차 사용일 비율 감소 + 인원 14→13
    ("QA 3팀", 13),      # 정상 + DQ plant
    ("QA 4팀", 12),      # Pattern B: 1주 spike 후 정상화 (HIGH 금지)
    ("CS 1팀", 12),      # 정상 + DQ plant
    ("CS 2팀", 12),      # 만성적 고강도 초과근무 (증가 추세 아님)
    ("운영지원팀", 8),    # 정상 + DQ plant
    ("인사총무팀", 7),    # 정상 + DQ plant (연차-출근 충돌)
    ("개발지원팀", 8),    # 정상 + leave balance 불일치 plant
]
JOB_FAMILY = {"QA": "QA", "CS": "CS"}  # 그 외 팀은 "지원"

LEAVER_ID = "E017"                   # QA 2팀 소속. end_date로 roster에서 제외된다.
LEAVER_END_DATE = date(2026, 8, 16)  # 일요일. 마지막 출근일은 2026-08-14(금, W14).

# 팀 주별 평균 초과근무 목표 (h/인/주). 16개 리터럴 — 우연이 아니라 설계다.
PLANTED_OVERTIME = {
    # baseline 평균 6.30, W12=6.3은 rising-week 계산(W12→W13)의 기준점
    "QA 2팀": [6.1, 6.5, 6.0, 6.4, 6.2, 6.6, 6.3, 6.1, 6.5, 6.2, 6.4, 6.3,
               6.2, 7.1, 9.4, 12.8],       # recent 평균 8.875 = baseline 대비 +40.9%
    # baseline 평균 5.80. recent +25.9%로 pct 기준(20%)은 넘지만
    # rising=2(<3), 마지막주 5.8(<8.0)로 sustained 규칙 미충족 → HIGH 금지 검증용
    "QA 4팀": [5.8, 5.7, 5.9, 5.8, 5.7, 5.8, 5.9, 5.8, 5.7, 5.9, 5.8, 5.8,
               5.9, 11.5, 6.0, 5.8],
    # 전 구간 9.0 이상 평탄 → SUSTAINED_HIGH_OVERTIME만 발화 (증가 추세 없음)
    "CS 2팀": [9.5, 9.8, 9.3, 9.6, 9.9, 9.4, 9.7, 9.5, 9.6, 9.8, 9.3, 9.6,
               9.7, 9.5, 9.8, 9.6],
}
# 정상팀 주별 목표: 팀 중심(5.4~6.8) ± 0.5h — 우연히 +20% 증가나 8.0h 도달이
# 불가능한 guardband. 마지막주 최대 7.3h < min_last_week_hours(8.0).
NORMAL_OT_CENTER_RANGE = (5.4, 6.8)
NORMAL_OT_WOBBLE = 0.5

# QA 2팀 주별 팀 연차 사용일수. baseline 71일/840인일=8.45%, recent 9일/270인일=3.33%
PLANTED_LEAVE_QA2 = [6, 6, 5, 7, 6, 6, 5, 6, 7, 6, 5, 6,
                     3, 2, 2, 2]

# Pattern C: 전사 지각 급증일 (화요일). 평상시 일 3~5명 → 이날 27명, 9개 팀 전체.
LATENESS_SPIKE_DATE = date(2026, 8, 11)
LATENESS_SPIKE_PER_TEAM = 3          # 9개 팀 × 3명 = 27명

# Pattern D: Data Quality plants. 전부 정상팀에만 — planted signal 계산 비오염.
# 아래 employee들은 임의 연차 배정에서 제외되어 해당 날짜 출근이 보장된다.
PLANTED_DQ = {
    "ATT_MISSING_CHECKOUT": [("E001", date(2026, 8, 5)),    # QA 1팀, W13 수
                             ("E054", date(2026, 8, 12)),   # CS 1팀, W14 수
                             ("E078", date(2026, 8, 19))],  # 운영지원팀, W15 수
    "ATT_IMPLAUSIBLE_HOURS": [("E055", date(2026, 8, 13)),  # CS 1팀: work_hours 23.5
                              ("E029", date(2026, 8, 20))], # QA 3팀: check_out 08:02 < check_in
    "ATT_LEAVE_CONFLICT": [("E086", date(2026, 8, 6))],     # 인사총무팀: 승인 연차일 출근 기록
    "ATT_DUPLICATE": [("E002", date(2026, 8, 4)),           # QA 1팀
                      ("E056", date(2026, 8, 10)),          # CS 1팀
                      ("E079", date(2026, 8, 18)),          # 운영지원팀
                      ("E094", date(2026, 8, 25))],         # 개발지원팀
}
LEAVE_BALANCE_MISMATCH_EMPLOYEE = "E093"  # 개발지원팀: used_leave가 기록보다 1 큼 (WARN)

# 연차 배정 제외 대상: DQ plant 대상(해당 날짜 출근 보장) + 퇴사자
_LEAVE_EXCLUDED = {LEAVER_ID} | {
    emp for pairs in PLANTED_DQ.values() for emp, _ in pairs
}

WORK_START_MIN = 9 * 60              # 09:00
LUNCH_HOURS = 1.0                    # 소정근로 8h + 점심 1h


def week_grid() -> list[tuple[int, date, date]]:
    """[(week_index 1..16, 월요일, 금요일)]"""
    return [(i + 1, W1_MONDAY + timedelta(weeks=i), W1_MONDAY + timedelta(weeks=i, days=4))
            for i in range(NUM_WEEKS)]


def _workdays(monday: date) -> list[date]:
    return [monday + timedelta(days=d) for d in range(5)]


def _fmt_time(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _build_employees(rng: np.random.Generator) -> list[dict]:
    employees = []
    eid = 0
    for team, size in TEAMS:
        prefix = team.split(" ")[0]
        family = JOB_FAMILY.get(prefix, "지원")
        for _ in range(size):
            eid += 1
            employees.append({"employee_id": f"E{eid:03d}", "team": team, "job_family": family})

    n = len(employees)
    # job_level 고정 quota 40/25/20/15
    levels = ["사원"] * 40 + ["주임"] * 25 + ["대리"] * 20 + ["과장"] * 15
    levels = list(rng.permutation(levels))
    # 재직기간 quota: 1년 미만 8명 / 1~3년 20명 / 3년 이상 72명 (tenure cohort 확보)
    buckets = ["recent"] * 8 + ["mid"] * 20 + ["old"] * 72
    buckets = list(rng.permutation(buckets))
    bucket_range = {  # join_date 구간 (전원 W1 이전 입사)
        "recent": (date(2025, 9, 1), date(2026, 4, 30)),
        "mid": (date(2023, 9, 1), date(2025, 8, 27)),
        "old": (date(2016, 1, 1), date(2023, 8, 31)),
    }
    types = ["정규직"] * 85 + ["계약직"] * 15
    types = list(rng.permutation(types))

    for i, emp in enumerate(employees):
        lo, hi = bucket_range[buckets[i]]
        emp["join_date"] = (lo + timedelta(days=int(rng.integers(0, (hi - lo).days + 1)))).isoformat()
        emp["job_level"] = levels[i]
        emp["employment_type"] = types[i]
        emp["end_date"] = LEAVER_END_DATE.isoformat() if emp["employee_id"] == LEAVER_ID else ""
    return employees


def _roster_for_week(employees: list[dict], week_start: date, week_end: date) -> list[dict]:
    """주별 재직자: join_date <= week_end AND (end_date 없음 OR end_date >= week_start)"""
    out = []
    for e in employees:
        if date.fromisoformat(e["join_date"]) > week_end:
            continue
        if e["end_date"] and date.fromisoformat(e["end_date"]) < week_start:
            continue
        out.append(e)
    return out


def _build_leave_plan(rng: np.random.Generator, employees: list[dict]) -> dict[str, set[date]]:
    """직원별 연차일 집합. 팀·주별 연차일수를 정하고 서로 다른 구성원에게 1일씩 배정
    (개인당 주 최대 1일 → 연속 결근으로 인한 오해 소지 원천 차단)."""
    by_team: dict[str, list[str]] = {}
    for e in employees:
        by_team.setdefault(e["team"], []).append(e["employee_id"])

    leave: dict[str, set[date]] = {e["employee_id"]: set() for e in employees}
    grid = week_grid()

    for team, size in TEAMS:
        eligible = [m for m in by_team[team] if m not in _LEAVE_EXCLUDED]
        if team == "QA 2팀":
            weekly_counts = list(PLANTED_LEAVE_QA2)
        else:
            # baseline 주별 인일의 5~10% 수준, recent는 baseline 평균의 0.85~1.15배
            # → recent/baseline 비율이 0.5 근처로 떨어질 수 없음 (LOW_LEAVE 오탐 방지)
            center = rng.uniform(0.05, 0.10) * size * 5
            base = [max(1, int(round(center + rng.uniform(-1.5, 1.5)))) for _ in range(12)]
            base_mean = sum(base) / 12
            recent = [max(1, int(round(base_mean * rng.uniform(0.85, 1.15)))) for _ in range(4)]
            weekly_counts = base + recent

        for (widx, monday, _), count in zip(grid, weekly_counts):
            count = min(count, len(eligible))
            picked = rng.choice(eligible, size=count, replace=False)
            days = _workdays(monday)
            for emp in picked:
                leave[emp].add(days[int(rng.integers(0, 5))])

    # DQ plant: E086의 승인 연차일(출근 기록과 충돌시킬 날짜)을 명시적으로 추가
    for emp, d in PLANTED_DQ["ATT_LEAVE_CONFLICT"]:
        leave[emp].add(d)
    return leave


def _build_lateness_plan(rng: np.random.Generator, employees: list[dict],
                         present: dict[date, dict[str, list[str]]]) -> dict[tuple[str, date], int]:
    """(employee_id, date) -> late_minutes. 평상시 일 3~5명, spike일은 팀당 3명씩 전 팀."""
    late: dict[tuple[str, date], int] = {}
    for d in sorted(present.keys()):
        teams_present = present[d]
        if d == LATENESS_SPIKE_DATE:
            for team, _ in TEAMS:
                members = teams_present.get(team, [])
                picked = rng.choice(members, size=min(LATENESS_SPIKE_PER_TEAM, len(members)),
                                    replace=False)
                for emp in picked:
                    late[(emp, d)] = int(rng.integers(15, 46))
        else:
            all_present = [m for members in teams_present.values() for m in members]
            n_late = int(rng.integers(3, 6))
            picked = rng.choice(all_present, size=n_late, replace=False)
            for emp in picked:
                late[(emp, d)] = int(rng.integers(5, 21))
    return late


def _build_attendance(rng: np.random.Generator, employees: list[dict],
                      leave: dict[str, set[date]]) -> list[dict]:
    grid = week_grid()
    by_team: dict[str, list[dict]] = {}
    for e in employees:
        by_team.setdefault(e["team"], []).append(e)

    # 1) 출근 캘린더: 팀·주별 roster에서 연차일 제외
    #    present[date][team] = [employee_id...]
    present: dict[date, dict[str, list[str]]] = {}
    present_days: dict[tuple[str, int], list[date]] = {}   # (emp, week_idx) -> 출근일
    for widx, monday, friday in grid:
        for team, _ in TEAMS:
            roster = _roster_for_week(by_team[team], monday, friday)
            for e in roster:
                emp = e["employee_id"]
                days = [d for d in _workdays(monday) if d not in leave[emp]]
                present_days[(emp, widx)] = days
                for d in days:
                    present.setdefault(d, {}).setdefault(team, []).append(emp)

    # 2) 지각 계획 (초과근무와 독립: check_out이 check_in에 연동되므로 OT 비오염)
    late_plan = _build_lateness_plan(rng, employees, present)

    # 3) 팀·주별 초과근무: 목표 T에 정확히 rescale 후 출근일에 분(minute) 단위 분배
    rows: list[dict] = []
    for widx, monday, friday in grid:
        for team, _ in TEAMS:
            roster = _roster_for_week(by_team[team], monday, friday)
            if not roster:
                continue
            if team in PLANTED_OVERTIME:
                target = PLANTED_OVERTIME[team][widx - 1]
            else:
                # 팀 중심은 팀명 정렬 순서로 항상 같은 draw를 받도록 최초 1회 캐시
                target = None
            if target is None:
                target = _normal_target(rng, team, widx)

            member_ids = [e["employee_id"] for e in roster]
            raw = np.clip(rng.normal(target, 1.2, size=len(member_ids)),
                          max(0.3, target - 3.0), target + 3.0)
            scale = target * len(member_ids) / raw.sum()
            weekly_minutes = np.rint(raw * scale * 60).astype(int)

            for emp, ot_min in zip(member_ids, weekly_minutes):
                days = present_days[(emp, widx)]
                if not days:
                    continue
                weights = rng.uniform(0.8, 1.2, size=len(days))
                shares = weights / weights.sum()
                daily = [int(round(ot_min * s)) for s in shares[:-1]]
                daily.append(max(0, int(ot_min) - sum(daily)))
                for d, o in zip(days, daily):
                    lm = late_plan.get((emp, d), 0)
                    if lm:
                        check_in = WORK_START_MIN + lm
                    else:
                        check_in = WORK_START_MIN - int(rng.integers(0, 13))  # 08:48~09:00
                    check_out = check_in + int((8 + LUNCH_HOURS) * 60) + o
                    rows.append({
                        "employee_id": emp,
                        "date": d.isoformat(),
                        "check_in": _fmt_time(check_in),
                        "check_out": _fmt_time(check_out),
                        "work_hours": f"{8 + o / 60:.2f}",
                        "overtime_hours": f"{o / 60:.2f}",
                        "late_minutes": str(lm),
                    })
    return rows


_normal_center_cache: dict[str, float] = {}


def _normal_target(rng: np.random.Generator, team: str, widx: int) -> float:
    if team not in _normal_center_cache:
        _normal_center_cache[team] = rng.uniform(*NORMAL_OT_CENTER_RANGE)
    return _normal_center_cache[team] + rng.uniform(-NORMAL_OT_WOBBLE, NORMAL_OT_WOBBLE)


def _inject_dq_plants(rows: list[dict], leave: dict[str, set[date]]) -> list[dict]:
    index = {(r["employee_id"], r["date"]): r for r in rows}

    for emp, d in PLANTED_DQ["ATT_MISSING_CHECKOUT"]:
        row = index[(emp, d.isoformat())]
        row["check_out"] = ""
        row["work_hours"] = ""

    emp, d = PLANTED_DQ["ATT_IMPLAUSIBLE_HOURS"][0]        # 비정상적으로 긴 근무시간
    index[(emp, d.isoformat())]["work_hours"] = "23.50"
    emp, d = PLANTED_DQ["ATT_IMPLAUSIBLE_HOURS"][1]        # 퇴근 < 출근 (음수 근무시간)
    index[(emp, d.isoformat())]["check_out"] = "08:02"

    for emp, d in PLANTED_DQ["ATT_LEAVE_CONFLICT"]:        # 승인 연차일에 출근 기록
        assert d in leave[emp]
        rows.append({
            "employee_id": emp, "date": d.isoformat(),
            "check_in": "08:55", "check_out": "19:00",
            "work_hours": "9.08", "overtime_hours": "1.08", "late_minutes": "0",
        })

    for emp, d in PLANTED_DQ["ATT_DUPLICATE"]:             # 완전 중복 행
        rows.append(dict(index[(emp, d.isoformat())]))
    return rows


def _build_leave_tables(employees: list[dict], leave: dict[str, set[date]]) -> tuple[list, list]:
    records = []
    for e in employees:
        for d in sorted(leave[e["employee_id"]]):
            records.append({"employee_id": e["employee_id"], "date": d.isoformat(),
                            "leave_type": "연차", "status": "승인"})
    summary = []
    for e in employees:
        years = (REFERENCE_DATE - date.fromisoformat(e["join_date"])).days / 365.25
        annual = 15 if years < 3 else (16 if years < 6 else 17)
        used = len(leave[e["employee_id"]])
        if e["employee_id"] == LEAVE_BALANCE_MISMATCH_EMPLOYEE:
            used += 1   # 의도적 불일치 → LEAVE_BALANCE_MISMATCH (WARN)
        summary.append({"employee_id": e["employee_id"], "annual_leave": str(annual),
                        "used_leave": str(used), "remaining_leave": str(annual - used)})
    return records, summary


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def generate(out_dir: Path, seed: int = SEED) -> None:
    """4개 CSV를 out_dir에 생성한다. 같은 seed면 byte 단위로 동일하다."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    _normal_center_cache.clear()
    rng = np.random.default_rng(seed)

    employees = _build_employees(rng)
    leave = _build_leave_plan(rng, employees)
    attendance = _build_attendance(rng, employees, leave)
    attendance = _inject_dq_plants(attendance, leave)
    attendance.sort(key=lambda r: (r["date"], r["employee_id"]))
    leave_records, leave_summary = _build_leave_tables(employees, leave)

    _write_csv(out_dir / "employees.csv", employees,
               ["employee_id", "team", "job_family", "job_level",
                "join_date", "employment_type", "end_date"])
    _write_csv(out_dir / "attendance.csv", attendance,
               ["employee_id", "date", "check_in", "check_out",
                "work_hours", "overtime_hours", "late_minutes"])
    _write_csv(out_dir / "leave_records.csv", leave_records,
               ["employee_id", "date", "leave_type", "status"])
    _write_csv(out_dir / "leave.csv", leave_summary,
               ["employee_id", "annual_leave", "used_leave", "remaining_leave"])


def check(data_dir: Path) -> bool:
    """커밋된 CSV와 재생성본의 byte 일치 여부."""
    files = ["employees.csv", "attendance.csv", "leave_records.csv", "leave.csv"]
    with tempfile.TemporaryDirectory() as tmp:
        generate(Path(tmp))
        ok = True
        for name in files:
            committed = (Path(data_dir) / name)
            if not committed.exists():
                print(f"MISSING: {name}")
                ok = False
                continue
            if committed.read_bytes() != (Path(tmp) / name).read_bytes():
                print(f"DRIFT: {name} 이 재생성본과 다릅니다")
                ok = False
        return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="데이터를 다시 만들지 않고 커밋본과의 drift만 검사")
    parser.add_argument("--out", default="data", help="출력 디렉토리 (기본 data/)")
    args = parser.parse_args()

    if args.check:
        if check(Path(args.out)):
            print("OK: 커밋된 데이터가 재생성본과 일치합니다")
            return 0
        return 1

    generate(Path(args.out))
    print(f"생성 완료: {args.out}/employees.csv, attendance.csv, leave_records.csv, leave.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
