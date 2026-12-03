from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from sqlmodel import Session, SQLModel

from app.config import Settings, get_settings
from app.db import create_db_engine, get_session
from app.main import create_app
from app.providers.toss import (
    TossAccessDeniedError,
    TossAffiliateProvider,
    TossAmbiguousWriteError,
    TossApiError,
    TossInvalidArgumentError,
    TossPartnerNotAuthorizedError,
    TossQuotaExceededError,
)
from app.services.auth import create_admin_user
from app.services.seed import ensure_default_data


def _make_provider(
    handler,
    *,
    live_enabled: bool = True,
    daily_link_limit: int = 20,
) -> TossAffiliateProvider:
    return TossAffiliateProvider(
        access_key="test-access-key",
        secret_key="super-secret-do-not-leak",
        publisher_id="pub-12345",
        live_enabled=live_enabled,
        local_rps=50.0,
        daily_link_limit=daily_link_limit,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _sec: None,
    )


def test_toss_live_disabled_makes_zero_requests() -> None:
    calls = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"resultType": "SUCCESS"})

    provider = _make_provider(_handler, live_enabled=False)
    check = provider.check_connection()
    assert check.status == "OFF"
    assert check.health_ok is False
    assert calls == 0

    with pytest.raises(TossAccessDeniedError) as exc:
        provider.issue_link(taca_item_id="1001", publisher_id="pub-12345")
    assert exc.value.error_code == "LIVE_DISABLED"
    assert calls == 0


def test_toss_token_caching_health_and_link_issuance_with_extra_fields() -> None:
    token_calls = 0
    link_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, link_calls
        if str(request.url) == "https://oauth2.cert.toss.im/token":
            token_calls += 1
            return httpx.Response(200, json={"access_token": "tok-abc", "expires_in": 3600})
        if request.url.path == "/openapi/health":
            assert request.headers["Authorization"] == "Bearer tok-abc"
            return httpx.Response(200, json={"resultType": "SUCCESS", "success": {"ok": True}})
        if request.url.path == "/openapi/links":
            link_calls += 1
            body = json.loads(request.content.decode("utf-8"))
            assert body["landingType"] == "PRODUCT"
            assert body["tacaItemId"] == "998877"
            assert body["publisherId"] == "pub-12345"
            assert body["subTagId"] == "threads"
            return httpx.Response(
                200,
                json={
                    "resultType": "SUCCESS",
                    "success": {
                        "shortUrl": "https://sharelink.toss.im/s/xyz9988",
                        "originUrl": "https://shopping.toss.im/products/998877",
                        "tacaItemId": "998877",
                        "unexpectedExtraField": "allowed",
                    },
                },
            )
        raise AssertionError(f"Unexpected URL: {request.url}")

    provider = _make_provider(_handler)
    check = provider.check_connection()
    assert check.health_ok is True
    assert check.status == "OK"

    issued = provider.issue_link(
        taca_item_id="998877",
        publisher_id="pub-12345",
        subtag_key="threads",
    )
    assert issued.short_url == "https://sharelink.toss.im/s/xyz9988"
    assert issued.origin_type == "TOSS_OFFICIAL"
    assert token_calls == 1  # Token reused across health + link calls!
    assert link_calls == 1


def test_toss_http200_fail_codes_and_read_capability_separation() -> None:
    def _make_fail(code: str, reason: str):
        def _handler(request: httpx.Request) -> httpx.Response:
            if "token" in str(request.url):
                return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
            return httpx.Response(
                200,
                json={"resultType": "FAIL", "error": {"errorCode": code, "reason": reason}},
            )

        return _handler

    # QUOTA_EXCEEDED -> retry_after_utc at KST midnight
    p_quota = _make_provider(_make_fail("QUOTA_EXCEEDED", "daily limit reached"))
    with pytest.raises(TossQuotaExceededError) as exc_q:
        p_quota.issue_link(taca_item_id="100", publisher_id="pub-12345")
    assert exc_q.value.retry_after_utc is not None
    assert exc_q.value.retryable is False

    # PARTNER_NOT_AUTHORIZED (including SHARELINK_OPENAPI_ prefix) -> read_capability=False
    p_read = _make_provider(
        _make_fail("SHARELINK_OPENAPI_PARTNER_NOT_AUTHORIZED", "not approved for read")
    )
    assert p_read.probe_product_read_capability() is False
    assert p_read.read_capability is False

    # PARTNER_NOT_AUTHORIZED on link issue -> raises non-retryable
    with pytest.raises(TossPartnerNotAuthorizedError):
        p_read.issue_link(taca_item_id="100", publisher_id="pub-12345")

    # ACCESS_DENIED -> IP/key error
    p_denied = _make_provider(_make_fail("ACCESS_DENIED", "ip not registered"))
    check = p_denied.check_connection()
    assert check.health_ok is False
    assert check.status == "ACCESS_DENIED"

    # INVALID_ARGUMENT
    p_invalid = _make_provider(_make_fail("INVALID_ARGUMENT", "bad item id"))
    with pytest.raises(TossInvalidArgumentError):
        p_invalid.issue_link(taca_item_id="bad", publisher_id="pub-12345")


def test_toss_item_id_mismatch_and_401_single_refresh_and_429_retry() -> None:
    # 1. Item ID mismatch must fail
    def _mismatch_handler(request: httpx.Request) -> httpx.Response:
        if "token" in str(request.url):
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
        return httpx.Response(
            200,
            json={
                "resultType": "SUCCESS",
                "success": {
                    "shortUrl": "https://sharelink.toss.im/s/abc",
                    "originUrl": "https://shopping.toss.im/products/OTHER",
                    "tacaItemId": "OTHER-ITEM",
                },
            },
        )

    p_mis = _make_provider(_mismatch_handler)
    with pytest.raises(TossApiError) as exc_mis:
        p_mis.issue_link(taca_item_id="EXPECTED-ITEM", publisher_id="pub-12345")
    assert exc_mis.value.error_code == "ITEM_ID_MISMATCH"

    # 2. HTTP 401 triggers single refresh only (no infinite loop)
    token_count = 0
    health_count = 0

    def _401_handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_count, health_count
        if "token" in str(request.url):
            token_count += 1
            return httpx.Response(
                200, json={"access_token": f"tok-{token_count}", "expires_in": 3600}
            )
        health_count += 1
        if health_count == 1:
            return httpx.Response(401, json={"error": "expired"})
        return httpx.Response(200, json={"resultType": "SUCCESS", "success": {}})

    p_401 = _make_provider(_401_handler)
    assert p_401.check_connection().health_ok is True
    assert token_count == 2
    assert health_count == 2

    # 3. HTTP 429 on safe GET retries up to 2 times
    attempts_429 = 0

    def _429_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts_429
        if "token" in str(request.url):
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
        attempts_429 += 1
        if attempts_429 <= 2:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"resultType": "SUCCESS", "success": {}})

    p_429 = _make_provider(_429_handler)
    assert p_429.check_connection().health_ok is True
    assert attempts_429 == 3


def test_toss_local_daily_quota_and_write_timeout_unknown_and_secret_masking() -> None:
    link_calls = 0

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal link_calls
        if "token" in str(request.url):
            return httpx.Response(200, json={"access_token": "tok-secret-val", "expires_in": 3600})
        link_calls += 1
        return httpx.Response(
            200,
            json={
                "resultType": "SUCCESS",
                "success": {
                    "shortUrl": f"https://sharelink.toss.im/s/{link_calls}",
                    "originUrl": "https://shopping.toss.im/products/1",
                    "tacaItemId": "1",
                },
            },
        )

    p_lim = _make_provider(_ok_handler, daily_link_limit=2)
    p_lim.issue_link(taca_item_id="1", publisher_id="pub-12345")
    p_lim.issue_link(taca_item_id="1", publisher_id="pub-12345")
    with pytest.raises(TossQuotaExceededError) as exc_lim:
        p_lim.issue_link(taca_item_id="1", publisher_id="pub-12345")
    assert exc_lim.value.error_code == "LOCAL_DAILY_LINK_LIMIT"
    assert link_calls == 2

    # Write timeout -> TossAmbiguousWriteError (UNKNOWN, never retried, no secret leaked)
    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        if "token" in str(request.url):
            return httpx.Response(200, json={"access_token": "tok-secret-val", "expires_in": 3600})
        raise httpx.ReadTimeout("simulated timeout")

    p_to = _make_provider(_timeout_handler)
    with pytest.raises(TossAmbiguousWriteError) as exc_to:
        p_to.issue_link(taca_item_id="1", publisher_id="pub-12345")
    assert exc_to.value.ambiguous_write is True
    assert "super-secret-do-not-leak" not in str(exc_to.value)
    assert "tok-secret-val" not in str(exc_to.value)


def test_connection_check_and_manual_admin_link_api(tmp_path: Path) -> None:
    db_path = tmp_path / "phase2_api.db"
    cfg = Settings(
        _env_file=None,
        app_env="test",
        provider_mode="mock",
        toss_live_enabled=False,
        database_url=f"sqlite:///{db_path.as_posix()}",
    )
    engine = create_db_engine(cfg)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        ensure_default_data(s)
        create_admin_user(s, login="admin", password="test-password-1234")

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: cfg

    def _override_session():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = _override_session

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            login = await client.post(
                "/api/v1/auth/login",
                json={"login": "admin", "password": "test-password-1234"},
            )
            headers = {"X-CSRF-Token": login.json()["csrf_token"]}

            chk = await client.post("/api/v1/connections/toss/check", headers=headers)
            assert chk.status_code == 200
            assert chk.json()["mode"] == "mock"
            assert chk.json()["live_enabled"] is False
            assert chk.json()["status"] == "MOCK_READY"

            # Register & verify product -> test manual admin link fallback
            cand = (
                await client.post(
                    "/api/v1/candidates",
                    headers=headers,
                    json={
                        "title": "수동 링크 테스트 상품",
                        "price_krw": 19900,
                        "taca_item_id": "T-555",
                    },
                )
            ).json()
            ver = (
                await client.post(
                    f"/api/v1/candidates/{cand['id']}/verify",
                    headers=headers,
                    json={"verified_item_id": "T-555", "price_krw": 19900, "sold_out": False},
                )
            ).json()
            pid = ver["product"]["id"]

            # Non-Toss third-party domain must be rejected!
            bad_link = await client.post(
                f"/api/v1/products/{pid}/links/manual",
                headers=headers,
                json={
                    "short_url": "https://evil.example.com/ref/123",
                    "evidence": "테스트",
                },
            )
            assert bad_link.status_code == 422

            # Own Toss Creator Admin link succeeds
            ok_link = await client.post(
                f"/api/v1/products/{pid}/links/manual",
                headers=headers,
                json={
                    "short_url": "https://sharelink.toss.im/s/myownlink01",
                    "evidence": "2026-12-02 본인 크리에이터 어드민 발급 확인",
                },
            )
            assert ok_link.status_code == 201
            assert ok_link.json()["origin_type"] == "MANUAL_ADMIN"

    asyncio.run(_run())
    engine.dispose()
