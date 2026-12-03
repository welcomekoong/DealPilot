from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_TREND_FILE_BYTES = 1024 * 1024  # 1 MiB
MAX_KEYWORDS_IN_FILE = 100
TOP_KEYWORDS_LIMIT = 10
MAX_FUTURE_DRIFT = timedelta(minutes=5)
STALE_THRESHOLD = timedelta(minutes=70)
ALLOWED_TOP_LEVEL_KEYS = {
    "schema_version",
    "source",
    "mode",
    "status",
    "collected_at",
    "source_updated_at",
    "keywords",
    "error_code",
}
FORBIDDEN_KEY_SUBSTRINGS = (
    "password",
    "passwd",
    "secret",
    "cookie",
    "token",
    "otp",
    "session",
    "authorization",
    "html",
    "script",
)
_WHITESPACE_RE = re.compile(r"\s+")


class TrendMode(StrEnum):
    MOCK = "mock"
    LIVE = "live"


class TrendStatus(StrEnum):
    SUCCESS = "success"
    ERROR = "error"


class TrendErrorCode(StrEnum):
    AUTH_REQUIRED = "AUTH_REQUIRED"
    ACCESS_DENIED = "ACCESS_DENIED"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    SOURCE_DEGRADED = "SOURCE_DEGRADED"
    UNKNOWN = "UNKNOWN"


class TrendIngestStatus(StrEnum):
    NEW = "NEW"
    WAIT_SYNC = "WAIT_SYNC"
    IMPORTED = "IMPORTED"
    DUPLICATE = "DUPLICATE"
    INVALID = "INVALID"
    CONFLICT = "CONFLICT"
    EXPIRED = "EXPIRED"
    ERROR = "ERROR"
    BLOCKED_DISABLED = "BLOCKED_DISABLED"


class TrendValidationError(ValueError):
    """Raised when a trend JSON payload violates TREND_COLLECTION.md schema v1.0."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_keyword(raw: str) -> str:
    nfkc = unicodedata.normalize("NFKC", raw).strip()
    collapsed = _WHITESPACE_RE.sub(" ", nfkc)
    return collapsed.casefold()


def floor_to_utc_hour(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise TrendValidationError("MISSING_TIMEZONE", "Timestamp must include timezone offset.")
    utc_dt = dt.astimezone(UTC)
    return utc_dt.replace(minute=0, second=0, microsecond=0)


class TrendKeywordItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int | None = None
    keyword: str = Field(min_length=1, max_length=100)

    @field_validator("rank")
    @classmethod
    def validate_rank(cls, value: int | None) -> int | None:
        if value is not None and (isinstance(value, bool) or value <= 0):
            raise ValueError("rank must be a positive integer or null")
        return value

    @field_validator("keyword")
    @classmethod
    def validate_keyword(cls, value: str) -> str:
        cleaned = _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", value).strip())
        if not cleaned or len(cleaned) > 100:
            raise ValueError("keyword must be 1..100 non-empty characters")
        lowered = cleaned.casefold()
        if "<html" in lowered or "<script" in lowered:
            raise ValueError("keyword must not contain HTML or script tags")
        return cleaned


class TrendEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"]
    source: Literal["toss_blue_ocean"]
    mode: TrendMode
    status: TrendStatus
    collected_at: datetime
    source_updated_at: datetime | None = None
    keywords: list[TrendKeywordItem] = Field(default_factory=list, max_length=MAX_KEYWORDS_IN_FILE)
    error_code: TrendErrorCode | None = None

    @field_validator("collected_at", "source_updated_at")
    @classmethod
    def validate_timezone_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("timestamp must include timezone offset")
        return value

    @model_validator(mode="after")
    def validate_status_rules(self) -> TrendEnvelope:
        if self.status == TrendStatus.ERROR:
            if self.keywords:
                raise ValueError("status=error must have empty keywords list")
            if self.error_code is None:
                raise ValueError("status=error requires error_code")
        elif self.error_code is not None:
            raise ValueError("error_code is only allowed when status=error")
        return self

    @property
    def slot_at_utc(self) -> datetime:
        return floor_to_utc_hour(self.collected_at)

    @property
    def is_empty_success_degraded(self) -> bool:
        return self.status == TrendStatus.SUCCESS and len(self.keywords) == 0

    def selected_top_keywords(self, limit: int = TOP_KEYWORDS_LIMIT) -> list[TrendKeywordItem]:
        """Select up to `limit` items: ranked ascending first, then unranked in input order."""
        indexed = list(enumerate(self.keywords))
        ranked = [(idx, item) for idx, item in indexed if item.rank is not None]
        unranked = [(idx, item) for idx, item in indexed if item.rank is None]
        ranked.sort(key=lambda pair: (pair[1].rank or 0, pair[0]))
        ordered = [item for _, item in ranked] + [item for _, item in unranked]
        return ordered[:limit]

    def normalized_duplicate_keywords(self) -> list[str]:
        seen: set[str] = set()
        dups: list[str] = []
        for item in self.keywords:
            norm = normalize_keyword(item.keyword)
            if norm in seen and norm not in dups:
                dups.append(norm)
            seen.add(norm)
        return dups

    def compute_semantic_hash(self) -> str:
        """Hash over status, error_code, and normalized selected keywords (excludes filename)."""
        canonical = {
            "source": self.source,
            "mode": self.mode.value,
            "status": self.status.value,
            "error_code": self.error_code.value if self.error_code else None,
            "keywords": [
                {"rank": item.rank, "keyword": normalize_keyword(item.keyword)}
                for item in self.selected_top_keywords()
            ],
        }
        encoded = json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


class ParsedTrendPayload(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    envelope: TrendEnvelope
    sha256: str
    semantic_hash: str
    slot_at_utc: datetime
    degraded_empty_success: bool
    duplicate_keywords: list[str]


def _reject_duplicate_and_sensitive_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TrendValidationError("DUPLICATE_JSON_KEY", f"Duplicate JSON key: {key}")
        lowered = key.casefold()
        for forbidden in FORBIDDEN_KEY_SUBSTRINGS:
            if forbidden in lowered:
                raise TrendValidationError(
                    "SENSITIVE_FIELD_FORBIDDEN",
                    f"Forbidden sensitive field detected: {key}",
                )
        result[key] = value
    return result


def _reject_non_finite_constant(constant: str) -> Any:
    raise TrendValidationError("INVALID_JSON_NUMBER", f"Non-finite JSON constant: {constant}")


def _check_no_nan(obj: Any) -> None:
    if isinstance(obj, float) and not math.isfinite(obj):
        raise TrendValidationError("INVALID_JSON_NUMBER", "Non-finite float value is not allowed.")
    if isinstance(obj, dict):
        for v in obj.values():
            _check_no_nan(v)
    elif isinstance(obj, list):
        for v in obj:
            _check_no_nan(v)


def parse_trend_json_bytes(
    raw: bytes,
    *,
    now_utc: datetime | None = None,
) -> ParsedTrendPayload:
    if len(raw) > MAX_TREND_FILE_BYTES:
        raise TrendValidationError("FILE_TOO_LARGE", "Trend JSON file exceeds 1 MiB limit.")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TrendValidationError("INVALID_UTF8", "Trend file is not valid UTF-8.") from exc

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_and_sensitive_keys,
            parse_constant=_reject_non_finite_constant,
        )
    except TrendValidationError:
        raise
    except json.JSONDecodeError as exc:
        raise TrendValidationError("INVALID_JSON", f"JSON parse error: {exc.msg}") from exc

    if not isinstance(parsed, dict):
        raise TrendValidationError("INVALID_ROOT", "Root JSON value must be an object.")

    _check_no_nan(parsed)

    unknown_keys = set(parsed.keys()) - ALLOWED_TOP_LEVEL_KEYS
    if unknown_keys:
        raise TrendValidationError(
            "UNKNOWN_FIELDS",
            f"Unknown top-level fields: {', '.join(sorted(unknown_keys))}",
        )

    try:
        envelope = TrendEnvelope.model_validate(parsed)
    except Exception as exc:
        raise TrendValidationError("SCHEMA_VALIDATION_ERROR", str(exc)) from exc

    reference_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
    if envelope.collected_at.astimezone(UTC) > reference_now + MAX_FUTURE_DRIFT:
        raise TrendValidationError(
            "FUTURE_TIMESTAMP",
            "collected_at cannot be more than 5 minutes in the future.",
        )

    return ParsedTrendPayload(
        envelope=envelope,
        sha256=hashlib.sha256(raw).hexdigest(),
        semantic_hash=envelope.compute_semantic_hash(),
        slot_at_utc=envelope.slot_at_utc,
        degraded_empty_success=envelope.is_empty_success_degraded,
        duplicate_keywords=envelope.normalized_duplicate_keywords(),
    )
