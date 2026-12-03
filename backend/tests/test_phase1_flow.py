from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlmodel import Session, SQLModel, select

from app.config import Settings, get_settings
from app.db import create_db_engine, get_session
from app.domain.models import Job, Post, PublishAttempt
from app.main import create_app
from app.services.auth import create_admin_user
from app.services.seed import ensure_default_data
from app.worker import SingleDbWorker


def _setup_test_app(tmp_path: Path):
    db_path = tmp_path / "phase1_test.db"
    cfg = Settings(
        _env_file=None,
        app_env="test",
        provider_mode="mock",
        live_publish=False,
        auto_collect=False,
        trend_import_enabled=False,
        auto_publish=False,
        database_url=f"sqlite:///{db_path.as_posix()}",
    )
    engine = create_db_engine(cfg)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        ensure_default_data(session)
        create_admin_user(session, login="operator", password="test-password-1234")

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: cfg

    def _override_session():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    return app, cfg, engine


def test_phase1_full_e2e_deal_and_trend_flow(tmp_path: Path) -> None:
    app, cfg, engine = _setup_test_app(tmp_path)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Unauthenticated access blocked
            unauth = await client.get("/api/v1/dashboard")
            assert unauth.status_code == 401

            # 2. Login + CSRF cookie/header
            login_res = await client.post(
                "/api/v1/auth/login",
                json={"login": "operator", "password": "test-password-1234"},
            )
            assert login_res.status_code == 200
            csrf = login_res.json()["csrf_token"]
            headers = {"X-CSRF-Token": csrf}

            # Missing CSRF on mutation must fail with 403
            no_csrf = await client.post("/api/v1/settings/pause", json={"pause": True})
            assert no_csrf.status_code == 403

            # 3. Manual trend import (rank_delta, duplicate, conflict, error->success)
            now_utc = datetime.now(UTC).replace(minute=5, second=0, microsecond=0)
            slot1_time = now_utc - timedelta(hours=1)
            slot2_time = now_utc

            payload_slot1 = json.dumps(
                {
                    "schema_version": "1.0",
                    "source": "toss_blue_ocean",
                    "mode": "mock",
                    "status": "success",
                    "collected_at": slot1_time.isoformat(),
                    "source_updated_at": None,
                    "keywords": [
                        {"rank": 1, "keyword": "온수매트"},
                        {"rank": 2, "keyword": "가습기"},
                    ],
                },
                ensure_ascii=False,
            )
            imp1 = await client.post(
                "/api/v1/trends/import",
                headers=headers,
                json={"raw_json": payload_slot1, "label": "slot1.json"},
            )
            assert imp1.status_code == 201

            # Duplicate same file -> 409 DUPLICATE
            dup1 = await client.post(
                "/api/v1/trends/import",
                headers=headers,
                json={"raw_json": payload_slot1, "label": "slot1_copy.json"},
            )
            assert dup1.status_code == 409

            # Conflicting payload for same slot1 -> 409 CONFLICT
            conflict_slot1 = json.dumps(
                {
                    "schema_version": "1.0",
                    "source": "toss_blue_ocean",
                    "mode": "mock",
                    "status": "success",
                    "collected_at": slot1_time.isoformat(),
                    "source_updated_at": None,
                    "keywords": [{"rank": 1, "keyword": "다른검색어"}],
                },
                ensure_ascii=False,
            )
            conf1 = await client.post(
                "/api/v1/trends/import",
                headers=headers,
                json={"raw_json": conflict_slot1, "label": "slot1_conflict.json"},
            )
            assert conf1.status_code == 409

            # Slot 2: error first, then success -> success must succeed and compute rank_delta!
            err_slot2 = json.dumps(
                {
                    "schema_version": "1.0",
                    "source": "toss_blue_ocean",
                    "mode": "mock",
                    "status": "error",
                    "collected_at": slot2_time.isoformat(),
                    "source_updated_at": None,
                    "keywords": [],
                    "error_code": "AUTH_REQUIRED",
                }
            )
            imp_err = await client.post(
                "/api/v1/trends/import",
                headers=headers,
                json={"raw_json": err_slot2, "label": "slot2_err.json"},
            )
            assert imp_err.status_code == 201
            assert imp_err.json()["status"] == "ERROR"

            ok_slot2 = json.dumps(
                {
                    "schema_version": "1.0",
                    "source": "toss_blue_ocean",
                    "mode": "mock",
                    "status": "success",
                    "collected_at": slot2_time.isoformat(),
                    "source_updated_at": None,
                    "keywords": [
                        {"rank": 1, "keyword": "가습기"},
                        {"rank": 2, "keyword": "온수매트"},
                        {"rank": 3, "keyword": "전기요"},
                    ],
                },
                ensure_ascii=False,
            )
            imp2 = await client.post(
                "/api/v1/trends/import",
                headers=headers,
                json={"raw_json": ok_slot2, "label": "slot2_ok.json"},
            )
            assert imp2.status_code == 201

            trends_res = await client.get("/api/v1/trends")
            assert trends_res.status_code == 200
            kw_map = {it["keyword"]: it for it in trends_res.json()["items"]}
            assert kw_map["가습기"]["rank_delta"] == 1
            assert kw_map["가습기"]["movement"] == "UP"
            assert kw_map["온수매트"]["rank_delta"] == -1
            assert kw_map["온수매트"]["movement"] == "DOWN"
            assert kw_map["전기요"]["movement"] == "NEW"

            # Discover mock candidates for "가습기"
            disc_res = await client.post(
                f"/api/v1/trends/{kw_map['가습기']['observation_id']}/discover",
                headers=headers,
            )
            assert disc_res.status_code == 200
            assert len(disc_res.json()["candidates"]) == 2

            # 4. Product register -> verify -> mock link -> draft -> approve -> publish
            cand_payload = {
                "title": "프리미엄 초음파 가습기 4L",
                "price_krw": 29900,
                "original_price_krw": 49900,
                "taca_item_id": "ITEM-90001",
                "url": "https://shopping.toss.im/products/ITEM-90001",
                "conditions": "무료배송",
                "sold_out": False,
            }
            cand_res = await client.post(
                "/api/v1/candidates",
                headers={**headers, "Idempotency-Key": "cand-key-1"},
                json=cand_payload,
            )
            assert cand_res.status_code == 201
            cand_id = cand_res.json()["id"]

            # Same Idempotency-Key + same payload -> replay
            cand_replay = await client.post(
                "/api/v1/candidates",
                headers={**headers, "Idempotency-Key": "cand-key-1"},
                json=cand_payload,
            )
            assert cand_replay.status_code == 201
            assert cand_replay.json()["id"] == cand_id

            # Same Idempotency-Key + different payload -> 409
            cand_conflict = await client.post(
                "/api/v1/candidates",
                headers={**headers, "Idempotency-Key": "cand-key-1"},
                json={**cand_payload, "title": "다른 상품"},
            )
            assert cand_conflict.status_code == 409

            verify_res = await client.post(
                f"/api/v1/candidates/{cand_id}/verify",
                headers=headers,
                json={
                    "verified_item_id": "ITEM-90001",
                    "price_krw": 29900,
                    "original_price_krw": 49900,
                    "sold_out": False,
                    "conditions": "무료배송",
                },
            )
            assert verify_res.status_code == 200
            product_id = verify_res.json()["product"]["id"]

            link_res = await client.post(
                f"/api/v1/products/{product_id}/links",
                headers=headers,
                json={"publisher_id": "mock-pub", "subtag_key": "threads"},
            )
            assert link_res.status_code == 201
            link_id = link_res.json()["id"]
            assert link_res.json()["short_url"].startswith("https://mock.sharelink.toss.im/s/")

            post_res = await client.post(
                "/api/v1/posts",
                headers=headers,
                json={"product_id": product_id, "link_id": link_id},
            )
            assert post_res.status_code == 201
            post = post_res.json()
            assert post["status"] == "REVIEW"
            assert post["draft_text"].startswith("[광고]")

            # Approve -> Edit must reset status back to REVIEW!
            app_res = await client.post(
                f"/api/v1/posts/{post['id']}/approve",
                headers=headers,
                json={"version": post["version"], "ack_policy": True},
            )
            assert app_res.status_code == 200
            assert app_res.json()["status"] == "APPROVED"

            edit_res = await client.patch(
                f"/api/v1/posts/{post['id']}",
                headers=headers,
                json={
                    "version": app_res.json()["version"],
                    "text": app_res.json()["draft_text"] + "\n(확인 완료)",
                },
            )
            assert edit_res.status_code == 200
            assert edit_res.json()["status"] == "REVIEW"
            assert edit_res.json()["approved_version"] is None

            # Re-approve & schedule due now
            app2 = await client.post(
                f"/api/v1/posts/{post['id']}/approve",
                headers=headers,
                json={"version": edit_res.json()["version"], "ack_policy": True},
            )
            assert app2.status_code == 200

            sched_res = await client.post(
                f"/api/v1/posts/{post['id']}/schedule",
                headers=headers,
                json={
                    "version": app2.json()["version"],
                    "scheduled_at": datetime.now(UTC).isoformat(),
                },
            )
            assert sched_res.status_code == 200
            assert sched_res.json()["post"]["status"] == "SCHEDULED"

            # Worker executes mock publish
            worker_res = await client.post("/api/v1/worker/run-once", headers=headers)
            assert worker_res.status_code == 200
            assert worker_res.json()["jobs_processed"] == 1

            posts_res = await client.get("/api/v1/posts")
            published_post = posts_res.json()["items"][0]
            assert published_post["status"] == "PUBLISHED"
            assert published_post["container_id"].startswith("mock_container_")
            assert published_post["thread_id"].startswith("mock_thread_")

            dash = await client.get("/api/v1/dashboard")
            assert dash.status_code == 200
            assert dash.json()["revenue"] is None
            assert dash.json()["counts"]["posts_published"] == 1

    asyncio.run(_run())
    engine.dispose()


def test_cancel_pause_and_unknown_reconcile_on_restart(tmp_path: Path) -> None:
    app, cfg, engine = _setup_test_app(tmp_path)

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            login_res = await client.post(
                "/api/v1/auth/login",
                json={"login": "operator", "password": "test-password-1234"},
            )
            headers = {"X-CSRF-Token": login_res.json()["csrf_token"]}

            # Register & verify product A -> cancel flow
            c1 = (
                await client.post(
                    "/api/v1/candidates",
                    headers=headers,
                    json={"title": "테스트 상품 A", "price_krw": 15000, "taca_item_id": "ITEM-A1"},
                )
            ).json()
            v1 = (
                await client.post(
                    f"/api/v1/candidates/{c1['id']}/verify",
                    headers=headers,
                    json={"verified_item_id": "ITEM-A1", "price_krw": 15000, "sold_out": False},
                )
            ).json()
            l1 = (
                await client.post(
                    f"/api/v1/products/{v1['product']['id']}/links",
                    headers=headers,
                    json={},
                )
            ).json()
            p1 = (
                await client.post(
                    "/api/v1/posts",
                    headers=headers,
                    json={"product_id": v1["product"]["id"], "link_id": l1["id"]},
                )
            ).json()
            p1_app = (
                await client.post(
                    f"/api/v1/posts/{p1['id']}/approve",
                    headers=headers,
                    json={"version": p1["version"], "ack_policy": True},
                )
            ).json()
            p1_sched = (
                await client.post(
                    f"/api/v1/posts/{p1['id']}/schedule",
                    headers=headers,
                    json={
                        "version": p1_app["version"],
                        "scheduled_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                    },
                )
            ).json()["post"]
            p1_cancel = await client.post(
                f"/api/v1/posts/{p1['id']}/cancel",
                headers=headers,
                json={"version": p1_sched["version"], "reason": "price_changed"},
            )
            assert p1_cancel.status_code == 200
            assert p1_cancel.json()["status"] == "CANCELED"

            # Register & verify product B -> simulated timeout -> UNKNOWN lock -> reconcile
            c2 = (
                await client.post(
                    "/api/v1/candidates",
                    headers=headers,
                    json={"title": "테스트 상품 B", "price_krw": 22000, "taca_item_id": "ITEM-B1"},
                )
            ).json()
            v2 = (
                await client.post(
                    f"/api/v1/candidates/{c2['id']}/verify",
                    headers=headers,
                    json={"verified_item_id": "ITEM-B1", "price_krw": 22000, "sold_out": False},
                )
            ).json()
            l2 = (
                await client.post(
                    f"/api/v1/products/{v2['product']['id']}/links",
                    headers=headers,
                    json={},
                )
            ).json()
            p2 = (
                await client.post(
                    "/api/v1/posts",
                    headers=headers,
                    json={"product_id": v2["product"]["id"], "link_id": l2["id"]},
                )
            ).json()
            p2_app = (
                await client.post(
                    f"/api/v1/posts/{p2['id']}/approve",
                    headers=headers,
                    json={"version": p2["version"], "ack_policy": True},
                )
            ).json()
            await client.post(
                f"/api/v1/posts/{p2['id']}/schedule",
                headers=headers,
                json={"version": p2_app["version"], "scheduled_at": datetime.now(UTC).isoformat()},
            )

            # Simulate worker publish timeout -> post MUST lock to UNKNOWN and never auto-republish
            worker = SingleDbWorker(settings=cfg, engine=engine)
            worker.run_once(simulate_publish_timeout=True)
            # Second tick must NOT republish UNKNOWN post
            worker.run_once(simulate_publish_timeout=False)

            with Session(engine) as s:
                post_b = s.get(Post, p2["id"])
                assert post_b is not None
                assert post_b.status == "UNKNOWN"
                assert post_b.container_id is not None
                attempts = s.exec(
                    select(PublishAttempt).where(PublishAttempt.post_id == p2["id"])
                ).all()
                assert len(attempts) == 2  # CREATE_CONTAINER + PUBLISH(UNKNOWN), no retry!
                jobs = s.exec(select(Job).where(Job.ref_id == p2["id"])).all()
                assert jobs[0].status == "UNKNOWN"

            # Reconcile UNKNOWN post manually
            rec = await client.post(
                f"/api/v1/posts/{p2['id']}/reconcile",
                headers=headers,
                json={"resolution": "MARK_FAILED", "evidence": "Threads 목록 확인 결과 미게시"},
            )
            assert rec.status_code == 200
            assert rec.json()["status"] == "FAILED"

    asyncio.run(_run())
    engine.dispose()
