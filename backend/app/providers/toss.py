from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Protocol

import httpx

KST = timezone(timedelta(hours=9), "KST")
ALLOWED_TOSS_HOSTS = {
    "sharelink.toss.im",
    "toss.im",
    "shopping.toss.im",
    "s.toss.im",
    "link.toss.im",
}


class TossApiError(RuntimeError):
    """Base error for Toss Sharelink API interactions (never embeds secrets)."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        retryable: bool = False,
        retry_after_utc: datetime | None = None,
        ambiguous_write: bool = False,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.retryable = retryable
        self.retry_after_utc = retry_after_utc
        self.ambiguous_write = ambiguous_write


class TossQuotaExceededError(TossApiError):
    pass


class TossPartnerNotAuthorizedError(TossApiError):
    pass


class TossAccessDeniedError(TossApiError):
    pass


class TossInvalidArgumentError(TossApiError):
    pass


class TossAmbiguousWriteError(TossApiError):
    pass


@dataclass(frozen=True)
class IssuedAffiliateLink:
    short_url: str
    origin_url: str
    taca_item_id: str
    publisher_id: str
    subtag_key: str
    origin_type: str  # MOCK | TOSS_OFFICIAL


@dataclass(frozen=True)
class TossConnectionCheckResult:
    provider: str
    mode: str
    live_enabled: bool
    credentials_configured: bool
    health_ok: bool
    read_capability: bool | None
    write_capability: bool | None
    status: str
    detail: str


class AffiliateProvider(Protocol):
    provider_name: str

    def check_connection(self) -> TossConnectionCheckResult: ...

    def issue_link(
        self,
        *,
        taca_item_id: str,
        publisher_id: str,
        subtag_key: str = "",
        taca_id: str | None = None,
    ) -> IssuedAffiliateLink: ...


def next_kst_midnight_utc(now_utc: datetime | None = None) -> datetime:
    ref = (now_utc or datetime.now(UTC)).astimezone(KST)
    next_day = (ref + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return next_day.astimezone(UTC)


class MockAffiliateProvider:
    """Zero-network deterministic mock provider for Phase 0/1/2 local development."""

    provider_name = "mock"

    def check_connection(self) -> TossConnectionCheckResult:
        return TossConnectionCheckResult(
            provider="toss",
            mode="mock",
            live_enabled=False,
            credentials_configured=False,
            health_ok=True,
            read_capability=False,
            write_capability=True,
            status="MOCK_READY",
            detail="Mock 모드 활성 중 (실제 토스 API 호출 0건).",
        )

    def issue_link(
        self,
        *,
        taca_item_id: str,
        publisher_id: str,
        subtag_key: str = "",
        taca_id: str | None = None,  # noqa: ARG002
    ) -> IssuedAffiliateLink:
        clean_pub = publisher_id.strip() or "mock-publisher"
        clean_sub = subtag_key.strip()
        digest = hashlib.sha256(f"{taca_item_id}|{clean_pub}|{clean_sub}".encode()).hexdigest()[:10]
        return IssuedAffiliateLink(
            short_url=f"https://mock.sharelink.toss.im/s/{digest}",
            origin_url=f"https://shopping.toss.im/products/{taca_item_id}",
            taca_item_id=taca_item_id,
            publisher_id=clean_pub,
            subtag_key=clean_sub,
            origin_type="MOCK",
        )


class TossAffiliateProvider:
    """Official Toss Sharelink Open API adapter (v0.4 Phase 2).

    - Enforces `live_enabled=True` fail-closed gate before any outbound call.
    - Caches OAuth2 client_credentials token with expiry margin; max 1 refresh on 401.
    - Separates HTTP 200 resultType=FAIL error codes (QUOTA_EXCEEDED, PARTNER_NOT_AUTHORIZED,
      ACCESS_DENIED, INVALID_ARGUMENT).
    - Enforces local RPS throttle and daily link quota stricter than Toss account limits.
    - Supports injectable `httpx.BaseTransport` for 100% offline fixture contract testing.
    """

    provider_name = "toss_official"

    def __init__(
        self,
        *,
        access_key: str,
        secret_key: str,
        publisher_id: str,
        token_url: str = "https://oauth2.cert.toss.im/token",
        api_base: str = "https://sharelink.toss.im/openapi",
        live_enabled: bool = False,
        local_rps: float = 1.0,
        daily_link_limit: int = 20,
        timeout_seconds: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Any = None,
    ) -> None:
        self._access_key = access_key.strip()
        self._secret_key = secret_key.strip()
        self._publisher_id = publisher_id.strip()
        self._token_url = token_url.rstrip("/")
        self._api_base = api_base.rstrip("/")
        self._live_enabled = live_enabled
        self._min_interval = 1.0 / max(local_rps, 0.1)
        self._daily_link_limit = daily_link_limit
        self._timeout = timeout_seconds
        self._transport = transport
        self._sleep = sleep_fn or time.sleep

        self._access_token: str | None = None
        self._token_expires_monotonic: float = 0.0
        self._last_request_monotonic: float = 0.0
        self._daily_link_date_kst: str = ""
        self._daily_link_count: int = 0
        self.read_capability: bool | None = None

    @property
    def credentials_configured(self) -> bool:
        return bool(self._access_key and self._secret_key and self._publisher_id)

    def _ensure_live_allowed(self) -> None:
        if not self._live_enabled:
            raise TossAccessDeniedError(
                "LIVE_DISABLED",
                "TOSS_LIVE_ENABLED=false 상태입니다. 고정 공인 IP 및 운영자 승인 후 활성화하세요.",
            )
        if not self.credentials_configured:
            raise TossAccessDeniedError(
                "CREDENTIALS_MISSING",
                "TOSS_ACCESS_KEY, TOSS_SECRET_KEY, TOSS_PUBLISHER_ID 설정이 필요합니다.",
            )

    def _throttle(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_request_monotonic
        if self._last_request_monotonic > 0 and elapsed < self._min_interval:
            self._sleep(self._min_interval - elapsed)
        self._last_request_monotonic = time.monotonic()

    def _check_and_increment_daily_link_quota(self, now_utc: datetime | None = None) -> None:
        today_kst = (now_utc or datetime.now(UTC)).astimezone(KST).strftime("%Y-%m-%d")
        if self._daily_link_date_kst != today_kst:
            self._daily_link_date_kst = today_kst
            self._daily_link_count = 0
        if self._daily_link_count >= self._daily_link_limit:
            raise TossQuotaExceededError(
                "LOCAL_DAILY_LINK_LIMIT",
                f"로컬 일일 링크 발급 한도({self._daily_link_limit}건)에 도달했습니다.",
                retryable=False,
                retry_after_utc=next_kst_midnight_utc(now_utc),
            )
        self._daily_link_count += 1

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout,
            transport=self._transport,
            follow_redirects=False,
        )

    def _get_token(self, *, force_refresh: bool = False) -> str:
        now_mono = time.monotonic()
        if (
            not force_refresh
            and self._access_token is not None
            and now_mono < self._token_expires_monotonic
        ):
            return self._access_token

        self._throttle()
        try:
            with self._client() as client:
                resp = client.post(
                    self._token_url,
                    data={
                        "grant_type": "client_credentials",
                        "client_id": self._access_key,
                        "client_secret": self._secret_key,
                        "scope": "sharelink:read sharelink:write",
                    },
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
        except httpx.HTTPError as exc:
            raise TossApiError(
                "TOKEN_NETWORK_ERROR", f"토큰 요청 실패: {type(exc).__name__}"
            ) from exc

        if resp.status_code != 200:
            raise TossAccessDeniedError(
                f"TOKEN_HTTP_{resp.status_code}",
                f"토스 OAuth 토큰 발급 실패 (HTTP {resp.status_code}). 키와 권한을 확인하세요.",
            )

        data = resp.json()
        token = data.get("access_token")
        expires_in = int(data.get("expires_in", 3600))
        if not isinstance(token, str) or not token.strip():
            raise TossApiError("TOKEN_INVALID_RESPONSE", "토큰 응답에 access_token이 없습니다.")

        self._access_token = token
        # Refresh 60s before expiry (or immediately if short-lived)
        self._token_expires_monotonic = time.monotonic() + max(expires_in - 60, 1)
        return self._access_token

    def _parse_toss_envelope(self, resp: httpx.Response, *, is_read: bool = False) -> Any:
        try:
            payload = resp.json()
        except ValueError as exc:
            raise TossApiError(
                "INVALID_JSON_RESPONSE",
                f"토스 API JSON 파싱 실패 (HTTP {resp.status_code}).",
            ) from exc

        if not isinstance(payload, dict):
            raise TossApiError("INVALID_ENVELOPE", "토스 API 응답 형식이 올바르지 않습니다.")

        result_type = payload.get("resultType")
        if result_type == "SUCCESS":
            return payload.get("success")

        if result_type == "FAIL":
            err = payload.get("error") or {}
            code = str(err.get("errorCode") or "UNKNOWN")
            reason = str(err.get("reason") or "토스 API 오류")
            if code == "QUOTA_EXCEEDED" or code.endswith("_QUOTA_EXCEEDED"):
                raise TossQuotaExceededError(
                    code,
                    f"토스 일일 한도 초과 ({reason}). KST 자정 이후 재시도하세요.",
                    retryable=False,
                    retry_after_utc=next_kst_midnight_utc(),
                )
            if code == "PARTNER_NOT_AUTHORIZED" or code.endswith("_PARTNER_NOT_AUTHORIZED"):
                if is_read:
                    self.read_capability = False
                raise TossPartnerNotAuthorizedError(
                    code,
                    f"권한 없음 ({reason}). 재시도하지 않고 수동 흐름을 유지합니다.",
                    retryable=False,
                )
            if code == "ACCESS_DENIED" or code.endswith("_ACCESS_DENIED"):
                raise TossAccessDeniedError(
                    code,
                    f"접근 거부 ({reason}). 등록된 고정 공인 IP 및 API 키를 확인하세요.",
                    retryable=False,
                )
            if code == "INVALID_ARGUMENT" or code.endswith("_INVALID_ARGUMENT"):
                raise TossInvalidArgumentError(
                    code,
                    f"잘못된 요청 파라미터 ({reason}).",
                    retryable=False,
                )
            raise TossApiError(code, f"토스 API 실패 ({code}: {reason})", retryable=False)

        raise TossApiError(
            "UNKNOWN_RESULT_TYPE",
            f"예상치 못한 토스 응답 resultType={result_type!r}",
        )

    def _request_api(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        is_read: bool = False,
        allow_429_retry: bool = False,
    ) -> Any:
        self._ensure_live_allowed()
        refreshed_once = False
        retries_429 = 0

        while True:
            token = self._get_token(force_refresh=False)
            self._throttle()
            try:
                with self._client() as client:
                    resp = client.request(
                        method,
                        f"{self._api_base}{path}",
                        json=json_body,
                        headers={
                            "Authorization": f"Bearer {token}",
                            "Accept": "application/json",
                        },
                    )
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                if not is_read:
                    raise TossAmbiguousWriteError(
                        "WRITE_TIMEOUT_UNKNOWN",
                        f"쓰기 요청 중 네트워크/타임아웃({type(exc).__name__}); 자동 재시도 금지.",
                        ambiguous_write=True,
                    ) from exc
                raise TossApiError(
                    "NETWORK_ERROR", f"조회 요청 실패: {type(exc).__name__}"
                ) from exc

            if resp.status_code == 401 and not refreshed_once:
                refreshed_once = True
                self._get_token(force_refresh=True)
                continue

            if resp.status_code == 429 and allow_429_retry and retries_429 < 2:
                retries_429 += 1
                retry_after = float(resp.headers.get("Retry-After", "1") or "1")
                self._sleep(min(max(retry_after, 0.0), 5.0))
                continue

            if resp.status_code in (400, 401, 403):
                raise TossAccessDeniedError(
                    f"HTTP_{resp.status_code}",
                    f"토스 API 인증/권한/요청 오류 (HTTP {resp.status_code}).",
                )
            if resp.status_code == 429:
                raise TossQuotaExceededError(
                    "HTTP_429",
                    "토스 API 요청 한도 초과 (HTTP 429).",
                    retryable=False,
                )
            if resp.status_code >= 500:
                if not is_read:
                    raise TossAmbiguousWriteError(
                        f"HTTP_{resp.status_code}",
                        f"토스 서버 오류 (HTTP {resp.status_code}); 상태 확인 전 재시도 금지.",
                        ambiguous_write=True,
                    )
                raise TossApiError(
                    f"HTTP_{resp.status_code}", f"토스 서버 오류 (HTTP {resp.status_code})."
                )

            return self._parse_toss_envelope(resp, is_read=is_read)

    def check_connection(self) -> TossConnectionCheckResult:
        if not self._live_enabled:
            return TossConnectionCheckResult(
                provider="toss",
                mode="live_disabled",
                live_enabled=False,
                credentials_configured=self.credentials_configured,
                health_ok=False,
                read_capability=None,
                write_capability=None,
                status="OFF",
                detail="TOSS_LIVE_ENABLED=false (PC 고정 공인 IP 및 운영자 승인 전 실호출 차단).",
            )
        if not self.credentials_configured:
            return TossConnectionCheckResult(
                provider="toss",
                mode="live",
                live_enabled=True,
                credentials_configured=False,
                health_ok=False,
                read_capability=None,
                write_capability=None,
                status="UNCONFIGURED",
                detail="TOSS_ACCESS_KEY / TOSS_SECRET_KEY / TOSS_PUBLISHER_ID가 비어 있습니다.",
            )

        try:
            self._request_api("GET", "/health", is_read=True, allow_429_retry=True)
        except TossApiError as exc:
            return TossConnectionCheckResult(
                provider="toss",
                mode="live",
                live_enabled=True,
                credentials_configured=True,
                health_ok=False,
                read_capability=self.read_capability,
                write_capability=False,
                status=exc.error_code,
                detail=exc.message,
            )

        return TossConnectionCheckResult(
            provider="toss",
            mode="live",
            live_enabled=True,
            credentials_configured=True,
            health_ok=True,
            read_capability=self.read_capability,
            write_capability=True,
            status="OK",
            detail="토스 쉐어링크 API health 확인 성공 (등록 IP 및 키 정상).",
        )

    def probe_product_read_capability(self) -> bool:
        """Separately checks whether product read endpoints are authorized for this creator."""
        try:
            self._request_api("GET", "/products/today-deals", is_read=True, allow_429_retry=True)
            self.read_capability = True
            return True
        except TossPartnerNotAuthorizedError:
            self.read_capability = False
            return False

    def issue_link(
        self,
        *,
        taca_item_id: str,
        publisher_id: str,
        subtag_key: str = "",
        taca_id: str | None = None,
    ) -> IssuedAffiliateLink:
        self._ensure_live_allowed()
        self._check_and_increment_daily_link_quota()

        clean_item_id = taca_item_id.strip()
        clean_pub = (publisher_id or self._publisher_id).strip()
        if not clean_item_id:
            raise TossInvalidArgumentError("ITEM_ID_REQUIRED", "tacaItemId가 비어 있습니다.")

        payload: dict[str, Any] = {
            "landingType": "PRODUCT",
            "publisherId": clean_pub,
            "tacaItemId": clean_item_id,
        }
        if taca_id and taca_id.strip():
            payload["tacaId"] = taca_id.strip()
        if subtag_key and subtag_key.strip():
            payload["subTagId"] = subtag_key.strip()

        data = self._request_api("POST", "/links", json_body=payload, is_read=False)
        if not isinstance(data, dict):
            raise TossApiError("INVALID_LINK_RESPONSE", "링크 발급 응답 형식이 올바르지 않습니다.")

        short_url = data.get("shortUrl")
        origin_url = data.get("originUrl")
        returned_item_id = data.get("tacaItemId")

        if not isinstance(short_url, str) or not short_url.startswith("https://"):
            raise TossApiError("MISSING_SHORT_URL", "링크 응답에 유효한 shortUrl이 없습니다.")
        if not isinstance(origin_url, str) or not origin_url.startswith("https://"):
            raise TossApiError("MISSING_ORIGIN_URL", "링크 응답에 유효한 originUrl이 없습니다.")
        if returned_item_id is not None and str(returned_item_id) != clean_item_id:
            raise TossApiError(
                "ITEM_ID_MISMATCH",
                f"tacaItemId 불일치 (요청={clean_item_id}, 반환={returned_item_id}).",
            )

        return IssuedAffiliateLink(
            short_url=short_url,
            origin_url=origin_url,
            taca_item_id=clean_item_id,
            publisher_id=clean_pub,
            subtag_key=subtag_key.strip(),
            origin_type="TOSS_OFFICIAL",
        )
