from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from sqlmodel import Session, SQLModel

from app.config import Settings, get_settings
from app.db import check_db_ready, create_db_engine, get_session
from app.main import create_app


def test_default_safety_gates_are_off() -> None:
    cfg = Settings(
        _env_file=None,
        database_url="sqlite:///:memory:",
    )
    assert cfg.provider_mode == "mock"
    assert cfg.live_publish is False
    assert cfg.auto_collect is False
    assert cfg.trend_import_enabled is False
    assert cfg.auto_publish is False
    assert cfg.trend_poll_seconds == 300
    assert cfg.worker_poll_seconds == 5


def test_mock_mode_blocks_live_publish() -> None:
    with pytest.raises(ValueError, match="LIVE_PUBLISH"):
        Settings(
            _env_file=None,
            provider_mode="mock",
            live_publish=True,
        )


def test_healthz_and_readyz_with_sqlite_wal(tmp_path: Path) -> None:
    db_path = tmp_path / "test_phase0.db"
    cfg = Settings(
        _env_file=None,
        app_env="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
    )
    engine = create_db_engine(cfg)
    SQLModel.metadata.create_all(engine)

    db_info = check_db_ready(engine)
    assert db_info["ok"] is True
    assert db_info["journal_mode"] == "wal"
    assert db_info["foreign_keys"] is True

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: cfg

    def _override_session():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = _override_session

    async def _run_requests() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            res_health = await client.get("/api/v1/healthz")
            assert res_health.status_code == 200
            assert res_health.json() == {"status": "ok"}

            res_ready = await client.get("/api/v1/readyz")
            assert res_ready.status_code == 200
            body = res_ready.json()
            assert body["status"] == "ready"
            assert body["db"]["journal_mode"] == "wal"
            assert body["safety"]["provider_mode"] == "mock"
            assert body["safety"]["live_publish"] is False
            assert body["safety"]["trend_import_enabled"] is False
            assert body["trend_plan"]["observation_interval_minutes"] == 60
            assert body["trend_plan"]["poll_interval_seconds"] == 300

            res_status = await client.get("/api/v1/system/status")
            assert res_status.status_code == 200
            assert res_status.json()["revenue_summary"] is None

    asyncio.run(_run_requests())
    engine.dispose()


def test_require_csrf_allows_https_same_origin_and_blocks_cross_origin() -> None:
    from types import SimpleNamespace

    from fastapi import HTTPException
    from starlette.requests import Request

    from app.api.deps import require_csrf
    from app.services.auth import CSRF_COOKIE_NAME

    cfg = Settings(
        _env_file=None,
        database_url="sqlite:///:memory:",
        allowed_origins="https://custom.example",
    )
    auth_ctx = SimpleNamespace(
        user=SimpleNamespace(login="admin"),
        session=SimpleNamespace(csrf_token="tok"),
    )

    def _req(headers: dict[str, str], path: str = "/") -> Request:
        raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        raw.append((b"cookie", f"{CSRF_COOKIE_NAME}=tok".encode()))
        return Request({"type": "http", "method": "POST", "path": path, "headers": raw})

    base = {"X-CSRF-Token": "tok", "Host": "abc.trycloudflare.com", "X-Forwarded-Proto": "https"}
    ok_same = _req({**base, "Origin": "https://abc.trycloudflare.com"})
    ok_cfg = _req({**base, "Origin": "https://custom.example"})
    assert require_csrf(ok_same, auth_ctx, cfg) is auth_ctx
    assert require_csrf(ok_cfg, auth_ctx, cfg) is auth_ctx
    with pytest.raises(HTTPException) as exc:
        require_csrf(_req({**base, "Origin": "https://evil.example"}), auth_ctx, cfg)
    assert exc.value.status_code == 403

    guest_ctx = SimpleNamespace(
        user=SimpleNamespace(login="guest"),
        session=SimpleNamespace(csrf_token="tok"),
    )
    with pytest.raises(HTTPException) as guest_exc:
        require_csrf(_req(base, path="/api/v1/settings/pause"), guest_ctx, cfg)
    assert guest_exc.value.status_code == 403
    assert require_csrf(_req(base, path="/api/v1/auth/logout"), guest_ctx, cfg) is guest_ctx
