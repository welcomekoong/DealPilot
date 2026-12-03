# ADR-0001: DealPilot v0.4 기술 스택 및 로컬 우선 아키텍처

- 상태: 승인됨 (Accepted)
- 날짜: 2026-12-02
- 관련 문서: `AGENTS.md`, `docs/PROJECT_SPEC.md`, `docs/TREND_COLLECTION.md`, `docs/LOCAL_OPERATIONS.md`

## 맥락

DealPilot은 1인 운영자가 토스쇼핑 인기 검색어 및 허가된 핫딜 후보를 검토하여 본인 쉐어링크를 발급하고 Threads에 합법적·투명하게 예약 게시하는 개인용 비공개 관제 서비스다. 초기에는 PC Antigravity 기반 로컬 개발 및 동일 PC 별도 운영 프로필로 운영하며, 무료/유료 클라우드 서버와 복잡한 분산 인프라는 도입하지 않는다.

## 결정

1. **백엔드**: Python 3.13 + FastAPI + SQLModel/SQLAlchemy + Alembic + SQLite(WAL 모드, `busy_timeout`, `foreign_keys=ON`) + Pydantic Settings.
   - 패키지/가상환경 관리: `uv` (`pyproject.toml` + `uv.lock`).
   - 품질/테스트: `Ruff`, `pytest`, `httpx`.
2. **작업 처리(Worker)**: 동일 Python 코드베이스의 단일 DB Worker 프로세스(`python -m app.worker`).
   - DB polling(5초), 트렌드 inbox 스캔(300초), lease/heartbeat 기반 중복 실행 방지.
   - Redis, Celery, RabbitMQ, Docker 필수화 제외.
3. **프론트엔드**: React + TypeScript + Vite + Tailwind CSS + TanStack Query + React Router.
   - `npm` (`package.json` + `package-lock.json`).
   - PC 및 모바일(360~430px) 반응형 UI, 개발 시 Vite proxy(`/api` → `127.0.0.1:8000`), 운영 시 FastAPI 동일 출처 정적 서빙.
4. **인기 검색어 수신**: 외부 AI 비서(60분 관측) → Google Drive JSON → PC Google Drive for desktop 동기화 폴더를 5분마다 읽는 `LocalFileTrendProvider`.
   - 앱에 Drive OAuth/API 및 토스 비즈니스 직접 로그인 구현 금지.
   - 향후 서버 이전 대비 `GoogleDriveTrendProvider`는 비활성 stub 인터페이스만 유지.
5. **안전 기본값**: `PROVIDER_MODE=mock`, `LIVE_PUBLISH=false`, `AUTO_COLLECT=false`, `TREND_IMPORT_ENABLED=false`, `AUTO_PUBLISH=false`.

## 결과

- 추가 호스팅 비용과 분산 인프라 복잡도 없이 PC 로컬에서 전체 개발·검증·초기 운영이 가능하다.
- 모든 의존성은 `uv.lock`과 `package-lock.json`에 고정되어 재현 가능한 빌드와 CI 검증을 보장한다.
- 단, PC 종료/절전 시 로컬 Worker와 수신이 중단되므로 Phase 5에서 복구·대사·백업 절차를 검증하고, 필요 시 별도 ADR로 클라우드 이전을 검토한다.
