from __future__ import annotations

import hashlib
import logging
import signal
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.config import Settings, get_settings
from app.db import get_engine
from app.domain.models import AuditEvent, Job, Post, PublishAttempt, WorkerHeartbeat
from app.providers.threads import (
    MockSocialProvider,
    SocialProvider,
    ThreadsAmbiguousPublishError,
    ThreadsApiError,
    ThreadsSocialProvider,
)
from app.services.auth import ensure_utc
from app.services.seed import ensure_default_data, is_globally_paused
from app.services.trends import scan_trend_inbox

logger = logging.getLogger("dealpilot.worker")
LEASE_DURATION = timedelta(seconds=60)
LATE_PUBLISH_THRESHOLD = timedelta(minutes=30)


class SingleDbWorker:
    """Single-process DB worker for Phase 1.

    - Polls DB every `worker_poll_seconds` (default 5s).
    - Scans configured trend inbox every `trend_poll_seconds` (default 300s).
    - Recovers expired leases on startup/tick (locking in-flight publish to UNKNOWN).
    - Executes Mock publish pipeline (SCHEDULED -> CONTAINER_CREATED -> PUBLISHED).
    - Zero external network calls in Mock mode.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        engine: Engine | None = None,
        worker_name: str = "primary",
        social_provider: SocialProvider | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.engine = engine or get_engine()
        self.worker_name = worker_name
        self.lease_token = uuid.uuid4().hex
        self._stop_requested = False
        self._last_trend_scan_monotonic: float | None = None
        self._social_provider = social_provider

    def _get_social_provider(self) -> SocialProvider:
        if self._social_provider is not None:
            return self._social_provider
        if self.settings.provider_mode == "live" and self.settings.live_publish:
            return ThreadsSocialProvider(
                user_id=self.settings.threads_user_id,
                access_token=self.settings.threads_access_token,
                app_id=self.settings.threads_app_id,
                app_secret=self.settings.threads_app_secret,
                redirect_uri=self.settings.threads_redirect_uri,
                api_base=self.settings.threads_api_base,
                live_publish=self.settings.live_publish,
            )
        return MockSocialProvider()

    def request_stop(self) -> None:
        self._stop_requested = True

    def recover_expired_leases(self, session: Session, now_utc: datetime) -> int:
        running_jobs = session.exec(select(Job).where(Job.status == "RUNNING")).all()
        recovered = 0
        for job in running_jobs:
            if job.lease_until is None or ensure_utc(job.lease_until) > now_utc:
                continue
            if job.kind == "preflight_publish":
                post = session.get(Post, job.ref_id)
                if post is not None and post.status in ("PUBLISHING", "CONTAINER_CREATED"):
                    post.status = "UNKNOWN"
                    post.last_error = "worker_lease_expired_during_publish"
                    post.updated_at = now_utc
                    session.add(post)
                job.status = "UNKNOWN"
                job.last_error = "lease_expired_locked_unknown"
                job.updated_at = now_utc
                session.add(job)
                session.add(
                    AuditEvent(
                        actor="worker",
                        action="job.lease_expired_unknown",
                        entity_id=job.ref_id,
                        result="UNKNOWN",
                        at=now_utc,
                        sanitized_detail="Publish job lease expired; manual reconcile required.",
                    )
                )
            else:
                job.status = "PENDING"
                job.lease_until = None
                job.lease_token = None
                job.updated_at = now_utc
                session.add(job)
            recovered += 1
        if recovered:
            session.commit()
        return recovered

    def _execute_mock_publish_job(
        self,
        session: Session,
        job: Job,
        now_utc: datetime,
        *,
        simulate_publish_timeout: bool = False,
    ) -> str:
        post = session.get(Post, job.ref_id)
        if post is None:
            job.status = "FAILED"
            job.last_error = "post_not_found"
            job.updated_at = now_utc
            session.add(job)
            session.commit()
            return "FAILED"

        if post.status != "SCHEDULED":
            job.status = "CANCELED"
            job.last_error = f"post_status_{post.status}"
            job.updated_at = now_utc
            session.add(job)
            session.commit()
            return "CANCELED"

        # Late schedule > 30m after restart -> return to REVIEW
        if (
            post.scheduled_at is not None
            and (now_utc - ensure_utc(post.scheduled_at)) > LATE_PUBLISH_THRESHOLD
        ):
            post.status = "REVIEW"
            post.approved_version = None
            post.scheduled_at = None
            post.last_error = "scheduled_time_exceeded_30m"
            post.updated_at = now_utc
            job.status = "FAILED"
            job.last_error = "late_schedule_returned_to_review"
            job.updated_at = now_utc
            session.add(post)
            session.add(job)
            session.commit()
            return "LATE_REVIEW"

        req_hash = hashlib.sha256(f"{post.id}:{post.body_hash}".encode()).hexdigest()
        provider = self._get_social_provider()

        # Phase 1: PREFLIGHT -> CONTAINER_CREATED (persist container_id before publish!)
        post.status = "PREFLIGHT"
        post.updated_at = now_utc
        session.add(post)
        session.commit()

        try:
            container_id = post.container_id or provider.create_container(post.draft_text or "")
            provider.wait_for_container(container_id)
        except ThreadsAmbiguousPublishError as exc:
            post.status = "UNKNOWN"
            post.last_error = exc.error_code
            post.updated_at = now_utc
            job.status = "UNKNOWN"
            job.last_error = exc.error_code
            job.updated_at = now_utc
            session.add(post)
            session.add(job)
            session.add(
                PublishAttempt(
                    post_id=post.id,
                    phase="CREATE_CONTAINER",
                    request_hash=req_hash,
                    started_at=now_utc,
                    finished_at=now_utc,
                    outcome="UNKNOWN",
                    error_code=exc.error_code,
                )
            )
            session.commit()
            return "UNKNOWN"
        except ThreadsApiError as exc:
            post.status = "FAILED"
            post.last_error = exc.error_code
            post.updated_at = now_utc
            job.status = "FAILED"
            job.last_error = exc.error_code
            job.updated_at = now_utc
            session.add(post)
            session.add(job)
            session.add(
                PublishAttempt(
                    post_id=post.id,
                    phase="CREATE_CONTAINER",
                    request_hash=req_hash,
                    started_at=now_utc,
                    finished_at=now_utc,
                    outcome="FAILED",
                    error_code=exc.error_code,
                )
            )
            session.commit()
            return "FAILED"

        post.container_id = container_id
        post.status = "CONTAINER_CREATED"
        post.updated_at = now_utc
        session.add(post)
        session.add(
            PublishAttempt(
                post_id=post.id,
                phase="CREATE_CONTAINER",
                request_hash=req_hash,
                started_at=now_utc,
                finished_at=now_utc,
                outcome="OK",
                external_id=container_id,
            )
        )
        session.commit()

        # Phase 2: PUBLISHING
        post.status = "PUBLISHING"
        post.updated_at = now_utc
        session.add(post)
        session.commit()

        if simulate_publish_timeout:
            post.status = "UNKNOWN"
            post.last_error = "simulated_publish_timeout_reconcile_required"
            post.updated_at = now_utc
            job.status = "UNKNOWN"
            job.last_error = "simulated_publish_timeout"
            job.updated_at = now_utc
            session.add(post)
            session.add(job)
            session.add(
                PublishAttempt(
                    post_id=post.id,
                    phase="PUBLISH",
                    request_hash=req_hash,
                    started_at=now_utc,
                    finished_at=now_utc,
                    outcome="UNKNOWN",
                    external_id=container_id,
                    error_code="TIMEOUT",
                )
            )
            session.commit()
            return "UNKNOWN"

        try:
            thread_id = provider.publish(container_id)
        except ThreadsAmbiguousPublishError as exc:
            post.status = "UNKNOWN"
            post.last_error = exc.error_code
            post.updated_at = now_utc
            job.status = "UNKNOWN"
            job.last_error = exc.error_code
            job.updated_at = now_utc
            session.add(post)
            session.add(job)
            session.add(
                PublishAttempt(
                    post_id=post.id,
                    phase="PUBLISH",
                    request_hash=req_hash,
                    started_at=now_utc,
                    finished_at=now_utc,
                    outcome="UNKNOWN",
                    external_id=container_id,
                    error_code=exc.error_code,
                )
            )
            session.commit()
            return "UNKNOWN"
        except ThreadsApiError as exc:
            post.status = "FAILED"
            post.last_error = exc.error_code
            post.updated_at = now_utc
            job.status = "FAILED"
            job.last_error = exc.error_code
            job.updated_at = now_utc
            session.add(post)
            session.add(job)
            session.add(
                PublishAttempt(
                    post_id=post.id,
                    phase="PUBLISH",
                    request_hash=req_hash,
                    started_at=now_utc,
                    finished_at=now_utc,
                    outcome="FAILED",
                    external_id=container_id,
                    error_code=exc.error_code,
                )
            )
            session.commit()
            return "FAILED"

        permalink = provider.get_permalink(thread_id)
        post.thread_id = thread_id
        post.permalink = permalink
        post.status = "PUBLISHED"
        post.published_at = now_utc
        post.last_error = None
        post.updated_at = now_utc
        job.status = "DONE"
        job.updated_at = now_utc
        session.add(post)
        session.add(job)
        session.add(
            PublishAttempt(
                post_id=post.id,
                phase="PUBLISH",
                request_hash=req_hash,
                started_at=now_utc,
                finished_at=now_utc,
                outcome="PUBLISHED",
                external_id=thread_id,
            )
        )
        session.add(
            AuditEvent(
                actor="worker",
                action=f"post.publish_{provider.provider_name}",
                entity_id=post.id,
                result="PUBLISHED",
                at=now_utc,
                sanitized_detail=f"provider={provider.provider_name} thread_id={thread_id}",
            )
        )
        session.commit()
        return "PUBLISHED"

    def process_due_jobs(
        self,
        session: Session,
        now_utc: datetime,
        *,
        simulate_publish_timeout: bool = False,
    ) -> int:
        paused, _ = is_globally_paused(session)
        due_jobs = session.exec(
            select(Job).where(Job.status == "PENDING").order_by(Job.run_at)  # type: ignore[arg-type]
        ).all()

        processed = 0
        for job in due_jobs:
            if ensure_utc(job.run_at) > now_utc:
                continue
            if paused and job.kind == "preflight_publish":
                continue
            # Lease acquisition
            job.status = "RUNNING"
            job.attempts += 1
            job.lease_token = self.lease_token
            job.lease_until = now_utc + LEASE_DURATION
            job.updated_at = now_utc
            session.add(job)
            session.commit()

            if job.kind == "preflight_publish":
                self._execute_mock_publish_job(
                    session,
                    job,
                    now_utc,
                    simulate_publish_timeout=simulate_publish_timeout,
                )
            else:
                job.status = "DONE"
                job.updated_at = now_utc
                session.add(job)
                session.commit()
            processed += 1
        return processed

    def run_once(
        self,
        *,
        force_trend_scan: bool = False,
        now_utc: datetime | None = None,
        simulate_publish_timeout: bool = False,
    ) -> dict[str, object]:
        now = ensure_utc(now_utc or datetime.now(UTC))
        now_mono = time.monotonic()

        should_scan_trends = force_trend_scan or (
            self._last_trend_scan_monotonic is None
            or (now_mono - self._last_trend_scan_monotonic) >= self.settings.trend_poll_seconds
        )

        with Session(self.engine) as session:
            ensure_default_data(session)
            recovered = self.recover_expired_leases(session, now)

            scanned_count = 0
            trend_scanned_at: datetime | None = None
            if should_scan_trends:
                # Only scan configured inbox automatically; never auto-scan fixtures in background
                if self.settings.trend_inbox_dir.strip():
                    scanned_records = scan_trend_inbox(
                        session,
                        self.settings,
                        now_utc=now,
                        actor="worker",
                    )
                    scanned_count = len(scanned_records)
                trend_scanned_at = now
                self._last_trend_scan_monotonic = now_mono

            jobs_processed = self.process_due_jobs(
                session,
                now,
                simulate_publish_timeout=simulate_publish_timeout,
            )

            row = session.get(WorkerHeartbeat, self.worker_name)
            if row is None:
                row = WorkerHeartbeat(
                    worker_name=self.worker_name,
                    lease_token=self.lease_token,
                    status="RUNNING",
                    last_heartbeat_at=now,
                    last_trend_scan_at=trend_scanned_at,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.lease_token = self.lease_token
                row.status = "RUNNING"
                row.last_heartbeat_at = now
                if trend_scanned_at is not None:
                    row.last_trend_scan_at = trend_scanned_at
                row.updated_at = now
            session.commit()

        return {
            "worker_name": self.worker_name,
            "heartbeat_at": now.isoformat(),
            "trend_scanned": should_scan_trends,
            "trend_items_seen": scanned_count,
            "jobs_processed": jobs_processed,
            "leases_recovered": recovered,
        }

    def run_forever(self) -> None:
        logger.info(
            "Starting DealPilot single worker (mode=%s, poll=%ss, trend_poll=%ss)",
            self.settings.provider_mode,
            self.settings.worker_poll_seconds,
            self.settings.trend_poll_seconds,
        )
        while not self._stop_requested:
            result = self.run_once()
            logger.info("Worker tick complete: %s", result)
            for _ in range(self.settings.worker_poll_seconds):
                if self._stop_requested:
                    break
                time.sleep(1)

        with Session(self.engine) as session:
            row = session.get(WorkerHeartbeat, self.worker_name)
            if row is not None:
                row.status = "STOPPED"
                row.updated_at = datetime.now(UTC)
                session.commit()
        logger.info("DealPilot worker stopped cleanly.")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    worker = SingleDbWorker()

    def _handle_signal(_signum: int, _frame: object) -> None:
        worker.request_stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    worker.run_forever()


if __name__ == "__main__":
    main()
