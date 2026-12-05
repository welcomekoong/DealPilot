# DealPilot | 개발 진행 기록

- 설계 v0.4 + ADR-0002 (2026-12-03)
- 상태: **Google Drive OAuth2 계정 연동·전환 및 PDF 경로 기반 상품 후보 수집 구현 완료** (웹 크롤링 대체, 실게시 `LIVE_PUBLISH=false` 유지)
- 현재 Phase: 3 완료 + Drive PDF 수집 전환 완료
- 개발/초기 운영: PC 로컬 Antigravity (Windows 11 `NT 10.0.26200.0`), 로컬 Git 저장소(`main`), 무료 클라우드 서버 보류.

---

## Google Drive OAuth2 PDF 수신 전환 작업 기록 (2026-12-03)

- **ADR**: `docs/adr/0002-drive-pdf-ingestion.md` (웹 크롤링 대신 Google Drive API OAuth2 PDF 수신 채택)
- **구현 내용**:
  - 의존성: `pypdf==6.21.4` 추가 (`uv.lock` 고정), Google OAuth2/Drive v3는 기존 `httpx`로 직접 구현.
  - 계정 설정 파일: `GOOGLE_DRIVE_ACCOUNTS_FILE=./data/gdrive_accounts.json` (Git 제외 로컬 파일, 복수 구글 계정 저장·활성 계정 전환·삭제 지원, API/UI에 토큰 미노출).
  - PDF 경로 규칙: 기본 경로 `hotdealmoa > jirumAlarm > toss`, `hotdealmoa > todaymoa > toss` 및 사용자 임의 경로(`a > b`) 추가·수정·삭제 지원 → 각 경로 하위의 최신 `yyyy-mm-dd` 폴더 → 최신 `hh-mm.pdf` 자동 선택·다운로드(15 MiB 상한) → 상품명·가격·토스 URL/ID 추출 후 `Candidate` 자동 등록.
  - API: `GET/PUT /api/v1/drive/config`, `POST /api/v1/drive/oauth/start`, `GET /api/v1/drive/oauth/callback`, `DELETE /api/v1/drive/accounts/{email}`, `POST /api/v1/drive/sync`.
  - UI: `SettingsPage`(구글 계정 연결/전환/삭제, PDF 경로 목록 편집·추가, 실제 Drive PDF 가져오기 및 샘플 Mock PDF 테스트), `ProductsPage`(자동 수집 후보 목록 메인화, 수동 등록은 `+ 수동 등록` 버튼으로 접기).
- **테스트 결과**:
  - `ruff check .` → 통과 (`All checks passed!`)
  - `pytest -v` → 통과 (**27 passed in 12.52s**, `tests/test_gdrive_pdf.py` 4개 오프라인 계약 테스트 포함)
  - `npm.cmd run lint`, `npm.cmd run typecheck`, `npm.cmd run build` → 모두 통과
- **2026-12-04 추가 완료**:
  - **PDF 추출 로그**: `GET /api/v1/drive/logs` + 후보 페이지 `PDF 추출 로그` 패널(수신 시각 KST, 폴더/섹션 경로, 날짜폴더/파일명, 추출 건수/신규 등록 건수, 오류 상태 표시).
  - **실제 토스 쉐어링크 발급 연동**: `POST /api/v1/products/{id}/links`가 `PROVIDER_MODE=live && TOSS_LIVE_ENABLED=true` 시 DB 캐시 우선 확인 후 `TossAffiliateProvider.issue_link` 호출(`origin_type=TOSS_OFFICIAL`), 검토함 버튼 자동 전환.
  - **네이버 쇼핑 공식 API 시세 비교**: `backend/app/providers/naver_shopping.py` + `POST /api/v1/candidates/{id}/price-check` + 후보 카드 `시세 비교(API)` 버튼(개당/100g당 단가 비교, 운영자 내부 참고용, `.env`에 `NAVER_CLIENT_ID`/`NAVER_CLIENT_SECRET` 설정 시 활성).
  - **24h TTL 캐시 정리 & Threads OAuth 시작점**: `POST /api/v1/worker/purge-cache`, `POST /api/v1/connections/threads/oauth/start` 추가 (`LIVE_PUBLISH=false` 유지).
  - **검증**: `ruff check .` 0오류, `pytest -v` **29 passed in 5.98s**, 프론트 `lint`/`typecheck`/`build` 0오류.

- **미확인 / 다음 단계**:
  - 실제 Google Drive OAuth 로그인을 위해 Google Cloud Console에서 OAuth 2.0 클라이언트 ID(리디렉션 URI: `http://127.0.0.1:8000/api/v1/drive/oauth/callback`)를 발급받아 로컬 `.env`에 입력.
  - 실제 `hotdealmoa` PDF 1건을 동기화한 뒤, 텍스트/링크 구조가 범용 파서와 다르면 해당 레이아웃에 맞춰 파서 정규식 보정.

---

## Phase 3 작업 기록

- **날짜 / Phase / 목표**: 2026-12-02 / Phase 3 / Meta Threads 공식 2단계 게시 어댑터(`POST /{user-id}/threads` → 컨테이너 처리 상태 확인 → `POST /{user-id}/threads_publish` → permalink/최근 글 대사), OAuth 일회성 만료 `state` 및 장기 토큰 갱신, 보수적 이모지/450자 글자수 계산, Worker 실게시/타임아웃 `UNKNOWN` 잠금 연동, `POST /api/v1/connections/threads/check` 및 설정 UI, 100% 오프라인 `httpx.MockTransport` 계약 테스트.
- **변경 파일**:
  - 설정: `backend/app/config.py` (`THREADS_API_BASE` 기본 `https://graph.threads.net/v1.0`).
  - Threads 어댑터: `backend/app/providers/threads.py` (`SocialProvider`, `MockSocialProvider`, `ThreadsSocialProvider`, `ThreadsOAuthStateStore`, `count_threads_chars` — `LIVE_PUBLISH=false` fail-closed 차단, Bearer 헤더 토큰 전송 및 오류 마스킹, Meta 오류 코드 190/401/403 즉시 중단, 게시 타임아웃/5xx 시 `ThreadsAmbiguousPublishError`로 `UNKNOWN` 잠금, 최근 글 목록 기반 `reconcile_recent`).
  - Worker 연동: `backend/app/worker.py` (`SingleDbWorker`에 `SocialProvider` 주입 지원, `container_id` 선영속화 후 `publish`, 타임아웃 시 `UNKNOWN` 잠금 및 재시도 중복 0건 보장, `permalink` 저장).
  - API / UI: `backend/app/api/router.py` (`POST /api/v1/connections/threads/check`), `frontend/src/features/settings/SettingsPage.tsx` (Threads 게시 연동 상태 점검 카드).
  - 오프라인 계약 테스트: `backend/tests/test_threads_provider.py` (5개 계약 테스트, 외부 실네트워크 호출 0건).
- **테스트 명령 및 실제 결과**:
  - `uv run ruff check .` → 통과 (`All checks passed!`)
  - `uv run pytest -v` → 통과 (**23 passed**, Phase 0+1+2+3 전체 통과, 실게시 호출 0건)
  - `npm.cmd run lint` → 통과 (오류 0건)
  - `npm.cmd run typecheck` → 통과 (오류 0건)
  - `npm.cmd run build` → 통과 (`dist/` 최신 빌드 반영)
- **정책/권한/보안 점검**:
  - `LIVE_PUBLISH=false` 상태에서 실외부 요청 0건 확인.
  - OAuth `state` 1회 소비 후 재사용(replay)·만료 차단 검증.
  - 액세스 토큰(`secret-threads-token-never-leak`)이 예외 메시지/응답에 노출되지 않음을 검증.
  - 게시 응답 타임아웃 시 `container_id` 영속화 + `UNKNOWN` 잠금 + 후속 Worker 실행 시 중복 게시 0건 검증.
- **미완료/차단 이슈**:
  - 실제 Threads tester 테스트 글 1건 발행은 운영자의 Meta Threads 앱/토큰(`.env` 로컬 설정) 및 명시 승인 후에만 진행.
- **다음 1개 프롬프트 (Phase 4)**:
  > AGENTS.md, docs/PROJECT_SPEC.md, docs/TREND_COLLECTION.md, docs/AI_COLLECTOR_GUIDE.md, docs/LOCAL_OPERATIONS.md, docs/PROGRESS.md를 읽고 Phase 3 결과가 통과했는지 확인해 줘. Phase 4만 진행해 줘. 외부 AI 비서 + Google Drive for desktop 동기화 폴더(`TREND_INBOX_DIR`) 기반 5분 수신 운영 준비(TTL 24시간 만료 캐시·키워드 자동 정리 `purge_cache`, 70분 STALE 경고, 3회 연속 안정 파일 오류 시 circuit breaker, 허가된 수집원 활성화 게이트 및 `metric_daily` 성과 테이블/조회 화면, 미연동 수익 '-' 표시)를 구현하고 fixture 테스트로 검증해 줘. 실제 Drive 수신(`TREND_IMPORT_ENABLED=false`)과 외부 수집(`AUTO_COLLECT=false`)·실게시(`LIVE_PUBLISH=false`)는 명시 승인 전까지 OFF로 유지하고 결과와 Phase 5 프롬프트를 PROGRESS.md에 한국어로 기록해 줘.

---

## Phase 2 작업 기록 (완료)
- 2026-12-02: `TossAffiliateProvider`(OAuth2 토큰 캐시/401 단일 갱신, HTTP 200 `resultType=FAIL` 및 `SHARELINK_OPENAPI_` 접두 오류 분리, 1 rps/20링크 로컬 한도), 본인 관리자 링크 수동 등록(`MANUAL_ADMIN`) 폴백, 연결 점검 API/UI 구현 및 오프라인 계약 테스트 통과. 운영자 승인 하에 PC 공인 IP(`210.91.51.249`) + 토스 `GET /openapi/health` 실점검 성공(`OK`), 상품 조회 API `SHARELINK_OPENAPI_PARTNER_NOT_AUTHORIZED` 확인.

## Phase 1 작업 기록 (완료)
- 2026-12-02: Argon2id/세션/CSRF 인증, 18개 SQLite 테이블(`0002_phase1_core_tables`), 상품 등록→검증→Mock 쉐어링크→초안→승인→예약→Mock 게시, Mock/Manual JSON 수신·슬롯·순위 변동(`rank_delta`)·후보 매칭, 반응형 UI 구현 및 `ruff`/`pytest`(12 passed)/`lint`/`typecheck`/`build` 통과.

## Phase 0 작업 기록 (완료)
- 2026-12-02: Windows 11 PC 환경 점검, `uv 0.13.12` + `CPython 3.13.18` 설치, 로컬 Git 초기화, FastAPI/SQLite WAL/Alembic/단일 Worker/React+Vite+Tailwind 스캐폴드, `TrendProvider`/`KeywordProductResolver` 인터페이스, Mock JSON fixture, CI/스크립트/ADR 작성 및 `ruff`/`pytest`(10 passed)/`lint`/`typecheck`/`build`/localhost smoke test 통과.
