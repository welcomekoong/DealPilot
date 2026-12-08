from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select

from app.api.deps import check_idempotency, require_admin, require_csrf, store_idempotency
from app.api.schemas import (
    CandidateBulkVerifyRequest,
    CandidateCreateRequest,
    CandidateVerifyRequest,
    DriveConfigUpdateRequest,
    DriveSyncRequest,
    LinkIssueRequest,
    LoginRequest,
    ManualAdminLinkRequest,
    PauseRequest,
    PostApproveRequest,
    PostCancelRequest,
    PostCreateRequest,
    PostReconcileRequest,
    PostScheduleRequest,
    PostUpdateRequest,
    TrendImportRequest,
)
from app.config import Settings, get_settings
from app.db import check_db_ready, get_session
from app.domain.models import (
    AdminUser,
    AffiliateLink,
    AuditEvent,
    Candidate,
    Job,
    Post,
    Product,
    ProductCache,
    Source,
    TrendCandidate,
    TrendIngestFile,
    TrendKeyword,
    TrendObservation,
    TrendRun,
    WorkerHeartbeat,
)
from app.providers.gdrive import DriveAccountStore, GoogleDriveClient, GoogleDriveError
from app.providers.naver_shopping import NaverShoppingClient
from app.providers.threads import (
    MockSocialProvider,
    ThreadsApiError,
    ThreadsOAuthStateStore,
    ThreadsSocialProvider,
)
from app.providers.toss import MockAffiliateProvider, TossAffiliateProvider
from app.providers.trends import ManualTrendProvider
from app.services.auth import (
    CSRF_COOKIE_NAME,
    GUEST_LOGIN,
    SESSION_COOKIE_NAME,
    AuthContext,
    ensure_utc,
    get_or_create_guest_user,
    issue_session,
    login_rate_limiter,
    revoke_session,
    verify_password,
)
from app.services.deals import (
    DealRuleError,
    approve_post,
    cancel_post,
    create_post_draft,
    issue_live_toss_affiliate_link,
    issue_mock_affiliate_link,
    purge_expired_caches,
    reconcile_post,
    register_manual_admin_link,
    register_manual_candidate,
    schedule_post,
    update_post_draft,
    verify_candidate,
)
from app.services.pdf_deals import (
    get_drive_pdf_sources,
    list_pdf_extract_logs,
    save_drive_pdf_sources,
    sync_drive_pdfs_to_candidates,
)
from app.services.recommendations import build_candidate_recommendations
from app.services.seed import ensure_default_data, is_globally_paused, set_global_pause
from app.services.trend_plan import build_trend_schedule_plan, is_observation_stale
from app.services.trends import (
    discover_candidates_for_observation,
    ingest_trend_scan_item,
    scan_trend_inbox,
)
from app.worker import SingleDbWorker

router = APIRouter(prefix="/api/v1")
drive_oauth_state_store = ThreadsOAuthStateStore()
threads_oauth_state_store = ThreadsOAuthStateStore()


def _raise_rule_error(exc: DealRuleError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    ) from exc


# ---------------------------------------------------------------------------
# Health & System
# ---------------------------------------------------------------------------


@router.get("/healthz", tags=["system"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", tags=["system"])
def readyz(
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    db_status = check_db_ready(session)
    worker_row = session.exec(
        select(WorkerHeartbeat).where(WorkerHeartbeat.worker_name == "primary")
    ).first()

    now_utc = datetime.now(UTC)
    worker_stale = True
    last_heartbeat_iso: str | None = None
    last_scan_iso: str | None = None
    if worker_row is not None:
        hb = ensure_utc(worker_row.last_heartbeat_at)
        last_heartbeat_iso = hb.isoformat()
        worker_stale = (now_utc - hb).total_seconds() > 60
        if worker_row.last_trend_scan_at is not None:
            last_scan_iso = ensure_utc(worker_row.last_trend_scan_at).isoformat()

    trend_plan = build_trend_schedule_plan(
        now_utc=now_utc,
        poll_interval_seconds=settings.trend_poll_seconds,
    )

    return {
        "status": "ready" if db_status["ok"] else "degraded",
        "db": db_status,
        "safety": settings.public_safety_flags(),
        "worker": {
            "name": "primary",
            "status": worker_row.status if worker_row else "NOT_STARTED",
            "last_heartbeat_at": last_heartbeat_iso,
            "last_trend_scan_at": last_scan_iso,
            "stale": worker_stale,
        },
        "trend_plan": trend_plan.to_dict(),
    }


@router.get("/system/status", tags=["system"])
def system_status(
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    ready = readyz(settings=settings, session=session)
    return {
        "service": "DealPilot",
        "version": "0.4.0-phase1",
        "timezone_display": "Asia/Seoul",
        "timezone_storage": "UTC",
        "revenue_summary": None,
        "readiness": ready,
    }


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


def _set_auth_cookies(
    response: Response,
    request: Request,
    settings: Settings,
    raw_token: str,
    csrf_token: str,
) -> None:
    is_https = (request.headers.get("X-Forwarded-Proto") or "").lower() == "https"
    secure_cookie = settings.app_env == "production" or is_https
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=secure_cookie,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=secure_cookie,
        path="/",
    )


@router.post("/auth/login", tags=["auth"])
def auth_login(
    body: LoginRequest,
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    client_host = request.client.host if request.client else "local"
    rate_key = f"{client_host}:{body.login.strip()}"
    if login_rate_limiter.is_blocked(rate_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "LOGIN_RATE_LIMITED",
                "message": "로그인 시도 횟수를 초과했습니다. 잠시 후 다시 시도하세요.",
            },
        )

    user = session.exec(select(AdminUser).where(AdminUser.login == body.login.strip())).first()
    if user is None or not user.active or not verify_password(body.password, user.password_hash):
        login_rate_limiter.record_failure(rate_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "INVALID_CREDENTIALS",
                "message": "아이디 또는 비밀번호가 올바르지 않습니다.",
            },
        )

    login_rate_limiter.reset(rate_key)
    raw_token, csrf_token, _row = issue_session(session, user)
    _set_auth_cookies(response, request, settings, raw_token, csrf_token)
    role = "guest" if user.login == GUEST_LOGIN else "admin"
    return {"id": user.id, "login": user.login, "role": role, "csrf_token": csrf_token}


@router.post("/auth/guest", tags=["auth"])
def auth_guest_login(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    user = get_or_create_guest_user(session)
    raw_token, csrf_token, _row = issue_session(session, user)
    _set_auth_cookies(response, request, settings, raw_token, csrf_token)
    return {"id": user.id, "login": user.login, "role": "guest", "csrf_token": csrf_token}


@router.post("/auth/logout", tags=["auth"])
def auth_logout(
    response: Response,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, str]:
    revoke_session(session, auth_ctx)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    return {"status": "logged_out"}


@router.get("/auth/me", tags=["auth"])
def auth_me(
    auth_ctx: AuthContext = Depends(require_admin),  # noqa: B008
) -> dict[str, str]:
    role = "guest" if auth_ctx.user.login == GUEST_LOGIN else "admin"
    return {
        "id": auth_ctx.user.id,
        "login": auth_ctx.user.login,
        "role": role,
        "csrf_token": auth_ctx.session.csrf_token,
    }


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


@router.get("/dashboard", tags=["dashboard"])
def get_dashboard(
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    ensure_default_data(session)
    now_utc = datetime.now(UTC)
    ready = readyz(settings=settings, session=session)
    paused, pause_reason = is_globally_paused(session)

    candidates = session.exec(select(Candidate)).all()
    posts = session.exec(select(Post)).all()
    latest_run = session.exec(
        select(TrendRun).order_by(TrendRun.slot_at_utc.desc())  # type: ignore[union-attr]
    ).first()
    discovered_count = len(session.exec(select(TrendCandidate)).all())

    last_observed = ensure_utc(latest_run.observed_at_utc) if latest_run else None
    last_received = ensure_utc(latest_run.received_at_utc) if latest_run else None
    trend_stale = is_observation_stale(last_observed, now_utc=now_utc)
    trend_plan = build_trend_schedule_plan(
        now_utc=now_utc,
        poll_interval_seconds=settings.trend_poll_seconds,
    )

    return {
        "mode": settings.provider_mode,
        "simulation_mode": settings.provider_mode == "mock" or not settings.live_publish,
        "global_pause": {"paused": paused, "reason": pause_reason},
        "counts": {
            "candidates_total": len(candidates),
            "candidates_needs_review": sum(
                1 for c in candidates if c.status in ("NEW", "NEEDS_REVIEW")
            ),
            "candidates_verified": sum(1 for c in candidates if c.status == "VERIFIED"),
            "posts_review": sum(1 for p in posts if p.status in ("DRAFT", "REVIEW", "APPROVED")),
            "posts_scheduled": sum(1 for p in posts if p.status == "SCHEDULED"),
            "posts_published": sum(1 for p in posts if p.status == "PUBLISHED"),
            "posts_unknown": sum(1 for p in posts if p.status == "UNKNOWN"),
            "posts_failed": sum(1 for p in posts if p.status == "FAILED"),
        },
        "revenue": None,  # Unconnected revenue must remain null ('-'), never 0
        "worker": ready["worker"],
        "safety": ready["safety"],
        "trend": {
            "status": "MOCK"
            if settings.provider_mode == "mock"
            else ("OFF" if not settings.trend_import_enabled else "ACTIVE"),
            "last_observed_at": last_observed.isoformat() if last_observed else None,
            "last_received_at": last_received.isoformat() if last_received else None,
            "last_scan_at": ready["worker"]["last_trend_scan_at"],  # type: ignore[index]
            "next_slot_at": trend_plan.next_expected_slot_utc.isoformat(),
            "stale": trend_stale,
            "discovered_count": discovered_count,
        },
    }


# ---------------------------------------------------------------------------
# Trends
# ---------------------------------------------------------------------------


@router.get("/trends", tags=["trends"])
def list_trends(
    run_id: str | None = Query(default=None),
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    run: TrendRun | None
    if run_id:
        run = session.get(TrendRun, run_id)
    else:
        run = session.exec(
            select(TrendRun).order_by(TrendRun.slot_at_utc.desc())  # type: ignore[union-attr]
        ).first()

    if run is None:
        return {"run": None, "items": []}

    observations = session.exec(
        select(TrendObservation).where(TrendObservation.run_id == run.id)
    ).all()
    observations.sort(key=lambda o: (o.rank is None, o.rank or 999))

    items = []
    for obs in observations:
        kw = session.get(TrendKeyword, obs.keyword_id)
        linked = session.exec(
            select(TrendCandidate).where(TrendCandidate.observation_id == obs.id)
        ).all()
        items.append(
            {
                "observation_id": obs.id,
                "keyword": kw.display_keyword if kw else "",
                "normalized_keyword": kw.normalized_keyword if kw else "",
                "rank": obs.rank,
                "rank_delta": obs.rank_delta,
                "movement": obs.movement,
                "observed_at": ensure_utc(obs.observed_at_utc).isoformat(),
                "candidate_count": len(linked),
            }
        )

    return {
        "run": {
            "id": run.id,
            "mode": run.mode,
            "slot_at_utc": ensure_utc(run.slot_at_utc).isoformat(),
            "observed_at_utc": ensure_utc(run.observed_at_utc).isoformat(),
            "received_at_utc": ensure_utc(run.received_at_utc).isoformat(),
            "status": run.status,
            "keyword_count": run.keyword_count,
        },
        "items": items,
    }


@router.get("/trends/runs", tags=["trends"])
def list_trend_runs(
    limit: int = Query(default=24, ge=1, le=100),
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    runs = session.exec(
        select(TrendRun).order_by(TrendRun.slot_at_utc.desc()).limit(limit)  # type: ignore[union-attr]
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "mode": r.mode,
                "slot_at_utc": ensure_utc(r.slot_at_utc).isoformat(),
                "observed_at_utc": ensure_utc(r.observed_at_utc).isoformat(),
                "received_at_utc": ensure_utc(r.received_at_utc).isoformat(),
                "status": r.status,
                "keyword_count": r.keyword_count,
            }
            for r in runs
        ]
    }


@router.get("/trends/files", tags=["trends"])
def list_trend_files(
    limit: int = Query(default=50, ge=1, le=100),
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    files = session.exec(
        select(TrendIngestFile).order_by(TrendIngestFile.received_at_utc.desc()).limit(limit)  # type: ignore[union-attr]
    ).all()
    return {
        "items": [
            {
                "id": f.id,
                "mode": f.mode,
                "basename": f.basename,
                "slot_at_utc": ensure_utc(f.slot_at_utc).isoformat() if f.slot_at_utc else None,
                "received_at_utc": ensure_utc(f.received_at_utc).isoformat(),
                "status": f.status,
                "sanitized_error": f.sanitized_error,
            }
            for f in files
        ]
    }


@router.post("/trends/import", status_code=status.HTTP_201_CREATED, tags=["trends"])
def import_trend_manual(
    body: TrendImportRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    cached = check_idempotency(
        session, key=idempotency_key, route="/trends/import", payload=body.model_dump()
    )
    if cached is not None:
        response.status_code = cached[0]
        return cached[1]

    provider = ManualTrendProvider(live_import_enabled=settings.trend_import_enabled)
    scan_item = provider.parse(body.raw_json, label=body.label)
    record = ingest_trend_scan_item(session, scan_item, actor=auth_ctx.user.login)

    if record.status in ("INVALID", "BLOCKED_DISABLED", "EXPIRED"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": record.status,
                "message": record.sanitized_error or "유효하지 않은 JSON입니다.",
            },
        )
    if record.status in ("DUPLICATE", "CONFLICT"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": record.status,
                "message": record.sanitized_error or "중복 또는 충돌입니다.",
            },
        )

    result = {
        "id": record.id,
        "status": record.status,
        "basename": record.basename,
        "slot_at_utc": ensure_utc(record.slot_at_utc).isoformat() if record.slot_at_utc else None,
        "sanitized_error": record.sanitized_error,
    }
    store_idempotency(
        session,
        key=idempotency_key,
        route="/trends/import",
        payload=body.model_dump(),
        status_code=status.HTTP_201_CREATED,
        response_body=result,
    )
    return result


@router.post("/trends/scan", status_code=status.HTTP_202_ACCEPTED, tags=["trends"])
def trigger_trend_scan(
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    records = scan_trend_inbox(session, settings, actor=auth_ctx.user.login)
    return {
        "status": "scanned",
        "processed_count": len(records),
        "results": [
            {"basename": r.basename, "status": r.status, "error": r.sanitized_error}
            for r in records
        ],
    }


@router.post("/trends/{observation_id}/discover", tags=["trends"])
def discover_from_observation(
    observation_id: str,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        candidates = discover_candidates_for_observation(
            session, observation_id, limit=2, actor=auth_ctx.user.login
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "OBSERVATION_NOT_FOUND", "message": str(exc)},
        ) from exc
    return {
        "observation_id": observation_id,
        "candidates": [
            {"id": c.id, "title": c.title, "status": c.status, "score": c.score} for c in candidates
        ],
    }


# ---------------------------------------------------------------------------
# Sources, Candidates, Products, Links
# ---------------------------------------------------------------------------


@router.get("/sources", tags=["sources"])
def list_sources(
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    ensure_default_data(session)
    rows = session.exec(select(Source)).all()
    return {
        "items": [
            {
                "id": s.id,
                "code": s.code,
                "name": s.name,
                "enabled": s.enabled,
                "status": s.status,
                "interval_minutes": s.interval_minutes,
            }
            for s in rows
        ]
    }


def _serialize_candidate(c: Candidate) -> dict[str, object]:
    return {
        "id": c.id,
        "source_id": c.source_id,
        "source_key": c.source_key,
        "source_ref": c.source_ref,
        "normalized_url": c.normalized_url,
        "title": c.title,
        "price_krw": c.price_krw,
        "original_price_krw": c.original_price_krw,
        "conditions": c.conditions,
        "sold_out": c.sold_out,
        "taca_id": c.taca_id,
        "taca_item_id": c.taca_item_id,
        "status": c.status,
        "score": c.score,
        "score_breakdown": json.loads(c.score_breakdown_json or "{}"),
        "seen_at": ensure_utc(c.seen_at).isoformat(),
    }


@router.post("/candidates", status_code=status.HTTP_201_CREATED, tags=["candidates"])
def create_candidate(
    body: CandidateCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    cached = check_idempotency(
        session, key=idempotency_key, route="/candidates", payload=body.model_dump()
    )
    if cached is not None:
        response.status_code = cached[0]
        return cached[1]

    try:
        cand = register_manual_candidate(
            session,
            title=body.title,
            price_krw=body.price_krw,
            original_price_krw=body.original_price_krw,
            taca_item_id=body.taca_item_id,
            taca_id=body.taca_id,
            url=body.url,
            conditions=body.conditions,
            sold_out=body.sold_out,
            source_ref=body.source_ref,
            actor=auth_ctx.user.login,
        )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    result = _serialize_candidate(cand)
    store_idempotency(
        session,
        key=idempotency_key,
        route="/candidates",
        payload=body.model_dump(),
        status_code=status.HTTP_201_CREATED,
        response_body=result,
    )
    return result


@router.get("/candidates", tags=["candidates"])
def list_candidates(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=100),
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    stmt = select(Candidate).order_by(Candidate.created_at.desc()).limit(limit)  # type: ignore[union-attr]
    if status_filter:
        stmt = (
            select(Candidate)
            .where(Candidate.status == status_filter)
            .order_by(Candidate.created_at.desc())  # type: ignore[union-attr]
            .limit(limit)
        )
    rows = session.exec(stmt).all()
    return {"items": [_serialize_candidate(c) for c in rows]}


@router.get("/candidates/recommendations", tags=["candidates"])
def get_candidate_recommendations(
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    return build_candidate_recommendations(session)


@router.post("/candidates/{candidate_id}/verify", tags=["candidates"])
def verify_candidate_route(
    candidate_id: str,
    body: CandidateVerifyRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        cand, product, cache = verify_candidate(
            session,
            candidate_id=candidate_id,
            verified_item_id=body.verified_item_id,
            price_krw=body.price_krw,
            original_price_krw=body.original_price_krw,
            sold_out=body.sold_out,
            conditions=body.conditions,
            taca_id=body.taca_id,
            method=body.method,
            actor=auth_ctx.user.login,
        )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    return {
        "candidate": _serialize_candidate(cand),
        "product": {
            "id": product.id,
            "taca_item_id": product.taca_item_id,
            "name": cache.name,
            "price_krw": cache.price_krw,
            "verified_at": ensure_utc(cache.verified_at).isoformat(),
            "expires_at": ensure_utc(cache.expires_at).isoformat(),
        },
    }


@router.post("/candidates/bulk-verify", tags=["candidates"])
def bulk_verify_candidates_route(
    body: CandidateBulkVerifyRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    if body.all_pending:
        targets = session.exec(
            select(Candidate).where(Candidate.status.in_(["NEW", "NEEDS_REVIEW"]))
        ).all()
    else:
        targets = [
            c
            for cid in body.candidate_ids
            if (c := session.get(Candidate, cid)) is not None and c.status != "VERIFIED"
        ]

    moved_ids: list[str] = []
    skipped: list[dict[str, str]] = []
    for cand in targets:
        if not cand.taca_item_id or not cand.taca_item_id.strip():
            skipped.append({"id": cand.id, "title": cand.title, "reason": "옵션 상품 ID 없음"})
            continue
        if not cand.price_krw or cand.price_krw <= 0:
            skipped.append({"id": cand.id, "title": cand.title, "reason": "가격 정보 없음"})
            continue
        if cand.sold_out:
            skipped.append({"id": cand.id, "title": cand.title, "reason": "품절 상품"})
            continue
        try:
            verify_candidate(
                session,
                candidate_id=cand.id,
                verified_item_id=cand.taca_item_id,
                price_krw=cand.price_krw,
                original_price_krw=cand.original_price_krw,
                sold_out=False,
                conditions=cand.conditions,
                taca_id=cand.taca_id,
                method="BULK_REVIEW",
                actor=auth_ctx.user.login,
            )
            moved_ids.append(cand.id)
        except DealRuleError as exc:
            skipped.append({"id": cand.id, "title": cand.title, "reason": exc.message})

    return {
        "moved_count": len(moved_ids),
        "skipped_count": len(skipped),
        "moved_ids": moved_ids,
        "skipped": skipped,
    }


@router.get("/products", tags=["products"])
def list_products(
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    products = session.exec(
        select(Product).order_by(Product.created_at.desc())  # type: ignore[union-attr]
    ).all()
    items = []
    for p in products:
        cache = session.get(ProductCache, p.id)
        links = session.exec(select(AffiliateLink).where(AffiliateLink.product_id == p.id)).all()
        items.append(
            {
                "id": p.id,
                "taca_item_id": p.taca_item_id,
                "taca_id": p.taca_id,
                "name": cache.name if cache else "",
                "price_krw": cache.price_krw if cache else None,
                "verified_at": ensure_utc(cache.verified_at).isoformat() if cache else None,
                "links": [
                    {
                        "id": lk.id,
                        "short_url": lk.short_url,
                        "origin_type": lk.origin_type,
                        "subtag_key": lk.subtag_key,
                    }
                    for lk in links
                ],
            }
        )
    return {"items": items}


@router.post("/products/{product_id}/links", status_code=status.HTTP_201_CREATED, tags=["products"])
def issue_product_link(
    product_id: str,
    body: LinkIssueRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        if settings.provider_mode == "live" and settings.toss_live_enabled:
            provider = TossAffiliateProvider(
                access_key=settings.toss_access_key,
                secret_key=settings.toss_secret_key,
                publisher_id=settings.toss_publisher_id,
                token_url=settings.toss_token_url,
                api_base=settings.toss_api_base,
                live_enabled=settings.toss_live_enabled,
                local_rps=settings.toss_local_rps,
                daily_link_limit=settings.toss_daily_link_limit,
            )
            link = issue_live_toss_affiliate_link(
                session,
                product_id=product_id,
                provider=provider,
                publisher_id=settings.toss_publisher_id or body.publisher_id,
                subtag_key=body.subtag_key,
                actor=auth_ctx.user.login,
            )
        else:
            link = issue_mock_affiliate_link(
                session,
                product_id=product_id,
                publisher_id=body.publisher_id,
                subtag_key=body.subtag_key,
                actor=auth_ctx.user.login,
            )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    return {
        "id": link.id,
        "product_id": link.product_id,
        "publisher_id": link.publisher_id,
        "subtag_key": link.subtag_key,
        "short_url": link.short_url,
        "origin_url": link.origin_url,
        "origin_type": link.origin_type,
    }


@router.post(
    "/products/{product_id}/links/manual",
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
def register_manual_link_route(
    product_id: str,
    body: ManualAdminLinkRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        link = register_manual_admin_link(
            session,
            product_id=product_id,
            short_url=body.short_url,
            publisher_id=body.publisher_id,
            subtag_key=body.subtag_key,
            evidence=body.evidence,
            actor=auth_ctx.user.login,
        )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    return {
        "id": link.id,
        "product_id": link.product_id,
        "publisher_id": link.publisher_id,
        "subtag_key": link.subtag_key,
        "short_url": link.short_url,
        "origin_url": link.origin_url,
        "origin_type": link.origin_type,
    }


@router.post("/connections/{provider}/check", tags=["connections"])
def check_provider_connection(
    provider: str,
    _auth: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> dict[str, object]:
    clean = provider.strip().lower()
    if clean == "toss":
        if settings.provider_mode == "mock":
            res = MockAffiliateProvider().check_connection()
        else:
            res = TossAffiliateProvider(
                access_key=settings.toss_access_key,
                secret_key=settings.toss_secret_key,
                publisher_id=settings.toss_publisher_id,
                token_url=settings.toss_token_url,
                api_base=settings.toss_api_base,
                live_enabled=settings.toss_live_enabled,
                local_rps=settings.toss_local_rps,
                daily_link_limit=settings.toss_daily_link_limit,
            ).check_connection()
        return {
            "provider": res.provider,
            "mode": res.mode,
            "live_enabled": res.live_enabled,
            "credentials_configured": res.credentials_configured,
            "health_ok": res.health_ok,
            "read_capability": res.read_capability,
            "write_capability": res.write_capability,
            "status": res.status,
            "detail": res.detail,
        }
    if clean == "threads":
        if settings.provider_mode == "mock" or not settings.live_publish:
            t_res = (
                MockSocialProvider().check_connection()
                if settings.provider_mode == "mock"
                else ThreadsSocialProvider(
                    user_id=settings.threads_user_id,
                    access_token=settings.threads_access_token,
                    api_base=settings.threads_api_base,
                    live_publish=False,
                ).check_connection()
            )
        else:
            t_res = ThreadsSocialProvider(
                user_id=settings.threads_user_id,
                access_token=settings.threads_access_token,
                app_id=settings.threads_app_id,
                app_secret=settings.threads_app_secret,
                redirect_uri=settings.threads_redirect_uri,
                api_base=settings.threads_api_base,
                live_publish=settings.live_publish,
            ).check_connection()
        return {
            "provider": t_res.provider,
            "mode": t_res.mode,
            "live_enabled": t_res.live_publish,
            "credentials_configured": t_res.credentials_configured,
            "health_ok": t_res.publish_capable,
            "read_capability": t_res.insights_capable,
            "write_capability": t_res.publish_capable,
            "status": t_res.status,
            "detail": t_res.detail,
        }
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"code": "UNKNOWN_PROVIDER", "message": f"지원하지 않는 provider입니다: {provider}"},
    )


# ---------------------------------------------------------------------------
# Posts, Jobs, Settings
# ---------------------------------------------------------------------------


def _serialize_post(session: Session, p: Post) -> dict[str, object]:
    cache = session.get(ProductCache, p.product_id)
    link = session.get(AffiliateLink, p.link_id)
    return {
        "id": p.id,
        "product_id": p.product_id,
        "product_name": cache.name if cache else "",
        "link_id": p.link_id,
        "short_url": link.short_url if link else "",
        "status": p.status,
        "draft_text": p.draft_text,
        "version": p.version,
        "approved_version": p.approved_version,
        "approved_at": ensure_utc(p.approved_at).isoformat() if p.approved_at else None,
        "scheduled_at": ensure_utc(p.scheduled_at).isoformat() if p.scheduled_at else None,
        "container_id": p.container_id,
        "thread_id": p.thread_id,
        "permalink": p.permalink,
        "published_at": ensure_utc(p.published_at).isoformat() if p.published_at else None,
        "last_error": p.last_error,
        "updated_at": ensure_utc(p.updated_at).isoformat(),
    }


@router.post("/posts", status_code=status.HTTP_201_CREATED, tags=["posts"])
def create_post_route(
    body: PostCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    cached = check_idempotency(
        session, key=idempotency_key, route="/posts", payload=body.model_dump()
    )
    if cached is not None:
        response.status_code = cached[0]
        return cached[1]
    try:
        post = create_post_draft(
            session,
            product_id=body.product_id,
            link_id=body.link_id,
            custom_text=body.draft_text,
            actor=auth_ctx.user.login,
        )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    result = _serialize_post(session, post)
    store_idempotency(
        session,
        key=idempotency_key,
        route="/posts",
        payload=body.model_dump(),
        status_code=status.HTTP_201_CREATED,
        response_body=result,
    )
    return result


@router.get("/posts", tags=["posts"])
def list_posts(
    status_filter: str | None = Query(default=None, alias="status"),
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    stmt = select(Post).order_by(Post.created_at.desc())  # type: ignore[union-attr]
    if status_filter:
        stmt = (
            select(Post).where(Post.status == status_filter).order_by(Post.created_at.desc())  # type: ignore[union-attr]
        )
    rows = session.exec(stmt).all()
    return {"items": [_serialize_post(session, p) for p in rows]}


@router.patch("/posts/{post_id}", tags=["posts"])
def patch_post_route(
    post_id: str,
    body: PostUpdateRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        post = update_post_draft(
            session,
            post_id=post_id,
            version=body.version,
            text=body.text,
            actor=auth_ctx.user.login,
        )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    return _serialize_post(session, post)


@router.post("/posts/{post_id}/approve", tags=["posts"])
def approve_post_route(
    post_id: str,
    body: PostApproveRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        post = approve_post(
            session,
            post_id=post_id,
            version=body.version,
            ack_policy=body.ack_policy,
            actor=auth_ctx.user.login,
        )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    return _serialize_post(session, post)


@router.post("/posts/{post_id}/schedule", tags=["posts"])
def schedule_post_route(
    post_id: str,
    body: PostScheduleRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        post, job = schedule_post(
            session,
            post_id=post_id,
            version=body.version,
            scheduled_at_utc=body.scheduled_at,
            actor=auth_ctx.user.login,
        )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    return {"post": _serialize_post(session, post), "job_id": job.id}


@router.post("/posts/{post_id}/cancel", tags=["posts"])
def cancel_post_route(
    post_id: str,
    body: PostCancelRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        post = cancel_post(
            session,
            post_id=post_id,
            version=body.version,
            reason=body.reason,
            actor=auth_ctx.user.login,
        )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    return _serialize_post(session, post)


@router.post("/posts/{post_id}/reconcile", tags=["posts"])
def reconcile_post_route(
    post_id: str,
    body: PostReconcileRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        post = reconcile_post(
            session,
            post_id=post_id,
            resolution=body.resolution,
            evidence=body.evidence,
            actor=auth_ctx.user.login,
        )
    except DealRuleError as exc:
        _raise_rule_error(exc)
    return _serialize_post(session, post)


@router.get("/jobs", tags=["jobs"])
def list_jobs(
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    rows = session.exec(select(Job).order_by(Job.created_at.desc()).limit(50)).all()  # type: ignore[union-attr]
    return {
        "items": [
            {
                "id": j.id,
                "kind": j.kind,
                "ref_id": j.ref_id,
                "status": j.status,
                "run_at": ensure_utc(j.run_at).isoformat(),
                "attempts": j.attempts,
                "last_error": j.last_error,
            }
            for j in rows
        ]
    }


@router.post("/worker/run-once", tags=["jobs"])
def run_worker_once_mock(
    _auth: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    if settings.provider_mode != "mock":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "MOCK_ONLY",
                "message": "수동 Worker 1회 실행은 Mock 모드에서만 허용됩니다.",
            },
        )
    worker = SingleDbWorker(settings=settings, engine=session.get_bind())  # type: ignore[arg-type]
    return worker.run_once(force_trend_scan=False)


@router.get("/settings", tags=["settings"])
def get_settings_route(
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    paused, reason = is_globally_paused(session)
    return {
        "safety": settings.public_safety_flags(),
        "global_pause": {"paused": paused, "reason": reason},
    }


@router.post("/settings/pause", tags=["settings"])
def set_pause_route(
    body: PauseRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    row = set_global_pause(session, paused=body.pause, reason=body.reason)
    session.add(
        AuditEvent(
            actor=auth_ctx.user.login,
            action="settings.pause",
            entity_id="global_pause",
            result="PAUSED" if body.pause else "RESUMED",
            at=datetime.now(UTC),
            sanitized_detail=body.reason.strip()[:200],
        )
    )
    session.commit()
    return {"paused": body.pause, "reason": body.reason.strip(), "version": row.version}


# ---------------------------------------------------------------------------
# Google Drive OAuth2, Account Switch & PDF Ingestion
# ---------------------------------------------------------------------------


def _drive_client(settings: Settings) -> GoogleDriveClient:
    return GoogleDriveClient(
        client_id=settings.google_drive_client_id,
        client_secret=settings.google_drive_client_secret,
        redirect_uri=settings.google_drive_redirect_uri,
    )


@router.get("/drive/config", tags=["drive"])
def get_drive_config_route(
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    store = DriveAccountStore(settings.resolved_drive_accounts_file())
    active_account, accounts = store.list_public_accounts()
    client = _drive_client(settings)
    return {
        "oauth_configured": client.oauth_configured,
        "accounts_file_name": settings.resolved_drive_accounts_file().name,
        "active_account": active_account,
        "accounts": accounts,
        "sources": get_drive_pdf_sources(session),
    }


@router.put("/drive/config", tags=["drive"])
def update_drive_config_route(
    body: DriveConfigUpdateRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    store = DriveAccountStore(settings.resolved_drive_accounts_file())
    try:
        if body.active_account is not None:
            store.set_active_account(body.active_account.strip())
        sources = (
            save_drive_pdf_sources(session, [s.model_dump() for s in body.sources])
            if body.sources is not None
            else get_drive_pdf_sources(session)
        )
    except GoogleDriveError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": exc.code, "message": exc.message},
        ) from exc

    active_account, accounts = store.list_public_accounts()
    session.add(
        AuditEvent(
            actor=auth_ctx.user.login,
            action="drive.config_update",
            entity_id=active_account or "none",
            result="OK",
            at=datetime.now(UTC),
            sanitized_detail=f"sources={len(sources)}",
        )
    )
    session.commit()
    return {
        "oauth_configured": _drive_client(settings).oauth_configured,
        "accounts_file_name": settings.resolved_drive_accounts_file().name,
        "active_account": active_account,
        "accounts": accounts,
        "sources": sources,
    }


@router.post("/drive/oauth/start", tags=["drive"])
def start_drive_oauth(
    _auth: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> dict[str, str]:
    client = _drive_client(settings)
    state = drive_oauth_state_store.issue_state()
    try:
        url = client.build_authorize_url(state=state)
    except GoogleDriveError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    return {"authorize_url": url}


@router.get("/drive/oauth/callback", tags=["drive"])
def drive_oauth_callback(
    code: str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> RedirectResponse:
    if error or not code or not drive_oauth_state_store.consume_state(state):
        return RedirectResponse(url="/settings?drive=error", status_code=302)
    client = _drive_client(settings)
    store = DriveAccountStore(settings.resolved_drive_accounts_file())
    try:
        info = client.exchange_code(code)
        store.upsert_account(
            email=info["email"],
            display_name=info["display_name"],
            access_token=info["access_token"],
            refresh_token=info["refresh_token"],
            expires_in=info["expires_in"],
            make_active=True,
        )
        session.add(
            AuditEvent(
                actor="oauth_callback",
                action="drive.account_connected",
                entity_id=info["email"],
                result="OK",
                at=datetime.now(UTC),
                sanitized_detail="Google Drive OAuth account connected",
            )
        )
        session.commit()
    except GoogleDriveError:
        return RedirectResponse(url="/settings?drive=error", status_code=302)
    return RedirectResponse(url="/settings?drive=connected", status_code=302)


@router.delete("/drive/accounts/{email}", tags=["drive"])
def delete_drive_account(
    email: str,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    store = DriveAccountStore(settings.resolved_drive_accounts_file())
    store.remove_account(email)
    active_account, accounts = store.list_public_accounts()
    session.add(
        AuditEvent(
            actor=auth_ctx.user.login,
            action="drive.account_removed",
            entity_id=email,
            result="OK",
            at=datetime.now(UTC),
            sanitized_detail="Google Drive account removed from local config",
        )
    )
    session.commit()
    return {"active_account": active_account, "accounts": accounts}


@router.post("/drive/sync", tags=["drive"])
def sync_drive_pdfs_route(
    body: DriveSyncRequest,
    auth_ctx: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    try:
        return sync_drive_pdfs_to_candidates(
            session,
            settings,
            use_mock=body.use_mock,
            actor=auth_ctx.user.login,
        )
    except GoogleDriveError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": exc.code, "message": exc.message},
        ) from exc


@router.get("/drive/logs", tags=["drive"])
def get_drive_extract_logs(
    limit: int = Query(default=50, ge=1, le=200),
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    return {"items": list_pdf_extract_logs(session, limit=limit)}


@router.post("/candidates/{candidate_id}/price-check", tags=["candidates"])
def check_candidate_market_price(
    candidate_id: str,
    _auth: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    cand = session.get(Candidate, candidate_id)
    if cand is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "NOT_FOUND", "message": "후보 상품을 찾을 수 없습니다."},
        )
    client = NaverShoppingClient(
        client_id=settings.naver_client_id,
        client_secret=settings.naver_client_secret,
    )
    return client.compare_candidate_price(title=cand.title, toss_price_krw=cand.price_krw)


@router.post("/worker/purge-cache", tags=["jobs"])
def trigger_purge_cache(
    _auth: AuthContext = Depends(require_csrf),  # noqa: B008
    session: Session = Depends(get_session),  # noqa: B008
) -> dict[str, int]:
    return purge_expired_caches(session)


@router.post("/connections/threads/oauth/start", tags=["connections"])
def start_threads_oauth(
    _auth: AuthContext = Depends(require_csrf),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> dict[str, str]:
    provider = ThreadsSocialProvider(
        user_id=settings.threads_user_id,
        access_token=settings.threads_access_token,
        app_id=settings.threads_app_id,
        app_secret=settings.threads_app_secret,
        redirect_uri=settings.threads_redirect_uri,
        api_base=settings.threads_api_base,
        live_publish=settings.live_publish,
    )
    state = threads_oauth_state_store.issue_state()
    try:
        url = provider.build_authorize_url(state=state)
    except ThreadsApiError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": exc.error_code, "message": exc.message},
        ) from exc
    return {"authorize_url": url}
