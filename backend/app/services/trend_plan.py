from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.domain.trends import STALE_THRESHOLD, floor_to_utc_hour

OBSERVATION_SLOT_INTERVAL = timedelta(hours=1)
SLOTS_PER_DAY = 24


@dataclass(frozen=True)
class TrendSchedulePlan:
    observation_interval_minutes: int
    poll_interval_seconds: int
    current_slot_utc: datetime
    next_expected_slot_utc: datetime
    stale_threshold_minutes: int
    slots_per_day: int

    def to_dict(self) -> dict[str, object]:
        return {
            "observation_interval_minutes": self.observation_interval_minutes,
            "poll_interval_seconds": self.poll_interval_seconds,
            "current_slot_utc": self.current_slot_utc.isoformat(),
            "next_expected_slot_utc": self.next_expected_slot_utc.isoformat(),
            "stale_threshold_minutes": self.stale_threshold_minutes,
            "slots_per_day": self.slots_per_day,
        }


def build_trend_schedule_plan(
    *,
    now_utc: datetime | None = None,
    poll_interval_seconds: int = 300,
) -> TrendSchedulePlan:
    ref = (now_utc or datetime.now(UTC)).astimezone(UTC)
    current_slot = floor_to_utc_hour(ref)
    next_slot = current_slot + OBSERVATION_SLOT_INTERVAL
    return TrendSchedulePlan(
        observation_interval_minutes=60,
        poll_interval_seconds=poll_interval_seconds,
        current_slot_utc=current_slot,
        next_expected_slot_utc=next_slot,
        stale_threshold_minutes=int(STALE_THRESHOLD.total_seconds() // 60),
        slots_per_day=SLOTS_PER_DAY,
    )


def build_24h_slot_window(now_utc: datetime | None = None) -> list[datetime]:
    """Return 24 hourly UTC slots ending at the current UTC hour slot."""
    ref = (now_utc or datetime.now(UTC)).astimezone(UTC)
    current_slot = floor_to_utc_hour(ref)
    return [current_slot - timedelta(hours=offset) for offset in range(SLOTS_PER_DAY - 1, -1, -1)]


def is_observation_stale(observed_at: datetime | None, *, now_utc: datetime | None = None) -> bool:
    if observed_at is None:
        return True
    ref = (now_utc or datetime.now(UTC)).astimezone(UTC)
    return (ref - observed_at.astimezone(UTC)) > STALE_THRESHOLD
