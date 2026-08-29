"""Data Quality Gate — 모든 HR 분석보다 먼저 실행된다.

데이터 오류를 HR 리스크로 오탐하지 않기 위해, 문제 record를 식별해
하위 분석에서 제외(또는 경고)하고 그 사실을 DQReport로 남긴다.

하위 모듈(metrics/signal detection)은 raw CSV를 직접 읽지 않고
이 모듈이 반환하는 CleanData만 입력받는다. 제외 규칙:
  - dq_drop=True         → 존재 자체를 집계에서 제외 (중복·미등록·충돌 등)
  - dq_exclude_hours=True → 출근(presence)으로는 인정하되 근무시간 집계에서만 제외
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

# 하루 근무시간이 이 값을 넘으면 기록 오류로 간주한다 (synthetic demo 기준)
MAX_PLAUSIBLE_HOURS = 16.0
# 기록된 work_hours와 (check_out - check_in - 점심 1h) 재계산값의 허용 오차
RECOMPUTE_TOLERANCE_HOURS = 0.25
LUNCH_HOURS = 1.0

SEVERITY_EXCLUDE_ROW = "EXCLUDE_ROW"
SEVERITY_EXCLUDE_HOURS = "EXCLUDE_HOURS"
SEVERITY_WARN = "WARN"


@dataclass(frozen=True)
class DQIssue:
    check: str
    severity: str
    employee_id: str | None
    date: str | None
    detail_ko: str

    def to_dict(self) -> dict:
        return {"check": self.check, "severity": self.severity,
                "employee_id": self.employee_id, "date": self.date,
                "detail_ko": self.detail_ko}


@dataclass(frozen=True)
class DQReport:
    issues: list[DQIssue]
    total_attendance_rows: int

    @property
    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for i in self.issues:
            out[i.check] = out.get(i.check, 0) + 1
        return out

    @property
    def excluded_row_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == SEVERITY_EXCLUDE_ROW)

    @property
    def excluded_hours_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == SEVERITY_EXCLUDE_HOURS)

    def issues_for(self, employee_ids: set[str]) -> list[DQIssue]:
        return [i for i in self.issues if i.employee_id in employee_ids]

    def to_dict(self) -> dict:
        return {
            "total_attendance_rows": self.total_attendance_rows,
            "issue_count": len(self.issues),
            "counts": self.counts,
            "excluded_row_count": self.excluded_row_count,
            "excluded_hours_count": self.excluded_hours_count,
            "issues": [i.to_dict() for i in self.issues],
        }


@dataclass(frozen=True)
class CleanData:
    """DQ Gate를 통과한 데이터. 하위 분석 모듈의 유일한 입력."""
    employees: pd.DataFrame      # + join_dt / end_dt (date 타입)
    attendance: pd.DataFrame     # + date_dt, dq_drop, dq_exclude_hours
    leave: pd.DataFrame
    leave_records: pd.DataFrame  # + date_dt
    dq_report: DQReport = field(compare=False)

    @property
    def attendance_present(self) -> pd.DataFrame:
        """존재(출근) 집계용: 중복·미등록 등 drop 대상만 제외."""
        return self.attendance[~self.attendance["dq_drop"]]

    @property
    def attendance_hours(self) -> pd.DataFrame:
        """근무시간 집계용: drop 대상 + 시간 신뢰 불가 기록 제외."""
        att = self.attendance
        return att[~att["dq_drop"] & ~att["dq_exclude_hours"]]


def _parse_hhmm(value) -> int | None:
    if not isinstance(value, str) or ":" not in value:
        return None
    h, m = value.split(":", 1)
    try:
        return int(h) * 60 + int(m)
    except ValueError:
        return None


def _load(data_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    read = lambda name: pd.read_csv(data_dir / name, encoding="utf-8-sig", dtype=str)
    employees = read("employees.csv")
    attendance = read("attendance.csv")
    leave = read("leave.csv")
    leave_records = read("leave_records.csv")

    employees["join_dt"] = pd.to_datetime(employees["join_date"], format="%Y-%m-%d", errors="coerce").dt.date
    # 잘못된 퇴사일에 fromisoformat이 던지면 게이트 자신이 죽는다 — coerce 후 이슈로 남긴다
    employees["end_dt"] = pd.to_datetime(
        employees["end_date"], format="%Y-%m-%d", errors="coerce").dt.date
    employees["end_dt"] = employees["end_dt"].where(employees["end_dt"].notna(), None)

    # errors="coerce": 파싱 불가 날짜는 NaT — 게이트가 잡아 제외해야 할 대상이지
    # 게이트 자신이 죽을 이유가 아니다 (DQ Gate는 손상 입력의 방어선이다).
    attendance["date_dt"] = pd.to_datetime(attendance["date"], format="%Y-%m-%d", errors="coerce").dt.date
    attendance["work_hours"] = pd.to_numeric(attendance["work_hours"], errors="coerce")
    attendance["overtime_hours"] = pd.to_numeric(attendance["overtime_hours"], errors="coerce")
    attendance["late_minutes"] = pd.to_numeric(attendance["late_minutes"], errors="coerce").fillna(0).astype(int)

    leave["annual_leave"] = pd.to_numeric(leave["annual_leave"], errors="coerce")
    leave["used_leave"] = pd.to_numeric(leave["used_leave"], errors="coerce")
    leave["remaining_leave"] = pd.to_numeric(leave["remaining_leave"], errors="coerce")
    leave_records["date_dt"] = pd.to_datetime(leave_records["date"], format="%Y-%m-%d", errors="coerce").dt.date
    return employees, attendance, leave, leave_records


def run_data_quality_gate(data_dir: str | Path) -> CleanData:
    employees, att, leave, leave_records = _load(Path(data_dir))
    issues: list[DQIssue] = []
    n = len(att)
    drop = pd.Series(False, index=att.index)
    exclude_hours = pd.Series(False, index=att.index)

    def flag(mask: pd.Series, check: str, severity: str, detail_fn) -> pd.Series:
        for idx in att.index[mask]:
            row = att.loc[idx]
            issues.append(DQIssue(check=check, severity=severity,
                                  employee_id=row["employee_id"], date=row["date"],
                                  detail_ko=detail_fn(row)))
        return mask

    # ── 존재 자체를 제외하는 검사 (EXCLUDE_ROW) ─────────────────────────────
    # 명부 날짜 손상은 headcount(=모든 팀 지표의 분모)를 조용히 왜곡하므로 먼저 알린다
    for _, emp in employees.iterrows():
        if pd.isna(emp["join_dt"]):
            issues.append(DQIssue(
                check="EMP_INVALID_JOIN_DATE", severity=SEVERITY_WARN,
                employee_id=emp["employee_id"], date=None,
                detail_ko=(f"{emp['employee_id']}의 입사일 '{emp['join_date']}'를 해석할 수 "
                           f"없어 재직 인원 집계에서 제외될 수 있습니다.")))
        if isinstance(emp["end_date"], str) and emp["end_date"].strip() and emp["end_dt"] is None:
            issues.append(DQIssue(
                check="EMP_INVALID_END_DATE", severity=SEVERITY_WARN,
                employee_id=emp["employee_id"], date=None,
                detail_ko=(f"{emp['employee_id']}의 퇴사일 '{emp['end_date']}'를 해석할 수 "
                           f"없어 재직 판정에 반영되지 않았습니다.")))

    known_ids = set(employees["employee_id"])
    m = ~att["employee_id"].isin(known_ids)
    drop |= flag(m, "ATT_UNKNOWN_EMPLOYEE", SEVERITY_EXCLUDE_ROW,
                 lambda r: f"{r['employee_id']}는 등록되지 않은 직원 ID입니다. 이 기록은 집계에서 제외되었습니다.")

    m = att["date_dt"].isna() & ~drop
    drop |= flag(m, "ATT_INVALID_DATE", SEVERITY_EXCLUDE_ROW,
                 lambda r: f"{r['employee_id']}의 날짜 '{r['date']}'를 해석할 수 없습니다. 집계에서 제외되었습니다.")

    m = att["date_dt"].map(lambda d: d is not None and d.weekday() >= 5) & ~drop
    drop |= flag(m, "ATT_WEEKEND", SEVERITY_EXCLUDE_ROW,
                 lambda r: f"{r['date']}는 주말입니다. 주중 기준 집계에서 제외되었습니다.")

    end_by_id = dict(zip(employees["employee_id"], employees["end_dt"]))
    end_of_row = att["employee_id"].map(end_by_id)
    m = end_of_row.notna() & (att["date_dt"] > end_of_row) & ~drop
    drop |= flag(m, "ATT_AFTER_END_DATE", SEVERITY_EXCLUDE_ROW,
                 lambda r: f"{r['employee_id']}의 퇴사일 이후 출근 기록입니다. 집계에서 제외되었습니다.")

    m = att.duplicated(subset=["employee_id", "date"], keep="first") & ~drop
    drop |= flag(m, "ATT_DUPLICATE", SEVERITY_EXCLUDE_ROW,
                 lambda r: f"{r['employee_id']} {r['date']} 출근 기록이 중복되어 첫 기록만 유지했습니다.")

    approved = set(zip(leave_records.loc[leave_records["status"] == "승인", "employee_id"],
                       leave_records.loc[leave_records["status"] == "승인", "date_dt"]))
    m = pd.Series(list(zip(att["employee_id"], att["date_dt"])),
                  index=att.index).isin(approved) & ~drop
    drop |= flag(m, "ATT_LEAVE_CONFLICT", SEVERITY_EXCLUDE_ROW,
                 lambda r: f"{r['employee_id']} {r['date']}는 승인된 연차일인데 출근 기록이 있습니다. "
                           f"연차로 간주하고 집계에서 제외했습니다. 인사담당자의 원본 확인이 필요합니다.")

    # ── 시간 신뢰성 검사 (EXCLUDE_HOURS) — drop되지 않은 행만 대상 ───────────
    in_min = att["check_in"].map(_parse_hhmm)
    out_min = att["check_out"].map(_parse_hhmm)
    m = (in_min.isna() | out_min.isna()) & ~drop
    exclude_hours |= flag(m, "ATT_MISSING_CHECKOUT", SEVERITY_EXCLUDE_HOURS,
                          lambda r: f"{r['employee_id']} {r['date']} 출근 또는 퇴근 기록이 누락되었습니다. "
                                    f"이 기록은 근무시간 신호 계산에서 제외되었습니다 (출근 여부 집계에는 포함).")

    recomputed = (out_min - in_min) / 60.0 - LUNCH_HOURS
    m = (~drop & ~exclude_hours
         & (att["work_hours"].isna()
            | (att["work_hours"] <= 0)
            | (att["work_hours"] > MAX_PLAUSIBLE_HOURS)
            | (recomputed <= 0)
            | ((att["work_hours"] - recomputed).abs() > RECOMPUTE_TOLERANCE_HOURS)))
    exclude_hours |= flag(m, "ATT_IMPLAUSIBLE_HOURS", SEVERITY_EXCLUDE_HOURS,
                          lambda r: f"{r['employee_id']} {r['date']} 근무시간 기록이 비정상적입니다 "
                                    f"(work_hours={r['work_hours']}, {r['check_in']}~{r['check_out']}). "
                                    f"근무시간 신호 계산에서 제외되었습니다.")

    # ── 휴가 잔여일수 정합성 (WARN) ─────────────────────────────────────────
    rec_counts = leave_records[leave_records["status"] == "승인"].groupby("employee_id").size()
    for _, row in leave.iterrows():
        expected = int(rec_counts.get(row["employee_id"], 0))
        used = row["used_leave"]
        if pd.isna(used):
            issues.append(DQIssue(
                check="LEAVE_BALANCE_MISSING", severity=SEVERITY_WARN,
                employee_id=row["employee_id"], date=None,
                detail_ko=(f"{row['employee_id']}의 사용 연차 값이 비어 있어 정합성을 "
                           f"확인할 수 없습니다. 원장 확인이 필요합니다."),
            ))
            continue
        if int(used) != expected:
            issues.append(DQIssue(
                check="LEAVE_BALANCE_MISMATCH", severity=SEVERITY_WARN,
                employee_id=row["employee_id"], date=None,
                detail_ko=(f"{row['employee_id']}의 사용 연차({int(used)}일)가 "
                           f"승인 기록({expected}일)과 일치하지 않습니다. 원장 확인이 필요합니다."),
            ))

    att = att.copy()
    att["dq_drop"] = drop
    att["dq_exclude_hours"] = exclude_hours
    return CleanData(employees=employees, attendance=att, leave=leave,
                     leave_records=leave_records,
                     dq_report=DQReport(issues=issues, total_attendance_rows=n))
