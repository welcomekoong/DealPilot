from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from sqlmodel import Session

from app.config import Settings, get_settings
from app.db import get_session
from app.domain.models import IdempotencyRecord
from app.services.auth import (
    CSRF_COOKIE_NAME,
    GUEST_LOGIN,
    SESSION_COOKIE_NAME,
    AuthContext,
    resolve_session,
)

ALLOWED_DEV_ORIGINS = {
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://testserver",
}


def require_admin(
    request: Request,
    session: Session = Depends(get_session),  # noqa: B008
) -> AuthContext:
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    auth_ctx = resolve_session(session, raw_token)
    if auth_ctx is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNAUTHORIZED", "message": "관리자 로그인이 필요합니다."},
        )
    return auth_ctx


def require_csrf(
    request: Request,
    auth_ctx: AuthContext = Depends(require_admin),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> AuthContext:
    header_token = request.headers.get("X-CSRF-Token", "")
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME, "")
    if (
        not header_token
        or not cookie_token
        or not secrets.compare_digest(header_token, auth_ctx.session.csrf_token)
        or not secrets.compare_digest(cookie_token, auth_ctx.session.csrf_token)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "CSRF_INVALID", "message": "CSRF 검증에 실패했습니다."},
        )

    origin = (request.headers.get("Origin") or "").rstrip("/")
    if origin:
        host = (request.headers.get("Host") or "").strip()
        forwarded_proto = (request.headers.get("X-Forwarded-Proto") or "").lower()
        allowed = ALLOWED_DEV_ORIGINS | settings.allowed_origins_set()
        same_https_origin = forwarded_proto == "https" and host and origin == f"https://{host}"
        if origin not in allowed and not same_https_origin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "ORIGIN_FORBIDDEN", "message": "허용되지 않은 Origin 요청입니다."},
            )
    if auth_ctx.user.login == GUEST_LOGIN and request.url.path != "/api/v1/auth/logout":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "GUEST_READ_ONLY",
                "message": "게스트 모드에서는 조회만 가능합니다. 관리자 계정으로 로그인하세요.",
            },
        )
    return auth_ctx


def compute_request_hash(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def check_idempotency(
    session: Session,
    *,
    key: str | None,
    route: str,
    payload: Any,
) -> tuple[int, dict[str, Any]] | None:
    if not key or not key.strip():
        return None
    clean_key = key.strip()[:128]
    req_hash = compute_request_hash(payload)
    existing = session.get(IdempotencyRecord, clean_key)
    if existing is None:
        return None
    if existing.route != route or existing.request_hash != req_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "IDEMPOTENCY_CONFLICT",
                "message": "동일한 Idempotency-Key로 서로 다른 요청이 전송되었습니다.",
            },
        )
    return existing.status_code, json.loads(existing.response_json)


def store_idempotency(
    session: Session,
    *,
    key: str | None,
    route: str,
    payload: Any,
    status_code: int,
    response_body: dict[str, Any],
) -> None:
    if not key or not key.strip():
        return
    clean_key = key.strip()[:128]
    if session.get(IdempotencyRecord, clean_key) is not None:
        return
    record = IdempotencyRecord(
        idempotency_key=clean_key,
        route=route,
        request_hash=compute_request_hash(payload),
        status_code=status_code,
        response_json=json.dumps(response_body, ensure_ascii=False, default=str),
    )
    session.add(record)
    session.commit()
