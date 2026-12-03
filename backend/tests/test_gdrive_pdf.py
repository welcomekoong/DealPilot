from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from sqlmodel import Session, SQLModel

from app.config import Settings, get_settings
from app.db import create_db_engine, get_session
from app.main import create_app
from app.providers.gdrive import (
    DriveAccountStore,
    GoogleDriveClient,
    GoogleDriveError,
    parse_path_segments,
    pick_latest_date_folder,
    pick_latest_time_pdf,
)
from app.services.auth import create_admin_user
from app.services.pdf_deals import (
    build_sample_mock_pdf_bytes,
    extract_deals_from_pdf_bytes,
    save_drive_pdf_sources,
    sync_drive_pdfs_to_candidates,
)
from app.services.seed import ensure_default_data


def test_path_parsing_and_latest_date_and_time_selection() -> None:
    assert parse_path_segments("hotdealmoa > jirumAlarm > toss") == [
        "hotdealmoa",
        "jirumAlarm",
        "toss",
    ]
    assert parse_path_segments("a > b") == ["a", "b"]
    with pytest.raises(GoogleDriveError):
        parse_path_segments("a > .. > b")

    latest_date = pick_latest_date_folder(
        [
            {"id": "1", "name": "2026-11-30"},
            {"id": "2", "name": "2026-12-03"},
            {"id": "3", "name": "not-a-date"},
            {"id": "4", "name": "2026-12-01"},
        ]
    )
    assert latest_date is not None and latest_date["name"] == "2026-12-03"

    latest_pdf = pick_latest_time_pdf(
        [
            {"id": "p1", "name": "09-15.pdf"},
            {"id": "p2", "name": "13-40.pdf"},
            {"id": "p3", "name": "13-05.pdf"},
            {"id": "p4", "name": "readme.pdf"},
        ]
    )
    assert latest_pdf is not None and latest_pdf["name"] == "13-40.pdf"


def test_drive_account_store_switch_and_delete(tmp_path: Path) -> None:
    store = DriveAccountStore(tmp_path / "gdrive_accounts.json")
    store.upsert_account(
        email="user1@gmail.com",
        display_name="User One",
        access_token="tok-1",
        refresh_token="ref-1",
        expires_in=3600,
    )
    store.upsert_account(
        email="user2@gmail.com",
        display_name="User Two",
        access_token="tok-2",
        refresh_token="ref-2",
        expires_in=3600,
    )
    active, accounts = store.list_public_accounts()
    assert active == "user2@gmail.com"
    assert len(accounts) == 2
    assert "access_token" not in accounts[0]
    assert "refresh_token" not in accounts[0]

    store.set_active_account("user1@gmail.com")
    active2, _ = store.list_public_accounts()
    assert active2 == "user1@gmail.com"

    store.remove_account("user1@gmail.com")
    active3, accounts3 = store.list_public_accounts()
    assert active3 == "user2@gmail.com"
    assert len(accounts3) == 1


def test_drive_mock_transport_traverses_custom_path_and_parses_pdf(tmp_path: Path) -> None:
    sample_pdf = build_sample_mock_pdf_bytes("Custom Path")
    deals = extract_deals_from_pdf_bytes(sample_pdf)
    assert len(deals) == 2
    assert deals[0].taca_item_id == "MOCK-PDF-101"
    assert deals[0].price_krw == 29900
    assert deals[0].original_price_krw == 49900

    # Mock Google Drive v3 API tree: root -> a -> b -> 2026-12-03 -> 13-10.pdf
    def _handler(req: httpx.Request) -> httpx.Response:
        q = req.url.params.get("q", "")
        if req.url.path == "/drive/v3/files":
            if "'root' in parents" in q and "name = 'a'" in q:
                return httpx.Response(200, json={"files": [{"id": "f_a", "name": "a"}]})
            if "'f_a' in parents" in q and "name = 'b'" in q:
                return httpx.Response(200, json={"files": [{"id": "f_b", "name": "b"}]})
            if "'f_b' in parents" in q:
                return httpx.Response(
                    200,
                    json={
                        "files": [
                            {"id": "d1", "name": "2026-12-01"},
                            {"id": "d2", "name": "2026-12-03"},
                        ]
                    },
                )
            if "'d2' in parents" in q:
                return httpx.Response(
                    200,
                    json={
                        "files": [
                            {"id": "pdf_old", "name": "09-00.pdf"},
                            {"id": "pdf_new", "name": "13-10.pdf"},
                        ]
                    },
                )
        if req.url.path == "/drive/v3/files/pdf_new":
            return httpx.Response(200, content=sample_pdf)
        raise AssertionError(f"Unexpected Drive API request: {req.url}")

    accounts_file = tmp_path / "gdrive_accounts.json"
    store = DriveAccountStore(accounts_file)
    store.upsert_account(
        email="tester@gmail.com",
        display_name="Tester",
        access_token="valid-tok",
        refresh_token="ref-tok",
        expires_in=3600,
    )

    client = GoogleDriveClient(
        client_id="cid",
        client_secret="csec",
        redirect_uri="http://127.0.0.1:8000/api/v1/drive/oauth/callback",
        transport=httpx.MockTransport(_handler),
    )
    match = client.fetch_latest_pdf_for_path("valid-tok", "a > b")
    assert match.date_folder == "2026-12-03"
    assert match.file_name == "13-10.pdf"

    # End-to-end sync into SQLite candidates
    db_path = tmp_path / "drive_sync.db"
    cfg = Settings(
        _env_file=None,
        app_env="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        google_drive_accounts_file=str(accounts_file),
    )
    engine = create_db_engine(cfg)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        ensure_default_data(s)
        save_drive_pdf_sources(
            s, [{"id": "custom_ab", "label": "커스텀", "path": "a > b", "enabled": True}]
        )
        out = sync_drive_pdfs_to_candidates(
            s,
            cfg,
            use_mock=False,
            transport=httpx.MockTransport(_handler),
            actor="admin",
        )
        assert out["total_created"] == 2
        assert out["results"][0]["date_folder"] == "2026-12-03"
        assert out["results"][0]["file_name"] == "13-10.pdf"
    engine.dispose()


def test_drive_config_and_mock_sync_api(tmp_path: Path) -> None:
    db_path = tmp_path / "drive_api.db"
    cfg = Settings(
        _env_file=None,
        app_env="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        google_drive_accounts_file=str(tmp_path / "gdrive_accounts.json"),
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

            get_cfg = await client.get("/api/v1/drive/config")
            assert get_cfg.status_code == 200
            sources = get_cfg.json()["sources"]
            assert any("hotdealmoa > jirumAlarm > toss" in s["path"] for s in sources)
            assert any("hotdealmoa > todaymoa > toss" in s["path"] for s in sources)

            # Update paths adding custom 'a > b'
            put_cfg = await client.put(
                "/api/v1/drive/config",
                headers=headers,
                json={
                    "sources": [
                        *sources,
                        {
                            "id": "custom_ab",
                            "label": "사용자 경로",
                            "path": "a > b",
                            "enabled": True,
                        },
                    ]
                },
            )
            assert put_cfg.status_code == 200
            assert len(put_cfg.json()["sources"]) == len(sources) + 1

            # Offline mock PDF sync populates candidates automatically
            sync_res = await client.post(
                "/api/v1/drive/sync",
                headers=headers,
                json={"use_mock": True},
            )
            assert sync_res.status_code == 200
            assert sync_res.json()["total_created"] >= 2

            # Bulk verify all pending candidates with item IDs -> moves to Review
            bulk_res = await client.post(
                "/api/v1/candidates/bulk-verify",
                headers=headers,
                json={"all_pending": True},
            )
            assert bulk_res.status_code == 200
            assert bulk_res.json()["moved_count"] >= 2
            assert bulk_res.json()["skipped_count"] == 0

    asyncio.run(_run())
    engine.dispose()


def test_drive_wildcard_expands_multiple_humong_sections() -> None:
    pdf_a = build_sample_mock_pdf_bytes("browse-best")
    pdf_b = build_sample_mock_pdf_bytes("cat-food")

    def _handler(req: httpx.Request) -> httpx.Response:
        q = req.url.params.get("q", "")
        if req.url.path == "/drive/v3/files":
            if "'root' in parents" in q and "name = 'hotdealmoa'" in q:
                return httpx.Response(200, json={"files": [{"id": "f_root", "name": "hotdealmoa"}]})
            if "'f_root' in parents" in q and "name = 'humong'" in q:
                return httpx.Response(200, json={"files": [{"id": "f_humong", "name": "humong"}]})
            if "'f_humong' in parents" in q:
                return httpx.Response(
                    200,
                    json={
                        "files": [
                            {"id": "s1", "name": "browse-best"},
                            {"id": "s2", "name": "cat-food"},
                            {"id": "s3", "name": "empty-section"},
                        ]
                    },
                )
            if "'s1' in parents" in q:
                return httpx.Response(200, json={"files": [{"id": "d_s1", "name": "2026-12-03"}]})
            if "'s2' in parents" in q:
                return httpx.Response(200, json={"files": [{"id": "d_s2", "name": "2026-12-03"}]})
            if "'s3' in parents" in q:
                return httpx.Response(200, json={"files": []})
            if "'d_s1' in parents" in q:
                return httpx.Response(200, json={"files": [{"id": "p_s1", "name": "16-56.pdf"}]})
            if "'d_s2' in parents" in q:
                return httpx.Response(200, json={"files": [{"id": "p_s2", "name": "16-57.pdf"}]})
        if req.url.path == "/drive/v3/files/p_s1":
            return httpx.Response(200, content=pdf_a)
        if req.url.path == "/drive/v3/files/p_s2":
            return httpx.Response(200, content=pdf_b)
        raise AssertionError(f"Unexpected: {req.url}")

    client = GoogleDriveClient(
        client_id="cid",
        client_secret="csec",
        redirect_uri="http://127.0.0.1:8000/api/v1/drive/oauth/callback",
        transport=httpx.MockTransport(_handler),
    )
    matches = client.fetch_latest_pdfs_for_path("tok", "hotdealmoa > humong > *")
    assert [m.section_name for m in matches] == ["browse-best", "cat-food"]
    assert matches[0].file_name == "16-56.pdf"
    assert matches[1].file_name == "16-57.pdf"
