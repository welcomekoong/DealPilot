from __future__ import annotations

import html
import re
from dataclasses import dataclass
from statistics import median
from typing import Any

import httpx

NAVER_SHOP_API = "https://openapi.naver.com/v1/search/shop.json"
_TAG_RE = re.compile(r"<[^>]+>")
_QTY_RE = re.compile(r"(\d+)\s*(?:개|입|팩|병|통|봉|박스|매|EA)", re.IGNORECASE)
_WEIGHT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(kg|g|ml|l)\b", re.IGNORECASE)


@dataclass(frozen=True)
class UnitMetrics:
    qty: int
    per_item_krw: int | None
    per_100_base_krw: int | None
    base_unit: str | None


def compute_unit_metrics(title: str, price_krw: int | None) -> UnitMetrics:
    if not price_krw or price_krw <= 0:
        return UnitMetrics(qty=1, per_item_krw=None, per_100_base_krw=None, base_unit=None)
    qty_m = _QTY_RE.search(title)
    qty = max(1, int(qty_m.group(1))) if qty_m else 1
    per_item = round(price_krw / qty)

    w_m = _WEIGHT_RE.search(title)
    per_100: int | None = None
    base_unit: str | None = None
    if w_m:
        val = float(w_m.group(1))
        unit = w_m.group(2).lower()
        total_base = val * 1000.0 * qty if unit in ("kg", "l") else val * qty
        if total_base > 0:
            per_100 = round((price_krw / total_base) * 100.0)
            base_unit = "100g" if unit in ("kg", "g") else "100ml"
    return UnitMetrics(
        qty=qty, per_item_krw=per_item, per_100_base_krw=per_100, base_unit=base_unit
    )


def clean_search_query(title: str) -> str:
    """Strip noisy promo brackets/quantities so Naver search finds comparable listings."""
    q = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", title)
    q = re.sub(r"\s+", " ", q).strip()
    return q[:80] or title[:80]


class NaverShoppingClient:
    """Official Naver Shopping Search Open API client for internal operator price reference."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self._client_id = client_id.strip()
        self._client_secret = client_secret.strip()
        self._transport = transport
        self._timeout = timeout_seconds

    @property
    def configured(self) -> bool:
        return bool(self._client_id and self._client_secret)

    def compare_candidate_price(self, *, title: str, toss_price_krw: int | None) -> dict[str, Any]:
        toss_unit = compute_unit_metrics(title, toss_price_krw)
        if not self.configured:
            return {
                "status": "UNCONFIGURED",
                "detail": "NAVER_CLIENT_ID / NAVER_CLIENT_SECRET을 .env에 설정하세요.",
                "toss_unit": {
                    "qty": toss_unit.qty,
                    "per_item_krw": toss_unit.per_item_krw,
                    "per_100_base_krw": toss_unit.per_100_base_krw,
                    "base_unit": toss_unit.base_unit,
                },
                "samples": [],
            }

        query = clean_search_query(title)
        try:
            with httpx.Client(
                timeout=self._timeout, transport=self._transport, follow_redirects=False
            ) as client:
                resp = client.get(
                    NAVER_SHOP_API,
                    params={"query": query, "display": 10, "sort": "sim"},
                    headers={
                        "X-Naver-Client-Id": self._client_id,
                        "X-Naver-Client-Secret": self._client_secret,
                        "Accept": "application/json",
                    },
                )
        except httpx.HTTPError as exc:
            return {
                "status": "NETWORK_ERROR",
                "detail": f"네이버 쇼핑 조회 실패: {type(exc).__name__}",
                "samples": [],
            }

        if resp.status_code != 200:
            return {
                "status": f"HTTP_{resp.status_code}",
                "detail": f"네이버 쇼핑 API 오류 (HTTP {resp.status_code}).",
                "samples": [],
            }

        raw_items = resp.json().get("items") or []
        samples: list[dict[str, Any]] = []
        per_item_prices: list[int] = []
        per_100_prices: list[int] = []

        for item in raw_items:
            raw_title = html.unescape(_TAG_RE.sub("", str(item.get("title") or ""))).strip()
            lprice_raw = str(item.get("lprice") or "").strip()
            if not lprice_raw.isdigit():
                continue
            lprice = int(lprice_raw)
            if lprice <= 0:
                continue
            um = compute_unit_metrics(raw_title, lprice)
            if um.per_item_krw:
                per_item_prices.append(um.per_item_krw)
            if um.per_100_base_krw and um.base_unit == toss_unit.base_unit:
                per_100_prices.append(um.per_100_base_krw)
            samples.append(
                {
                    "title": raw_title,
                    "mall": str(item.get("mallName") or ""),
                    "lprice": lprice,
                    "per_item_krw": um.per_item_krw,
                    "per_100_base_krw": um.per_100_base_krw,
                    "link": str(item.get("link") or ""),
                }
            )

        basis = "per_item"
        market_median: int | None = None
        toss_compare: int | None = None
        if toss_unit.per_100_base_krw and per_100_prices:
            basis = toss_unit.base_unit or "per_100"
            market_median = round(median(per_100_prices))
            toss_compare = toss_unit.per_100_base_krw
        elif toss_unit.per_item_krw and per_item_prices:
            basis = "개당"
            market_median = round(median(per_item_prices))
            toss_compare = toss_unit.per_item_krw

        diff_pct: float | None = None
        if market_median and toss_compare:
            diff_pct = round(((toss_compare - market_median) / market_median) * 100.0, 1)

        return {
            "status": "OK",
            "query": query,
            "basis": basis,
            "toss_unit_krw": toss_compare,
            "market_median_unit_krw": market_median,
            "diff_pct": diff_pct,  # Negative means Toss is cheaper than market median
            "note": "운영자 내부 참고용 시세 비교 (게시 문구 '최저가' 단정 금지)",
            "samples": samples[:5],
        }
