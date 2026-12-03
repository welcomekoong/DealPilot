# ADR-0002: 웹 크롤링 대신 Google Drive OAuth2 PDF 수신 채택

- 상태: 승인됨 (Accepted)
- 날짜: 2026-12-03
- 관련 문서: `AGENTS.md`, `docs/PROJECT_SPEC.md`, `docs/adr/0001-stack.md`

## 맥락

토스 공식 상품 조회 API가 별도 거래처 전용(`SHARELINK_OPENAPI_PARTNER_NOT_AUTHORIZED`)으로 제한되어 있고, 외부 핫딜 사이트 직접 웹 크롤링은 이용약관·HTML 변경 부담이 크다. 운영자는 이미 Google Drive의 `hotdealmoa` 폴더 아래(`jirumAlarm/toss`, `todaymoa/toss`)에 날짜(`yyyy-mm-dd`) 및 시각(`hh-mm.pdf`) 구조로 핫딜 PDF를 보유하고 있다.

## 결정

1. **웹 크롤링 대체**: 직접 웹 크롤링 대신 Google Drive API(OAuth2 `drive.readonly`)로 최신 `yyyy-mm-dd` 폴더 내 최신 `hh-mm.pdf`를 읽어 상품 후보를 추출한다.
2. **최소 의존성**: 무거운 Google SDK 대신 기존 `httpx`로 Google OAuth2/Drive v3 REST를 직접 호출하고, PDF 파싱은 경량 순수 Python 라이브러리 `pypdf` 1개만 추가한다.
3. **계정 전환 및 경로 설정**:
   - OAuth 자격증명(`GOOGLE_DRIVE_CLIENT_ID`, `GOOGLE_DRIVE_CLIENT_SECRET`)은 `.env`에, 연결된 구글 계정별 토큰은 Git 제외 로컬 설정 파일(`data/gdrive_accounts.json`)에 보관한다(프론트엔드/로그 미노출).
   - 기본 경로(`hotdealmoa > jirumAlarm > toss`, `hotdealmoa > todaymoa > toss`) 외에 임의 경로(`a > b`)를 웹 설정에서 추가·수정·삭제할 수 있으며, 항상 `<설정경로>/<yyyy-mm-dd>/<hh-mm>.pdf` 규칙으로 최신 PDF를 선택한다.
4. **안전 게이트 유지**: PDF에서 추출된 후보는 검토→본인 토스 쉐어링크 발급→승인→예약→Threads 게시 파이프라인을 그대로 따르며, `LIVE_PUBLISH=false` 기본 차단을 유지한다.
