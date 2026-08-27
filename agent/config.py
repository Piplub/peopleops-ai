"""LLM 설정 공용 모듈 (orchestrator / followup 초안 생성이 공유)."""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_MODEL = "claude-sonnet-5"
MAX_TOKENS = 8192


def model_name() -> str:
    return os.getenv("PEOPLEOPS_MODEL", DEFAULT_MODEL)


def effort_level() -> str:
    return os.getenv("PEOPLEOPS_EFFORT", "medium")


def is_llm_available() -> bool:
    """API 자격 증명 존재 여부 (환경변수 또는 anthropic CLI 프로필 디렉토리)."""
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").exists()
