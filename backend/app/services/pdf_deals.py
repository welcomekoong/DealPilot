from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from pypdf import PdfReader
from sqlmodel import Session, select

from app.config import Settings
from app.domain.models import AppSetting, AuditEvent, Candidate, Source
from app.providers.gdrive import (
    DriveAccountStore,
    GoogleDriveClient,
    GoogleDriveError,
    parse_path_segments,
)
from app.services.deals import CACHE_TTL, calculate_candidate_score
from app.services.seed import ensure_default_data

DRIVE_PDF_CONFIG_KEY = "drive_pdf_config"
DEFAULT_DRIVE_PDF_SOURCES: list[dict[str, Any]] = [
    {
        "id": "jirum_toss",
        "label": "지름알림 토스",
        "path": "hotdealmoa > jirumAlarm > toss",
        "enabled": True,
    },
    {
        "id": "todaymoa_toss",
        "label": "투데모아 토스",
        "path": "hotdealmoa > todaymoa > toss",
        "enabled": True,
    },
    {
        "id": "humong_all",
        "label": "오늘의 득템 (전체 섹션)",
        "path": "hotdealmoa > humong > *",
        "enabled": True,
    },
]

PRICE_KRW_OR_WON_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d{4,7})\s*(?:원|KRW)", re.IGNORECASE)
TOSS_URL_RE = re.compile(r"https?://(?:shopping|s|sharelink)\.toss\.im/[^\s)\]>]+")
TOSS_ITEM_ID_RE = re.compile(
    r"(?:products/|tacaItemId=|itemId=|productId=)([A-Za-z0-9_-]{3,64})",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedPdfDeal:
    title: str
    price_krw: int | None
    original_price_krw: int | None
    url: str | None
    taca_item_id: str | None
    conditions: str | None


def get_drive_pdf_sources(session: Session) -> list[dict[str, Any]]:
    row = session.get(AppSetting, DRIVE_PDF_CONFIG_KEY)
    if row is None:
        return [dict(item) for item in DEFAULT_DRIVE_PDF_SOURCES]
    try:
        parsed = json.loads(row.value_json)
        sources = parsed.get("sources")
        if isinstance(sources, list) and sources:
            return sources
    except (json.JSONDecodeError, AttributeError):
        pass
    return [dict(item) for item in DEFAULT_DRIVE_PDF_SOURCES]


def save_drive_pdf_sources(session: Session, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for idx, src in enumerate(sources):
        path = str(src.get("path") or "").strip()
        parse_path_segments(path)  # Validate syntax
        label = str(src.get("label") or f"경로 {idx + 1}").strip()[:80]
        src_id = str(src.get("id") or f"src_{idx + 1}").strip()[:64]
        cleaned.append(
            {
                "id": src_id,
                "label": label,
                "path": path,
                "enabled": bool(src.get("enabled", True)),
            }
        )
    now = datetime.now(UTC)
    payload = json.dumps({"sources": cleaned}, ensure_ascii=False)
    row = session.get(AppSetting, DRIVE_PDF_CONFIG_KEY)
    if row is None:
        row = AppSetting(key=DRIVE_PDF_CONFIG_KEY, value_json=payload, version=1, updated_at=now)
    else:
        row.value_json = payload
        row.version += 1
        row.updated_at = now
    session.add(row)
    session.commit()
    return cleaned


def extract_deals_from_pdf_bytes(pdf_bytes: bytes) -> list[ParsedPdfDeal]:
    """Generic PDF parser extracting product titles, KRW prices, Toss URLs, and item IDs.

    shortcut: heuristic line/block parser until real hotdealmoa PDF sample is inspected;
    upgrade regex/table rules once user provides an actual PDF.
    """
    reader = PdfReader(io.BytesIO(pdf_bytes))
    uris: list[str] = []
    lines: list[str] = []

    for page in reader.pages:
        text = page.extract_text() or ""
        for raw_line in text.splitlines():
            clean = re.sub(r"\s+", " ", raw_line).strip()
            if clean:
                lines.append(clean)
        annots = page.get("/Annots") or []
        for annot_ref in annots:
            try:
                annot = annot_ref.get_object()
                action = annot.get("/A")
                if action and "/URI" in action:
                    uri = str(action["/URI"]).strip()
                    if uri:
                        uris.append(uri)
            except Exception:
                continue

    deals: list[ParsedPdfDeal] = []
    uri_idx = 0
    for i, line in enumerate(lines):
        prices = [int(m.replace(",", "")) for m in PRICE_KRW_OR_WON_RE.findall(line)]
        url_match = TOSS_URL_RE.search(line)
        if not prices and not url_match:
            continue

        stripped = TOSS_URL_RE.sub("", PRICE_KRW_OR_WON_RE.sub("", line))
        title_candidate = stripped.strip(" -|·:/[]0123456789.")
        if len(title_candidate) < 3 and i > 0:
            prev_raw = TOSS_URL_RE.sub("", PRICE_KRW_OR_WON_RE.sub("", lines[i - 1]))
            prev = prev_raw.strip(" -|·:/[]")
            if len(prev) >= 3:
                title_candidate = prev
        if len(title_candidate) < 2:
            continue

        price_krw = min(prices) if prices else None
        original_price_krw = max(prices) if len(prices) >= 2 and max(prices) > min(prices) else None
        url = url_match.group(0) if url_match else None
        if url is None and uri_idx < len(uris):
            url = uris[uri_idx]
            uri_idx += 1

        id_match = TOSS_ITEM_ID_RE.search(url or line)
        taca_item_id = id_match.group(1) if id_match else None
        conditions = "무료배송" if "무료배송" in line else None

        deals.append(
            ParsedPdfDeal(
                title=title_candidate[:200],
                price_krw=price_krw,
                original_price_krw=original_price_krw,
                url=url,
                taca_item_id=taca_item_id,
                conditions=conditions,
            )
        )
    return deals


def build_sample_mock_pdf_bytes(source_label: str) -> bytes:
    """Build a minimal valid single-page ASCII PDF for offline pipeline testing."""
    lines = [
        f"Hotdeal PDF Sample - {source_label}",
        "1. Ultrasonic Humidifier 4L 29,900원 49,900원 https://shopping.toss.im/products/MOCK-PDF-101",
        "2. Winter Electric Mat 39,900원 59,900원 https://shopping.toss.im/products/MOCK-PDF-102",
    ]
    # Emit ASCII-safe Type1 Helvetica stream using KRW price marker
    stream_lines = ["BT", "/F1 11 Tf", "40 760 Td", "18 TL"]
    for idx, text in enumerate(lines):
        safe = text.replace("원", " KRW").replace("(", "[").replace(")", "]")
        safe_ascii = safe.encode("ascii", "ignore").decode("ascii")
        op = f"({safe_ascii}) Tj" if idx == 0 else f"T* ({safe_ascii}) Tj"
        stream_lines.append(op)
    stream_lines.append("ET")
    stream_data = "\n".join(stream_lines).encode("ascii")

    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"\nendstream\nendobj\n"
        ),
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(buf)


def _map_source_code(path_expr: str) -> str:
    lowered = path_expr.casefold()
    if "jirum" in lowered:
        return "JIRUMALARM"
    if "today" in lowered:
        return "TODAYDEAL"
    if "humong" in lowered:
        return "HUMONG"
    return "MANUAL"


def sync_drive_pdfs_to_candidates(
    session: Session,
    settings: Settings,
    *,
    use_mock: bool = False,
    transport: httpx.BaseTransport | None = None,
    actor: str = "admin",
) -> dict[str, Any]:
    ensure_default_data(session)
    sources_cfg = get_drive_pdf_sources(session)
    enabled_sources = [s for s in sources_cfg if s.get("enabled", True)]

    store = DriveAccountStore(settings.resolved_drive_accounts_file())
    client = GoogleDriveClient(
        client_id=settings.google_drive_client_id,
        client_secret=settings.google_drive_client_secret,
        redirect_uri=settings.google_drive_redirect_uri,
        transport=transport,
    )

    access_token = ""
    active_email = "mock@local"
    if not use_mock:
        active_email, access_token = client.ensure_valid_access_token(store)

    now = datetime.now(UTC)
    results: list[dict[str, Any]] = []
    total_created = 0

    for src in enabled_sources:
        path_expr = str(src["path"])
        label = str(src.get("label") or path_expr)
        try:
            if use_mock:
                pdf_items = [
                    (
                        path_expr,
                        None,
                        now.strftime("%Y-%m-%d"),
                        now.strftime("%H-%M.pdf"),
                        build_sample_mock_pdf_bytes(label),
                    )
                ]
            else:
                matches = client.fetch_latest_pdfs_for_path(access_token, path_expr)
                pdf_items = [
                    (m.path_expr, m.section_name, m.date_folder, m.file_name, m.pdf_bytes)
                    for m in matches
                ]

            source_code = _map_source_code(path_expr)
            db_source = session.exec(select(Source).where(Source.code == source_code)).first()
            if db_source is None:
                db_source = session.exec(select(Source).where(Source.code == "MANUAL")).first()
            assert db_source is not None

            parsed_total = 0
            created_here = 0
            last_date_folder = ""
            last_file_name = ""

            for item_path, sec_name, date_folder, file_name, pdf_bytes in pdf_items:
                last_date_folder = date_folder
                last_file_name = file_name
                deals = extract_deals_from_pdf_bytes(pdf_bytes)
                parsed_total += len(deals)
                item_created = 0
                for deal in deals:
                    raw_key = f"{item_path}|{deal.title}".encode()
                    fallback_hash = hashlib.sha256(raw_key).hexdigest()[:20]
                    source_key = (
                        f"pdf:{deal.taca_item_id}" if deal.taca_item_id else f"pdf:{fallback_hash}"
                    )
                    existing = session.exec(
                        select(Candidate).where(
                            Candidate.source_id == db_source.id,
                            Candidate.source_key == source_key,
                        )
                    ).first()
                    if existing is not None:
                        continue

                    score, breakdown = calculate_candidate_score(
                        price_krw=deal.price_krw,
                        original_price_krw=deal.original_price_krw,
                        age_minutes=0.0,
                        source_code=source_code,
                    )
                    ref_prefix = f"section:{sec_name}|" if sec_name else ""
                    cand = Candidate(
                        source_id=db_source.id,
                        source_key=source_key,
                        source_ref=f"{ref_prefix}gdrive:{item_path}/{date_folder}/{file_name}",
                        normalized_url=deal.url,
                        title=deal.title,
                        price_krw=deal.price_krw,
                        original_price_krw=deal.original_price_krw,
                        conditions=deal.conditions,
                        sold_out=False,
                        taca_item_id=deal.taca_item_id,
                        status="NEEDS_REVIEW",
                        match_confidence=0.9 if deal.taca_item_id else 0.5,
                        score=score,
                        score_breakdown_json=json.dumps(breakdown, ensure_ascii=False),
                        seen_at=now,
                        expires_at=now + CACHE_TTL,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(cand)
                    created_here += 1
                    item_created += 1

                # Record per-PDF extraction audit log ("which date, which folder, how many deals")
                log_detail = json.dumps(
                    {
                        "label": label,
                        "path": item_path,
                        "section": sec_name,
                        "date_folder": date_folder,
                        "file_name": file_name,
                        "parsed": len(deals),
                        "created": item_created,
                        "account": active_email,
                        "mock": use_mock,
                    },
                    ensure_ascii=False,
                )
                session.add(
                    AuditEvent(
                        actor=actor,
                        action="drive.pdf_extract",
                        entity_id=str(src["id"]),
                        result="OK",
                        at=now,
                        sanitized_detail=log_detail[:510],
                    )
                )

            total_created += created_here
            results.append(
                {
                    "id": src["id"],
                    "label": label,
                    "path": path_expr,
                    "status": "OK",
                    "date_folder": last_date_folder,
                    "file_name": (
                        f"{len(pdf_items)}개 섹션" if len(pdf_items) > 1 else last_file_name
                    ),
                    "parsed_count": parsed_total,
                    "created_count": created_here,
                }
            )
        except GoogleDriveError as exc:
            err_detail = json.dumps(
                {
                    "label": label,
                    "path": path_expr,
                    "error": exc.message,
                    "account": active_email,
                    "mock": use_mock,
                },
                ensure_ascii=False,
            )
            session.add(
                AuditEvent(
                    actor=actor,
                    action="drive.pdf_extract",
                    entity_id=str(src["id"]),
                    result=exc.code,
                    at=now,
                    sanitized_detail=err_detail[:510],
                )
            )
            results.append(
                {
                    "id": src["id"],
                    "label": label,
                    "path": path_expr,
                    "status": exc.code,
                    "error": exc.message,
                    "parsed_count": 0,
                    "created_count": 0,
                }
            )

    session.add(
        AuditEvent(
            actor=actor,
            action="drive.pdf_sync",
            entity_id=active_email,
            result="OK",
            at=now,
            sanitized_detail=(
                f"mock={use_mock} sources={len(enabled_sources)} created={total_created}"
            ),
        )
    )
    session.commit()
    return {
        "account": active_email,
        "use_mock": use_mock,
        "total_created": total_created,
        "results": results,
    }


def list_pdf_extract_logs(session: Session, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = session.exec(
        select(AuditEvent)
        .where(AuditEvent.action == "drive.pdf_extract")
        .order_by(AuditEvent.at.desc())  # type: ignore[union-attr]
        .limit(limit)
    ).all()
    items: list[dict[str, Any]] = []
    for r in rows:
        try:
            meta = json.loads(r.sanitized_detail)
        except json.JSONDecodeError:
            meta = {}
        items.append(
            {
                "id": r.id,
                "synced_at": r.at.replace(tzinfo=UTC).isoformat()
                if r.at.tzinfo is None
                else r.at.isoformat(),
                "status": r.result,
                "label": str(meta.get("label") or ""),
                "path": str(meta.get("path") or ""),
                "section": meta.get("section"),
                "date_folder": meta.get("date_folder"),
                "file_name": meta.get("file_name"),
                "parsed_count": int(meta.get("parsed", 0)),
                "created_count": int(meta.get("created", 0)),
                "account": str(meta.get("account") or ""),
                "mock": bool(meta.get("mock", False)),
                "error": meta.get("error"),
            }
        )
    return items
