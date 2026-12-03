from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    login: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class TrendImportRequest(BaseModel):
    raw_json: str = Field(min_length=2)
    label: str = Field(default="manual_input.json", max_length=255)


class CandidateCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    price_krw: int | None = Field(default=None, gt=0)
    original_price_krw: int | None = Field(default=None, gt=0)
    taca_item_id: str | None = Field(default=None, max_length=64)
    taca_id: str | None = Field(default=None, max_length=64)
    url: str | None = Field(default=None, max_length=1024)
    conditions: str | None = Field(default=None, max_length=512)
    sold_out: bool | None = None
    source_ref: str = Field(default="manual_form", max_length=255)


class CandidateVerifyRequest(BaseModel):
    verified_item_id: str = Field(min_length=1, max_length=64)
    price_krw: int = Field(gt=0)
    original_price_krw: int | None = Field(default=None, gt=0)
    sold_out: bool = False
    conditions: str | None = Field(default=None, max_length=512)
    taca_id: str | None = Field(default=None, max_length=64)
    method: str = Field(default="MANUAL", max_length=32)


class CandidateBulkVerifyRequest(BaseModel):
    candidate_ids: list[str] = Field(default_factory=list, max_length=100)
    all_pending: bool = False


class LinkIssueRequest(BaseModel):
    publisher_id: str = Field(default="mock-publisher", max_length=64)
    subtag_key: str = Field(default="threads", max_length=64)


class ManualAdminLinkRequest(BaseModel):
    short_url: str = Field(min_length=10, max_length=512)
    publisher_id: str = Field(default="manual-admin", max_length=64)
    subtag_key: str = Field(default="manual", max_length=64)
    evidence: str = Field(min_length=2, max_length=255)


class PostCreateRequest(BaseModel):
    product_id: str = Field(min_length=1, max_length=36)
    link_id: str = Field(min_length=1, max_length=36)
    draft_text: str | None = None


class PostUpdateRequest(BaseModel):
    version: int = Field(ge=1)
    text: str = Field(min_length=1)


class PostApproveRequest(BaseModel):
    version: int = Field(ge=1)
    ack_policy: bool = True


class PostScheduleRequest(BaseModel):
    version: int = Field(ge=1)
    scheduled_at: datetime


class PostCancelRequest(BaseModel):
    version: int = Field(ge=1)
    reason: str = Field(default="operator_canceled", max_length=255)


class PostReconcileRequest(BaseModel):
    resolution: str = Field(pattern="^(MARK_FAILED|MARK_PUBLISHED)$")
    evidence: str = Field(min_length=1, max_length=512)


class PauseRequest(BaseModel):
    pause: bool
    reason: str = Field(default="", max_length=255)


class DrivePdfSourceSchema(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=80)
    path: str = Field(min_length=1, max_length=255)
    enabled: bool = True


class DriveConfigUpdateRequest(BaseModel):
    active_account: str | None = Field(default=None, max_length=128)
    sources: list[DrivePdfSourceSchema] | None = None


class DriveSyncRequest(BaseModel):
    use_mock: bool = False
