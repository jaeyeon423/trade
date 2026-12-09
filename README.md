# Kiwoom Quant Desk — 키움증권 REST API 주식 자동매매 프로그램

Python 3.13(**FastAPI + Pandas**) 기반 자동매매·백테스팅 서버와 **Next.js (TypeScript + Tailwind CSS)** 웹 대시보드로 구성된 국내 주식 트레이딩 플랫폼입니다. 기본 모드는 안전한 오프라인 모의 매매(`BROKER_MODE=paper`)이며, 키움증권 차세대 REST/WebSocket API(`openapi.kiwoom.com` / `mockapi.kiwoom.com`) 연동을 지원합니다.

## 주요 기능

- **키움증권 REST/WebSocket 어댑터 (`backend/app/broker/`)**
  - OAuth 토큰 발급(`au10001`), KST 만료 시각 관리, 캐싱 및 401 자동 재발급
  - 국내주식 매수/매도/취소(`kt10000`, `kt10001`, `kt10003`), 계좌평가잔고(`kt00018`), 일봉차트(`ka10081`)
  - 초당 5회 제한(`AsyncTokenBucketLimiter`) 및 WebSocket `LOGIN`/`REG`(최대 200종목) 지원
- **이중 안전 잠금(Dual-Flag Live Lock) 및 사전 리스크 가드 (`backend/app/risk/`)**
  - 실전 서버(`https://api.kiwoom.com`)는 `KIWOOM_ENV=live` **AND** `LIVE_TRADING_ENABLED=true` 두 플래그가 모두 활성화된 경우에만 허용
  - `RiskManager`: 1회 최대 주문금액, 종목 비중 상한, 일일 최대 손실 한도, `client_order_id` 중복 방지, 긴급 킬스위치
- **퀀트 전략 & KRX 백테스팅 엔진 (`backend/app/strategies/`, `backend/app/backtest/`)**
  - SMA 골든/데드 크로스(`SmaCrossoverStrategy`), RSI 평균회귀(`RsiMeanReversionStrategy`)
  - KRX 매수/매도 수수료(`0.015%`), 매도 거래세(`0.15%`), 슬리피지(`5bps`), `t+1` 시가 체결(Zero Lookahead) 반영
- **웹 대시보드 (`frontend/`)**
  - 실시간 자산/보유 종목 현황, SVG 일봉 캔들 + SMA20/SMA60/RSI14 차트, 수동 주문 티켓, 자동매매 봇 제어, 킬스위치 및 백테스팅 UI

---

## 빠른 시작 (로컬 실행 방법)

### 1. 백엔드 실행 (FastAPI)

```bash
cd /Users/jaeyeon423/wc/trade
cp backend/.env.example backend/.env
backend/.venv/bin/uvicorn app.main:app --app-dir backend --reload --host 127.0.0.1 --port 8000
```

- 기본값(`BROKER_MODE=paper`)으로 키움 API 키 없이도 시드된 종목(`005930` 삼성전자, `000660` SK하이닉스, `035420` NAVER, `035720` 카카오)으로 즉시 모의 매매 및 백테스트가 가능합니다.
- API 문서: `http://127.0.0.1:8000/docs`

### 2. 프론트엔드 실행 (Next.js)

```bash
cd /Users/jaeyeon423/wc/trade
cp frontend/.env.example frontend/.env.local
npm --prefix frontend run dev
```

- 브라우저에서 `http://localhost:3000` 으로 접속합니다.

---

## 키움증권 모의투자 / 실전투자 연동 설정 (`backend/.env`)

키움 REST API 포털(`https://openapi.kiwoom.com`)에서 App Key / Secret Key를 발급받은 후 `backend/.env`를 수정하세요.

### 모의투자 (`mockapi.kiwoom.com`) — 권장 테스트 환경

```env
BROKER_MODE=kiwoom
KIWOOM_ENV=mock
LIVE_TRADING_ENABLED=false
KIWOOM_APP_KEY=발급받은_모의투자_앱키
KIWOOM_SECRET_KEY=발급받은_모의투자_시크릿키
KIWOOM_ACCOUNT_NO=모의투자_계좌번호_10자리
```

### 실전투자 (`api.kiwoom.com`) — 주의 필요

```env
BROKER_MODE=kiwoom
KIWOOM_ENV=live
LIVE_TRADING_ENABLED=true
KIWOOM_APP_KEY=발급받은_실전_앱키
KIWOOM_SECRET_KEY=발급받은_실전_시크릿키
KIWOOM_ACCOUNT_NO=실전_계좌번호_10자리
API_AUTH_TOKEN=강력한_로컬_인증토큰
```

---

## 테스트 및 품질 검증 명령

```bash
# 백엔드 테스트 & 커버리지 (80% 이상)
backend/.venv/bin/pytest backend/tests --cov=backend/app --cov-report=term-missing --cov-fail-under=80

# 백엔드 린트
backend/.venv/bin/ruff check backend

# 프론트엔드 단위/컴포넌트 테스트
npm --prefix frontend test

# 프론트엔드 타입 체크 & 프로덕션 빌드
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

---

## Vercel 통합 배포 (Vercel Services Beta)

루트의 [vercel.json](vercel.json)이 `frontend`(Next.js)와 `backend`(Python FastAPI)를 하나의 Vercel 프로젝트로 묶어 `/api/v1/*` 및 `/ws/*` 요청을 백엔드로 라우팅합니다.

1. Vercel **New Project** 화면에서 `Root Directory`를 `./` 그대로 두고 **Deploy**합니다.
2. 별도 환경 변수가 없으면 자동으로 안전한 `BROKER_MODE=paper`(가상 시뮬레이션)로 동작합니다.
3. 키움 모의투자(`mockapi.kiwoom.com`)를 연결하려면 Vercel **Environment Variables**에 아래 값을 추가하세요:
   - `BROKER_MODE=kiwoom`
   - `KIWOOM_ENV=mock`
   - `LIVE_TRADING_ENABLED=false`
   - `KIWOOM_APP_KEY=<모의투자 앱키>`
   - `KIWOOM_SECRET_KEY=<모의투자 시크릿키>`
   - `KIWOOM_ACCOUNT_NO=<계좌번호>`
   - (외부 공개 시 권장) `API_AUTH_TOKEN=<강력한_토큰>` 및 `NEXT_PUBLIC_API_TOKEN=<동일_토큰>`

---

## 프로젝트 문서 (ECC 산출물)

- [Acceptance Brief](docs/acceptance-brief.md)
- [System Architecture](docs/architecture.md)
- [Architecture Decision Records](docs/adr/README.md)
- [TDD & Verification Evidence Report](docs/tdd/mvp-evidence.tdd.md)
