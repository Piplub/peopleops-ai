"""분석 파이프라인 조립: CSV → DQ Gate → Metrics → Signal Detection → Priority.

Streamlit과 agent tool이 같은 결과를 공유하도록 단일 lru_cache를 사용한다.
(st.cache_data는 DataFrame/dataclass 해싱 문제가 있어 쓰지 않는다.)
"""
from __future__ import annotations

import functools
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from analytics.calculate_metrics import MetricsBundle, build_metrics
from analytics.data_quality import CleanData, run_data_quality_gate
from analytics.detect_signals import Signal, assign_priorities, load_yaml, scan_signals

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
RULES_DIR = ROOT / "rules"


@dataclass(frozen=True)
class AnalysisBundle:
    clean: CleanData
    metrics: MetricsBundle
    signals: list[Signal]
    taxonomy: dict
    priority_rules: dict
    generated_at: str = field(default="", compare=False)   # 분석 갱신 시각 (UI 표시용)

    @property
    def teams_with_no_signal(self) -> list[str]:
        flagged = {s.target for s in self.signals if s.unit == "team"}
        return [t for t in self.metrics.teams if t not in flagged]


def build_bundle(data_dir: str | Path = DATA_DIR,
                 rules_dir: str | Path = RULES_DIR) -> AnalysisBundle:
    clean = run_data_quality_gate(data_dir)
    metrics = build_metrics(clean)
    taxonomy = load_yaml(Path(rules_dir) / "issue_taxonomy.yaml")
    priority_rules = load_yaml(Path(rules_dir) / "priority_rules.yaml")
    signals = scan_signals(metrics, taxonomy, clean.dq_report)
    signals = assign_priorities(signals, priority_rules)
    return AnalysisBundle(clean=clean, metrics=metrics, signals=signals,
                          taxonomy=taxonomy, priority_rules=priority_rules,
                          generated_at=datetime.now().isoformat(timespec="seconds"))


@functools.lru_cache(maxsize=1)
def get_bundle() -> AnalysisBundle:
    return build_bundle()


def refresh_bundle() -> None:
    get_bundle.cache_clear()
