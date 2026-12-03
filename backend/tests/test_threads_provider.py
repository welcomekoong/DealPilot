from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlmodel import Session, SQLModel, select

from app.config import Settings, get_settings
from app.db import create_db_engine, get_session
from app.domain.models import Job, Post, PublishAttempt
from app.main import create_app
from app.providers.threads import (
    ThreadsAmbiguousPublishError,
    ThreadsAuthError,
    ThreadsOAuthStateStore,
    ThreadsPolicyError,
    ThreadsSocialProvider,
    count_threads_chars,
)
from app.services.auth import create_admin_user
from app.services.deals import (
    approve_post,
    create_post_draft,
    issue_mock_affiliate_link,
    register_manual_candidate,
    schedule_post,
    verify_candidate,
)
from app.services.seed import ensure_default_data
from app.worker import SingleDbWorker


def _make_threads(handler, *, live_publish: bool = True) -> ThreadsSocialProvider:
    return ThreadsSocialProvider(
        user_id="123456789",
        access_token="secret-threads-token-never-leak",
        app_id="app-111",
        app_secret="secret-app-never-leak",
        redirect_uri="https://localhost/callback",
        api_base="https://graph.threads.net/v1.0",
        live_publish=live_publish,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _s: None,
    )


def test_threads_live_publish_off_makes_zero_requests() -> None:
    calls = 0

    def _handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"id": "should-not-run"})

    provider = _make_threads(_handler, live_publish=False)
    chk = provider.check_connection()
    assert chk.status == "OFF"
    assert chk.publish_capable is False
    assert calls == 0

    with pytest.raises(ThreadsPolicyError) as exc:
        provider.create_container("[광고] 테스트")
    assert exc.value.error_code == "LIVE_PUBLISH_DISABLED"
    assert calls == 0


def test_threads_two_step_publish_and_permalink_and_reconcile() -> None:
    status_polls = 0
    approved_text = (
        "[광고] 이 링크를 통해 구매가 이루어지면 수수료를 받을 수 있습니다.\n"
        "테스트 상품\nhttps://mock.sharelink.toss.im/s/abc"
    )

    def _handler(req: httpx.Request) -> httpx.Response:
        nonlocal status_polls
        assert req.headers["Authorization"] == "Bearer secret-threads-token-never-leak"
        if req.method == "POST" and req.url.path == "/v1.0/123456789/threads":
            return httpx.Response(200, json={"id": "cont_999"})
        if req.method == "GET" and req.url.path == "/v1.0/cont_999":
            status_polls += 1
            st = "IN_PROGRESS" if status_polls == 1 else "FINISHED"
            return httpx.Response(200, json={"status": st})
        if req.method == "POST" and req.url.path == "/v1.0/123456789/threads_publish":
            return httpx.Response(200, json={"id": "th_777"})
        if req.method == "GET" and req.url.path == "/v1.0/th_777":
            return httpx.Response(
                200,
                json={"id": "th_777", "permalink": "https://www.threads.net/@me/post/th_777"},
            )
        if req.method == "GET" and req.url.path == "/v1.0/123456789/threads":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "th_777",
                            "permalink": "https://www.threads.net/@me/post/th_777",
                            "text": approved_text,
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    p = _make_threads(_handler)
    cid = p.create_container(approved_text)
    assert cid == "cont_999"
    assert p.wait_for_container(cid) == "FINISHED"
    assert status_polls == 2
    tid = p.publish(cid)
    assert tid == "th_777"
    assert p.get_permalink(tid) == "https://www.threads.net/@me/post/th_777"

    remote = p.reconcile_recent(expected_text=approved_text)
    assert remote is not None
    assert remote.thread_id == "th_777"


def test_threads_oauth_state_one_time_and_token_refresh_and_char_count() -> None:
    store = ThreadsOAuthStateStore(ttl=timedelta(minutes=10))
    now = datetime(2026, 12, 2, 1, 0, 0, tzinfo=UTC)
    state = store.issue_state(now_utc=now)
    # Valid once
    assert store.consume_state(state, now_utc=now + timedelta(minutes=5)) is True
    # Replay rejected
    assert store.consume_state(state, now_utc=now + timedelta(minutes=6)) is False
    # Expired rejected
    state2 = store.issue_state(now_utc=now)
    assert store.consume_state(state2, now_utc=now + timedelta(minutes=11)) is False

    # Emoji counts as 2 units conservatively
    assert count_threads_chars("abc") == 3
    assert count_threads_chars("🔥") == 2

    def _refresh_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1.0/refresh_access_token":
            return httpx.Response(
                200, json={"access_token": "new-long-token", "expires_in": 5184000}
            )
        raise AssertionError(f"Unexpected: {req.url}")

    p = _make_threads(_refresh_handler)
    url = p.build_authorize_url(state="st-123")
    assert "state=st-123" in url
    assert "threads_content_publish" in url
    res = p.refresh_long_lived_token()
    assert res["refreshed"] is True
    assert res["expires_in"] == 5184000


def test_threads_errors_mask_tokens_and_worker_locks_unknown_on_publish_timeout(
    tmp_path: Path,
) -> None:
    # 1. Token expired (code 190) -> ThreadsAuthError, no secret leaked
    def _auth_err(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": 190, "message": "Expired"}})

    p_auth = _make_threads(_auth_err)
    with pytest.raises(ThreadsAuthError) as exc_auth:
        p_auth.create_container("[광고] 테스트")
    assert "secret-threads-token-never-leak" not in str(exc_auth.value)

    # 2. Publish timeout in Worker -> container_id persisted, status=UNKNOWN, 0 duplicate retries
    publish_calls = 0

    def _timeout_on_publish(req: httpx.Request) -> httpx.Response:
        nonlocal publish_calls
        if req.method == "POST" and req.url.path.endswith("/threads"):
            return httpx.Response(200, json={"id": "cont_live_001"})
        if req.method == "GET" and req.url.path.endswith("/cont_live_001"):
            return httpx.Response(200, json={"status": "FINISHED"})
        if req.method == "POST" and req.url.path.endswith("/threads_publish"):
            publish_calls += 1
            raise httpx.ReadTimeout("simulated publish timeout")
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    p_to = _make_threads(_timeout_on_publish)
    db_path = tmp_path / "threads_worker.db"
    cfg = Settings(_env_file=None, app_env="test", database_url=f"sqlite:///{db_path.as_posix()}")
    engine = create_db_engine(cfg)
    SQLModel.metadata.create_all(engine)

    with Session(engine) as s:
        ensure_default_data(s)
        cand = register_manual_candidate(
            s,
            title="Threads 타임아웃 테스트",
            price_krw=10000,
            original_price_krw=None,
            taca_item_id="TH-1",
            taca_id=None,
            url=None,
            conditions=None,
            sold_out=False,
            source_ref="test",
            actor="admin",
        )
        _, prod, _ = verify_candidate(
            s,
            candidate_id=cand.id,
            verified_item_id="TH-1",
            price_krw=10000,
            original_price_krw=None,
            sold_out=False,
            conditions=None,
            taca_id=None,
            method="MANUAL",
            actor="admin",
        )
        link = issue_mock_affiliate_link(s, product_id=prod.id, actor="admin")
        post = create_post_draft(s, product_id=prod.id, link_id=link.id, actor="admin")
        post = approve_post(
            s, post_id=post.id, version=post.version, ack_policy=True, actor="admin"
        )
        post, _ = schedule_post(
            s,
            post_id=post.id,
            version=post.version,
            scheduled_at_utc=datetime.now(UTC),
            actor="admin",
        )
        post_id = post.id

    worker = SingleDbWorker(settings=cfg, engine=engine, social_provider=p_to)
    worker.run_once()
    worker.run_once()  # Second tick must NOT republish!

    assert publish_calls == 1
    with Session(engine) as s:
        locked = s.get(Post, post_id)
        assert locked is not None
        assert locked.status == "UNKNOWN"
        assert locked.container_id == "cont_live_001"
        jobs = s.exec(select(Job).where(Job.ref_id == post_id)).all()
        assert jobs[0].status == "UNKNOWN"
        attempts = s.exec(select(PublishAttempt).where(PublishAttempt.post_id == post_id)).all()
        assert len(attempts) == 2

    # Verify direct publish error type
    with pytest.raises(ThreadsAmbiguousPublishError):
        p_to.publish("cont_live_001")
    engine.dispose()


def test_threads_connection_check_api(tmp_path: Path) -> None:
    db_path = tmp_path / "phase3_api.db"
    cfg = Settings(
        _env_file=None,
        app_env="test",
        provider_mode="mock",
        live_publish=False,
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
            res = await client.post("/api/v1/connections/threads/check", headers=headers)
            assert res.status_code == 200
            body = res.json()
            assert body["provider"] == "threads"
            assert body["live_enabled"] is False
            assert body["status"] == "MOCK_READY"

    asyncio.run(_run())
    engine.dispose()
