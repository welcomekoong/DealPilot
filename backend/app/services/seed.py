from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlmodel import Session, select

from app.domain.models import AppSetting, Source

DEFAULT_SOURCES: tuple[dict[str, object], ...] = (
    {"code": "MANUAL", "name": "수동 등록", "enabled": True, "interval_minutes": 0},
    {"code": "MOCK", "name": "Mock 테스트", "enabled": True, "interval_minutes": 60},
    {
        "code": "TOSS_BLUE_OCEAN",
        "name": "토스 블루오션 (Drive JSON)",
        "enabled": False,
        "interval_minutes": 60,
    },
    {
        "code": "TOSS_OFFICIAL",
        "name": "토스 공식 상품 API",
        "enabled": False,
        "interval_minutes": 60,
    },
    {"code": "TODAYDEAL", "name": "투데모아", "enabled": False, "interval_minutes": 1440},
    {"code": "JIRUMALARM", "name": "지름알림", "enabled": False, "interval_minutes": 60},
    {"code": "HUMONG", "name": "오늘의 득템", "enabled": False, "interval_minutes": 60},
)


def ensure_default_data(session: Session) -> None:
    now = datetime.now(UTC)
    changed = False
    for spec in DEFAULT_SOURCES:
        code = str(spec["code"])
        existing = session.exec(select(Source).where(Source.code == code)).first()
        if existing is None:
            session.add(
                Source(
                    code=code,
                    name=str(spec["name"]),
                    enabled=bool(spec["enabled"]),
                    interval_minutes=int(spec["interval_minutes"]),
                    status="ACTIVE" if spec["enabled"] else "OFF",
                    created_at=now,
                    updated_at=now,
                )
            )
            changed = True

    pause_setting = session.get(AppSetting, "global_pause")
    if pause_setting is None:
        session.add(
            AppSetting(
                key="global_pause",
                value_json=json.dumps({"paused": False, "reason": ""}),
                version=1,
                updated_at=now,
            )
        )
        changed = True

    if changed:
        session.commit()


def is_globally_paused(session: Session) -> tuple[bool, str]:
    row = session.get(AppSetting, "global_pause")
    if row is None:
        return False, ""
    try:
        data = json.loads(row.value_json)
        return bool(data.get("paused", False)), str(data.get("reason", ""))
    except json.JSONDecodeError:
        return False, ""


def set_global_pause(session: Session, *, paused: bool, reason: str = "") -> AppSetting:
    now = datetime.now(UTC)
    row = session.get(AppSetting, "global_pause")
    payload = json.dumps({"paused": paused, "reason": reason.strip()}, ensure_ascii=False)
    if row is None:
        row = AppSetting(key="global_pause", value_json=payload, version=1, updated_at=now)
    else:
        row.value_json = payload
        row.version += 1
        row.updated_at = now
    session.add(row)
    session.commit()
    session.refresh(row)
    return row
