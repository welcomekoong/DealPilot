from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GOOGLE_DRIVE_API = "https://www.googleapis.com/drive/v3"
DRIVE_SCOPES = (
    "https://www.googleapis.com/auth/drive.readonly https://www.googleapis.com/auth/userinfo.email"
)
MAX_PDF_BYTES = 15 * 1024 * 1024  # 15 MiB
DATE_FOLDER_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
TIME_PDF_RE = re.compile(r"^(\d{2})-(\d{2})(?:[^0-9].*)?\.pdf$", re.IGNORECASE)


class GoogleDriveError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def parse_path_segments(path_expr: str) -> list[str]:
    """Parse 'a > b > c' or 'a/b/c' into clean folder segments."""
    raw_parts = re.split(r"[>/\\]+", path_expr.strip())
    segments = [p.strip() for p in raw_parts if p.strip()]
    if not segments:
        raise GoogleDriveError(
            "INVALID_PATH", "유효한 폴더 경로를 입력하세요 (예: hotdealmoa > jirumAlarm > toss)."
        )
    for seg in segments:
        if seg in (".", "..") or "'" in seg:
            raise GoogleDriveError("INVALID_PATH", f"허용되지 않는 폴더명입니다: {seg}")
    return segments


def pick_latest_date_folder(folders: list[dict[str, Any]]) -> dict[str, Any] | None:
    dated: list[tuple[str, dict[str, Any]]] = []
    for folder in folders:
        name = str(folder.get("name") or "").strip()
        if DATE_FOLDER_RE.match(name):
            dated.append((name, folder))
    if not dated:
        return None
    dated.sort(key=lambda pair: pair[0], reverse=True)
    return dated[0][1]


def pick_latest_time_pdf(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    timed: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
    for f in files:
        name = str(f.get("name") or "").strip()
        m = TIME_PDF_RE.match(name)
        if m:
            hh, mm = int(m.group(1)), int(m.group(2))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                timed.append(((hh, mm, name), f))
    if not timed:
        return None
    timed.sort(key=lambda pair: pair[0], reverse=True)
    return timed[0][1]


class DriveAccountStore:
    """Stores linked Google Drive accounts in a local gitignored JSON config file."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = file_path

    def _load(self) -> dict[str, Any]:
        if not self.file_path.is_file():
            return {"active_account": "", "accounts": {}}
        try:
            data = json.loads(self.file_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {"active_account": "", "accounts": {}}
            data.setdefault("active_account", "")
            data.setdefault("accounts", {})
            return data
        except (OSError, json.JSONDecodeError):
            return {"active_account": "", "accounts": {}}

    def _save(self, data: dict[str, Any]) -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.file_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def list_public_accounts(self) -> tuple[str, list[dict[str, str]]]:
        data = self._load()
        active = str(data.get("active_account") or "")
        accounts = []
        for email, info in sorted((data.get("accounts") or {}).items()):
            accounts.append(
                {
                    "email": email,
                    "display_name": str(info.get("display_name") or email),
                    "connected_at": str(info.get("updated_at") or ""),
                }
            )
        return active, accounts

    def upsert_account(
        self,
        *,
        email: str,
        display_name: str,
        access_token: str,
        refresh_token: str | None,
        expires_in: int,
        make_active: bool = True,
    ) -> None:
        data = self._load()
        accounts = data.setdefault("accounts", {})
        existing = accounts.get(email, {})
        now = datetime.now(UTC)
        accounts[email] = {
            "email": email,
            "display_name": display_name or email,
            "access_token": access_token,
            "refresh_token": refresh_token or existing.get("refresh_token", ""),
            "expires_at_utc": (now + timedelta(seconds=max(expires_in - 60, 10))).isoformat(),
            "updated_at": now.isoformat(),
        }
        if make_active or not data.get("active_account"):
            data["active_account"] = email
        self._save(data)

    def set_active_account(self, email: str) -> None:
        data = self._load()
        if email and email not in (data.get("accounts") or {}):
            raise GoogleDriveError("ACCOUNT_NOT_FOUND", f"등록되지 않은 구글 계정입니다: {email}")
        data["active_account"] = email
        self._save(data)

    def remove_account(self, email: str) -> None:
        data = self._load()
        accounts = data.get("accounts") or {}
        accounts.pop(email, None)
        if data.get("active_account") == email:
            data["active_account"] = next(iter(accounts.keys()), "")
        self._save(data)

    def get_active_credentials(self) -> dict[str, Any] | None:
        data = self._load()
        active = str(data.get("active_account") or "")
        if not active:
            return None
        return (data.get("accounts") or {}).get(active)


@dataclass(frozen=True)
class DrivePdfMatch:
    path_expr: str
    date_folder: str
    file_id: str
    file_name: str
    pdf_bytes: bytes
    section_name: str | None = None


class GoogleDriveClient:
    """Minimal httpx-based Google Drive OAuth2 + v3 REST client (zero heavy SDKs)."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._client_id = client_id.strip()
        self._client_secret = client_secret.strip()
        self._redirect_uri = redirect_uri.strip()
        self._transport = transport
        self._timeout = timeout_seconds

    @property
    def oauth_configured(self) -> bool:
        return bool(self._client_id and self._client_secret and self._redirect_uri)

    def _http(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout, transport=self._transport, follow_redirects=False
        )

    def build_authorize_url(self, *, state: str) -> str:
        if not self.oauth_configured:
            raise GoogleDriveError(
                "OAUTH_NOT_CONFIGURED",
                "GOOGLE_DRIVE_CLIENT_ID 및 GOOGLE_DRIVE_CLIENT_SECRET을 .env에 설정하세요.",
            )
        params = urlencode(
            {
                "client_id": self._client_id,
                "redirect_uri": self._redirect_uri,
                "response_type": "code",
                "scope": DRIVE_SCOPES,
                "access_type": "offline",
                "prompt": "select_account consent",
                "state": state,
            }
        )
        return f"{GOOGLE_AUTH_URL}?{params}"

    def exchange_code(self, code: str) -> dict[str, Any]:
        if not self.oauth_configured:
            raise GoogleDriveError(
                "OAUTH_NOT_CONFIGURED", "Google Drive OAuth 설정이 비어 있습니다."
            )
        try:
            with self._http() as client:
                tok_resp = client.post(
                    GOOGLE_TOKEN_URL,
                    data={
                        "code": code,
                        "client_id": self._client_id,
                        "client_secret": self._client_secret,
                        "redirect_uri": self._redirect_uri,
                        "grant_type": "authorization_code",
                    },
                )
        except httpx.HTTPError as exc:
            raise GoogleDriveError(
                "TOKEN_EXCHANGE_ERROR", f"토큰 교환 실패: {type(exc).__name__}"
            ) from exc

        if tok_resp.status_code != 200:
            raise GoogleDriveError(
                f"TOKEN_HTTP_{tok_resp.status_code}",
                f"구글 OAuth 토큰 교환 실패 (HTTP {tok_resp.status_code}).",
            )
        tok_data = tok_resp.json()
        access_token = str(tok_data.get("access_token") or "")
        refresh_token = tok_data.get("refresh_token")
        expires_in = int(tok_data.get("expires_in") or 3600)
        if not access_token:
            raise GoogleDriveError("MISSING_TOKEN", "구글 응답에 access_token이 없습니다.")

        try:
            with self._http() as client:
                u_resp = client.get(
                    GOOGLE_USERINFO_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                )
        except httpx.HTTPError as exc:
            raise GoogleDriveError(
                "USERINFO_ERROR", f"구글 계정 조회 실패: {type(exc).__name__}"
            ) from exc

        if u_resp.status_code != 200:
            raise GoogleDriveError("USERINFO_ERROR", "구글 계정 이메일을 확인할 수 없습니다.")
        u_data = u_resp.json()
        email = str(u_data.get("email") or "").strip()
        if not email:
            raise GoogleDriveError("USERINFO_NO_EMAIL", "구글 계정 이메일이 비어 있습니다.")
        return {
            "email": email,
            "display_name": str(u_data.get("name") or email),
            "access_token": access_token,
            "refresh_token": str(refresh_token) if refresh_token else None,
            "expires_in": expires_in,
        }

    def ensure_valid_access_token(self, store: DriveAccountStore) -> tuple[str, str]:
        creds = store.get_active_credentials()
        if creds is None:
            raise GoogleDriveError(
                "NO_ACTIVE_ACCOUNT",
                "연결된 구글 드라이브 계정이 없습니다. 설정에서 구글 계정을 먼저 연결하세요.",
            )
        email = str(creds["email"])
        access_token = str(creds.get("access_token") or "")
        expires_raw = str(creds.get("expires_at_utc") or "")
        if access_token and expires_raw:
            try:
                if datetime.fromisoformat(expires_raw) > datetime.now(UTC):
                    return email, access_token
            except ValueError:
                pass

        refresh_token = str(creds.get("refresh_token") or "")
        if not refresh_token:
            raise GoogleDriveError("REFRESH_TOKEN_MISSING", "구글 계정을 다시 연결해 주세요.")
        if not self.oauth_configured:
            raise GoogleDriveError(
                "OAUTH_NOT_CONFIGURED", "Google Drive OAuth 클라이언트 설정이 필요합니다."
            )

        try:
            with self._http() as client:
                resp = client.post(
                    GOOGLE_TOKEN_URL,
                    data={
                        "client_id": self._client_id,
                        "client_secret": self._client_secret,
                        "refresh_token": refresh_token,
                        "grant_type": "refresh_token",
                    },
                )
        except httpx.HTTPError as exc:
            raise GoogleDriveError(
                "REFRESH_ERROR", f"구글 토큰 갱신 실패: {type(exc).__name__}"
            ) from exc

        if resp.status_code != 200:
            raise GoogleDriveError(
                f"REFRESH_HTTP_{resp.status_code}",
                "구글 토큰 갱신에 실패했습니다. 계정을 다시 연결하세요.",
            )
        tok = resp.json()
        new_token = str(tok.get("access_token") or "")
        expires_in = int(tok.get("expires_in") or 3600)
        store.upsert_account(
            email=email,
            display_name=str(creds.get("display_name") or email),
            access_token=new_token,
            refresh_token=refresh_token,
            expires_in=expires_in,
            make_active=False,
        )
        return email, new_token

    def _list_children(
        self,
        access_token: str,
        *,
        parent_id: str,
        folders_only: bool,
        name_equals: str | None = None,
    ) -> list[dict[str, Any]]:
        q_parts = [f"'{parent_id}' in parents", "trashed = false"]
        if folders_only:
            q_parts.append("mimeType = 'application/vnd.google-apps.folder'")
        else:
            q_parts.append("mimeType = 'application/pdf'")
        if name_equals:
            q_parts.append(f"name = '{name_equals}'")

        try:
            with self._http() as client:
                resp = client.get(
                    f"{GOOGLE_DRIVE_API}/files",
                    params={
                        "q": " and ".join(q_parts),
                        "fields": "files(id,name,mimeType,modifiedTime,size)",
                        "pageSize": 100,
                    },
                    headers={"Authorization": f"Bearer {access_token}"},
                )
        except httpx.HTTPError as exc:
            raise GoogleDriveError(
                "DRIVE_LIST_ERROR", f"드라이브 조회 실패: {type(exc).__name__}"
            ) from exc

        if resp.status_code != 200:
            raise GoogleDriveError(
                f"DRIVE_HTTP_{resp.status_code}",
                f"구글 드라이브 폴더 조회 실패 (HTTP {resp.status_code}).",
            )
        return list(resp.json().get("files") or [])

    def _download_latest_pdf_from_folder(
        self,
        access_token: str,
        *,
        folder_id: str,
        path_expr: str,
        section_name: str | None = None,
    ) -> DrivePdfMatch:
        date_folders = self._list_children(access_token, parent_id=folder_id, folders_only=True)
        latest_date = pick_latest_date_folder(date_folders)
        if latest_date is None:
            raise GoogleDriveError(
                "DATE_FOLDER_NOT_FOUND",
                f"'{path_expr}' 하위에 yyyy-mm-dd 날짜 폴더가 없습니다.",
            )

        pdfs = self._list_children(
            access_token,
            parent_id=str(latest_date["id"]),
            folders_only=False,
        )
        latest_pdf = pick_latest_time_pdf(pdfs)
        if latest_pdf is None:
            raise GoogleDriveError(
                "TIME_PDF_NOT_FOUND",
                f"'{path_expr} > {latest_date['name']}' 하위에 hh-mm.pdf 파일이 없습니다.",
            )

        file_id = str(latest_pdf["id"])
        file_name = str(latest_pdf["name"])
        try:
            with self._http() as client:
                dl = client.get(
                    f"{GOOGLE_DRIVE_API}/files/{file_id}",
                    params={"alt": "media"},
                    headers={"Authorization": f"Bearer {access_token}"},
                )
        except httpx.HTTPError as exc:
            raise GoogleDriveError(
                "PDF_DOWNLOAD_ERROR", f"PDF 다운로드 실패: {type(exc).__name__}"
            ) from exc

        if dl.status_code != 200:
            raise GoogleDriveError(
                "PDF_DOWNLOAD_ERROR", f"PDF 다운로드 실패 (HTTP {dl.status_code})."
            )
        if len(dl.content) > MAX_PDF_BYTES:
            raise GoogleDriveError("PDF_TOO_LARGE", "PDF 파일이 15 MiB 제한을 초과합니다.")

        return DrivePdfMatch(
            path_expr=path_expr,
            date_folder=str(latest_date["name"]),
            file_id=file_id,
            file_name=file_name,
            pdf_bytes=dl.content,
            section_name=section_name,
        )

    def fetch_latest_pdf_for_path(self, access_token: str, path_expr: str) -> DrivePdfMatch:
        segments = parse_path_segments(path_expr)
        parent_id = "root"
        for seg in segments:
            matches = self._list_children(
                access_token,
                parent_id=parent_id,
                folders_only=True,
                name_equals=seg,
            )
            if not matches:
                raise GoogleDriveError(
                    "FOLDER_NOT_FOUND",
                    f"구글 드라이브에서 폴더를 찾을 수 없습니다: {seg} (경로: {path_expr})",
                )
            parent_id = str(matches[0]["id"])
        return self._download_latest_pdf_from_folder(
            access_token, folder_id=parent_id, path_expr=path_expr
        )

    def fetch_latest_pdfs_for_path(self, access_token: str, path_expr: str) -> list[DrivePdfMatch]:
        """Supports single path ('a > b') or wildcard ('hotdealmoa > humong > *' / 'browse-*')."""
        segments = parse_path_segments(path_expr)
        if "*" not in segments[-1]:
            return [self.fetch_latest_pdf_for_path(access_token, path_expr)]

        pattern = segments[-1]
        parent_id = "root"
        for seg in segments[:-1]:
            matches = self._list_children(
                access_token,
                parent_id=parent_id,
                folders_only=True,
                name_equals=seg,
            )
            if not matches:
                raise GoogleDriveError(
                    "FOLDER_NOT_FOUND",
                    f"구글 드라이브에서 폴더를 찾을 수 없습니다: {seg} (경로: {path_expr})",
                )
            parent_id = str(matches[0]["id"])

        section_folders = self._list_children(access_token, parent_id=parent_id, folders_only=True)
        matched_sections = [
            f
            for f in sorted(section_folders, key=lambda item: str(item.get("name") or ""))
            if fnmatch.fnmatchcase(str(f.get("name") or ""), pattern)
            and not DATE_FOLDER_RE.match(str(f.get("name") or ""))
        ]
        if not matched_sections:
            raise GoogleDriveError(
                "SECTION_NOT_FOUND",
                f"'{path_expr}' 패턴과 일치하는 하위 섹션 폴더가 없습니다.",
            )

        prefix = " > ".join(segments[:-1])
        results: list[DrivePdfMatch] = []
        for sec in matched_sections:
            sec_name = str(sec["name"])
            sec_path = f"{prefix} > {sec_name}" if prefix else sec_name
            try:
                results.append(
                    self._download_latest_pdf_from_folder(
                        access_token,
                        folder_id=str(sec["id"]),
                        path_expr=sec_path,
                        section_name=sec_name,
                    )
                )
            except GoogleDriveError:
                continue
        return results
