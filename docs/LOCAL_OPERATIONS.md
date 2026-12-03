# DealPilot | 로컬 PC 운영 및 향후 이전 v0.4

## 1. 운영 원칙
- 초기 운영은 PC Antigravity로 개발한 애플리케이션을 같은 PC의 별도 운영 프로필에서 실행한다. 무료 서버/유료 서버/도메인/클라우드 자원 생성은 현재 범위 밖. 초기 비용은 기존 PC 활용으로 최소화; 외부 AI 구독 및 전력 비용은 별도. 필요 시 이후 검토.
- 개발: Vite localhost:5173, FastAPI localhost:8000, Worker 하나. 운영: React 빌드를 FastAPI와 동일 출처로 제공, localhost 기본. PC/모바일 반응형 화면을 유지하지만 모바일 실접속은 운영자가 승인한 LAN/VPN+HTTPS 인증 설정 이후. 개발 서버 인터넷 공개/포트포워딩 기본 금지.
- SQLite WAL/DB/비밀/로그는 Drive 동기화 폴더와 Git 밖의 로컬 디스크. 개발/운영 파일과 설정 분리. Drive에는 허용된 수집 JSON만. 앱 계정은 inbox 읽기 권한만; 외부 AI/운영자가 승인된 정리를 담당.

## 2. 구성 및 실행
| 구성 | 목표 |
|---|---|
| PC | Windows 기준, OS 확인 후 명령 조정. Python 3.13/uv, Node LTS/npm, Git, 브라우저 |
| Drive | for desktop 설치/로그인(사용자), 승인된 inbox 동기화 및 오프라인 사용 설정, 실제 경로 확인 |
| Web | FastAPI + React 정적 빌드, loopback 기본 |
| Worker | 단일 프로세스, DB lease/heartbeat, inbox 300초 scan, 예약 처리 5초 polling |
| DB | SQLite, Alembic migration, local backup API |
| 배포 | 로컬 시작/종료/백업 스크립트, Docker 선택, Windows 작업 스케줄러는 승인 후 |

`docs/PC_QUICKSTART.md` 실행 예시 참고. scaffold가 생성한 README의 경로와 실제 명령을 우선한다. `.env.example`에는 값 없는 비밀 필드 및 아래 제안값만 기록한다.
```dotenv
APP_ENV=development
PROVIDER_MODE=mock
LIVE_PUBLISH=false
AUTO_COLLECT=false
TREND_IMPORT_ENABLED=false
AUTO_PUBLISH=false
TREND_INBOX_DIR=
TREND_POLL_SECONDS=300
```
실제 동기화 경로는 사용자가 설정(예: `G:/My Drive/DealPilot/incoming/toss-trends`, 환경별 상이). 개발 fixture 경로는 별도. Drive 프로세스가 사용자 로그인 후 실행되는 환경에서는 무인 서비스 계정에 동일 경로가 보인다고 가정하지 않는다. 앱과 Drive의 실행 계정·권한·절전 상태를 검증한다.

## 3. 실 API 연결 전 검증
- 토스 쉐어링크 API 출발지 공인 IP가 등록 조건에 맞는지 확인(PC 사설 IP 아님). 유동 IP/CGNAT/회선 변경으로 불충족 시 실호출 OFF, 관리자에서 본인 링크 수동 발급·등록. 임의 우회 금지. 공식 상품 조회와 링크 발급 권한 분리.
- Threads OAuth redirect URI, 계정 tester 및 publish 권한 확인. 실제 API 호출/실게시 전 명시 승인. PC에서 OAuth 콜백이 지원되지 않으면 공식 지원 설정 확인 후 연동, 우회하지 않는다.
- AI 비서 예약/토스 허락/Drive 권한/샘플/보존·삭제 검증은 TREND_COLLECTION 및 AI_COLLECTOR_GUIDE 기준. 실수신과 게시 활성화 독립.

## 4. 장애 및 백업
- PC 종료·절전·네트워크 단절·Drive 일시 정지 때 Worker 예약과 수신 중단. 외부 AI가 계속 작동하더라도 앱은 정지. 재시작 시 DB lease 복구, 허용 TTL 안의 파일만 처리, 가장 최신 신선 관측만 신규 발굴. 30분 초과 늦은 게시 REVIEW, UNKNOWN은 대사 전 자동 재게시 금지.
- 관제: Worker heartbeat 1분 경고, scan 최종 시각, 관측 70분 지연, 파일 중복/충돌/실패, API 토큰 만료, 글로벌 정지. 실제 실패와 미확인을 구분한다.
- SQLite Online Backup API 사용, WAL 단순 파일 복사 금지. 캐시 포함 시 허용 TTL 내 폐기 또는 캐시 제외 논리 백업. 원본 Drive/휴지통/동기화 사본도 동일 정책; 정리 불가 시 실수신 중지. 별도 암호화 저장, 복구 테스트 및 restore 후 live OFF, 외부 게시 결과 대사.
- 24h 모의 또는 승인된 실운영으로 24 슬롯/누락 경보/중복 0, PC 절전과 재기동, Drive 지연/실패/보존, 예약 대사 및 백업 복원을 검증한다. 7일 수동 승인 운영 후 제한 자동화를 별도 승인.

## 5. 향후 무료 서버 검토 (현재 구현 제외)
PC 상시 운영이 불편해지면 VM/호스팅의 영속 디스크, 예약 Worker, 고정 outbound IP, 정책/비용, 보안, 백업, 무료 자원 회수 가능성을 평가한다. LocalFileTrendProvider 대신 GoogleDriveTrendProvider를 동일 계약으로 연결할 수 있게 설계만 해 둔다. API/OAuth 최소 권한, 토큰 보관, PC DB 마이그레이션·백업/복구, 미발행 예약/UNKNOWN 대사, 기존 Worker 정지 후 단일 새 Worker 시작, 실제 계정 IP 등록 검증이 필요하다. 무료 서비스 선정/생성 및 Docker 배포는 운영자 별도 승인 전 수행하지 않는다.

공식 참고: https://www.google.com/drive/download/ · https://developers.google.com/workspace/drive/api/guides/manage-downloads
