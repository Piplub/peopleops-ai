"""LLM 설정 공용 모듈 (orchestrator / followup 초안 생성이 공유)."""
from __future__ import annotations

import os

DEFAULT_MODEL = "claude-sonnet-5"
MAX_TOKENS = 8192


def model_name() -> str:
    return os.getenv("PEOPLEOPS_MODEL", DEFAULT_MODEL)


def effort_level() -> str:
    return os.getenv("PEOPLEOPS_EFFORT", "medium")


def is_llm_available() -> bool:
    """API 자격 증명 존재 여부. anthropic SDK(1.x)는 환경변수로만 자격을 해석하므로
    그 외 경로(프로필 디렉토리 등)를 신뢰하지 않는다."""
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))
