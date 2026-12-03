from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx

THREADS_OFFICIAL_CHAR_LIMIT = 500
DEALPILOT_SAFE_CHAR_LIMIT = 450
OAUTH_STATE_TTL = timedelta(minutes=10)


class ThreadsApiError(RuntimeError):
    """Base error for Meta Threads API interactions (never embeds secrets/tokens)."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        retryable: bool = False,
        ambiguous_write: bool = False,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.retryable = retryable
        self.ambiguous_write = ambiguous_write


class ThreadsAuthError(ThreadsApiError):
    pass


class ThreadsPolicyError(ThreadsApiError):
    pass


class ThreadsRateLimitError(ThreadsApiError):
    pass


class ThreadsAmbiguousPublishError(ThreadsApiError):
    pass


def count_threads_chars(text: str) -> int:
    """Conservative character count for emoji (UTF-16 surrogate pairs = 2)."""
    total = 0
    for ch in text:
        total += 2 if ord(ch) > 0xFFFF else 1
    return total


@dataclass(frozen=True)
class ThreadsConnectionCheckResult:
    provider: str
    mode: str
    live_publish: bool
    credentials_configured: bool
    publish_capable: bool
    insights_capable: bool | None
    status: str
    detail: str


@dataclass(frozen=True)
class ThreadsRemotePost:
    thread_id: str
    permalink: str | None
    text: str | None = None
    timestamp: str | None = None


class SocialProvider(Protocol):
    provider_name: str

    def check_connection(self) -> ThreadsConnectionCheckResult: ...

    def create_container(self, approved_text: str) -> str: ...

    def wait_for_container(self, container_id: str) -> str: ...

    def publish(self, container_id: str) -> str: ...

    def get_permalink(self, thread_id: str) -> str | None: ...

    def reconcile_recent(self, *, expected_text: str) -> ThreadsRemotePost | None: ...


class ThreadsOAuthStateStore:
    """One-time expiring OAuth state store preventing CSRF and replay."""

    def __init__(self, *, ttl: timedelta = OAUTH_STATE_TTL) -> None:
        self._ttl = ttl
        self._states: dict[str, datetime] = {}

    def issue_state(self, now_utc: datetime | None = None) -> str:
        now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        state = secrets.token_urlsafe(24)
        self._states[state] = now + self._ttl
        return state

    def consume_state(self, state: str, now_utc: datetime | None = None) -> bool:
        now = (now_utc or datetime.now(UTC)).astimezone(UTC)
        # Prune expired states
        expired = [k for k, exp in self._states.items() if exp <= now]
        for k in expired:
            self._states.pop(k, None)

        matched_key: str | None = None
        for existing in self._states:
            if secrets.compare_digest(existing, state):
                matched_key = existing
                break
        if matched_key is None:
            return False
        self._states.pop(matched_key, None)
        return True


class MockSocialProvider:
    """Zero-network deterministic mock Threads provider."""

    provider_name = "mock"

    def check_connection(self) -> ThreadsConnectionCheckResult:
        return ThreadsConnectionCheckResult(
            provider="threads",
            mode="mock",
            live_publish=False,
            credentials_configured=False,
            publish_capable=True,
            insights_capable=False,
            status="MOCK_READY",
            detail="Mock 모드 활성 중 (실제 Threads 게시 호출 0건).",
        )

    def create_container(self, approved_text: str) -> str:
        if count_threads_chars(approved_text.strip()) > DEALPILOT_SAFE_CHAR_LIMIT:
            raise ThreadsPolicyError("TEXT_TOO_LONG", "450자 제한을 초과했습니다.")
        return f"mock_container_{secrets.token_hex(6)}"

    def wait_for_container(self, container_id: str) -> str:  # noqa: ARG002
        return "FINISHED"

    def publish(self, container_id: str) -> str:
        suffix = container_id.replace("mock_container_", "")
        return f"mock_thread_{suffix}"

    def get_permalink(self, thread_id: str) -> str | None:
        return f"https://mock.threads.net/@dealpilot/post/{thread_id}"

    def reconcile_recent(self, *, expected_text: str) -> ThreadsRemotePost | None:  # noqa: ARG002
        return None


class ThreadsSocialProvider:
    """Official Meta Threads API adapter (v0.4 Phase 3).

    - Enforces `live_publish=True` fail-closed gate before any write call.
    - Sends access token via Authorization Bearer header (never logged or in error text).
    - 2-step publish: create TEXT container -> check container status -> publish container.
    - Locks ambiguous publish failures (timeout/5xx) as `ThreadsAmbiguousPublishError`.
    - Supports injectable `httpx.BaseTransport` for 100% offline contract testing.
    """

    provider_name = "threads_official"

    def __init__(
        self,
        *,
        user_id: str,
        access_token: str,
        app_id: str = "",
        app_secret: str = "",
        redirect_uri: str = "",
        api_base: str = "https://graph.threads.net/v1.0",
        live_publish: bool = False,
        timeout_seconds: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Any = None,
    ) -> None:
        self._user_id = user_id.strip()
        self._access_token = access_token.strip()
        self._app_id = app_id.strip()
        self._app_secret = app_secret.strip()
        self._redirect_uri = redirect_uri.strip()
        self._api_base = (api_base.strip() or "https://graph.threads.net/v1.0").rstrip("/")
        self._live_publish = live_publish
        self._timeout = timeout_seconds
        self._transport = transport
        self._sleep = sleep_fn or time.sleep

    @property
    def credentials_configured(self) -> bool:
        return bool(self._user_id and self._access_token and self._api_base)

    def build_authorize_url(self, *, state: str) -> str:
        if not self._app_id or not self._redirect_uri:
            raise ThreadsAuthError(
                "OAUTH_CONFIG_MISSING",
                "THREADS_APP_ID 및 THREADS_REDIRECT_URI 설정이 필요합니다.",
            )
        params = urlencode(
            {
                "client_id": self._app_id,
                "redirect_uri": self._redirect_uri,
                "scope": "threads_basic,threads_content_publish",
                "response_type": "code",
                "state": state,
            }
        )
        return f"https://threads.net/oauth/authorize?{params}"

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Accept": "application/json",
        }

    def _ensure_write_allowed(self) -> None:
        if not self._live_publish:
            raise ThreadsPolicyError(
                "LIVE_PUBLISH_DISABLED",
                "LIVE_PUBLISH=false 상태입니다. 운영자 명시 승인 후 실게시를 활성화하세요.",
            )
        if not self.credentials_configured:
            raise ThreadsAuthError(
                "CREDENTIALS_MISSING",
                "THREADS_USER_ID, THREADS_ACCESS_TOKEN, THREADS_API_BASE 설정이 필요합니다.",
            )

    def _handle_error_response(self, resp: httpx.Response, *, is_publish_write: bool) -> None:
        err_code = f"HTTP_{resp.status_code}"
        err_msg = f"Threads API 오류 (HTTP {resp.status_code})"
        try:
            body = resp.json()
            if isinstance(body, dict) and isinstance(body.get("error"), dict):
                meta_err = body["error"]
                meta_code = meta_err.get("code")
                if meta_code is not None:
                    err_code = f"META_{meta_code}"
                if meta_code == 190:
                    raise ThreadsAuthError(
                        err_code,
                        "Threads 액세스 토큰이 만료되었거나 유효하지 않습니다. 갱신이 필요합니다.",
                    )
        except ThreadsApiError:
            raise
        except ValueError:
            pass

        if resp.status_code == 401:
            raise ThreadsAuthError(err_code, "Threads 인증 실패 (HTTP 401). 토큰을 확인하세요.")
        if resp.status_code == 403:
            raise ThreadsPolicyError(
                err_code,
                "Threads 권한 또는 정책 위반 (HTTP 403). 발행을 즉시 중단합니다.",
            )
        if resp.status_code == 429:
            raise ThreadsRateLimitError(
                err_code,
                "Threads 요청 한도 초과 (HTTP 429).",
                retryable=False,
            )
        if resp.status_code >= 500 and is_publish_write:
            raise ThreadsAmbiguousPublishError(
                err_code,
                f"Threads 게시 응답 불명확 (HTTP {resp.status_code}); UNKNOWN 잠금 및 대사 필요.",
                ambiguous_write=True,
            )
        raise ThreadsApiError(err_code, err_msg)

    def refresh_long_lived_token(self) -> dict[str, Any]:
        """Refreshes a Threads long-lived token before expiry (never returns token in logs)."""
        if not self._access_token:
            raise ThreadsAuthError("TOKEN_MISSING", "갱신할 THREADS_ACCESS_TOKEN이 없습니다.")
        try:
            with self._client() as client:
                resp = client.get(
                    f"{self._api_base}/refresh_access_token",
                    params={"grant_type": "th_refresh_token"},
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            raise ThreadsAuthError(
                "REFRESH_NETWORK_ERROR", f"토큰 갱신 실패: {type(exc).__name__}"
            ) from exc

        if resp.status_code != 200:
            self._handle_error_response(resp, is_publish_write=False)

        data = resp.json()
        new_token = data.get("access_token")
        expires_in = int(data.get("expires_in", 0))
        if not isinstance(new_token, str) or not new_token.strip():
            raise ThreadsAuthError(
                "REFRESH_INVALID_RESPONSE", "토큰 갱신 응답에 access_token이 없습니다."
            )
        self._access_token = new_token
        return {"refreshed": True, "expires_in": expires_in}

    def check_connection(self) -> ThreadsConnectionCheckResult:
        if not self._live_publish:
            return ThreadsConnectionCheckResult(
                provider="threads",
                mode="live_disabled",
                live_publish=False,
                credentials_configured=self.credentials_configured,
                publish_capable=False,
                insights_capable=None,
                status="OFF",
                detail="LIVE_PUBLISH=false (실제 Threads 게시 및 호출 차단 유지).",
            )
        if not self.credentials_configured:
            return ThreadsConnectionCheckResult(
                provider="threads",
                mode="live",
                live_publish=True,
                credentials_configured=False,
                publish_capable=False,
                insights_capable=None,
                status="UNCONFIGURED",
                detail="THREADS_USER_ID 또는 THREADS_ACCESS_TOKEN이 설정되지 않았습니다.",
            )

        try:
            with self._client() as client:
                resp = client.get(
                    f"{self._api_base}/{self._user_id}",
                    params={"fields": "id,username"},
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            return ThreadsConnectionCheckResult(
                provider="threads",
                mode="live",
                live_publish=True,
                credentials_configured=True,
                publish_capable=False,
                insights_capable=None,
                status="NETWORK_ERROR",
                detail=f"Threads 프로필 조회 실패: {type(exc).__name__}",
            )

        if resp.status_code != 200:
            try:
                self._handle_error_response(resp, is_publish_write=False)
            except ThreadsApiError as exc:
                return ThreadsConnectionCheckResult(
                    provider="threads",
                    mode="live",
                    live_publish=True,
                    credentials_configured=True,
                    publish_capable=False,
                    insights_capable=None,
                    status=exc.error_code,
                    detail=exc.message,
                )

        return ThreadsConnectionCheckResult(
            provider="threads",
            mode="live",
            live_publish=True,
            credentials_configured=True,
            publish_capable=True,
            insights_capable=None,
            status="OK",
            detail="Threads 계정 연결 확인 완료 (실제 게시는 승인·예약 건만 수행).",
        )

    def create_container(self, approved_text: str) -> str:
        self._ensure_write_allowed()
        clean_text = approved_text.strip()
        char_len = count_threads_chars(clean_text)
        if char_len > DEALPILOT_SAFE_CHAR_LIMIT:
            raise ThreadsPolicyError(
                "TEXT_TOO_LONG",
                f"Threads 안전 글자수({DEALPILOT_SAFE_CHAR_LIMIT}자) 초과 (계산={char_len}).",
            )

        try:
            with self._client() as client:
                resp = client.post(
                    f"{self._api_base}/{self._user_id}/threads",
                    data={"media_type": "TEXT", "text": clean_text},
                    headers=self._headers(),
                )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise ThreadsAmbiguousPublishError(
                "CREATE_CONTAINER_TIMEOUT",
                f"컨테이너 생성 중 타임아웃({type(exc).__name__}); 수동 확인 필요.",
                ambiguous_write=True,
            ) from exc

        if resp.status_code != 200:
            self._handle_error_response(resp, is_publish_write=True)

        data = resp.json()
        container_id = data.get("id")
        if not isinstance(container_id, str) or not container_id.strip():
            raise ThreadsApiError("MISSING_CONTAINER_ID", "컨테이너 생성 응답에 id가 없습니다.")
        return container_id

    def wait_for_container(self, container_id: str, *, max_polls: int = 3) -> str:
        self._ensure_write_allowed()
        for attempt in range(max_polls):
            try:
                with self._client() as client:
                    resp = client.get(
                        f"{self._api_base}/{container_id}",
                        params={"fields": "status,error_message"},
                        headers=self._headers(),
                    )
            except httpx.HTTPError as exc:
                raise ThreadsApiError(
                    "CONTAINER_STATUS_NETWORK_ERROR",
                    f"컨테이너 상태 조회 실패: {type(exc).__name__}",
                ) from exc

            if resp.status_code != 200:
                self._handle_error_response(resp, is_publish_write=False)

            data = resp.json()
            status_val = str(data.get("status") or "UNKNOWN").upper()
            if status_val == "FINISHED":
                return status_val
            if status_val in ("ERROR", "EXPIRED"):
                raise ThreadsPolicyError(
                    f"CONTAINER_{status_val}",
                    f"Threads 컨테이너 처리 실패 (status={status_val}).",
                )
            if attempt + 1 < max_polls:
                self._sleep(1.0)
        raise ThreadsAmbiguousPublishError(
            "CONTAINER_STILL_PROCESSING",
            "컨테이너 처리가 시간 내 완료되지 않았습니다. 수동 대사가 필요합니다.",
            ambiguous_write=True,
        )

    def publish(self, container_id: str) -> str:
        self._ensure_write_allowed()
        try:
            with self._client() as client:
                resp = client.post(
                    f"{self._api_base}/{self._user_id}/threads_publish",
                    data={"creation_id": container_id},
                    headers=self._headers(),
                )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise ThreadsAmbiguousPublishError(
                "PUBLISH_TIMEOUT_UNKNOWN",
                f"게시 타임아웃({type(exc).__name__}); 자동 재게시 금지, 대사 필요.",
                ambiguous_write=True,
            ) from exc

        if resp.status_code != 200:
            self._handle_error_response(resp, is_publish_write=True)

        data = resp.json()
        thread_id = data.get("id")
        if not isinstance(thread_id, str) or not thread_id.strip():
            raise ThreadsAmbiguousPublishError(
                "MISSING_THREAD_ID",
                "게시 응답에 thread_id가 없어 대사가 필요합니다.",
                ambiguous_write=True,
            )
        return thread_id

    def get_permalink(self, thread_id: str) -> str | None:
        if not self.credentials_configured:
            return None
        try:
            with self._client() as client:
                resp = client.get(
                    f"{self._api_base}/{thread_id}",
                    params={"fields": "id,permalink,timestamp"},
                    headers=self._headers(),
                )
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        data = resp.json()
        link = data.get("permalink")
        return str(link) if isinstance(link, str) and link.startswith("https://") else None

    def reconcile_recent(self, *, expected_text: str) -> ThreadsRemotePost | None:
        """Checks recent remote Threads posts to reconcile an UNKNOWN publish outcome."""
        if not self.credentials_configured:
            return None
        try:
            with self._client() as client:
                resp = client.get(
                    f"{self._api_base}/{self._user_id}/threads",
                    params={"fields": "id,permalink,timestamp,text", "limit": 10},
                    headers=self._headers(),
                )
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        items = resp.json().get("data") or []
        clean_expected = expected_text.strip()
        for item in items:
            if not isinstance(item, dict):
                continue
            remote_text = str(item.get("text") or "").strip()
            if remote_text == clean_expected and item.get("id"):
                return ThreadsRemotePost(
                    thread_id=str(item["id"]),
                    permalink=str(item["permalink"]) if item.get("permalink") else None,
                    text=remote_text,
                    timestamp=str(item["timestamp"]) if item.get("timestamp") else None,
                )
        return None
