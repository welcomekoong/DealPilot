from __future__ import annotations

import os
import stat
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from app.domain.trends import (
    MAX_TREND_FILE_BYTES,
    ParsedTrendPayload,
    TrendIngestStatus,
    TrendMode,
    TrendValidationError,
    parse_trend_json_bytes,
)


@dataclass(frozen=True)
class TrendScanItem:
    basename: str
    status: TrendIngestStatus
    payload: ParsedTrendPayload | None = None
    error_code: str | None = None
    sanitized_error: str | None = None


class TrendProvider(Protocol):
    """Common interface for Mock, Manual, LocalFile, and future GoogleDrive providers."""

    provider_name: str

    def scan(self, now_utc: datetime | None = None) -> list[TrendScanItem]: ...


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(file_attrs & reparse_flag)


class LocalFileTrendProvider:
    """Reads regular `.json` files directly under a configured local directory (read-only).

    - No directory recursion, no symlink/junction escape.
    - Checks file size + mtime stability before and after reading.
    - Never moves, modifies, or deletes source files.
    - Blocks `mode=live` payloads when `live_import_enabled` is False.
    """

    provider_name = "local_file"

    def __init__(
        self,
        inbox_dir: Path | str,
        *,
        allowed_mode: TrendMode = TrendMode.MOCK,
        live_import_enabled: bool = False,
        stability_delay_seconds: float = 0.05,
    ) -> None:
        self.inbox_dir = Path(inbox_dir) if str(inbox_dir).strip() else None
        self.allowed_mode = allowed_mode
        self.live_import_enabled = live_import_enabled
        self.stability_delay_seconds = stability_delay_seconds

    def scan(self, now_utc: datetime | None = None) -> list[TrendScanItem]:
        if self.inbox_dir is None or not self.inbox_dir.exists() or not self.inbox_dir.is_dir():
            return []

        base_real = os.path.realpath(self.inbox_dir)
        results: list[TrendScanItem] = []

        for entry in sorted(self.inbox_dir.iterdir(), key=lambda p: p.name):
            basename = entry.name
            if not basename.lower().endswith(".json"):
                continue

            if _is_reparse_or_symlink(entry):
                results.append(
                    TrendScanItem(
                        basename=basename,
                        status=TrendIngestStatus.INVALID,
                        error_code="SYMLINK_FORBIDDEN",
                        sanitized_error="Symbolic links or reparse points are not allowed.",
                    )
                )
                continue

            entry_real = os.path.realpath(entry)
            if os.path.dirname(entry_real) != base_real:
                results.append(
                    TrendScanItem(
                        basename=basename,
                        status=TrendIngestStatus.INVALID,
                        error_code="PATH_ESCAPE_FORBIDDEN",
                        sanitized_error="File path escapes configured inbox directory.",
                    )
                )
                continue

            if not entry.is_file():
                continue

            results.append(self._read_and_validate_file(entry, basename, now_utc=now_utc))

        return results

    def _read_and_validate_file(
        self,
        path: Path,
        basename: str,
        *,
        now_utc: datetime | None,
    ) -> TrendScanItem:
        try:
            st1 = path.stat()
            if st1.st_size == 0:
                return TrendScanItem(
                    basename=basename,
                    status=TrendIngestStatus.WAIT_SYNC,
                    error_code="EMPTY_FILE",
                    sanitized_error="File is empty; waiting for sync completion.",
                )
            if st1.st_size > MAX_TREND_FILE_BYTES:
                return TrendScanItem(
                    basename=basename,
                    status=TrendIngestStatus.INVALID,
                    error_code="FILE_TOO_LARGE",
                    sanitized_error="File exceeds 1 MiB limit.",
                )

            if self.stability_delay_seconds > 0:
                time.sleep(self.stability_delay_seconds)

            st2 = path.stat()
            if st1.st_size != st2.st_size or st1.st_mtime_ns != st2.st_mtime_ns:
                return TrendScanItem(
                    basename=basename,
                    status=TrendIngestStatus.WAIT_SYNC,
                    error_code="SYNC_IN_PROGRESS",
                    sanitized_error="File changed during stability check.",
                )

            raw = path.read_bytes()
            st3 = path.stat()
            if st2.st_size != st3.st_size or st2.st_mtime_ns != st3.st_mtime_ns:
                return TrendScanItem(
                    basename=basename,
                    status=TrendIngestStatus.WAIT_SYNC,
                    error_code="MODIFIED_DURING_READ",
                    sanitized_error="File modified while reading.",
                )
        except OSError:
            return TrendScanItem(
                basename=basename,
                status=TrendIngestStatus.WAIT_SYNC,
                error_code="IO_LOCKED",
                sanitized_error="File is locked or unreadable; will retry on next scan.",
            )

        try:
            payload = parse_trend_json_bytes(raw, now_utc=now_utc)
        except TrendValidationError as exc:
            return TrendScanItem(
                basename=basename,
                status=TrendIngestStatus.INVALID,
                error_code=exc.code,
                sanitized_error=exc.message,
            )

        if payload.envelope.mode != self.allowed_mode:
            return TrendScanItem(
                basename=basename,
                status=TrendIngestStatus.INVALID,
                error_code="MODE_MISMATCH",
                sanitized_error=(
                    f"File mode '{payload.envelope.mode.value}' does not match "
                    f"provider mode '{self.allowed_mode.value}'."
                ),
            )

        if payload.envelope.mode == TrendMode.LIVE and not self.live_import_enabled:
            return TrendScanItem(
                basename=basename,
                status=TrendIngestStatus.BLOCKED_DISABLED,
                error_code="TREND_IMPORT_DISABLED",
                sanitized_error="Live trend import is disabled (TREND_IMPORT_ENABLED=false).",
            )

        return TrendScanItem(
            basename=basename,
            status=TrendIngestStatus.NEW,
            payload=payload,
        )


class MockTrendProvider:
    """Reads local synthetic mock JSON fixtures without any external network calls."""

    provider_name = "mock"

    def __init__(self, fixtures_dir: Path) -> None:
        self._delegate = LocalFileTrendProvider(
            inbox_dir=fixtures_dir,
            allowed_mode=TrendMode.MOCK,
            live_import_enabled=False,
            stability_delay_seconds=0.0,
        )

    def scan(self, now_utc: datetime | None = None) -> list[TrendScanItem]:
        return self._delegate.scan(now_utc=now_utc)


class ManualTrendProvider:
    """Validates a manually submitted JSON payload using the identical schema v1.0 contract."""

    provider_name = "manual"

    def __init__(self, *, live_import_enabled: bool = False) -> None:
        self.live_import_enabled = live_import_enabled

    def parse(
        self,
        raw_json: str | bytes,
        *,
        label: str = "manual_input.json",
        now_utc: datetime | None = None,
    ) -> TrendScanItem:
        raw_bytes = raw_json.encode("utf-8") if isinstance(raw_json, str) else raw_json
        try:
            payload = parse_trend_json_bytes(raw_bytes, now_utc=now_utc)
        except TrendValidationError as exc:
            return TrendScanItem(
                basename=label,
                status=TrendIngestStatus.INVALID,
                error_code=exc.code,
                sanitized_error=exc.message,
            )

        if payload.envelope.mode == TrendMode.LIVE and not self.live_import_enabled:
            return TrendScanItem(
                basename=label,
                status=TrendIngestStatus.BLOCKED_DISABLED,
                error_code="TREND_IMPORT_DISABLED",
                sanitized_error="Live trend import is disabled (TREND_IMPORT_ENABLED=false).",
            )

        return TrendScanItem(
            basename=label,
            status=TrendIngestStatus.NEW,
            payload=payload,
        )

    def scan(self, now_utc: datetime | None = None) -> list[TrendScanItem]:
        return []


class GoogleDriveTrendProvider:
    """Disabled stub for future cloud migration (no Drive OAuth/API in v0.4 local operation)."""

    provider_name = "google_drive_stub"
    enabled = False

    def scan(self, now_utc: datetime | None = None) -> list[TrendScanItem]:
        raise NotImplementedError(
            "GoogleDriveTrendProvider is a disabled stub in v0.4. "
            "Use LocalFileTrendProvider with Google Drive for desktop sync instead."
        )
