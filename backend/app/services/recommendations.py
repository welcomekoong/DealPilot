from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlmodel import Session, select

from app.domain.models import (
    Candidate,
    Post,
    Product,
    TrendCandidate,
    TrendKeyword,
    TrendObservation,
    TrendRun,
)
from app.domain.trends import normalize_keyword
from app.services.auth import ensure_utc

DAILY_SLOTS_KST = ("09:00 KST", "12:00 KST", "15:00 KST", "18:00 KST", "21:00 KST")

HOT_SECTION_RULES: tuple[tuple[str, float, str], ...] = (
    ("browse-hot", 15.0, "인기 급상승(browse-hot)"),
    ("home-drops", 15.0, "한정 특가(home-drops)"),
    ("browse-best", 12.0, "베스트(browse-best)"),
    ("home-best", 12.0, "홈 베스트(home-best)"),
    ("browse-picks", 10.0, "추천 픽(browse-picks)"),
    ("home-picks", 10.0, "홈 픽(home-picks)"),
    ("browse-today", 9.0, "오늘의 특가(browse-today)"),
    ("home-today", 9.0, "홈 오늘특가(home-today)"),
    ("home-season", 9.0, "시즌 특집(home-season)"),
    ("season-", 10.0, "시즌 기획전"),
    ("cat-food", 6.0, "식품(생활밀착)"),
    ("cat-living", 6.0, "생활용품(생활밀착)"),
    ("cat-appliance", 6.0, "가전(고단가)"),
)
_SECTION_RE = re.compile(r"^section:([^|]+)\|")


def extract_section_name(source_ref: str) -> str | None:
    m = _SECTION_RE.match(source_ref or "")
    return m.group(1) if m else None


def score_hot_section(section_name: str | None) -> tuple[float, str | None]:
    if not section_name:
        return 0.0, None
    low = section_name.lower()
    for prefix, weight, label in HOT_SECTION_RULES:
        if low == prefix or (prefix.endswith("-") and low.startswith(prefix)):
            return weight, label
    return 0.0, None


def build_candidate_recommendations(session: Session) -> dict[str, Any]:
    now = datetime.now(UTC)
    seven_days_ago = now - timedelta(days=7)

    # Exclude recently posted products (last 7 days) from fresh recommendations
    recent_posts = session.exec(
        select(Post).where(Post.status.in_(["SCHEDULED", "PUBLISHING", "PUBLISHED"]))
    ).all()
    recent_item_ids: set[str] = set()
    for post in recent_posts:
        ref_dt = post.published_at or post.scheduled_at or post.created_at
        if ensure_utc(ref_dt) >= seven_days_ago:
            prod = session.get(Product, post.product_id)
            if prod and prod.taca_item_id:
                recent_item_ids.add(prod.taca_item_id)

    # Load latest Toss trend observations
    latest_run = session.exec(
        select(TrendRun).order_by(TrendRun.slot_at_utc.desc())  # type: ignore[union-attr]
    ).first()
    trend_obs_list: list[dict[str, Any]] = []
    linked_cand_trends: dict[str, list[dict[str, Any]]] = {}
    if latest_run is not None:
        obs_rows = session.exec(
            select(TrendObservation).where(TrendObservation.run_id == latest_run.id)
        ).all()
        for obs in obs_rows:
            kw = session.get(TrendKeyword, obs.keyword_id)
            if kw is None:
                continue
            info = {
                "keyword": kw.display_keyword,
                "normalized": kw.normalized_keyword,
                "rank": obs.rank,
                "rank_delta": obs.rank_delta,
                "movement": obs.movement,
            }
            trend_obs_list.append(info)
            for tc in session.exec(
                select(TrendCandidate).where(TrendCandidate.observation_id == obs.id)
            ).all():
                linked_cand_trends.setdefault(tc.candidate_id, []).append(info)

    candidates = session.exec(
        select(Candidate).order_by(Candidate.created_at.desc()).limit(300)  # type: ignore[union-attr]
    ).all()

    scored_items: list[dict[str, Any]] = []
    for cand in candidates:
        if cand.sold_out:
            continue
        if cand.taca_item_id and cand.taca_item_id in recent_item_ids:
            continue

        sec = extract_section_name(cand.source_ref)
        sec_weight, sec_reason = score_hot_section(sec)

        norm_title = normalize_keyword(cand.title)
        matched_trends: list[dict[str, Any]] = list(linked_cand_trends.get(cand.id, []))
        seen_kw = {t["normalized"] for t in matched_trends}
        for t in trend_obs_list:
            if t["normalized"] and t["normalized"] in norm_title and t["normalized"] not in seen_kw:
                matched_trends.append(t)
                seen_kw.add(t["normalized"])

        trend_bonus = 0.0
        if matched_trends:
            best_rank = min((t["rank"] or 10) for t in matched_trends)
            trend_bonus = round(15.0 * max(0.3, 1.0 - (best_rank - 1) / 10.0), 2)

        reasons: list[str] = []
        if sec_reason:
            reasons.append(sec_reason)
        if matched_trends:
            top_kw = matched_trends[0]
            rank_str = f"#{top_kw['rank']} " if top_kw["rank"] else ""
            reasons.append(f"검색어 매칭({rank_str}{top_kw['keyword']})")
        if cand.original_price_krw and cand.price_krw and cand.original_price_krw > cand.price_krw:
            pct = round(
                ((cand.original_price_krw - cand.price_krw) / cand.original_price_krw) * 100
            )
            reasons.append(f"표시할인 {pct}%")
        if cand.taca_item_id:
            reasons.append("ID 확인됨")

        curated_score = round(float(cand.score) + sec_weight + trend_bonus, 2)
        scored_items.append(
            {
                "id": cand.id,
                "source_id": cand.source_id,
                "source_key": cand.source_key,
                "source_ref": cand.source_ref,
                "normalized_url": cand.normalized_url,
                "title": cand.title,
                "price_krw": cand.price_krw,
                "original_price_krw": cand.original_price_krw,
                "conditions": cand.conditions,
                "sold_out": cand.sold_out,
                "taca_id": cand.taca_id,
                "taca_item_id": cand.taca_item_id,
                "status": cand.status,
                "score": cand.score,
                "score_breakdown": json.loads(cand.score_breakdown_json or "{}"),
                "seen_at": ensure_utc(cand.seen_at).isoformat(),
                "section": sec,
                "section_weight": sec_weight,
                "curated_score": curated_score,
                "reasons": reasons,
                "matched_trends": [
                    {"keyword": t["keyword"], "rank": t["rank"], "movement": t["movement"]}
                    for t in matched_trends
                ],
            }
        )

    scored_items.sort(key=lambda x: (x["curated_score"], x["score"]), reverse=True)

    # 1. Top 10 (diversified: max 2 per section)
    top10: list[dict[str, Any]] = []
    sec_counts_10: dict[str, int] = {}
    for item in scored_items:
        sec_key = item["section"] or "general"
        if sec_counts_10.get(sec_key, 0) >= 2:
            continue
        sec_counts_10[sec_key] = sec_counts_10.get(sec_key, 0) + 1
        top10.append(item)
        if len(top10) >= 10:
            break

    # 2. Daily 5 for Threads (diversified: prefer max 1 per section, assign KST posting slots)
    daily5_raw: list[dict[str, Any]] = []
    used_sections_5: set[str] = set()
    for item in top10:
        sec_key = item["section"] or "general"
        if sec_key in used_sections_5 and len(top10) > 5:
            continue
        used_sections_5.add(sec_key)
        daily5_raw.append(item)
        if len(daily5_raw) >= 5:
            break
    if len(daily5_raw) < 5:
        picked_ids = {x["id"] for x in daily5_raw}
        for item in top10:
            if item["id"] not in picked_ids:
                daily5_raw.append(item)
                if len(daily5_raw) >= 5:
                    break
    daily5 = [
        {**item, "suggested_slot_kst": DAILY_SLOTS_KST[idx]} for idx, item in enumerate(daily5_raw)
    ]

    # 3. Toss search trend matched items
    trend_matched = [item for item in scored_items if item["matched_trends"]]
    trend_matched.sort(
        key=lambda x: (
            min((t["rank"] or 99) for t in x["matched_trends"]),
            -x["curated_score"],
        )
    )

    # 4. Hot sections predicted items
    hot_sections = [item for item in scored_items if item["section_weight"] > 0]
    hot_sections.sort(key=lambda x: (x["section_weight"], x["curated_score"]), reverse=True)
    section_counts: dict[str, int] = {}
    for item in hot_sections:
        if item["section"]:
            section_counts[item["section"]] = section_counts.get(item["section"], 0) + 1

    return {
        "top10": top10,
        "daily5": daily5,
        "trend_matched": trend_matched,
        "hot_sections": hot_sections,
        "hot_section_summary": [
            {"section": sec, "count": cnt}
            for sec, cnt in sorted(section_counts.items(), key=lambda p: -p[1])
        ],
        "latest_trend_keywords": [
            {"keyword": t["keyword"], "rank": t["rank"], "movement": t["movement"]}
            for t in sorted(trend_obs_list, key=lambda x: (x["rank"] is None, x["rank"] or 99))
        ],
    }
