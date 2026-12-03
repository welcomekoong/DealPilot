# DealPilot (v0.4)

개인 운영자용 토스쇼핑 쉐어링크 발굴·검토·Threads 예약 게시 비공개 관제 서비스.
현재 Phase 0 로컬 스캐폴드 상태이며, **실제 외부 API 호출·실게시·자동 수집·실 Drive 수신은 모두 기본 OFF(Mock 모드)**입니다.

## 디렉터리 구조

- `backend/` — FastAPI, SQLModel/SQLAlchemy, Alembic, SQLite WAL, 단일 Worker, TrendProvider/KeywordProductResolver 인터페이스
- `frontend/` — React, TypeScript, Vite, Tailwind CSS, TanStack Query, React Router (PC/모바일 반응형)
- `docs/` — 제품 명세(`PROJECT_SPEC.md`), 인기 검색어 수신(`TREND_COLLECTION.md`), 외부 AI 가이드(`AI_COLLECTOR_GUIDE.md`), 로컬 운영(`LOCAL_OPERATIONS.md`), 진행 기록(`PROGRESS.md`), ADR(`adr/0001-stack.md`)
- `data/` — 로컬 SQLite DB 및 로그 저장소 (Git 및 Google Drive 동기화 폴더 제외)
- `scripts/` — Windows PowerShell 로컬 실행 및 검증 스크립트

## 사전 준비

1. `.env.example`을 복사하여 루트에 `.env`를 생성합니다(필요 시). 기본 설정만으로도 키 없이 Mock 모드로 실행됩니다.
2. Backend 의존성 동기화:
   ```powershell
   Set-Location backend
   uv sync --locked
   uv run alembic upgrade head
   ```
3. Frontend 의존성 설치:
   ```powershell
   Set-Location frontend
   npm.cmd ci
   ```

## 로컬 실행 (터미널 3개)

- **터미널 A — Backend API (`http://127.0.0.1:8000`)**
  ```powershell
  .\scripts\dev-backend.ps1
  ```
- **터미널 B — 단일 Worker (동시에 1개만 실행)**
  ```powershell
  .\scripts\dev-worker.ps1
  ```
- **터미널 C — Frontend Dev (`http://127.0.0.1:5173`, `/api` → `127.0.0.1:8000` 프록시)**
  ```powershell
  .\scripts\dev-frontend.ps1
  ```

## 검증 명령

```powershell
.\scripts\check-all.ps1
```

또는 개별 실행:
- Backend: `Set-Location backend; uv run ruff check .; uv run pytest`
- Frontend: `Set-Location frontend; npm.cmd run lint; npm.cmd run typecheck; npm.cmd run build`

## 안전 기본값

- `PROVIDER_MODE=mock`
- `LIVE_PUBLISH=false`
- `AUTO_COLLECT=false`
- `TREND_IMPORT_ENABLED=false`
- `AUTO_PUBLISH=false`
- 모든 개발 서버는 `127.0.0.1`에만 바인딩됩니다.
