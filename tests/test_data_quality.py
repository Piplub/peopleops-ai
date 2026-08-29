"""Data Quality Gate 테스트 — planted DQ 오류가 정확히 탐지·제외되는지."""
from pathlib import Path

import generate_data
from generate_data import PLANTED_DQ, LEAVE_BALANCE_MISMATCH_EMPLOYEE

ROOT = Path(__file__).resolve().parents[1]


def test_committed_data_matches_generator():
    """커밋된 CSV가 generator 재생성본과 byte 단위로 일치 (drift 방지)."""
    assert generate_data.check(ROOT / "data"), "data/*.csv가 generator와 어긋남 — python generate_data.py 재실행 필요"


def test_issue_counts_match_plants(clean):
    counts = clean.dq_report.counts
    assert counts.get("ATT_MISSING_CHECKOUT", 0) == 3
    assert counts.get("ATT_IMPLAUSIBLE_HOURS", 0) == 2
    assert counts.get("ATT_LEAVE_CONFLICT", 0) == 1
    assert counts.get("ATT_DUPLICATE", 0) == 4
    assert counts.get("LEAVE_BALANCE_MISMATCH", 0) == 1
    # planted 외 오탐 없음
    assert counts.get("ATT_UNKNOWN_EMPLOYEE", 0) == 0
    assert counts.get("ATT_AFTER_END_DATE", 0) == 0
    assert counts.get("ATT_WEEKEND", 0) == 0
    assert len(clean.dq_report.issues) == 11  # attendance 10건 + balance WARN 1건


def test_issue_locations_match_plants(clean):
    found = {(i.check, i.employee_id, i.date) for i in clean.dq_report.issues
             if i.check.startswith("ATT_")}
    expected = {(check, emp, d.isoformat())
                for check, pairs in PLANTED_DQ.items() for emp, d in pairs}
    assert found == expected


def test_missing_checkout_excluded_from_hours_but_present(clean):
    """Test D: 퇴근 누락은 장시간 근무 신호 계산에서 제외되되 출근으로는 인정."""
    for emp, d in PLANTED_DQ["ATT_MISSING_CHECKOUT"]:
        att = clean.attendance
        row = att[(att["employee_id"] == emp) & (att["date"] == d.isoformat())]
        assert len(row) == 1
        assert not bool(row["dq_drop"].iloc[0])
        assert bool(row["dq_exclude_hours"].iloc[0])
        # 시간 집계 뷰에는 없어야 하고, 존재 집계 뷰에는 있어야 한다
        hours = clean.attendance_hours
        present = clean.attendance_present
        assert len(hours[(hours["employee_id"] == emp) & (hours["date"] == d.isoformat())]) == 0
        assert len(present[(present["employee_id"] == emp) & (present["date"] == d.isoformat())]) == 1


def test_duplicates_collapse_to_single_row(clean):
    present = clean.attendance_present
    for emp, d in PLANTED_DQ["ATT_DUPLICATE"]:
        kept = present[(present["employee_id"] == emp) & (present["date"] == d.isoformat())]
        assert len(kept) == 1


def test_leave_conflict_row_dropped(clean):
    present = clean.attendance_present
    for emp, d in PLANTED_DQ["ATT_LEAVE_CONFLICT"]:
        assert len(present[(present["employee_id"] == emp)
                           & (present["date"] == d.isoformat())]) == 0


def test_clean_rows_pass_recompute(clean):
    """clean 행은 전부 (check_out-check_in)-점심 재계산과 일치해야 한다."""
    hours = clean.attendance_hours

    def to_min(v):
        h, m = v.split(":")
        return int(h) * 60 + int(m)

    recomputed = (hours["check_out"].map(to_min) - hours["check_in"].map(to_min)) / 60 - 1.0
    assert ((hours["work_hours"] - recomputed).abs() <= 0.25).all()
    assert (hours["work_hours"] > 0).all()
    assert (hours["work_hours"] <= 16).all()


def test_balance_mismatch_is_warn_only(clean):
    warns = [i for i in clean.dq_report.issues if i.check == "LEAVE_BALANCE_MISMATCH"]
    assert len(warns) == 1
    assert warns[0].employee_id == LEAVE_BALANCE_MISMATCH_EMPLOYEE
    assert warns[0].severity == "WARN"


# ── 손상 입력 내성 (감사 2026-08-29: DQ Gate 자신이 죽던 경로) ──

import shutil

import pytest


@pytest.mark.parametrize("filename,column,bad_value,expected_check", [
    ("leave.csv", "used_leave", "", "LEAVE_BALANCE_MISSING"),
    ("attendance.csv", "date", "not-a-date", "ATT_INVALID_DATE"),
])
def test_gate_survives_malformed_input(tmp_path, filename, column, bad_value, expected_check):
    """DQ Gate는 손상 입력의 방어선이다 — 자신이 예외로 죽으면 앱 전체가 기동 불가."""
    import pandas as pd

    from analytics.data_quality import run_data_quality_gate
    from analytics.pipeline import DATA_DIR

    for f in DATA_DIR.glob("*.csv"):
        shutil.copy(f, tmp_path / f.name)           # 커밋 CSV 원본은 건드리지 않는다
    target = tmp_path / filename
    df = pd.read_csv(target, encoding="utf-8-sig", dtype=str)
    df.loc[0, column] = bad_value
    df.to_csv(target, index=False, encoding="utf-8-sig")

    clean = run_data_quality_gate(tmp_path)          # 예외 없이 통과해야 한다
    assert expected_check in {i.check for i in clean.dq_report.issues}
