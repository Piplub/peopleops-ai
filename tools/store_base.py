"""파일 store 공통 유틸 — 원자적 쓰기·관용적 읽기·ID 생성.

네 개 store(captions/followups/profiles/chat_sessions)가 같은 패턴을 복제하고
있었고, 그 결과 방어 수준이 store마다 갈라져 실제 버그가 났다(중복 ID, 손상 파일
내성 차이). 규칙을 한 곳에 모아 갈라짐을 구조적으로 막는다.

경로는 반드시 **호출 시점에 인자로** 받는다 — 테스트가 각 store 모듈의 전역 경로
상수를 monkeypatch하므로, import 시점에 경로를 캡처하면 격리가 깨진다.
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path


def atomic_write_json(path: Path, data, *, indent: int | None = 2, default=None) -> None:
    """tempfile + os.replace 원자적 쓰기 (부분 기록된 파일이 남지 않는다)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent, default=default)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json_list(path: Path) -> list[dict] | None:
    """레코드 목록을 읽는다.

    반환: 정상 목록 / 파일 없음이면 [] / **손상되었으면 None**.
    None과 []를 구분하는 이유 — 손상을 빈 목록으로 착각하면 다음 저장에서 기존
    데이터를 통째로 덮어써 잃는다. 호출부는 None을 '쓰지 말 것' 신호로 다뤄야 한다.
    """
    if not path.exists():
        return []
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None
    if not isinstance(items, list):
        return None
    if any(not isinstance(r, dict) for r in items):
        # 일부만 걸러내면 다음 저장에서 그 레코드들이 영구 소실된다 — 전체를 손상으로 본다
        return None
    return items


CORRUPT_ERROR = ("저장 파일이 손상되어 변경을 중단했습니다. "
                 "기존 기록을 덮어쓰지 않도록 파일을 확인해 주세요.")


def load_for_write(path: Path) -> list[dict] | None:
    """변경 작업용 로드. 손상 시 None — 호출부는 저장하지 말고 오류를 반환해야 한다.

    손상을 빈 목록으로 취급하면 다음 저장이 파일 전체를 날린다(fail closed).
    """
    return read_json_list(path)


def new_id(prefix: str) -> str:
    """UUID 기반 ID.

    번호 증가(len+1, max+1)는 삭제가 있는 store에서 재사용을 만든다 — 최고 번호를
    지우면 같은 번호가 다시 발급되어 이전 참조가 새 레코드를 가리킨다(실제 발생 버그).
    """
    return f"{prefix}-{uuid.uuid4().hex[:12]}"
