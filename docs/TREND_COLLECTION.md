# DealPilot | 인기 검색어 및 Google Drive 수신 상세 명세 v0.4

## 1. 역할 및 활성화 조건
- 출처: https://business-accounts.toss.im/shopping/blue-ocean-products. 비즈니스 계정 로그인 후 확인하는 페이지. 외부 AI 비서가 권한 있는 계정에서 매시간 관측하고, 허락된 최소 데이터만 Google Drive에 저장한다. DealPilot은 로그인·세션·비공개 API를 직접 관리하지 않는다.
- 실제 로그인 후 화면/데이터 포맷, AI 비서의 60분 예약 및 Drive 쓰기 권한, 토스의 자동 조회·외부 저장·보존 허락은 검증 전이다. 먼저 운영자가 승인한 샘플 1건 및 만료/삭제 절차를 검증한다. 계정 제한/OTP/CAPTCHA 우회 금지. 토스 공식 API 목록에는 일반 키워드 검색 API 미확인; 상품 매칭 권한은 별도다.
- PC에 Google Drive for desktop 설치(승인 후), 전용 비공개 폴더 `DealPilot/incoming/toss-trends/`를 동기화하고 오프라인 사용 가능 설정 확인. `TREND_INBOX_DIR`에 실제 로컬 절대 경로 설정. 기본 빈 값. 경로/동기화 권한·보존 조건 확인 전 live import OFF. Drive API/OAuth는 초기 범위 제외. ChatGPT Drive 연동은 사람이 요청한 분석/문서 작업에만 보조적으로 사용하며 정기 Worker를 대체하지 않는다.
- `source.code=TOSS_BLUE_OCEAN`, `permission_ref`, `permitted_at`, `allowed_fields`, `allowed_interval_minutes`, `retention_seconds`, `enabled` 기록. 외부 AI의 허용 주기가 60분보다 길면 더 엄격한 제한을 적용하고 요구 미충족 경고. `TREND_IMPORT_ENABLED=false` 기본(live 파일만 게이트). Mock fixture/수동 입력은 테스트 프로필에서 별도. `AUTO_COLLECT`는 외부 상품 수집, `LIVE_PUBLISH`는 실제 게시에 별도 적용; 검색어 수신이 게시를 승인하지 않는다.

## 2. 파일 전달 계약 (schema_version 1.0)
- 경로: `DealPilot/incoming/toss-trends/YYYYMMDD_HHMMSS.json` (KST 수집 완료시각), UTF-8 JSON. 외부 AI가 전체 내용을 완료한 후 최종 파일명으로 업로드한다. 가능하면 임시 확장자 `.part`로 저장 후 rename; 지원 안 하면 완료된 파일 한 번에 업로드. 기존 파일 덮어쓰기 금지. 동명 충돌 시 기존 파일 변경 금지, 운영자 확인. 초기에는 JSON만; CSV/Sheets 직접 연동은 추가 기능이다.
- 성공 예시(합성 데이터; 실제 트렌드 아님):
```json
{
  "schema_version": "1.0",
  "source": "toss_blue_ocean",
  "mode": "mock",
  "status": "success",
  "collected_at": "2026-12-02T09:00:00+09:00",
  "source_updated_at": null,
  "keywords": [
    {"rank": 1, "keyword": "온수매트"},
    {"rank": 2, "keyword": "가습기"},
    {"rank": null, "keyword": "전기요"}
  ]
}
```
- 필수: schema_version 문자열 1.0, source 고정, mode mock/live, status success/error, collected_at ISO8601 with offset(실제 확인 완료 시각), keywords 배열, keyword 문자열 1~100자, rank positive integer 또는 null. `source_updated_at` nullable(실제 화면에서 확인된 경우만). 선택 `error_code`: status=error일 때만 AUTH_REQUIRED / ACCESS_DENIED / SOURCE_UNAVAILABLE / SOURCE_DEGRADED / UNKNOWN. 실패 keywords=[]; 성공 빈 목록은 SOURCE_DEGRADED로 격리하여 운영자 확인 전 정상 관측으로 취급하지 않음. 알 수 없는 필드/중복 JSON key/잘못된 UTF-8/NaN/타임존 없는 시각/5분 초과 미래 시각/100개 초과 항목/1 MiB 초과 파일/민감필드 포함은 거부. 비밀번호, 세션, 쿠키, 토큰, 개인 식별자, HTML, 실행할 코드 포함 금지. 수동 입력도 동일 검증.
- 상위 10개만 처리(제안). 순위가 확인되면 오름차순, 없다면 입력 순서로 최대 10개를 선택하되 순위 추정 금지. NFKC, 공백 정리, casefold 후 키워드 중복 검사(충돌은 검토). 원문과 정규화 키 분리. live 파일에 mock을 혼용하지 않는다. 샘플 및 실제 계약 승인 후 버전 고정; 미확인 값 추정 금지.

## 3. 파일 수신, 시간 슬롯 및 장애 처리
1. 외부 AI 매시 정각 KST 목표, 로컬 Worker `trend_inbox_scan` 300초 polling(수동 '지금 확인'도 동일 mutex/job). 원본 조회와 파일 수신은 별개. `slot_at_utc`는 collected_at의 UTC 시간 내림; 목표 정각에 실패해 다음 시간에 실제 수집한 자료를 이전 시간으로 위조하지 않는다. 24슬롯/일 목표. observed_at(실제 관측), received_at(로컬 수신), source_updated_at(제공 시만) 분리. 다음 예상 슬롯 표시. PC가 꺼져 있던 동안 AI는 능력에 따라 계속 수집할 수 있으나 DealPilot은 정지한다.
2. 지정된 폴더 아래 정규 파일 `.json`만 읽기, 재귀/임의 경로/심볼릭 링크·junction·reparse point 탈출 금지(동기화 공급자 파일은 실제 경로와 읽기 가능 여부 검증). 크기·mtime 두 번 확인 및 읽기 전후 변경 여부 확인, 동기화 미완료/잠금/IO 오류는 WAIT_SYNC 후 다음 poll. JSON parse 오류는 안정된 파일에서 최대 3회 검사 뒤 INVALID; 동일 파일 오류 알림 중복 금지. 원본 파일을 앱이 임의 이동/수정/삭제하지 않는다. 입력은 데이터로만 처리하고 실행하지 않는다.
3. 바이트 SHA-256, 정규화 payload hash(순위와 정규화된 키워드 목록 기준, 파일명·수신 시각 제외)와 `(source_id, mode, slot_at_utc)` unique 성공 관측을 트랜잭션으로 처리한다. 동일 파일/해시 및 동일 슬롯 동일 의미 데이터는 DUPLICATE, 새 슬롯의 동일 키워드는 별도 정상 관측. 동일 슬롯 다른 성공 데이터는 CONFLICT, 기존 관측 덮어쓰기 금지; 운영자 승인 후 교체 시 기존 후보/추천 재평가. error 상태는 별도 시도 이력, 이후 같은 슬롯 정상 파일 수신 가능. 관측·수신 이력·후보 발굴 작업을 같은 DB 트랜잭션에 기록; 재시작/중복 scan은 idempotent. payload/raw 내용 로그 금지.
4. 재시작 시 허용 TTL 내 미처리 파일을 관측시각 순으로 import. 최신 성공 관측만 발굴에 사용; 70분 초과 데이터는 STALE로 표시하고 신규 후보 자동 발굴하지 않음. 누락 슬롯은 MISSED, 늦게 도착하면 LATE/IMPORTED 기록; 중간 슬롯이 비어 있으면 순위 변화 UNKNOWN. 이전의 정확히 1시간 슬롯이 성공한 경우에만 `rank_delta=prev_rank-current_rank`; rank null은 UNKNOWN, 신규/상승/유지/하락/이탈 구분. 마지막 정상 관측 70분 초과 STALE, 마지막 scan/수신 시간과 외부 AI 실패 코드를 별도 노출. 3회 연속 안정된 파일 오류/권한 실패 시 일시 중지 및 운영자 확인. 누락 데이터 재생성/무단 외부 재조회 금지. 다른 수집원/기존 검토 작업은 독립 동작.
5. 출처별 허용 TTL과 24시간 중 짧은 기간을 보수적 초기 상한으로 적용. 만료 파일은 import 금지, 오래된 캐시 및 keyword/관측/연결 삭제. Drive 원본/휴지통/로컬 동기화 사본/백업에도 동일 보존·삭제 정책 적용. 외부 AI 또는 운영자가 승인된 정리 절차 담당; 앱은 삭제 권한 없이 읽기만 하고 초과 보존 경고. 원본 파일 영구 저장 금지. 정책상 삭제 보장 불가하거나 외부 반출 금지면 실수신 OFF. DB에는 비식별 운영 메타데이터만 장기 보존.

## 4. 후보 발굴 및 추천
1. 신규·상승·상위 검색어를 우선하여 매 슬롯 최대 3개 키워드 × 키워드당 최대 2개 후보(제안). 최대 6개/시간, 144개/일의 신규 후보 평가 목표(실제 중복·검색 결과·권한·일일 잔여 예산에 따라 감소). 전체 200상품/일 검증 한도와 20링크/일은 기존 전역 한도; 검증 예산 잔여량이 없으면 이월이 아니라 WAIT_BUDGET/수동 검토, 만료 시 폐기. 상위 키워드 10개는 후보 탐색 제한과 독립.
2. `KeywordProductResolver`: 허락된 공식 키워드 상품 검색 API가 있으면 사용, 없으면 이미 수집된 허가 상품 후보/공식 베스트·하루특가 캐시의 제목·카테고리와 로컬 매칭(권한 있을 때만); 부족하면 검색어별 수동 발굴 작업을 만든다. 키워드 일치만으로 정확 상품/옵션/재고/가격 증명 불가. 본인 상품 ID 및 가격 검증 후 VERIFIED; 출처 ID/공식 item ID 중복 제거, 기존 후보에 키워드 provenance 연결. 검증되지 않은 상품 자동 게시 금지.
3. 기존 점수의 인기도 25점 중 공식 상품 신호 15, 검증된 트렌드 관련성 10으로 구분(권장 기본값; 할인 30/최신성 25/카테고리 10/출처 10 유지). trend feature = verified match × rank signal × freshness, rank signal = max(0,1-(rank-1)/10), rank null 또는 오래됨은 0/미확인. 순위 상승은 탐색 우선순위에만 사용(검색량·수익률로 표시하지 않음). 동일 상품 여러 키워드에 매칭되면 최대 trend feature만 적용, 점수 중복 가산 금지. 후보의 일치 여부 검토를 별도 기록. 상품 필수 검증/승인/일일 발행 5건/60분 간격 기존 규칙 유지. 인기 검색어는 발행 명령이 아니다.
- 가장 최근의 유효한 스냅샷만 발굴 job을 생성하고, 늦게 도착한 과거 스냅샷이 이미 진행된 발굴을 반복하지 않게 한다. 신규/상승 우선 규칙은 직전 연속 슬롯이 존재하는 경우만. 해당 API 없으면 허가된 기존 상품 데이터와 제목/카테고리 매칭 후 수동 검토.

## 5. DB/서비스/API 계약
| 테이블 | 주요 컬럼 / 제약 |
|---|---|
| trend_ingest_file | id, source_id, mode, basename, sha256, semantic_hash, slot_at nullable, received_at, status, sanitized_error, unique(source_id,mode,sha256) (유효 파일); 파일별 검사 이력과 충돌 근거, 원문 없음 |
| trend_run | id, source_id, mode, slot_at_utc, observed_at_utc, received_at_utc, source_updated_at nullable, status, payload_hash, count, UNIQUE(source_id,mode,slot_at_utc); 성공 관측/누락만, 실패 시도 별도 |
| trend_keyword | id, normalized_keyword UNIQUE, display_keyword, expires_at; 만료된 참조 없는 키 삭제 |
| trend_observation | run_id FK, keyword_id FK, rank nullable, rank_delta nullable, movement, observed_at, expires_at, UNIQUE(run_id,keyword_id) |
| trend_candidate | observation_id FK, candidate_id FK, match_method, confidence nullable, review_status, expires_at, UNIQUE(observation_id,candidate_id) |
| keyword_discovery_task | observation_id FK, status PENDING/MATCHED/NEEDS_MANUAL/WAIT_BUDGET/EXPIRED, unique_key UNIQUE, expires_at |
- 인덱스: slot, expiry, candidate_id, file status. Mock와 live는 DB/폴더 분리. TTL purge/backup restore 검증. 중복 방지를 위한 비식별 수신 메타데이터만 보존, 경로는 basename만 로그. DB·비밀은 Drive 외부.
- `TrendProvider`: `LocalFileTrendProvider.scan()` -> list of validated envelopes, `MockTrendProvider`, `ManualTrendProvider`; 미래 `GoogleDriveTrendProvider` disabled stub. Provider는 공통 envelope 반환; parser/검증·slot service·DB 처리 분리. `KeywordProductResolver`: Mock/Manual/LocalAuthorizedCatalog/AuthorizedSearch(공식 계약 확인 전 disabled). 외부 데이터를 명령으로 실행하지 않는다.
- `GET /api/v1/trends?run_id=&cursor=` 최근 유효 관측/순위/변동/후보; `GET /api/v1/trends/runs` 슬롯 성공/누락/지연; `GET /api/v1/trends/files` 수신 이력/상태/오류; `POST /api/v1/trends/import` 수동 JSON envelope, 201/422/409; `POST /api/v1/trends/scan` 설정된 폴더만 읽는 job 202, 승인 및 중복 검사; `POST /api/v1/trends/{observation_id}/discover` 후보 발굴 job. 모두 관리자, mutation CSRF+Idempotency-Key. `/dashboard`에 trend_last_observed_at, trend_last_received_at, trend_last_scan_at, trend_next_slot_at, trend_stale, trend_status, discovered_count. `/candidates` keyword filter/evidence. 임의 절대경로 업로드/조회 API 금지.

## 6. 화면 및 수용 기준
- 대시보드: 외부 관측/로컬 수신/최근 scan/다음 예상 시각, 오늘 24슬롯 성공/누락/지연/오류, OFF/MOCK/STALE/WAIT_SYNC/AUTH_REQUIRED 표시. '지금 파일 확인' 버튼, 실제 수집 버튼 없음.
- 검색어 탭: 최신 순위·변동(nullable)·관측 시각·매칭 후보 수, 수동 입력 및 재검토. 검색량/상승률 추측 금지. 파일 수신 이력: NEW/WAIT_SYNC/IMPORTED/DUPLICATE/INVALID/CONFLICT/EXPIRED/ERROR, 오류 및 재검토. Drive 자체의 로그인 상태는 외부 error/수신 지연에서만 추정; 직접 확인한 것으로 표시하지 않는다.
- Phase 0: 인터페이스·환경설정·fixture 계획, live OFF. Phase 1: Mock JSON/Manual/로컬 파일 수신, 슬롯·화면·매칭/재시작 테스트. Phase 4: 권한·실제 샘플 검증, 외부 AI/Drive 운영 연계, 허가 상품 매칭. Phase 5: 로컬 24h 관측/절전·복구·TTL·백업 검증. 실게시 별도 승인.
- 테스트: 정상/중복/파일명 다름/동일 해시 새 슬롯/동일 슬롯 충돌/동일 슬롯 error→success, 부분 파일·동기화 지연·권한·크기·잘못된 JSON·비밀 필드·경로 탈출, KST/UTC·미래·누락·늦은 파일·순위 null/신규/상승/하락, PC 재시작/lease/트랜잭션, TTL/Drive 정리, 예산 소진/상품 검색 API 없음→Manual, 다중 키워드 상품 중복, 360px E2E, Mock 외부 네트워크 0.
