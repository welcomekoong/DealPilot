from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlmodel import Session, select

from app.config import BACKEND_ROOT, Settings
from app.domain.models import (
    AuditEvent,
    Candidate,
    KeywordDiscoveryTask,
    Source,
    TrendCandidate,
    TrendIngestFile,
    TrendKeyword,
    TrendObservation,
    TrendRun,
)
from app.domain.trends import (
    TrendIngestStatus,
    TrendMode,
    TrendStatus,
    normalize_keyword,
)
from app.providers.resolver import MockKeywordProductResolver
from app.providers.trends import LocalFileTrendProvider, MockTrendProvider, TrendScanItem
from app.services.auth import ensure_utc
from app.services.seed import ensure_default_data

TREND_TTL = timedelta(hours=24)


def _get_or_create_source(session: Session, code: str) -> Source:
    ensure_default_data(session)
    src = session.exec(select(Source).where(Source.code == code)).first()
    if src is None:
        raise ValueError(f"Unknown source code: {code}")
    return src


def ingest_trend_scan_item(
    session: Session,
    item: TrendScanItem,
    *,
    now_utc: datetime | None = None,
    actor: str = "worker",
    source_code: str = "TOSS_BLUE_OCEAN",
) -> TrendIngestFile:
    now = ensure_utc(now_utc or datetime.now(UTC))
    source = _get_or_create_source(session, source_code)

    if item.payload is None:
        # Invalid, blocked, or waiting sync
        record = TrendIngestFile(
            source_id=source.id,
            mode="unknown",
            basename=item.basename,
            sha256="",
            semantic_hash=None,
            slot_at_utc=None,
            received_at_utc=now,
            status=item.status.value,
            sanitized_error=item.sanitized_error or item.error_code,
            created_at=now,
        )
        session.add(record)
        session.commit()
        session.refresh(record)
        return record

    payload = item.payload
    env = payload.envelope
    mode = env.mode.value
    slot_utc = ensure_utc(payload.slot_at_utc)
    observed_utc = ensure_utc(env.collected_at)

    # 1. Byte SHA-256 deduplication
    existing_sha = session.exec(
        select(TrendIngestFile).where(
            TrendIngestFile.source_id == source.id,
            TrendIngestFile.mode == mode,
            TrendIngestFile.sha256 == payload.sha256,
            TrendIngestFile.status.in_(["IMPORTED", "ERROR"]),
        )
    ).first()
    if existing_sha is not None:
        dup = TrendIngestFile(
            source_id=source.id,
            mode=mode,
            basename=item.basename,
            sha256=payload.sha256,
            semantic_hash=payload.semantic_hash,
            slot_at_utc=slot_utc,
            received_at_utc=now,
            status=TrendIngestStatus.DUPLICATE.value,
            sanitized_error="Identical file SHA-256 already processed.",
            created_at=now,
        )
        session.add(dup)
        session.commit()
        session.refresh(dup)
        return dup

    # 2. TTL check (do not import expired > 24h files)
    if (now - observed_utc) > TREND_TTL:
        expired = TrendIngestFile(
            source_id=source.id,
            mode=mode,
            basename=item.basename,
            sha256=payload.sha256,
            semantic_hash=payload.semantic_hash,
            slot_at_utc=slot_utc,
            received_at_utc=now,
            status=TrendIngestStatus.EXPIRED.value,
            sanitized_error="Observation exceeds 24h retention TTL.",
            created_at=now,
        )
        session.add(expired)
        session.commit()
        session.refresh(expired)
        return expired

    # 3. Error envelope — record attempt without blocking later success for the same slot
    if env.status == TrendStatus.ERROR:
        err_rec = TrendIngestFile(
            source_id=source.id,
            mode=mode,
            basename=item.basename,
            sha256=payload.sha256,
            semantic_hash=payload.semantic_hash,
            slot_at_utc=slot_utc,
            received_at_utc=now,
            status=TrendIngestStatus.ERROR.value,
            sanitized_error=env.error_code.value if env.error_code else "UNKNOWN",
            created_at=now,
        )
        session.add(err_rec)
        session.add(
            AuditEvent(
                actor=actor,
                action="trend.ingest_error",
                entity_id=err_rec.id,
                result="ERROR",
                at=now,
                sanitized_detail=f"error_code={err_rec.sanitized_error}",
            )
        )
        session.commit()
        session.refresh(err_rec)
        return err_rec

    # 4. Empty success -> SOURCE_DEGRADED quarantine
    if payload.degraded_empty_success:
        degraded = TrendIngestFile(
            source_id=source.id,
            mode=mode,
            basename=item.basename,
            sha256=payload.sha256,
            semantic_hash=payload.semantic_hash,
            slot_at_utc=slot_utc,
            received_at_utc=now,
            status="SOURCE_DEGRADED",
            sanitized_error="Success payload has empty keywords list; quarantined.",
            created_at=now,
        )
        session.add(degraded)
        session.commit()
        session.refresh(degraded)
        return degraded

    # 5. Slot uniqueness: DUPLICATE if same semantic hash, CONFLICT if different
    existing_run = session.exec(
        select(TrendRun).where(
            TrendRun.source_id == source.id,
            TrendRun.mode == mode,
            TrendRun.slot_at_utc == slot_utc,
        )
    ).first()
    if existing_run is not None:
        if existing_run.payload_hash == payload.semantic_hash:
            status_val = TrendIngestStatus.DUPLICATE.value
            detail = "Same slot and semantic payload already imported."
        else:
            status_val = TrendIngestStatus.CONFLICT.value
            detail = "Conflicting payload for existing slot; original run preserved."
        rec = TrendIngestFile(
            source_id=source.id,
            mode=mode,
            basename=item.basename,
            sha256=payload.sha256,
            semantic_hash=payload.semantic_hash,
            slot_at_utc=slot_utc,
            received_at_utc=now,
            status=status_val,
            sanitized_error=detail,
            created_at=now,
        )
        session.add(rec)
        session.commit()
        session.refresh(rec)
        return rec

    # 6. Look up exact previous 1-hour slot for rank_delta
    prev_slot_utc = slot_utc - timedelta(hours=1)
    prev_run = session.exec(
        select(TrendRun).where(
            TrendRun.source_id == source.id,
            TrendRun.mode == mode,
            TrendRun.slot_at_utc == prev_slot_utc,
        )
    ).first()
    prev_ranks: dict[str, int | None] = {}
    has_prev_slot = prev_run is not None
    if prev_run is not None:
        prev_obs = session.exec(
            select(TrendObservation).where(TrendObservation.run_id == prev_run.id)
        ).all()
        for obs in prev_obs:
            prev_ranks[obs.keyword_id] = obs.rank

    selected = env.selected_top_keywords()
    expires_at = observed_utc + TREND_TTL

    run = TrendRun(
        source_id=source.id,
        mode=mode,
        slot_at_utc=slot_utc,
        observed_at_utc=observed_utc,
        received_at_utc=now,
        source_updated_at_utc=ensure_utc(env.source_updated_at) if env.source_updated_at else None,
        status="IMPORTED",
        payload_hash=payload.semantic_hash,
        keyword_count=len(selected),
        created_at=now,
    )
    session.add(run)
    session.flush()

    seen_kw_ids: set[str] = set()
    for kw_item in selected:
        norm = normalize_keyword(kw_item.keyword)
        kw_row = session.exec(
            select(TrendKeyword).where(TrendKeyword.normalized_keyword == norm)
        ).first()
        if kw_row is None:
            kw_row = TrendKeyword(
                normalized_keyword=norm,
                display_keyword=kw_item.keyword,
                expires_at=expires_at,
                created_at=now,
                updated_at=now,
            )
            session.add(kw_row)
            session.flush()
        else:
            kw_row.display_keyword = kw_item.keyword
            kw_row.expires_at = max(ensure_utc(kw_row.expires_at), expires_at)
            kw_row.updated_at = now
            session.add(kw_row)

        if kw_row.id in seen_kw_ids:
            continue
        seen_kw_ids.add(kw_row.id)

        rank_delta: int | None = None
        if not has_prev_slot or kw_item.rank is None:
            movement = "UNKNOWN"
        elif kw_row.id not in prev_ranks:
            movement = "NEW"
        else:
            prev_r = prev_ranks[kw_row.id]
            if prev_r is None:
                movement = "UNKNOWN"
            else:
                rank_delta = prev_r - kw_item.rank
                if rank_delta > 0:
                    movement = "UP"
                elif rank_delta < 0:
                    movement = "DOWN"
                else:
                    movement = "SAME"

        obs = TrendObservation(
            run_id=run.id,
            keyword_id=kw_row.id,
            rank=kw_item.rank,
            rank_delta=rank_delta,
            movement=movement,
            observed_at_utc=observed_utc,
            expires_at=expires_at,
        )
        session.add(obs)

    ingest_rec = TrendIngestFile(
        source_id=source.id,
        mode=mode,
        basename=item.basename,
        sha256=payload.sha256,
        semantic_hash=payload.semantic_hash,
        slot_at_utc=slot_utc,
        received_at_utc=now,
        status=TrendIngestStatus.IMPORTED.value,
        sanitized_error=None,
        created_at=now,
    )
    session.add(ingest_rec)
    session.add(
        AuditEvent(
            actor=actor,
            action="trend.import",
            entity_id=run.id,
            result="IMPORTED",
            at=now,
            sanitized_detail=f"mode={mode} slot={slot_utc.isoformat()} keywords={len(seen_kw_ids)}",
        )
    )
    session.commit()
    session.refresh(ingest_rec)
    return ingest_rec


def scan_trend_inbox(
    session: Session,
    settings: Settings,
    *,
    now_utc: datetime | None = None,
    actor: str = "worker",
    override_dir: Path | None = None,
) -> list[TrendIngestFile]:
    if override_dir is not None:
        provider = LocalFileTrendProvider(
            inbox_dir=override_dir,
            allowed_mode=TrendMode.MOCK if settings.provider_mode == "mock" else TrendMode.LIVE,
            live_import_enabled=settings.trend_import_enabled,
            stability_delay_seconds=0.0,
        )
    elif settings.trend_inbox_dir.strip():
        provider = LocalFileTrendProvider(
            inbox_dir=Path(settings.trend_inbox_dir),
            allowed_mode=TrendMode.MOCK if settings.provider_mode == "mock" else TrendMode.LIVE,
            live_import_enabled=settings.trend_import_enabled,
            stability_delay_seconds=0.05,
        )
    elif settings.provider_mode == "mock":
        fixtures_dir = BACKEND_ROOT / "tests" / "fixtures" / "trends"
        provider = MockTrendProvider(fixtures_dir)
    else:
        return []

    scanned = provider.scan(now_utc=now_utc)
    # Sort valid payloads chronologically by collected_at so rank_delta computes in order
    valid_items = sorted(
        [x for x in scanned if x.payload is not None],
        key=lambda x: ensure_utc(x.payload.envelope.collected_at),  # type: ignore[union-attr]
    )
    other_items = [x for x in scanned if x.payload is None]

    records: list[TrendIngestFile] = []
    for scan_item in valid_items + other_items:
        records.append(
            ingest_trend_scan_item(
                session,
                scan_item,
                now_utc=now_utc,
                actor=actor,
            )
        )
    return records


def discover_candidates_for_observation(
    session: Session,
    observation_id: str,
    *,
    limit: int = 2,
    actor: str = "admin",
) -> list[Candidate]:
    obs = session.get(TrendObservation, observation_id)
    if obs is None:
        raise ValueError("Trend observation not found.")
    kw = session.get(TrendKeyword, obs.keyword_id)
    if kw is None:
        raise ValueError("Trend keyword not found.")

    now = datetime.now(UTC)
    mock_source = _get_or_create_source(session, "MOCK")
    resolver = MockKeywordProductResolver()
    matches = resolver.resolve(kw.display_keyword, limit=limit)

    created_or_linked: list[Candidate] = []
    for match in matches:
        existing_cand = session.exec(
            select(Candidate).where(
                Candidate.source_id == mock_source.id,
                Candidate.source_key == match.source_key,
            )
        ).first()
        if existing_cand is None:
            breakdown = {
                "discount": 0.0,
                "popularity": 10.0,
                "freshness": 25.0,
                "category": 5.0,
                "source_trust": 5.0,
                "note": "Mock 키워드 매칭 후보 (수동 검증 필요)",
            }
            existing_cand = Candidate(
                source_id=mock_source.id,
                source_key=match.source_key,
                source_ref=f"trend:{kw.display_keyword}",
                title=match.title,
                price_krw=None,
                original_price_krw=None,
                status="NEEDS_REVIEW",
                match_confidence=match.confidence,
                score=45.0,
                score_breakdown_json=json.dumps(breakdown, ensure_ascii=False),
                seen_at=now,
                expires_at=now + TREND_TTL,
                created_at=now,
                updated_at=now,
            )
            session.add(existing_cand)
            session.flush()

        existing_link = session.exec(
            select(TrendCandidate).where(
                TrendCandidate.observation_id == obs.id,
                TrendCandidate.candidate_id == existing_cand.id,
            )
        ).first()
        if existing_link is None:
            session.add(
                TrendCandidate(
                    observation_id=obs.id,
                    candidate_id=existing_cand.id,
                    match_method=match.match_method.value,
                    confidence=match.confidence,
                    review_status="PENDING",
                    expires_at=now + TREND_TTL,
                    created_at=now,
                )
            )
        created_or_linked.append(existing_cand)

    task_key = f"discover:{obs.id}"
    task = session.exec(
        select(KeywordDiscoveryTask).where(KeywordDiscoveryTask.unique_key == task_key)
    ).first()
    task_status = "MATCHED" if created_or_linked else "NEEDS_MANUAL"
    if task is None:
        session.add(
            KeywordDiscoveryTask(
                observation_id=obs.id,
                status=task_status,
                unique_key=task_key,
                expires_at=now + TREND_TTL,
                created_at=now,
                updated_at=now,
            )
        )
    else:
        task.status = task_status
        task.updated_at = now
        session.add(task)

    session.add(
        AuditEvent(
            actor=actor,
            action="trend.discover",
            entity_id=obs.id,
            result=task_status,
            at=now,
            sanitized_detail=f"keyword={kw.display_keyword} matched={len(created_or_linked)}",
        )
    )
    session.commit()
    for c in created_or_linked:
        session.refresh(c)
    return created_or_linked
