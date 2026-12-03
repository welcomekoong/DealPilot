# DealPilot | PC Antigravity 시작 가이드 v0.4

## 1. 준비
- Windows PC 기준 예시다. 실제 OS에 따라 명령을 조정한다.
- ZIP 압축을 `D:/Projects/dealpilot` 등 쓰기 가능한 로컬 폴더에 푼다. AGENTS.md가 최상위에 있는지 확인한다.
- PC Antigravity에서 해당 프로젝트 폴더를 연다. 모바일 Remote Agents/Remote Control은 사용하지 않는다.
- PowerShell에서 아래 도구 설치 여부를 확인한다. 미설치 도구는 Antigravity가 공식 설치 방법과 호환 버전을 제안하고 사용자 승인 후 설치한다.

```powershell
Set-Location D:/Projects/dealpilot
git --version
uv --version
node --version
npm.cmd --version
```

Python은 uv로 프로젝트별 관리, Node는 Vite/React 호환 LTS, Git은 로컬 버전 관리. Docker Desktop과 WSL은 초기 필수 아님. GitHub 연결은 선택 사항이다.

## 2. 첫 작업: Phase 0
AGENTS.md의 첫 실행 프롬프트를 Antigravity에 입력한다. Phase 0 결과에는 다음이 포함되어야 한다.
- FastAPI/React/SQLite/Alembic/단일 Worker scaffold, uv.lock/package-lock.json, README, .env.example, .gitignore, CI 설정.
- Mock 모드 기본, 실게시/자동수집/실제 Drive 수신/자동게시 OFF, 실제 키 없음. TREND_COLLECTION.md, AI_COLLECTOR_GUIDE.md, LOCAL_OPERATIONS.md 적용; 클라우드 서버 생성/유료 자원 가입은 하지 않는다.
- 개발 DB/로그/비밀/빌드 결과를 Git에서 제외. localhost 연결만 허용.
- 실행 명령과 lint/typecheck/build/test 결과를 PROGRESS.md에 기록. 사용자 검토 후 Phase 1 착수.

## 3. 로컬 실행 예시 (scaffold 생성 후)
Antigravity가 실제 생성한 README를 우선한다. 다음은 목표 명령이며 아직 실행 가능한 소스가 제공된 것은 아니다.

터미널 A — backend:
```powershell
Set-Location backend
uv sync --locked
uv run alembic upgrade head
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```
터미널 B — worker (프로젝트 루트에서):
```powershell
Set-Location backend
uv run python -m app.worker
```
터미널 C — frontend (프로젝트 루트에서):
```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev -- --host 127.0.0.1
```
프론트 기본 목표: http://127.0.0.1:5173, API: http://127.0.0.1:8000. 실제 포트, proxy, DB 경로는 README에 기록하고 검증한다. 동시에 Worker 여러 개 실행 금지. Mock 테스트 중 외부 토스/Threads 호출 0건.

## 4. Phase 1 프롬프트 (Phase 0 검토 후)
> AGENTS.md, docs/PROJECT_SPEC.md, docs/TREND_COLLECTION.md, docs/AI_COLLECTOR_GUIDE.md, docs/LOCAL_OPERATIONS.md, docs/PROGRESS.md를 읽고 Phase 0 결과가 통과했는지 확인해 줘. Phase 1만 구현해 줘. PC 로컬 환경에서 인증, 상품 수동 등록, 검토, 쉐어링크 Mock 발급, 승인, 예약, Mock 게시의 전체 흐름과 Mock/Manual JSON 파일 수신 및 인기 검색어 시간 슬롯, 순위 변동 및 상품 후보 연결을 완성해 줘. SQLite 데이터 영속성과 중복/취소/재시작 테스트, 데스크톱 및 모바일 Playwright 테스트를 수행해 줘. 실제 외부 API, 게시, 자동수집, live Drive 수신은 OFF로 유지하고 결과와 다음 프롬프트를 PROGRESS.md에 기록해 줘.

## 5. Google Drive 연결 준비 (Phase 1은 로컬 테스트만)
- `docs/AI_COLLECTOR_GUIDE.md`로 외부 AI 1회 테스트를 준비한다. 실제 자동 수집·Drive 저장 허락과 데이터 규격 확인 전 mock 데이터만 사용.
- Drive for desktop은 사용자 승인 후 설치하고 비공개 inbox 폴더를 동기화한다. 폴더의 실제 경로와 오프라인 접근을 확인하되 앱에 Drive 로그인 정보를 입력하지 않는다. `TREND_INBOX_DIR` 설정, Mock과 live 경로 분리. `TREND_IMPORT_ENABLED=false` 기본이며 Phase 4 승인 후 실수신만 활성화. 로컬 DB와 비밀은 동기화 폴더 밖에 보관.
- Phase 1에서는 fixture로 수신/중복/지연/누락/매칭을 검증한다. AI 비서의 예약 실행은 앱에서 직접 시작하지 않는다.

## 6. 운영 전환 원칙
PC 종료·절전 시 로컬 Worker/예약 게시가 중단된다. 초기에는 같은 PC에서 운영 프로필을 분리하고 수동 실행, 필요 시 승인 후 시작 작업 등록. 무료 서버 선정은 추후 검토. 고정 IP/토스 및 Threads 실제 권한 검증 전 실 API/실게시 OFF. 모바일 반응형은 유지하되 LAN/VPN/HTTPS 외부 접속은 별도 승인 후. 운영 및 복구는 LOCAL_OPERATIONS.md 참고.
