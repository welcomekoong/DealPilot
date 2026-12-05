from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from urllib.parse import urlparse

from sqlmodel import Session, select

from app.domain.models import (
    AffiliateLink,
    AuditEvent,
    Candidate,
    Job,
    KeywordDiscoveryTask,
    Post,
    Product,
    ProductCache,
    Source,
    TrendCandidate,
    TrendObservation,
)
from app.providers.toss import ALLOWED_TOSS_HOSTS, TossAffiliateProvider, TossApiError
from app.services.auth import ensure_utc
from app.services.seed import ensure_default_data, is_globally_paused

KST = timezone(timedelta(hours=9), "KST")
DISCLOSURE_LINE = "[광고] 이 링크를 통해 구매가 이루어지면 수수료를 받을 수 있습니다."
PRICE_DISCLAIMER_LINE = "가격·재고는 구매 시점에 달라질 수 있습니다."
MAX_POST_CHARS = 450
DAILY_PUBLISH_LIMIT = 5
MIN_PUBLISH_INTERVAL = timedelta(minutes=60)
PRODUCT_DEDUPE_WINDOW = timedelta(days=7)
CACHE_TTL = timedelta(hours=24)


class DealRuleError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def calculate_candidate_score(
    *,
    price_krw: int | None,
    original_price_krw: int | None,
    age_minutes: float = 0.0,
    source_code: str = "MANUAL",
    trend_signal: float = 0.0,
) -> tuple[float, dict[str, object]]:
    discount_pts = 0.0
    discount_pct: float | None = None
    if price_krw is not None and original_price_krw is not None and original_price_krw > price_krw:
        ratio = (original_price_krw - price_krw) / original_price_krw
        discount_pct = round(ratio * 100, 1)
        discount_pts = round(min(max(ratio / 0.6, 0.0), 1.0) * 30.0, 2)

    freshness_pts = round(max(0.0, 1.0 - max(age_minutes, 0.0) / 1440.0) * 25.0, 2)
    trend_pts = round(min(max(trend_signal, 0.0), 1.0) * 10.0, 2)
    source_pts = 10.0 if source_code in ("MANUAL", "TOSS_OFFICIAL") else 6.0
    category_pts = 5.0
    total = round(discount_pts + trend_pts + freshness_pts + category_pts + source_pts, 2)
    return total, {
        "discount": discount_pts,
        "discount_pct": discount_pct,
        "trend": trend_pts,
        "freshness": freshness_pts,
        "category": category_pts,
        "source_trust": source_pts,
    }


def register_manual_candidate(
    session: Session,
    *,
    title: str,
    price_krw: int | None,
    original_price_krw: int | None,
    taca_item_id: str | None,
    taca_id: str | None,
    url: str | None,
    conditions: str | None,
    sold_out: bool | None,
    source_ref: str,
    actor: str,
) -> Candidate:
    ensure_default_data(session)
    source = session.exec(select(Source).where(Source.code == "MANUAL")).first()
    if source is None:
        raise DealRuleError("SOURCE_NOT_FOUND", "MANUAL 출처가 초기화되지 않았습니다.", 500)

    clean_title = title.strip()
    if not clean_title:
        raise DealRuleError("INVALID_TITLE", "상품명을 입력해야 합니다.")

    source_key = (
        f"item:{taca_item_id.strip()}"
        if taca_item_id and taca_item_id.strip()
        else f"manual:{hashlib.sha256(f'{clean_title}|{url or ""}'.encode()).hexdigest()[:24]}"
    )

    existing = session.exec(
        select(Candidate).where(
            Candidate.source_id == source.id,
            Candidate.source_key == source_key,
        )
    ).first()
    if existing is not None:
        raise DealRuleError("DUPLICATE_CANDIDATE", "이미 등록된 동일 후보 상품입니다.", 409)

    now = datetime.now(UTC)
    score, breakdown = calculate_candidate_score(
        price_krw=price_krw,
        original_price_krw=original_price_krw,
        age_minutes=0.0,
        source_code="MANUAL",
    )

    cand = Candidate(
        source_id=source.id,
        source_key=source_key,
        source_ref=source_ref.strip() or "manual_form",
        normalized_url=url.strip() if url and url.strip() else None,
        title=clean_title,
        price_krw=price_krw,
        original_price_krw=original_price_krw,
        conditions=conditions.strip() if conditions and conditions.strip() else None,
        sold_out=sold_out,
        taca_id=taca_id.strip() if taca_id and taca_id.strip() else None,
        taca_item_id=taca_item_id.strip() if taca_item_id and taca_item_id.strip() else None,
        status="NEEDS_REVIEW",
        match_confidence=1.0 if taca_item_id else None,
        score=score,
        score_breakdown_json=json.dumps(breakdown, ensure_ascii=False),
        seen_at=now,
        expires_at=now + CACHE_TTL,
        created_at=now,
        updated_at=now,
    )
    session.add(cand)
    session.add(
        AuditEvent(
            actor=actor,
            action="candidate.create",
            entity_id=cand.id,
            result="OK",
            at=now,
            sanitized_detail=f"source=MANUAL source_key={source_key}",
        )
    )
    session.commit()
    session.refresh(cand)
    return cand


def verify_candidate(
    session: Session,
    *,
    candidate_id: str,
    verified_item_id: str,
    price_krw: int,
    original_price_krw: int | None,
    sold_out: bool,
    conditions: str | None,
    taca_id: str | None,
    method: str,
    actor: str,
) -> tuple[Candidate, Product, ProductCache]:
    cand = session.get(Candidate, candidate_id)
    if cand is None:
        raise DealRuleError("NOT_FOUND", "후보 상품을 찾을 수 없습니다.", 404)
    clean_item_id = verified_item_id.strip()
    if not clean_item_id:
        raise DealRuleError("ITEM_ID_REQUIRED", "검증된 옵션 상품 ID(taca_item_id)가 필요합니다.")
    if price_krw <= 0:
        raise DealRuleError("INVALID_PRICE", "가격은 0보다 큰 정수여야 합니다.")
    if sold_out:
        raise DealRuleError("SOLD_OUT", "품절 상품은 검증 통과시킬 수 없습니다.", 409)

    now = datetime.now(UTC)
    product = session.exec(select(Product).where(Product.taca_item_id == clean_item_id)).first()
    if product is None:
        product = Product(
            taca_item_id=clean_item_id,
            taca_id=taca_id.strip() if taca_id and taca_id.strip() else cand.taca_id,
            blocked=False,
            last_seen_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(product)
        session.flush()
    else:
        product.last_seen_at = now
        product.updated_at = now
        session.add(product)

    cache = session.get(ProductCache, product.id)
    if cache is None:
        cache = ProductCache(
            product_id=product.id,
            name=cand.title,
            price_krw=price_krw,
            original_price_krw=original_price_krw,
            conditions=conditions.strip() if conditions and conditions.strip() else cand.conditions,
            sold_out=False,
            verified_at=now,
            verification_method=method.strip() or "MANUAL",
            expires_at=now + CACHE_TTL,
            image_allowed=False,
        )
    else:
        cache.name = cand.title
        cache.price_krw = price_krw
        cache.original_price_krw = original_price_krw
        cache.conditions = (
            conditions.strip() if conditions and conditions.strip() else cand.conditions
        )
        cache.sold_out = False
        cache.verified_at = now
        cache.verification_method = method.strip() or "MANUAL"
        cache.expires_at = now + CACHE_TTL
        cache.image_allowed = False
    session.add(cache)

    cand.taca_item_id = clean_item_id
    cand.price_krw = price_krw
    cand.original_price_krw = original_price_krw
    cand.sold_out = False
    cand.status = "VERIFIED"
    cand.updated_at = now
    session.add(cand)
    session.add(
        AuditEvent(
            actor=actor,
            action="candidate.verify",
            entity_id=cand.id,
            result="VERIFIED",
            at=now,
            sanitized_detail=f"product_id={product.id} item_id={clean_item_id}",
        )
    )
    session.commit()
    session.refresh(cand)
    session.refresh(product)
    session.refresh(cache)
    return cand, product, cache


def issue_mock_affiliate_link(
    session: Session,
    *,
    product_id: str,
    publisher_id: str = "mock-publisher",
    subtag_key: str = "threads",
    actor: str = "admin",
) -> AffiliateLink:
    product = session.get(Product, product_id)
    if product is None:
        raise DealRuleError("PRODUCT_NOT_FOUND", "검증된 상품을 찾을 수 없습니다.", 404)
    if product.blocked:
        raise DealRuleError("PRODUCT_BLOCKED", "차단된 상품에는 링크를 발급할 수 없습니다.", 409)

    clean_pub = publisher_id.strip() or "mock-publisher"
    clean_sub = subtag_key.strip()
    existing = session.exec(
        select(AffiliateLink).where(
            AffiliateLink.product_id == product.id,
            AffiliateLink.publisher_id == clean_pub,
            AffiliateLink.subtag_key == clean_sub,
        )
    ).first()
    if existing is not None:
        return existing

    now = datetime.now(UTC)
    digest = hashlib.sha256(f"{product.taca_item_id}|{clean_pub}|{clean_sub}".encode()).hexdigest()[
        :10
    ]
    short_url = f"https://mock.sharelink.toss.im/s/{digest}"
    origin_url = f"https://shopping.toss.im/products/{product.taca_item_id}"

    link = AffiliateLink(
        product_id=product.id,
        publisher_id=clean_pub,
        subtag_key=clean_sub,
        short_url=short_url,
        origin_url=origin_url,
        verified_at=now,
        origin_type="MOCK",
        created_at=now,
    )
    session.add(link)
    session.add(
        AuditEvent(
            actor=actor,
            action="link.issue_mock",
            entity_id=link.id,
            result="OK",
            at=now,
            sanitized_detail=f"product_id={product.id} origin_type=MOCK",
        )
    )
    session.commit()
    session.refresh(link)
    return link


def issue_live_toss_affiliate_link(
    session: Session,
    *,
    product_id: str,
    provider: TossAffiliateProvider,
    publisher_id: str,
    subtag_key: str = "threads",
    actor: str = "admin",
) -> AffiliateLink:
    """Issue an official Toss Sharelink via TossAffiliateProvider (cache-first)."""
    product = session.get(Product, product_id)
    if product is None:
        raise DealRuleError("PRODUCT_NOT_FOUND", "검증된 상품을 찾을 수 없습니다.", 404)
    if product.blocked:
        raise DealRuleError("PRODUCT_BLOCKED", "차단된 상품에는 링크를 발급할 수 없습니다.", 409)

    clean_pub = publisher_id.strip()
    clean_sub = subtag_key.strip()
    existing = session.exec(
        select(AffiliateLink).where(
            AffiliateLink.product_id == product.id,
            AffiliateLink.publisher_id == clean_pub,
            AffiliateLink.subtag_key == clean_sub,
        )
    ).first()
    if existing is not None:
        return existing

    try:
        issued = provider.issue_link(
            taca_item_id=product.taca_item_id,
            publisher_id=clean_pub,
            subtag_key=clean_sub,
            taca_id=product.taca_id,
        )
    except TossApiError as exc:
        raise DealRuleError(exc.error_code, exc.message, 502) from exc

    now = datetime.now(UTC)
    link = AffiliateLink(
        product_id=product.id,
        publisher_id=issued.publisher_id,
        subtag_key=issued.subtag_key,
        short_url=issued.short_url,
        origin_url=issued.origin_url,
        verified_at=now,
        origin_type="TOSS_OFFICIAL",
        created_at=now,
    )
    session.add(link)
    session.add(
        AuditEvent(
            actor=actor,
            action="link.issue_toss_official",
            entity_id=link.id,
            result="OK",
            at=now,
            sanitized_detail=f"product_id={product.id} origin_type=TOSS_OFFICIAL",
        )
    )
    session.commit()
    session.refresh(link)
    return link


def purge_expired_caches(session: Session, *, now_utc: datetime | None = None) -> dict[str, int]:
    """Delete >24h expired cache/trend rows while preserving audit, links, and post metadata."""
    now = ensure_utc(now_utc or datetime.now(UTC))
    purged_caches = 0
    for cache in session.exec(select(ProductCache)).all():
        if ensure_utc(cache.expires_at) <= now:
            session.delete(cache)
            purged_caches += 1

    purged_tc = 0
    for tc in session.exec(select(TrendCandidate)).all():
        if ensure_utc(tc.expires_at) <= now:
            session.delete(tc)
            purged_tc += 1

    purged_tasks = 0
    for tk in session.exec(select(KeywordDiscoveryTask)).all():
        if ensure_utc(tk.expires_at) <= now:
            session.delete(tk)
            purged_tasks += 1

    purged_obs = 0
    for obs in session.exec(select(TrendObservation)).all():
        if ensure_utc(obs.expires_at) <= now:
            session.delete(obs)
            purged_obs += 1

    session.add(
        AuditEvent(
            actor="worker",
            action="cache.purge",
            entity_id="ttl_24h",
            result="OK",
            at=now,
            sanitized_detail=(
                f"caches={purged_caches} obs={purged_obs} tc={purged_tc} tasks={purged_tasks}"
            ),
        )
    )
    session.commit()
    return {
        "product_caches": purged_caches,
        "trend_observations": purged_obs,
        "trend_candidates": purged_tc,
        "discovery_tasks": purged_tasks,
    }


def register_manual_admin_link(
    session: Session,
    *,
    product_id: str,
    short_url: str,
    publisher_id: str,
    subtag_key: str = "manual",
    evidence: str = "",
    actor: str = "admin",
) -> AffiliateLink:
    """Register an operator's own link issued in Toss Creator Admin (fallback when no fixed IP)."""
    product = session.get(Product, product_id)
    if product is None:
        raise DealRuleError("PRODUCT_NOT_FOUND", "검증된 상품을 찾을 수 없습니다.", 404)
    if product.blocked:
        raise DealRuleError("PRODUCT_BLOCKED", "차단된 상품에는 링크를 등록할 수 없습니다.", 409)

    clean_url = short_url.strip()
    parsed = urlparse(clean_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in ALLOWED_TOSS_HOSTS:
        raise DealRuleError(
            "INVALID_LINK_DOMAIN",
            "본인 토스 쉐어링크 관리자에서 발급한 HTTPS 토스 도메인 링크만 등록할 수 있습니다.",
        )
    if not evidence.strip():
        raise DealRuleError(
            "EVIDENCE_REQUIRED",
            "본인 크리에이터 어드민 발급 확인 근거를 입력해야 합니다.",
        )

    clean_pub = publisher_id.strip() or "manual-admin"
    clean_sub = subtag_key.strip() or "manual"
    existing = session.exec(
        select(AffiliateLink).where(
            AffiliateLink.product_id == product.id,
            AffiliateLink.publisher_id == clean_pub,
            AffiliateLink.subtag_key == clean_sub,
        )
    ).first()
    now = datetime.now(UTC)
    origin_url = f"https://shopping.toss.im/products/{product.taca_item_id}"

    if existing is not None:
        existing.short_url = clean_url
        existing.verified_at = now
        existing.origin_type = "MANUAL_ADMIN"
        link = existing
    else:
        link = AffiliateLink(
            product_id=product.id,
            publisher_id=clean_pub,
            subtag_key=clean_sub,
            short_url=clean_url,
            origin_url=origin_url,
            verified_at=now,
            origin_type="MANUAL_ADMIN",
            created_at=now,
        )
    session.add(link)
    session.add(
        AuditEvent(
            actor=actor,
            action="link.register_manual_admin",
            entity_id=link.id,
            result="OK",
            at=now,
            sanitized_detail=f"product_id={product.id} evidence={evidence.strip()[:120]}",
        )
    )
    session.commit()
    session.refresh(link)
    return link


def build_compliant_draft_text(
    *,
    name: str,
    price_krw: int,
    verified_at: datetime,
    short_url: str,
    conditions: str | None = None,
) -> str:
    kst_str = ensure_utc(verified_at).astimezone(KST).strftime("%Y-%m-%d %H:%M KST")
    lines = [
        DISCLOSURE_LINE,
        f"{name}",
        f"확인 가격: {price_krw:,}원 ({kst_str} 기준)",
    ]
    if conditions and conditions.strip():
        lines.append(f"조건: {conditions.strip()}")
    lines.append(PRICE_DISCLAIMER_LINE)
    lines.append(short_url)
    return "\n".join(lines)


def validate_post_text(text: str, *, short_url: str) -> None:
    stripped = text.strip()
    if not stripped.startswith(DISCLOSURE_LINE):
        raise DealRuleError(
            "DISCLOSURE_REQUIRED",
            f"게시물 첫 줄은 반드시 '{DISCLOSURE_LINE}'로 시작해야 합니다.",
        )
    if short_url not in stripped:
        raise DealRuleError(
            "LINK_REQUIRED",
            "본인 발급 쉐어링크(shortUrl)가 본문에 포함되어야 합니다.",
        )
    if len(stripped) > MAX_POST_CHARS:
        raise DealRuleError(
            "TEXT_TOO_LONG",
            f"본문 길이는 최대 {MAX_POST_CHARS}자까지 허용됩니다 (현재 {len(stripped)}자).",
        )


def _body_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def create_post_draft(
    session: Session,
    *,
    product_id: str,
    link_id: str,
    custom_text: str | None = None,
    actor: str = "admin",
) -> Post:
    product = session.get(Product, product_id)
    cache = session.get(ProductCache, product_id) if product else None
    link = session.get(AffiliateLink, link_id)
    if product is None or cache is None or link is None or link.product_id != product.id:
        raise DealRuleError("INVALID_PRODUCT_OR_LINK", "검증된 상품과 본인 쉐어링크가 필요합니다.")

    now = datetime.now(UTC)
    if ensure_utc(cache.expires_at) <= now:
        raise DealRuleError(
            "CACHE_EXPIRED", "상품 가격 캐시가 만료되었습니다. 재검증이 필요합니다."
        )

    text = (
        custom_text.strip()
        if custom_text and custom_text.strip()
        else build_compliant_draft_text(
            name=cache.name,
            price_krw=cache.price_krw,
            verified_at=cache.verified_at,
            short_url=link.short_url,
            conditions=cache.conditions,
        )
    )
    validate_post_text(text, short_url=link.short_url)

    # Active dedupe check (7-day window per product/account)
    window_bucket = now.astimezone(KST).strftime("%Y-W%W")
    dedupe_key = f"primary:{product.id}:{window_bucket}"
    existing_active = session.exec(
        select(Post).where(
            Post.dedupe_key == dedupe_key,
            Post.status != "CANCELED",
        )
    ).first()
    if existing_active is not None:
        raise DealRuleError(
            "DUPLICATE_POST",
            "동일 상품의 활성/최근 7일 내 게시물이 이미 존재합니다.",
            409,
        )
    # If previous canceled post used the same dedupe_key, append short unique suffix
    if session.exec(select(Post).where(Post.dedupe_key == dedupe_key)).first() is not None:
        dedupe_key = f"{dedupe_key}:{int(now.timestamp())}"

    post = Post(
        account_key="primary",
        product_id=product.id,
        link_id=link.id,
        status="REVIEW",
        body_hash=_body_hash(text),
        draft_text=text,
        version=1,
        price_verification_at=cache.verified_at,
        dedupe_key=dedupe_key,
        created_at=now,
        updated_at=now,
    )
    session.add(post)
    session.add(
        AuditEvent(
            actor=actor,
            action="post.create",
            entity_id=post.id,
            result="REVIEW",
            at=now,
            sanitized_detail=f"product_id={product.id}",
        )
    )
    session.commit()
    session.refresh(post)
    return post


def update_post_draft(
    session: Session,
    *,
    post_id: str,
    version: int,
    text: str,
    actor: str,
) -> Post:
    post = session.get(Post, post_id)
    if post is None:
        raise DealRuleError("POST_NOT_FOUND", "게시물을 찾을 수 없습니다.", 404)
    if post.version != version:
        raise DealRuleError(
            "VERSION_CONFLICT", "다른 변경이 먼저 반영되었습니다. 새로고침하세요.", 409
        )
    if post.status in ("PUBLISHING", "PUBLISHED", "UNKNOWN", "CANCELED"):
        raise DealRuleError(
            "INVALID_STATE", f"현재 상태({post.status})에서는 수정할 수 없습니다.", 409
        )

    link = session.get(AffiliateLink, post.link_id)
    if link is None:
        raise DealRuleError("LINK_NOT_FOUND", "연결된 쉐어링크를 찾을 수 없습니다.", 500)
    validate_post_text(text, short_url=link.short_url)

    now = datetime.now(UTC)
    was_approved_or_scheduled = post.status in ("APPROVED", "SCHEDULED")
    post.draft_text = text.strip()
    post.body_hash = _body_hash(text)
    post.version += 1
    # Editing after approval MUST reset to REVIEW and invalidate approval!
    if was_approved_or_scheduled:
        post.status = "REVIEW"
        post.approved_version = None
        post.approved_at = None
        post.scheduled_at = None
        pending_jobs = session.exec(
            select(Job).where(Job.ref_id == post.id, Job.status == "PENDING")
        ).all()
        for job in pending_jobs:
            job.status = "CANCELED"
            job.updated_at = now
            session.add(job)
    post.updated_at = now
    session.add(post)
    session.add(
        AuditEvent(
            actor=actor,
            action="post.update",
            entity_id=post.id,
            result=post.status,
            at=now,
            sanitized_detail=f"version={post.version} reset_review={was_approved_or_scheduled}",
        )
    )
    session.commit()
    session.refresh(post)
    return post


def approve_post(
    session: Session,
    *,
    post_id: str,
    version: int,
    ack_policy: bool,
    actor: str,
) -> Post:
    if not ack_policy:
        raise DealRuleError("POLICY_ACK_REQUIRED", "광고 표시 및 정책 확인 체크가 필요합니다.")
    post = session.get(Post, post_id)
    if post is None:
        raise DealRuleError("POST_NOT_FOUND", "게시물을 찾을 수 없습니다.", 404)
    if post.version != version:
        raise DealRuleError("VERSION_CONFLICT", "버전 충돌이 발생했습니다.", 409)
    if post.status not in ("DRAFT", "REVIEW"):
        raise DealRuleError(
            "INVALID_STATE", f"현재 상태({post.status})에서는 승인할 수 없습니다.", 409
        )

    link = session.get(AffiliateLink, post.link_id)
    if link is None or not post.draft_text:
        raise DealRuleError("INVALID_DRAFT", "초안 또는 쉐어링크가 누락되었습니다.")
    validate_post_text(post.draft_text, short_url=link.short_url)

    now = datetime.now(UTC)
    post.status = "APPROVED"
    post.approved_version = post.version
    post.approved_at = now
    post.updated_at = now
    session.add(post)
    session.add(
        AuditEvent(
            actor=actor,
            action="post.approve",
            entity_id=post.id,
            result="APPROVED",
            at=now,
            sanitized_detail=f"approved_version={post.approved_version}",
        )
    )
    session.commit()
    session.refresh(post)
    return post


def schedule_post(
    session: Session,
    *,
    post_id: str,
    version: int,
    scheduled_at_utc: datetime,
    actor: str,
) -> tuple[Post, Job]:
    paused, reason = is_globally_paused(session)
    if paused:
        raise DealRuleError(
            "GLOBAL_PAUSED",
            f"글로벌 일시정지 상태에서는 예약할 수 없습니다. ({reason or '운영자 중지'})",
            409,
        )

    post = session.get(Post, post_id)
    if post is None:
        raise DealRuleError("POST_NOT_FOUND", "게시물을 찾을 수 없습니다.", 404)
    if post.version != version:
        raise DealRuleError("VERSION_CONFLICT", "버전 충돌이 발생했습니다.", 409)
    if post.status != "APPROVED" or post.approved_version != post.version:
        raise DealRuleError(
            "NOT_APPROVED", "최신 버전 승인이 완료된 게시물만 예약할 수 있습니다.", 409
        )

    target_utc = ensure_utc(scheduled_at_utc)
    target_kst = target_utc.astimezone(KST)
    day_start_kst = target_kst.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end_kst = day_start_kst + timedelta(days=1)

    same_day_posts = session.exec(
        select(Post).where(
            Post.account_key == post.account_key,
            Post.status.in_(
                ["SCHEDULED", "PREFLIGHT", "CONTAINER_CREATED", "PUBLISHING", "PUBLISHED"]
            ),
            Post.id != post.id,
        )
    ).all()

    same_day_count = 0
    for other in same_day_posts:
        ref_time = other.scheduled_at or other.published_at
        if ref_time is None:
            continue
        ref_utc = ensure_utc(ref_time)
        ref_kst = ref_utc.astimezone(KST)
        if day_start_kst <= ref_kst < day_end_kst:
            same_day_count += 1
        if abs(ref_utc - target_utc) < MIN_PUBLISH_INTERVAL:
            raise DealRuleError(
                "INTERVAL_LIMIT",
                "동일 계정 게시 간격은 최소 60분 이상이어야 합니다.",
                409,
            )

    if same_day_count >= DAILY_PUBLISH_LIMIT:
        raise DealRuleError(
            "DAILY_LIMIT_EXCEEDED",
            f"일일 게시 상한({DAILY_PUBLISH_LIMIT}건)을 초과했습니다.",
            409,
        )

    now = datetime.now(UTC)
    post.status = "SCHEDULED"
    post.scheduled_at = target_utc
    post.version += 1
    post.updated_at = now
    session.add(post)

    job_key = f"publish:{post.id}:v{post.version}"
    job = Job(
        kind="preflight_publish",
        ref_id=post.id,
        unique_key=job_key,
        status="PENDING",
        run_at=target_utc,
        created_at=now,
        updated_at=now,
    )
    session.add(job)
    session.add(
        AuditEvent(
            actor=actor,
            action="post.schedule",
            entity_id=post.id,
            result="SCHEDULED",
            at=now,
            sanitized_detail=f"scheduled_at={target_utc.isoformat()}",
        )
    )
    session.commit()
    session.refresh(post)
    session.refresh(job)
    return post, job


def cancel_post(
    session: Session,
    *,
    post_id: str,
    version: int,
    reason: str,
    actor: str,
) -> Post:
    post = session.get(Post, post_id)
    if post is None:
        raise DealRuleError("POST_NOT_FOUND", "게시물을 찾을 수 없습니다.", 404)
    if post.version != version:
        raise DealRuleError("VERSION_CONFLICT", "버전 충돌이 발생했습니다.", 409)
    if post.status in ("PUBLISHING", "PUBLISHED", "UNKNOWN"):
        raise DealRuleError(
            "CANNOT_CANCEL",
            f"현재 상태({post.status})에서는 취소할 수 없습니다. 대사 절차를 사용하세요.",
            409,
        )

    now = datetime.now(UTC)
    post.status = "CANCELED"
    post.version += 1
    post.last_error = reason.strip() or "operator_canceled"
    post.updated_at = now
    session.add(post)

    pending_jobs = session.exec(
        select(Job).where(Job.ref_id == post.id, Job.status == "PENDING")
    ).all()
    for job in pending_jobs:
        job.status = "CANCELED"
        job.updated_at = now
        session.add(job)

    session.add(
        AuditEvent(
            actor=actor,
            action="post.cancel",
            entity_id=post.id,
            result="CANCELED",
            at=now,
            sanitized_detail=reason.strip()[:200],
        )
    )
    session.commit()
    session.refresh(post)
    return post


def reconcile_post(
    session: Session,
    *,
    post_id: str,
    resolution: str,
    evidence: str,
    actor: str,
) -> Post:
    post = session.get(Post, post_id)
    if post is None:
        raise DealRuleError("POST_NOT_FOUND", "게시물을 찾을 수 없습니다.", 404)
    if post.status != "UNKNOWN":
        raise DealRuleError("NOT_UNKNOWN", "UNKNOWN 상태 게시물만 대사할 수 있습니다.", 409)
    if resolution not in ("MARK_FAILED", "MARK_PUBLISHED"):
        raise DealRuleError(
            "INVALID_RESOLUTION", "대사 결과는 MARK_FAILED 또는 MARK_PUBLISHED여야 합니다."
        )

    now = datetime.now(UTC)
    if resolution == "MARK_PUBLISHED":
        post.status = "PUBLISHED"
        post.published_at = post.published_at or now
    else:
        post.status = "FAILED"
    post.version += 1
    post.last_error = f"reconciled:{resolution}"
    post.updated_at = now
    session.add(post)
    session.add(
        AuditEvent(
            actor=actor,
            action="post.reconcile",
            entity_id=post.id,
            result=post.status,
            at=now,
            sanitized_detail=f"{resolution}: {evidence.strip()[:200]}",
        )
    )
    session.commit()
    session.refresh(post)
    return post
