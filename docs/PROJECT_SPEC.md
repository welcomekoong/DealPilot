# DealPilot | 제품 요구사항 및 기술 설계서

- 버전: v0.4 / 기준일: 2026-12-02 / 개인 운영자 1인, Threads 계정 1개 / PC 로컬 개발·초기 운영
- 목적: 인기 검색어 매 1시간 및 핫딜 기반 상품 후보 발굴 → 검증 → 본인 토스 쉐어링크 발급 → 콘텐츠 검토/예약 → Threads 게시 → 수익·성과 관제
- 비목표: 공개 쇼핑몰/가격비교 서비스, 무단 크롤링, 대량 스팸 게시, 개인화 가격 추정, 자동 결제, 다중 사용자 SaaS.
- 문서 내 수치 중 운영 정책은 제안 기본값이다. 외부 API 계약·한도는 공식 문서 및 본인 계정에서 다시 확인한다.

## v0.4 필수 추가 명세
- `docs/TREND_COLLECTION.md`: 외부 AI 비서의 60분 검색어 수집, Google Drive JSON, 로컬 5분 polling, 슬롯/중복/보존/매칭/화면 및 테스트 계약. `docs/AI_COLLECTOR_GUIDE.md`: 외부 AI 비서의 입력 프롬프트 및 샘플. `docs/LOCAL_OPERATIONS.md`: PC 실행·운영·복구 및 향후 서버 이전. 이 문서들을 함께 적용한다. 무료 서버 선정은 보류하며 v0.3 FREE_DEPLOYMENT.md는 폐기한다.

## 1. 출시 타당성과 외부 계약

### 1.1 토스 쉐어링크
- [공식 연동 시작](https://sharelink-docs.toss.im/developers/open-api/auth.md): 판매자 API와 별개. 크리에이터 어드민(https://sharelink.toss.im) 연동→API 키 발급에서 Access/Secret, 회원 연동 ID(publisherId) 확인. 실제 운영 서버의 고정 출발지 IP를 등록한다. 테스트 전용 환경이 없다는 공식 안내에 따라 mock으로 개발하고, 승인 후 최소 실호출한다.
- 상품 조회 5종은 별도 인증된 크리에이터만 가능하며 신청을 받지 않는다고 안내된다. 조회 권한과 링크 발급 권한을 별개로 모델링한다. `PARTNER_NOT_AUTHORIZED`는 재시도하지 않는다. 권한 없는 운영자는 수동 상품 ID/가격 확인, 본인 관리자에서 발급한 링크 등록 또는 공식 링크 발급 API를 사용한다.
- 제휴 SNS 자동화는 허용 유형으로 명시되어 있으나 공개 상품 전시/가격비교 웹은 금지된다. 본 앱은 로그인 필수의 내부 업무 관제. 토스에 실제 사용 범위/저장/이미지 조건 확인 후 활성화. 데이터는 필요한 목적만, 최대 24h 캐시, 가격 내역의 영구 보관 제외. 본인이 작성한 게시 콘텐츠의 보관 범위도 약관 확인; 원문 상품 데이터는 TTL 삭제, 게시 ID/시간/해시/결과 등 메타데이터로 감사 가능하게 한다.
- [공통 규약](https://sharelink-docs.toss.im/developers/open-api/convention.md) 기준 지속 50 rps, burst 100, 상품 조회/신규 링크 각각 50,000건/일(한국 자정). 제안 로컬 한도 1 rps, 200상품/일, 20링크/일(실제 계정 한도보다 작게). 공식 한도가 변경될 수 있으므로 설정화. 베스트 1시간/카테고리 베스트 09:00 갱신, 상품 데이터 24h 초과 캐시 금지. HTTP 200이라도 resultType FAIL이면 오류.
- [이용 가이드](https://sharelink-docs.toss.im/) 기본 수수료율 안내는 5%이나 프로모션·정산 인정 조건 변동 가능. 수익은 실제 공식 집계만 사용; 확정/예상 구분. 본인 테스트 구매 유도 금지.

### 1.2 Threads
- Meta Threads use case 앱 생성, 본인 계정 tester/권한 승인 여부 확인. `threads_basic`, `threads_content_publish` 필요. 분석 기능은 `threads_manage_insights` 별도 권한 확인. OAuth redirect URI 정확히 등록, state 일회성/만료, 서버에서 토큰 교환 및 장기 토큰 갱신(만료 전). 키/토큰 로그 금지.
- [공식 게시 문서](https://developers.facebook.com/docs/threads/posts): TEXT 게시 500자 제한, 이모지 산정 규칙 별도. 자체 제한 450자, 공식 계산 규칙 검증. 1단계 `POST /{threads-user-id}/threads` (media_type=TEXT,text), 2단계 `POST /{threads-user-id}/threads_publish` (creation_id); 공식 권고 처리 대기/상태 조회. API base/version은 공식 문서로 고정 설정(문서 예시 graph.threads.com/v1.0, Postman 예시 graph.threads.net; 실제 지원 host/version 검증). `container_id`, `thread_id` 따로 저장. 게시 후 permalink/실패 상태를 공식 조회로 대사한다.
- 콘텐츠와 링크는 상업 관계 명확히 표시하고 Meta 정책 및 토스 가이드 준수. 자동화 승인과 계정 상태 검증 후 운영. 실제 게시 API의 한도는 현재 계정/공식 문서로 확인, 별도 내부 한도를 더 낮게 적용.

## 2. 수집원 전략 / 실행 게이트

| 수집원 | 역할 | 수집 데이터 | 기본 상태 |
|---|---|---|---|
| Manual | URL/상품 ID/상품명/가격 및 조건 수동 확인 | 사실, 확인 시각, 출처, 확인자 | 활성 |
| Mock | 합성 fixture | 테스트 ID/가격/상태/실패 | 개발 기본 |
| Toss Blue Ocean via Drive | 외부 AI 매시 관측, 로컬 5분 파일 수신/상품 발굴 | 허락된 JSON 검색어/순위/관측 시각 | 실수신 OFF, Mock/Manual 먼저 |
| Toss Official | 인증 시 공식 상품 정보/재검증 | ID, 표시가, 할인, 품절, 평점/리뷰, 갱신 시각 | 권한 검증 전 OFF |
| TodayDeal | 07:00 이후 특가 발굴 | 허락된 최소 상품 식별 사실·출처 | 허락 전 OFF |
| JirumAlarm | 커뮤니티 기반 후보 발굴 | 허락된 최소 상품 식별 사실·출처 | 허락 전 OFF |

- 투데모아(https://todaydeal.brandkr.com/toss/)는 특가·랭킹·가격·리뷰 신호를 노출. 지름알림(https://jirum-alarm.com/curation/toss)은 커뮤니티 딜을 모으고 가격·시각 등을 노출. 관찰된 공개 페이지 정보이며 데이터 이용 권한/자동 수집 API/셀렉터는 검증되지 않았다.
- 자동 연결 전에 이용약관·robots.txt·운영자 허락·재사용 범위·허용 주기 기록. 접근 금지, CAPTCHA, 로그인 제한, 403/429 발생 시 우회하지 말고 중단/백오프. 허가된 RSS/공식 API 우선, 정적 HTML 다음, 동적 브라우저 수집은 명시 허가 시만 후순위. 사이트의 제휴 구매 링크 추적 파라미터를 제거/교체해 발급하는 식의 변조 금지. 공개된 허용 상품 식별자 또는 공식 원본 상품 주소를 확보한다. ID를 얻을 수 없으면 수동 등록/검토로 전환한다.
- 스케줄: 외부 AI의 Toss Blue Ocean 관측 1h, Drive 동기화 폴더 수신 5분(상세 명세 적용), Official best 1h(제안), today deals 07:10 + 변경 확인(공식 갱신 기준), TodayDeal 07:15 1회/일, JirumAlarm 60분(허용 주기 우선); 초기에는 Mock/Manual 및 테스트용 파일 수신만. 인기 검색어는 비즈니스 계정 로그인 영역이며 직접 수집하지 않는다. 외부 AI의 예약/로그인/반출·보존 허락 및 실제 JSON 검증 전 실수신 OFF. 공식 키워드 검색 API 미확인. 출처별 timeout 10s, 1개 동시 요청, 최대 2회 안전 재시도. 수집 결과 0건 급증/스키마 변경 시 SOURCE_DEGRADED, 기존 데이터를 신규로 가장하지 않는다.
- URL import는 HTTPS 허용 도메인·경로, redirect 최대 3회, 매 hop DNS/IP 확인(사설/루프백/메타데이터/IPv6 로컬 차단), 연결 시 IP 재검증 또는 고정, 제한된 크기/시간. 일반 외부 URL 프록시가 되지 않도록 한다. 원문 HTML·리뷰 복제 금지. HTML fixture도 합성/허락 받은 데이터만. ID 추출 규칙은 공식 문서 또는 확인한 URL 형식에서만 채택한다.

## 3. 아키텍처 및 기술 선택

```mermaid
flowchart TD
  X[External AI: authorized Blue Ocean hourly] --> Y[Google Drive JSON / desktop sync]
  Y --> Z[LocalFileTrendProvider / 5min polling]
  Z --> B[Collector adapters]
  A[Manual / Mock / Toss / Authorized sources] --> B
  B --> C[Normalize and verify]
  C --> D[(SQLite WAL)]
  D --> E[Rank / review / draft]
  E --> F[Issue own affiliate link]
  F --> G[Approve / schedule]
  G --> H[Persistent job queue]
  H --> I[Single worker / preflight]
  I --> J[Threads create container / publish]
  J --> D
  K[Mobile React dashboard] <--> L[FastAPI same-origin API]
  L <--> D
  M[Toss / Threads official insights] --> D
```

- 모듈러 모놀리스: FastAPI, Python 3.13(호환성 확인 후 stable minor), SQLModel/SQLAlchemy, Alembic, SQLite WAL + busy_timeout + FK. uv/Ruff/pytest/HTTPX/Pydantic Settings. HTML 허가 시 Beautiful Soup. Worker는 동일 Python 코드의 별도 프로세스, DB polling 5초, 스케줄 작업도 DB에 기록. Celery/Redis/RabbitMQ 없음. 단일 쓰기 짧은 트랜잭션, NFS 및 Drive 동기화 폴더에 DB 저장 금지.
- UI React/TypeScript/Vite, shadcn/ui, Tailwind, TanStack Query, React Router(간단 라우팅), Recharts(필요한 그래프만), npm lock. 공개 페이지 없음. 운영은 React 정적 빌드를 FastAPI가 제공하고 /api 동일 출처. 개발만 Vite proxy. 프론트는 자동 생성 OpenAPI 타입 또는 얇은 타입 클라이언트. 임의 API 계약 중복 금지.
- 대안: HTMX + Jinja2는 한 언어 중심의 더 가벼운 구현 가능. 그러나 모바일 카드/필터/상태 갱신과 UI 확장성 때문에 React 우선. Go/Node 단일 런타임 대안은 현 요구에는 이점이 작다. 새 기술은 star 수뿐 아니라 라이선스, 릴리스/보안, 호환성, 버스팩터 검토. 전체 공식 FastAPI 템플릿을 복제하지 않고 인증/테스트/agents skills를 참고한다.
- GitHub 확인 2026-12-02 근사: shadcn 130k, FastAPI 105k, Playwright 102k, uv 92.8k, Vite 84.3k, full-stack template 46.4k. 출처 아래. 버전 최신 여부는 구현 시 릴리스 확인 후 정확히 pin한다.

### 저장소 구조
```
dealpilot/
  AGENTS.md
  docs/PROJECT_SPEC.md
  docs/PROGRESS.md
  docs/PC_QUICKSTART.md
  docs/TREND_COLLECTION.md
  docs/AI_COLLECTOR_GUIDE.md
  docs/LOCAL_OPERATIONS.md
  docs/adr/0001-stack.md
  backend/
    pyproject.toml  uv.lock
    app/main.py  config.py  db.py  worker.py
    app/api/       # router, schemas, auth
    app/domain/    # models, state, score, policy
    app/services/  # collect, resolve, trend_inbox_scan, keyword_discovery, link, draft, publish, metrics
    app/providers/ # manual, mock, toss, threads, todaydeal, jirum, trend_mock, trend_manual, trend_local_file, trend_drive_stub
    app/repositories/
    migrations/    tests/
  frontend/
    package.json  package-lock.json
    src/features/{dashboard,trends,products,review,queue,posts,settings}/
    src/components/ui/  src/lib/api.ts  tests/
  data/  # local database and logs, outside Drive; gitignored
  scripts/  # local start/stop/backup; cloud deploy deferred
  .env.example  .gitignore  .github/workflows/ci.yml
```

## 4. 데이터 모델

UUID 내부 PK, 외부 숫자 ID는 정밀도 보존용 TEXT(전송 시 공식 API 정수 타입 검증), 금액 KRW 정수, 모든 시각 UTC ISO8601, KST 화면. `created_at`, `updated_at` 공통. 외부 상품 캐시는 expire_at 기준 삭제/필드 소거; 원본 API 전체 응답을 영구 저장하지 않는다.

| 테이블 | 핵심 컬럼 / 무결성 |
|---|---|
| admin_user | id, login unique, password_hash, active |
| session | token_hash unique, user_id FK, expiry, revoked_at |
| source | code unique, enabled, permitted_at, policy_ref, interval, status, last_ok_at |
| collection_run | source_id, started/finished, count_new, count_seen, result, sanitized_error |
| trend_ingest_file / trend_run / trend_keyword / trend_observation / trend_candidate / keyword_discovery_task | 파일 해시, source+mode+slot unique, 수신/관측·순위·변동·매칭·TTL: TREND_COLLECTION.md 참조 |
| candidate | source_id, source_key, source_ref, normalized_url(nullable), taca_id/item_id(nullable), status, match_confidence, seen_at, expires_at; unique(source_id,source_key) |
| product | id, taca_item_id UNIQUE, taca_id nullable, blocked, last_seen_at; 가격/명칭은 cache 분리 |
| product_cache | product_id FK unique, name, price, original_price, conditions, sold_out(nullable), rating, reviews, verified_at, verification_method, expires_at <= verified_at+24h, image_allowed=false |
| affiliate_link | product_id FK, publisher_id, subtag_key NOT NULL default '', short_url, origin_url, verified_at, origin_type; unique(product_id,publisher_id,subtag_key) |
| post | account_key, product_id FK, link_id FK, status, body_hash, draft_text nullable/TTL, version, approved_version, approved_at, scheduled_at, container_id, thread_id UNIQUE nullable, permalink, price_verification_at, published_at, dedupe_key UNIQUE |
| job | kind, ref_id, unique_key UNIQUE, status, run_at, attempts, lease_until, lease_token, last_error, created_at |
| publish_attempt | post_id, phase, request_hash, started_at, finished_at, outcome, external_id nullable, error_code |
| metric_daily | date_kst, account_key, scope_key, origin, views, likes, clicks, orders, expected_krw, confirmed_krw, currency; unique(date_kst,account_key,scope_key,origin) |
| audit_event | actor, action, entity_id, result, at, sanitized_detail (no secrets/prices/raw source payload) |
| settings | key UNIQUE, value JSON (non-secret), version |

Candidate에는 임시 이름/가격이 필요하면 TTL 캐시 별도 사용(최대 24h), product FK 연결은 확인된 option ID만. 후보 원문 대신 URL/출처 참조와 식별 근거. 링크 수동 입력은 본인 관리자 발급 증거/확인자 등록, 외부 타인의 링크 금지. 수동 모드에서 옵션 ID 불명은 후보 단계 유지. 날짜별 집계 지표는 원본 이벤트를 쌓지 않고 정책 허용 범위 내 공식 합계만 보관. SQLite 백업 및 Drive 원본 파일에도 출처별 보존 정책을 준수한다. 원문/키워드 보존 24h 상한은 명시 허락 전 보수적 기본값이며 더 엄격한 조건 우선.

## 5. 상태 전이 / 작업 처리

- Candidate: NEW → NEEDS_REVIEW → VERIFIED 또는 REJECTED/EXPIRED. 공식 ID + 최신 가격/품절 검증 또는 운영자 수동 확인. 매칭 규칙: 공식 item ID > 검증된 group ID + 옵션 확인 > 이름 유사도(추천만). 이름 유사만으로 자동 매핑 금지. tacaId 발급 시 응답 실제 item ID를 기존 확인 대상과 대조한다.
- Post: DRAFT → REVIEW → APPROVED → SCHEDULED → PREFLIGHT → CONTAINER_CREATED → PUBLISHING → PUBLISHED. 별도 terminal CANCELED/BLOCKED/FAILED, 애매한 외부 응답은 UNKNOWN. APPROVED 이후 내용·가격·링크 변경은 REVIEW로 되돌림. PUBLISHED는 수정 발행 대신 정책 허용된 새 작업 또는 수동 후속 처리.
- Job: PENDING → RUNNING → DONE/FAILED/UNKNOWN, 안전한 조회 실패에만 RETRY_WAIT. `BEGIN IMMEDIATE` 또는 조건 UPDATE로 실행권 확보, lease 60초와 heartbeat 15초(HTTP timeout보다 길게, 확장 가능). 외부 요청 전 DB commit, 결과 후 lease_token 일치 검증. 네트워크 호출 동안 DB lock 금지. 재시작 시 조회 job만 자동 복구; 외부 게시 진행 중 lease 만료는 UNKNOWN 대사. create 성공 후 container id 영속화. 동일 컨테이너 재발행 가능 여부는 공식 상태 확인, 확인 불가 시 사람 검토. `publish` 응답 timeout/DB commit 전 crash는 자동 재게시 금지. 원격 글 목록/상태와 시간·해시·ID를 확인한다. 운영자 대사 결과/근거 감사 기록. '정확히 한 번'을 외부 API에 보장한다고 주장하지 않는다.
- 중복: unique item ID, source key, link cache key. 게시 dedupe_key = account + item + 캠페인/허용 재게시 구간(서버 생성), DB 활성 예약 guard와 일일 예산 트랜잭션. 기본 동일 상품/그룹 7일 내 재게시 금지. 가격 크게 변경(예: 10% 이상)해도 자동 예외 금지, 운영자 재검토. 계정별 미발행 예약은 중복 승인/발행 버튼 연타에도 하나. 일일/간격 예약·발행 시 모두 검사.
- 작업 종류: trend_inbox_scan(5분 polling, 단일 Worker), keyword_discovery(매시 UTC slot unique, 상세 명세 참조), collect, refresh, issue_link, build_draft, preflight_publish, reconcile, sync_metrics, purge_cache. 예약 시각 KST 입력/UTC 저장. 서버 재시작 후 늦어진 예약은 30분 초과 시 REVIEW. 설정 중지 시 예약 보존하되 새 publish 막고 이미 시작한 원격 작업은 대사. Worker heartbeat 1분 이상 없음 경고.

## 6. 점수/콘텐츠/자동화

- 적격 필터: 허용 범주/출처, 검증된 ID·옵션, 최신 가격(공식/수동 확인), 품절 아님, 제휴 링크 본인 발급, 계정/정책 OK, 중복/간격 OK. null은 0 또는 미검증으로 표시, 모르는 값으로 할인/혜택 만들지 않는다. 규제/성인·고위험 품목은 초기 제외.
- 설명 가능한 점수 0~100: 할인율 30 + 인기도 25(상품 신호 15 + 검증된 검색어 관련성 10) + 최신성 25 + 카테고리 우선순위 10 + 출처 신뢰 10 (각 feature 0~1 정규화, 결측 0 및 coverage 표시). 예: 할인율 clamp(discount/60%,0,1); 상품 인기도 log1p(review_count)/log1p(1000) 상한 1 또는 공식 rank 점수; 트렌드 관련성은 TREND_COLLECTION.md 규칙; 최신성 max(0,1-age_minutes/1440); 카테고리/출처 관리 설정. 할인율 원가 없으면 unknown, 개인화 쿠폰은 제외. 가격비교/장기 가격 이력 구축하지 않는다. 점수는 예상 수익이 아님. 점수 70 이상 추천(제안), 점수 낮아도 수동 검토 가능하지만 필수 게이트 우회 불가.
- 문구 기본 템플릿: 첫 줄 `[광고] 이 링크를 통해 구매가 이루어지면 수수료를 받을 수 있습니다.` 다음 줄 확인된 상품명/규격, 확인된 표시가와 가격 확인 시각(필요한 조건), `가격·재고는 구매 시점에 달라질 수 있습니다.` 마지막 본인 shortUrl. 확인 안 된 할인율/최저가/품절 임박/직접 사용 후기/건강 효능 금지. 가격 확인은 발행 15분 이내; API 권한 없으면 운영자 15분 이내 직접 확인, 자동 재검증 없는 경우 자동 발행 불허. 가격 변경/품절이면 BLOCKED 또는 REVIEW. 토스 displayPrice는 배송비 포함 안내에 따라 중복 계산 금지. 이모지/글자수 검사, 링크/광고문구 삭제 방지. 초기 텍스트 게시만; AI optional phase 5, 구조화 fact JSON만 전달, 생성 후 deterministic 검사 + 사람 승인, 모델에 토큰/원문 HTML 전달 금지.
- 기본 실행: LIVE_PUBLISH=false, AUTO_COLLECT=false, TREND_IMPORT_ENABLED=false, AUTO_PUBLISH=false; manual/mock 먼저. 실제 모드는 운영자가 키/권한/정책 확인 후 명시 활성화. 초기 자동 게시가 아니라 수동 승인 + 예약; 안정화 후 승인된 규칙에 한해 제한적 자동화(별도 운영자 결정). 제안 상한 하루 5개, 게시 간격 60분, KST 08:00~22:00, 계정 상태/공식 한도가 더 엄격하면 그것 우선. 실패 3회 연속 시 source/게시 circuit breaker 및 수동 해제. 글로벌 일시정지 버튼 즉시 적용, 중복·광고표시·권한은 항상 강제.

## 7. 웹 화면 및 사용자 시나리오

| 화면 | 모바일 기본 구성 / 완료 조건 |
|---|---|
| 로그인 | 1인 admin, cookie session; 기본 비밀번호 없음, 잘못된 로그인 제한 |
| 대시보드 | 실제/Mock 배지, 오늘 후보·검토·예약·게시 성공/실패, 수익 미연동은 '-'로 표시, Worker/API 상태, 중지 버튼 |
| 인기 검색어 | 마지막 외부 관측/로컬 수신/다음 예상 슬롯, 순위·변동 nullable, 후보 매칭, 파일 수동 입력, 동기화/누락/오류 상태 |
| 후보 상품 | 카드 리스트, 출처/최신성/상태 필터, 직접 URL/ID 등록, 매칭 확인, 품절/미검증 뱃지, 추천 점수 근거 |
| 검토함 | 원본 출처 열기, 최신 사실 확인, 본인 링크 발급/검증, 광고표시 포함 초안 편집, 승인/반려/예약 |
| 발행 큐 | KST 타임라인, 재검증 시각, 변경/취소, 실패와 UNKNOWN 구분, 대사 작업 |
| 게시 이력 | thread_id/permalink, 시간·상태·오류, 실제 통계 연결; 내용 변경 시 새 승인 필요 |
| 성과 | 날짜·계정·subTag 단위 공식 실적, 예상/확정 수익 구분, 데이터 출처·최종 동기화 시각 |
| 설정 | 수집 허락/활성, API 권한 확인, 스케줄/한도/차단 카테고리, 안전 모드, 마스킹된 연결 상태 |
| 운영 로그 | 실행별 처리 수, 외부 오류 코드, 재시도 정책, 검색/필터, 토큰 제외 |

- 하단 모바일 내비: 홈/후보/검토/예약/더보기(인기 검색어 탭은 홈·후보에서도 접근). 화면 폭 360~430px, 버튼 44px 이상, 카드 우선, 데스크톱 사이드바, 행 테이블은 카드로 전환. 상단 고정 상태 및 stop. 예약 클릭 후 로딩/더블탭 차단 및 서버 멱등성. 대시보드 30초 polling(visibility 숨김 시 정지), 초기 실시간 WebSocket 불필요. 홈 화면 추가/PWA는 Phase 5(비밀·관리자 응답 service worker 캐시 금지).

## 8. 내부 REST 계약 (구현용, 외부 API 아님)

공통 `/api/v1`, JSON, cursor pagination `limit<=100`, 요청 ID, 오류 `{code,message,request_id}`, mutation은 인증/CSRF/권한 검증. POST 생성 201/비동기 job 202, 충돌/상태 위반 409, 검증 422, 인증 401/권한 403, rate 429. 쓰기 API는 Idempotency-Key + 서버 제약, 동일 키 다른 요청은 409. 승인/예약 수정은 version으로 낙관적 잠금. OpenAPI 문서에서 실제 스키마 생성.

| Method / path | 핵심 요청/응답 |
|---|---|
| POST /auth/login, POST /auth/logout, GET /auth/me | 세션 발급/폐기, 현재 사용자 |
| GET /dashboard | counts, mode, last_worker_at, capabilities, revenue nullable, trend status/last observed/last received/next expected slot |
| GET /trends, GET /trends/runs, GET /trends/files, POST /trends/import, POST /trends/scan, POST /trends/{observation_id}/discover | 인기 검색어 관측/수신 이력/수동 입력/지금 파일 확인/후보 발굴; TREND_COLLECTION.md |
| GET /sources; PATCH /sources/{id} | permitted_at, permission_ref, enabled, interval |
| POST /sources/{id}/collect | job_id, accepted status |
| POST /candidates | url 또는 item/group ID, 확인 사실, source_ref, idempotency |
| GET /candidates?status=&cursor= | items,next_cursor, verification, score |
| POST /candidates/{id}/verify | verified_item_id, price, sold_out, conditions, method/evidence |
| POST /products/{id}/links | publisher/subtag(서버 검증), link_id 또는 job_id |
| POST /posts; GET /posts?status= | product_id, link_id, draft/template, status |
| PATCH /posts/{id} | version,text; 승인 무효화 |
| POST /posts/{id}/approve | version, ack policy; approved_version |
| POST /posts/{id}/schedule | version, scheduled_at UTC |
| POST /posts/{id}/cancel | version, reason |
| POST /posts/{id}/reconcile | 증빙 기록, 실 상태 조회 job; 자동 재발행 금지 |
| GET /jobs; GET /runs | status, error code, next attempt |
| GET /metrics?from=&to= | 공식 출처, 범위, nullable 수치 |
| POST /connections/{provider}/check | mock/live status, read/write capabilities, no token |
| GET /settings; PATCH /settings | 로컬 제한·수동 정책, version |
| POST /settings/pause | pause=true/false, reason, audit |
| GET /healthz; GET /readyz | 최소 무민감 health, readiness admin 또는 내부 접근 |

## 9. 외부 adapter 계약 및 실패 정책

```python
# 개념 인터페이스. 실제 구현 시 공식 요청/응답 및 타입으로 구체화.
class ProductProvider(Protocol):
    async def collect(self, cursor: str | None) -> Page: ...
    async def verify(self, item_ids: list[str]) -> list[VerifiedProduct]: ...
class AffiliateProvider(Protocol):
    async def issue(self, target: VerifiedProduct, publisher: str, subtag: str | None) -> AffiliateLink: ...
class SocialProvider(Protocol):
    async def create_container(self, approved_text: str) -> str: ...
    async def publish(self, container_id: str) -> str: ...
    async def reconcile(self, container_id: str | None) -> RemoteStatus: ...
```

- 토스 토큰 `POST https://oauth2.cert.toss.im/token` form client_credentials/client_id/client_secret/scope(sharelink:read sharelink:write), expires_in 기반 재사용. `GET https://sharelink.toss.im/openapi/health`, 목록 `/products/today-deals`, `/products/best-selling`, `/products/best-categories/{categoryId}`, 상세 `/products/detail`(파라미터 공식 상세 문서 확인; 최대 30건), `POST /links` with landingType PRODUCT, tacaItemId 또는 tacaId, publisherId, 선택 subTagId. 반환 shortUrl/originUrl/실제 tacaItemId 검사. 실제 링크 ID/도메인/사용자 소유 근거 확인. 응답 unknown field 허용, 필수 필드 없음 실패. 표준 URL 재발급은 cache 우선. 성과/정산은 공식 API index 확인 후 계약 테스트를 작성; 엔드포인트/지표 추정 금지.
- HTTP 429 Retry-After; 안전한 GET/검증된 멱등 요청만 backoff+jitter 최대 2회. 토스 HTTP 200 FAIL 분리: QUOTA_EXCEEDED → 해당 작업 KST 자정 이후 재개(자동 재게시 아님), PARTNER_NOT_AUTHORIZED → read capability false, ACCESS_DENIED → IP/키 점검, INVALID_ARGUMENT/400/401/403 → 원인 수정 전 중단. 알 수 없는 write 응답은 UNKNOWN. OAuth 토큰 만료는 문서대로 갱신하고 무한루프 금지.
- Threads create → 저장 → 처리 상태 확인 → publish → 저장. API 오류·토큰 만료 알림, 정책 오류는 중단. 수익 지표는 Toss API, 반응 지표는 Meta API, 조회수 대비 구매는 동일 집계 단위/기간일 때만 계산. 상품/포스트별 수익은 실제 귀속 식별값 없으면 제공하지 않는다. subTag는 Threads 채널 단위부터; per-post 태그/링크 변경은 약관·지원 검증 후.

## 10. 배포/운영/보안

- 초기 운영은 개발 PC의 로컬 프로필에서 수행한다. PC 종료·절전/Drive 동기화 중지/Worker 종료 시 상품 처리와 예약 게시가 중단된다. FastAPI가 정적 UI와 API를 동일 출처로 제공하고 Worker는 한 개, SQLite는 Drive 밖 로컬 디스크. 기본 localhost. 운영 DB/비밀/로그 분리, PC 시작 후 수동 실행 또는 승인된 Windows 작업 스케줄러. 외부 모바일 접근은 별도 HTTPS/VPN 및 인증 검토 후 승인. 무료 클라우드 선정/배포는 추후 과제, 현재 생성 금지. 상세 LOCAL_OPERATIONS.md.
- PC 로컬 개발(Windows PowerShell 예시, uv 우선): `uv sync --locked`, `uv run alembic upgrade head`, `uv run uvicorn app.main:app --host 127.0.0.1 --port 8000`, 다른 터미널 `uv run python -m app.worker`, frontend `npm ci` 및 `npm run dev`. scaffold에서 실제 경로/스크립트와 README 제공. 개발/운영 DB 및 설정 분리, Worker 단일 실행. 프론트 개발 서버도 localhost. 초기 실운영은 동일 출처 UI 빌드, 명시 승인 및 API 권한/출발지 IP 검증 후 시작.
- 설정 예시(비밀값 미포함): APP_ENV=development, PROVIDER_MODE=mock, LIVE_PUBLISH=false, AUTO_COLLECT=false, TREND_IMPORT_ENABLED=false, AUTO_PUBLISH=false, TREND_INBOX_DIR=, TREND_POLL_SECONDS=300, DATABASE_URL=sqlite:///./data/dealpilot.db, SESSION_SECRET, ADMIN_PASSWORD_HASH(or bootstrap command), TOSS_ACCESS_KEY, TOSS_SECRET_KEY, TOSS_PUBLISHER_ID, THREADS_APP_ID, THREADS_APP_SECRET, THREADS_USER_ID, THREADS_ACCESS_TOKEN, THREADS_API_BASE, THREADS_REDIRECT_URI. DB 절대 경로/설정 파일은 실행 위치에 독립적으로 해석. live 필수 값 없으면 fail closed, mock 실 API outbound 없음. 비밀은 OS 계정 권한으로 보호하고 Git/Drive 제외. 로컬 HTTP 쿠키 예외는 loopback 개발 프로필에서만 허용, 외부 접근은 HTTPS Secure 쿠키.
- 세션 random opaque token hash, Argon2id password, HttpOnly/Secure/SameSite cookie, CSRF token + origin, OAuth state, login limit; 모든 관리 경로 인증, role admin, 기본 계정/비번 금지. CORS same origin, CSP, escape user content, SSRF 방어, SQL parameter binding, secret masking, API timeout; 인터넷에 dev server 노출 금지. 사설 VPN/Tailscale 또는 HTTPS+강한 인증(비용/운영 선택). Callback이 필요한 경우 해당 HTTPS route만 검토.
- SQLite Online Backup API/`sqlite3 .backup`(WAL 파일 단순 복사 금지), 복구 테스트, 데이터 캐시 TTL을 백업에도 적용(가격 캐시를 포함한 백업은 24h 내 폐기 또는 캐시 제외 논리 백업). 감사 메타데이터/링크/설정만 장기 백업, 암호화된 외부 보관 7일/4주 제안(약관 확인). restore 시 live OFF, 중복/UNKNOWN 대사. DB schema migration 전 백업. 로그 JSON, request id, worker health, last success, 실패율/토큰 만료 경고, 민감 필드 제거. 중지/재개 매뉴얼과 복구 runbook 작성.

## 11. 개발 로드맵 / 수용 기준

| 단계 | 구현 범위 | 완료 조건 |
|---|---|---|
| 0 | PC 로컬 환경 확인, Git, 의존성 lock, CI, trend inbox/provider 인터페이스, scaffold | localhost에서 키 없이 build/test; 실게시·실수신 OFF; 미확인 목록 기록 |
| 1 | 인증, DB/마이그레이션, Mock/Manual trend 및 JSON 로컬 파일 수신, 상품·UI, 검토/예약/모의 publish | 360px 화면, 상품 1건 끝까지 mock, 파일 중복/동기화 지연/재시작/취소 테스트 통과 |
| 2 | PC 출발지 IP 및 토스 권한 확인, 공식 API 실연결(승인 후), health, 링크 발급 | 등록 IP health success, 본인 item ID와 shortUrl 확인; 고정 IP/조회 권한 없으면 수동 흐름 유지 |
| 3 | Threads OAuth와 tester 게시, 예약/재시도/대사 | 명시 승인 테스트 글 1건, thread_id/permalink 확인, timeout crash 시 UNKNOWN/중복 0 |
| 4 | 허가된 수집원, 외부 AI·Drive 매시 검색어 실수신/매칭, 점수, 공식 성과 | 허락, 실제 샘플·동기화·TTL 검증, 공식 집계; 금지 출처 OFF |
| 5 | PC 로컬 운영/24h 슬롯 및 절전·재시작/백업/보안 검증, 제한 자동화, AI/PWA 선택 | 7일 제안 수동 운영, 백업 복구, 정지 버튼, 정책·실패 검토 후 승인 |

테스트 매트릭스: (1) 중복 상품 두 출처/동시 버튼, (2) 그룹 vs 옵션 오매칭, (3) 품절/가격 변경/오래된 데이터, (4) HTTP200 FAIL/IP·권한 거부/429/timeout, (5) 토큰 만료/secret masking, (6) 컨테이너 생성 후 crash/게시 응답 유실/lease 충돌, (7) 예약 후 승인 내용 변동/일일 5건/60분 간격/정지, (8) 외부 URL SSRF redirect 및 CSRF/미인가, (9) TTL purge/백업 복원, (10) 모바일 360/390/430px/desktop, 오류/빈 화면/더블탭, (11) Mock에서 실 네트워크 0, (12) 광고표시/글자수/링크 소유 검증, (13) Drive JSON 중복/충돌/부분 파일/지연/누락/재시작/보존, (14) 통계 미연동 '-' vs 0 구분. CI fixture 기반, live 테스트 opt-in 및 명시 승인.

## 12. PC Antigravity 개발 시작

1. ZIP을 PC 로컬 폴더(예: `D:/Projects/dealpilot`)에 풀고 Antigravity에서 해당 폴더를 연다. `AGENTS.md`는 루트에, 명세·진행 기록·PC 실행 안내는 docs에 둔다. 상세 시작 절차는 `docs/PC_QUICKSTART.md` 참조.
2. 설치 도구와 OS 확인: Git, uv/Python, Node.js LTS/npm, 브라우저. 호환 안정 버전 및 lockfile을 확인하고 설치/시스템 설정 변경은 승인 후 수행. Docker는 초기 선택 사항. Git 로컬 저장소로 시작할 수 있으며 GitHub 비공개 원격 연결은 선택 사항이다. 비밀·로컬 DB·로그는 커밋하지 않는다.
3. AGENTS.md의 첫 프롬프트로 Phase 0만 실행. 백엔드 localhost, 프론트 localhost, 단일 Worker, 로컬 SQLite, Mock 모드에서 scaffold/build/test 검증. PC에서 코드 diff/테스트/스크린샷을 검토한다. Phase 0 통과 후 Phase 1의 상품 등록→검토→모의 게시 및 Mock JSON 수신 수직 흐름을 구현한다. 모바일 360~430px 및 데스크톱 화면을 Playwright로 확인한다.
4. Phase 2 이후 실제 API는 운영자 승인 및 고정 IP/계정 권한 확인 후 연동. 다음 프롬프트: `PROGRESS와 spec을 읽고 해당 Phase의 공식 계약과 수용 기준을 검토해라. 먼저 fixture 테스트를 작성하고, 실제 호출은 승인 전 하지 마라.` 단계마다 검증 결과를 기록한다. 운영 키·토큰을 채팅에 넣지 않는다.
5. 필요한 에이전트 스킬만 공식 FastAPI 풀스택 템플릿 등의 저장소에서 검토하고 버전/라이선스를 확인한다. 임의 외부 스킬 설치/스크립트 실행 금지. 모바일 원격 개발은 필요 시 별도로 검토하며, PC를 초기 운영에도 사용하되 종료·절전 시 작업이 중단되는 점을 관제한다. [Antigravity 규칙](https://antigravity.google/docs/rules/), [선택 사항: 원격 개발](https://antigravity.google/docs/remote-agents).

## 13. 운영 성과 및 비용

- 지표: 오늘 수집/검증/승인/게시, 성공률(성공/시도), 중복 차단, UNKNOWN, stale 후보, 계정 건강. 조회수/좋아요/댓글 등 공식 조회 가능 항목, 토스 clicks/orders/예상/확정 수익은 공식 응답 기준으로만. 수익 미연동은 미확인, 0원으로 표시하지 않음. 매일 오전 수익 업데이트(공식 집계 지연 안내). 같은 기간/채널 단위에서만 클릭 대비 구매율, 비용 대비 순수익. 인위적 클릭/자기 구매로 테스트 수익 만들지 않음.
- 로컬 PC를 우선 활용해 추가 호스팅 비용을 발생시키지 않는다. AI 비서 구독/전력/인터넷 등의 비용은 별도이며 실제 비용 보장 없음. 유료 API/외부 서비스 사용은 승인 전 금지. 클라우드 서버와 Drive API 연동은 이후 필요 시 검토한다.
- 검증 미완료: 토스 계정/상품 조회 권한, PC 공인 출발지 고정 IP, Threads 권한, 두 사이트 재사용 허락/ID 매핑, 성과 API, 외부 AI 비서의 예약·로그인·Drive 저장 능력, 실제 JSON 샘플·반출/저장/삭제 허락 및 키워드 매칭 계약. 관련 플래그는 OFF. Drive for desktop 동기화 경로는 사용자 설정. 클라우드 서버는 나중에 별도 결정.

## 14. 근거 및 참고 링크 (확인일 2026-12-02)

공식: [Toss Sharelink guide](https://sharelink-docs.toss.im/) · [API 개요](https://sharelink-docs.toss.im/developers/open-api.md) · [인증/권한](https://sharelink-docs.toss.im/developers/open-api/auth.md) · [빠른 시작](https://sharelink-docs.toss.im/developers/open-api/readme.md) · [링크 발급](https://sharelink-docs.toss.im/developers/open-api/api/link.md) · [공통 규약](https://sharelink-docs.toss.im/developers/open-api/convention.md) · [Meta Threads 게시](https://developers.facebook.com/docs/threads/posts) · [Meta Postman](https://www.postman.com/meta/threads/overview) · [공정위 추천·보증 심사지침 2026-06-01 시행](https://www.law.go.kr/admRulInfoP.do?admRulSeq=2100000280130). 법적 적용과 제휴 정책은 실제 운영 전 최신 전문 확인.

개발: [FastAPI](https://github.com/fastapi/fastapi), [FastAPI Full Stack Template](https://github.com/fastapi/full-stack-fastapi-template), [shadcn/ui](https://github.com/shadcn-ui/ui), [uv](https://github.com/astral-sh/uv), [Ruff](https://github.com/astral-sh/ruff), [SQLModel](https://github.com/fastapi/sqlmodel), [Vite](https://github.com/vitejs/vite), [Playwright](https://github.com/microsoft/playwright), [Antigravity rules](https://antigravity.google/docs/rules/), [Remote Agents](https://antigravity.google/docs/remote-agents).

수집원: [TodayDeal](https://todaydeal.brandkr.com/toss/), [JirumAlarm](https://jirum-alarm.com/curation/toss). 공개 페이지의 관찰은 자동 수집 또는 재게시 허락을 의미하지 않는다. 추가: [토스 블루오션](https://business-accounts.toss.im/shopping/blue-ocean-products), [공식 API 목록](https://sharelink-docs.toss.im/developers/open-api.md), [Google Drive for desktop](https://www.google.com/drive/download/) · [Drive 파일 다운로드 API(향후)](https://developers.google.com/workspace/drive/api/guides/manage-downloads).
