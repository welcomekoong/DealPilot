from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_uuid() -> str:
    return str(uuid.uuid4())


class WorkerHeartbeat(SQLModel, table=True):
    __tablename__ = "worker_heartbeat"

    worker_name: str = Field(primary_key=True, max_length=64)
    lease_token: str = Field(max_length=64)
    status: str = Field(default="IDLE", max_length=32)
    last_heartbeat_at: datetime = Field(default_factory=utc_now)
    last_trend_scan_at: datetime | None = Field(default=None)
    updated_at: datetime = Field(default_factory=utc_now)


class AppSetting(SQLModel, table=True):
    __tablename__ = "settings"

    key: str = Field(primary_key=True, max_length=128)
    value_json: str = Field(default="{}")
    version: int = Field(default=1)
    updated_at: datetime = Field(default_factory=utc_now)


class AdminUser(SQLModel, table=True):
    __tablename__ = "admin_user"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    login: str = Field(unique=True, index=True, max_length=64)
    password_hash: str = Field(max_length=255)
    active: bool = Field(default=True)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class AdminSession(SQLModel, table=True):
    __tablename__ = "session"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    token_hash: str = Field(unique=True, index=True, max_length=64)
    user_id: str = Field(foreign_key="admin_user.id", index=True, max_length=36)
    csrf_token: str = Field(max_length=64)
    expires_at: datetime
    revoked_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=utc_now)


class Source(SQLModel, table=True):
    __tablename__ = "source"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    code: str = Field(unique=True, index=True, max_length=64)
    name: str = Field(max_length=128)
    enabled: bool = Field(default=False)
    permitted_at: datetime | None = Field(default=None)
    policy_ref: str | None = Field(default=None, max_length=255)
    interval_minutes: int = Field(default=60)
    status: str = Field(default="IDLE", max_length=32)
    last_ok_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class TrendIngestFile(SQLModel, table=True):
    __tablename__ = "trend_ingest_file"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    source_id: str = Field(foreign_key="source.id", index=True, max_length=36)
    mode: str = Field(max_length=16)
    basename: str = Field(max_length=255)
    sha256: str = Field(index=True, max_length=64)
    semantic_hash: str | None = Field(default=None, max_length=64)
    slot_at_utc: datetime | None = Field(default=None, index=True)
    received_at_utc: datetime = Field(default_factory=utc_now)
    status: str = Field(index=True, max_length=32)
    sanitized_error: str | None = Field(default=None, max_length=512)
    created_at: datetime = Field(default_factory=utc_now)


class TrendRun(SQLModel, table=True):
    __tablename__ = "trend_run"
    __table_args__ = (
        UniqueConstraint("source_id", "mode", "slot_at_utc", name="uq_trend_run_source_mode_slot"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    source_id: str = Field(foreign_key="source.id", index=True, max_length=36)
    mode: str = Field(max_length=16)
    slot_at_utc: datetime = Field(index=True)
    observed_at_utc: datetime
    received_at_utc: datetime = Field(default_factory=utc_now)
    source_updated_at_utc: datetime | None = Field(default=None)
    status: str = Field(default="IMPORTED", max_length=32)
    payload_hash: str = Field(max_length=64)
    keyword_count: int = Field(default=0)
    created_at: datetime = Field(default_factory=utc_now)


class TrendKeyword(SQLModel, table=True):
    __tablename__ = "trend_keyword"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    normalized_keyword: str = Field(unique=True, index=True, max_length=128)
    display_keyword: str = Field(max_length=128)
    expires_at: datetime = Field(index=True)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class TrendObservation(SQLModel, table=True):
    __tablename__ = "trend_observation"
    __table_args__ = (UniqueConstraint("run_id", "keyword_id", name="uq_trend_observation_run_kw"),)

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    run_id: str = Field(foreign_key="trend_run.id", index=True, max_length=36)
    keyword_id: str = Field(foreign_key="trend_keyword.id", index=True, max_length=36)
    rank: int | None = Field(default=None)
    rank_delta: int | None = Field(default=None)
    movement: str = Field(default="UNKNOWN", max_length=16)
    observed_at_utc: datetime
    expires_at: datetime = Field(index=True)


class Candidate(SQLModel, table=True):
    __tablename__ = "candidate"
    __table_args__ = (UniqueConstraint("source_id", "source_key", name="uq_candidate_source_key"),)

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    source_id: str = Field(foreign_key="source.id", index=True, max_length=36)
    source_key: str = Field(max_length=255)
    source_ref: str = Field(max_length=255)
    normalized_url: str | None = Field(default=None, max_length=1024)
    title: str = Field(max_length=255)
    price_krw: int | None = Field(default=None)
    original_price_krw: int | None = Field(default=None)
    conditions: str | None = Field(default=None, max_length=512)
    sold_out: bool | None = Field(default=None)
    taca_id: str | None = Field(default=None, max_length=64)
    taca_item_id: str | None = Field(default=None, index=True, max_length=64)
    status: str = Field(default="NEW", index=True, max_length=32)
    match_confidence: float | None = Field(default=None)
    score: float = Field(default=0.0)
    score_breakdown_json: str = Field(default="{}")
    seen_at: datetime = Field(default_factory=utc_now)
    expires_at: datetime = Field(index=True)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class TrendCandidate(SQLModel, table=True):
    __tablename__ = "trend_candidate"
    __table_args__ = (
        UniqueConstraint("observation_id", "candidate_id", name="uq_trend_candidate_obs_cand"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    observation_id: str = Field(foreign_key="trend_observation.id", index=True, max_length=36)
    candidate_id: str = Field(foreign_key="candidate.id", index=True, max_length=36)
    match_method: str = Field(max_length=64)
    confidence: float | None = Field(default=None)
    review_status: str = Field(default="PENDING", max_length=32)
    expires_at: datetime = Field(index=True)
    created_at: datetime = Field(default_factory=utc_now)


class KeywordDiscoveryTask(SQLModel, table=True):
    __tablename__ = "keyword_discovery_task"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    observation_id: str = Field(foreign_key="trend_observation.id", index=True, max_length=36)
    status: str = Field(default="PENDING", max_length=32)
    unique_key: str = Field(unique=True, max_length=128)
    expires_at: datetime = Field(index=True)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class Product(SQLModel, table=True):
    __tablename__ = "product"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    taca_item_id: str = Field(unique=True, index=True, max_length=64)
    taca_id: str | None = Field(default=None, max_length=64)
    blocked: bool = Field(default=False)
    last_seen_at: datetime = Field(default_factory=utc_now)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class ProductCache(SQLModel, table=True):
    __tablename__ = "product_cache"

    product_id: str = Field(foreign_key="product.id", primary_key=True, max_length=36)
    name: str = Field(max_length=255)
    price_krw: int
    original_price_krw: int | None = Field(default=None)
    conditions: str | None = Field(default=None, max_length=512)
    sold_out: bool | None = Field(default=None)
    rating: float | None = Field(default=None)
    reviews: int | None = Field(default=None)
    verified_at: datetime
    verification_method: str = Field(default="MANUAL", max_length=32)
    expires_at: datetime = Field(index=True)
    image_allowed: bool = Field(default=False)


class AffiliateLink(SQLModel, table=True):
    __tablename__ = "affiliate_link"
    __table_args__ = (
        UniqueConstraint("product_id", "publisher_id", "subtag_key", name="uq_affiliate_link_key"),
    )

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    product_id: str = Field(foreign_key="product.id", index=True, max_length=36)
    publisher_id: str = Field(max_length=64)
    subtag_key: str = Field(default="", max_length=64)
    short_url: str = Field(max_length=512)
    origin_url: str = Field(max_length=1024)
    verified_at: datetime = Field(default_factory=utc_now)
    origin_type: str = Field(default="MOCK", max_length=32)
    created_at: datetime = Field(default_factory=utc_now)


class Post(SQLModel, table=True):
    __tablename__ = "post"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    account_key: str = Field(default="primary", max_length=64)
    product_id: str = Field(foreign_key="product.id", index=True, max_length=36)
    link_id: str = Field(foreign_key="affiliate_link.id", index=True, max_length=36)
    status: str = Field(default="DRAFT", index=True, max_length=32)
    body_hash: str = Field(max_length=64)
    draft_text: str | None = Field(default=None)
    version: int = Field(default=1)
    approved_version: int | None = Field(default=None)
    approved_at: datetime | None = Field(default=None)
    scheduled_at: datetime | None = Field(default=None, index=True)
    container_id: str | None = Field(default=None, max_length=128)
    thread_id: str | None = Field(default=None, unique=True, max_length=128)
    permalink: str | None = Field(default=None, max_length=512)
    price_verification_at: datetime | None = Field(default=None)
    published_at: datetime | None = Field(default=None)
    dedupe_key: str = Field(unique=True, max_length=128)
    last_error: str | None = Field(default=None, max_length=512)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class Job(SQLModel, table=True):
    __tablename__ = "job"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    kind: str = Field(index=True, max_length=64)
    ref_id: str = Field(index=True, max_length=64)
    unique_key: str = Field(unique=True, max_length=128)
    status: str = Field(default="PENDING", index=True, max_length=32)
    run_at: datetime = Field(default_factory=utc_now, index=True)
    attempts: int = Field(default=0)
    lease_until: datetime | None = Field(default=None)
    lease_token: str | None = Field(default=None, max_length=64)
    last_error: str | None = Field(default=None, max_length=512)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class PublishAttempt(SQLModel, table=True):
    __tablename__ = "publish_attempt"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    post_id: str = Field(foreign_key="post.id", index=True, max_length=36)
    phase: str = Field(max_length=32)
    request_hash: str = Field(max_length=64)
    started_at: datetime = Field(default_factory=utc_now)
    finished_at: datetime | None = Field(default=None)
    outcome: str = Field(max_length=32)
    external_id: str | None = Field(default=None, max_length=128)
    error_code: str | None = Field(default=None, max_length=64)


class AuditEvent(SQLModel, table=True):
    __tablename__ = "audit_event"

    id: str = Field(default_factory=new_uuid, primary_key=True, max_length=36)
    actor: str = Field(max_length=64)
    action: str = Field(index=True, max_length=64)
    entity_id: str = Field(index=True, max_length=64)
    result: str = Field(max_length=32)
    at: datetime = Field(default_factory=utc_now, index=True)
    sanitized_detail: str = Field(default="", max_length=512)


class IdempotencyRecord(SQLModel, table=True):
    __tablename__ = "idempotency_record"

    idempotency_key: str = Field(primary_key=True, max_length=128)
    route: str = Field(max_length=128)
    request_hash: str = Field(max_length=64)
    status_code: int
    response_json: str
    created_at: datetime = Field(default_factory=utc_now)
