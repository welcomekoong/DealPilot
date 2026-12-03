from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.domain.trends import (
    TrendErrorCode,
    TrendIngestStatus,
    TrendMode,
    TrendStatus,
    TrendValidationError,
    parse_trend_json_bytes,
)
from app.providers.resolver import (
    AuthorizedSearchResolverStub,
    ManualKeywordProductResolver,
    MockKeywordProductResolver,
)
from app.providers.trends import (
    GoogleDriveTrendProvider,
    LocalFileTrendProvider,
    ManualTrendProvider,
    MockTrendProvider,
)
from app.services.trend_plan import (
    build_24h_slot_window,
    build_trend_schedule_plan,
    is_observation_stale,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "trends"
FIXED_NOW_UTC = datetime(2026, 12, 2, 1, 15, 0, tzinfo=UTC)  # 2026-12-02 10:15:00 KST


def test_mock_trend_provider_scans_fixtures() -> None:
    provider = MockTrendProvider(FIXTURES_DIR)
    items = {item.basename: item for item in provider.scan(now_utc=FIXED_NOW_UTC)}

    ok = items["20261202_090000.json"]
    assert ok.status == TrendIngestStatus.NEW
    assert ok.payload is not None
    assert ok.payload.envelope.status == TrendStatus.SUCCESS
    assert ok.payload.slot_at_utc == datetime(2026, 12, 2, 0, 0, 0, tzinfo=UTC)
    top_keywords = ok.payload.envelope.selected_top_keywords()
    assert [k.keyword for k in top_keywords] == ["온수매트", "가습기", "전기요"]

    err = items["20261202_100000_error.json"]
    assert err.status == TrendIngestStatus.NEW
    assert err.payload is not None
    assert err.payload.envelope.status == TrendStatus.ERROR
    assert err.payload.envelope.error_code == TrendErrorCode.AUTH_REQUIRED

    bad = items["invalid_secret_field.json"]
    assert bad.status == TrendIngestStatus.INVALID
    assert bad.error_code == "SENSITIVE_FIELD_FORBIDDEN"


def test_local_file_provider_blocks_live_when_disabled(tmp_path: Path) -> None:
    live_file = tmp_path / "20261202_090000.json"
    live_file.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "source": "toss_blue_ocean",
                "mode": "live",
                "status": "success",
                "collected_at": "2026-12-02T09:00:00+09:00",
                "source_updated_at": None,
                "keywords": [{"rank": 1, "keyword": "가습기"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    provider = LocalFileTrendProvider(
        tmp_path,
        allowed_mode=TrendMode.LIVE,
        live_import_enabled=False,
        stability_delay_seconds=0.0,
    )
    results = provider.scan(now_utc=FIXED_NOW_UTC)
    assert len(results) == 1
    assert results[0].status == TrendIngestStatus.BLOCKED_DISABLED
    assert results[0].error_code == "TREND_IMPORT_DISABLED"


def test_manual_provider_and_strict_validation() -> None:
    provider = ManualTrendProvider(live_import_enabled=False)
    valid_json = json.dumps(
        {
            "schema_version": "1.0",
            "source": "toss_blue_ocean",
            "mode": "mock",
            "status": "success",
            "collected_at": "2026-12-02T09:05:00+09:00",
            "source_updated_at": None,
            "keywords": [{"rank": 1, "keyword": "온수매트"}],
        },
        ensure_ascii=False,
    )
    res = provider.parse(valid_json, now_utc=FIXED_NOW_UTC)
    assert res.status == TrendIngestStatus.NEW
    assert res.payload is not None
    assert res.payload.slot_at_utc == datetime(2026, 12, 2, 0, 0, 0, tzinfo=UTC)

    # Duplicate JSON keys must be rejected
    dup_key_raw = b'{"schema_version":"1.0","schema_version":"1.0"}'
    with pytest.raises(TrendValidationError) as exc_info:
        parse_trend_json_bytes(dup_key_raw, now_utc=FIXED_NOW_UTC)
    assert exc_info.value.code == "DUPLICATE_JSON_KEY"

    # Future timestamp > 5 min must be rejected
    future_json = json.dumps(
        {
            "schema_version": "1.0",
            "source": "toss_blue_ocean",
            "mode": "mock",
            "status": "success",
            "collected_at": (FIXED_NOW_UTC + timedelta(minutes=10)).isoformat(),
            "source_updated_at": None,
            "keywords": [{"rank": 1, "keyword": "온수매트"}],
        }
    ).encode("utf-8")
    with pytest.raises(TrendValidationError) as exc_future:
        parse_trend_json_bytes(future_json, now_utc=FIXED_NOW_UTC)
    assert exc_future.value.code == "FUTURE_TIMESTAMP"


def test_google_drive_provider_stub_is_disabled() -> None:
    stub = GoogleDriveTrendProvider()
    assert stub.enabled is False
    with pytest.raises(NotImplementedError):
        stub.scan()


def test_keyword_product_resolvers() -> None:
    mock_resolver = MockKeywordProductResolver()
    candidates = mock_resolver.resolve("온수매트", limit=2)
    assert len(candidates) == 2
    assert all(c.requires_manual_verification for c in candidates)

    manual_resolver = ManualKeywordProductResolver()
    assert manual_resolver.resolve("온수매트") == []

    auth_stub = AuthorizedSearchResolverStub()
    assert auth_stub.enabled is False
    with pytest.raises(NotImplementedError):
        auth_stub.resolve("온수매트")


def test_60min_slot_and_5min_polling_plan() -> None:
    plan = build_trend_schedule_plan(now_utc=FIXED_NOW_UTC, poll_interval_seconds=300)
    assert plan.observation_interval_minutes == 60
    assert plan.poll_interval_seconds == 300
    assert plan.current_slot_utc == datetime(2026, 12, 2, 1, 0, 0, tzinfo=UTC)
    assert plan.next_expected_slot_utc == datetime(2026, 12, 2, 2, 0, 0, tzinfo=UTC)

    window = build_24h_slot_window(now_utc=FIXED_NOW_UTC)
    assert len(window) == 24
    assert window[-1] == datetime(2026, 12, 2, 1, 0, 0, tzinfo=UTC)

    fresh_ts = FIXED_NOW_UTC - timedelta(minutes=65)
    stale_ts = FIXED_NOW_UTC - timedelta(minutes=75)
    assert is_observation_stale(fresh_ts, now_utc=FIXED_NOW_UTC) is False
    assert is_observation_stale(stale_ts, now_utc=FIXED_NOW_UTC) is True
