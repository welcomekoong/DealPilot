from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class KeywordResolutionMethod(StrEnum):
    MOCK = "mock"
    MANUAL_REQUIRED = "manual_required"
    LOCAL_AUTHORIZED_CATALOG = "local_authorized_catalog"
    AUTHORIZED_SEARCH_API = "authorized_search_api"


@dataclass(frozen=True)
class KeywordMatchCandidate:
    keyword: str
    title: str
    source_code: str
    source_key: str
    match_method: KeywordResolutionMethod
    confidence: float | None = None
    requires_manual_verification: bool = True


class KeywordProductResolver(Protocol):
    """Interface for mapping an observed trend keyword to product candidates."""

    resolver_name: str

    def resolve(self, keyword: str, *, limit: int = 2) -> list[KeywordMatchCandidate]: ...


class MockKeywordProductResolver:
    """Synthetic deterministic resolver for Phase 0/1 local testing (zero external calls)."""

    resolver_name = "mock"

    def resolve(self, keyword: str, *, limit: int = 2) -> list[KeywordMatchCandidate]:
        safe_limit = max(0, min(limit, 2))
        return [
            KeywordMatchCandidate(
                keyword=keyword,
                title=f"[MOCK] {keyword} 테스트 후보 #{idx + 1}",
                source_code="MOCK",
                source_key=f"mock-kw-{keyword}-{idx + 1}",
                match_method=KeywordResolutionMethod.MOCK,
                confidence=0.85 if idx == 0 else 0.70,
                requires_manual_verification=True,
            )
            for idx in range(safe_limit)
        ]


class ManualKeywordProductResolver:
    """Fallback when no authorized search API or local catalog match is available."""

    resolver_name = "manual"

    def resolve(self, keyword: str, *, limit: int = 2) -> list[KeywordMatchCandidate]:
        return []


class AuthorizedSearchResolverStub:
    """Disabled stub until Toss official keyword search API availability is confirmed."""

    resolver_name = "authorized_search_stub"
    enabled = False

    def resolve(self, keyword: str, *, limit: int = 2) -> list[KeywordMatchCandidate]:
        raise NotImplementedError(
            "AuthorizedSearchResolverStub is disabled until an official keyword search API "
            "is documented and approved."
        )
