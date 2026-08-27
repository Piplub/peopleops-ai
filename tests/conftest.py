import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import generate_data  # noqa: E402
from analytics.data_quality import run_data_quality_gate  # noqa: E402

requires_llm = pytest.mark.skipif(
    not os.getenv("ANTHROPIC_API_KEY"),
    reason="LLM 통합 테스트 — ANTHROPIC_API_KEY 필요",
)


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory) -> Path:
    """커밋본에 의존하지 않도록 동일 seed로 tmp 디렉토리에 재생성한다."""
    out = tmp_path_factory.mktemp("data")
    generate_data.generate(out)
    return out


@pytest.fixture(scope="session")
def clean(data_dir):
    return run_data_quality_gate(data_dir)


@pytest.fixture(scope="session")
def bundle(data_dir):
    from analytics.pipeline import build_bundle
    return build_bundle(data_dir, ROOT / "rules")
