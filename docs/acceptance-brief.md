# Acceptance Brief: Kiwoom REST API Stock Auto-Trading & Backtesting Platform

**Status:** Approved
**Revision:** 1
**Prepared for:** Trader / System Owner
**Approval required before risky work:** Yes — live trading (`https://api.kiwoom.com`) is strictly locked behind a dual-flag gate (`KIWOOM_ENV=live` and `LIVE_TRADING_ENABLED=true`).

## Revision Log

| Rev | Date | Changed criteria | Reason |
| --- | --- | --- | --- |
| 1 | 2026-12-09 | — | Initial ECC acceptance brief |

## Goal

Deliver a local-first Korean stock automated trading server, KRX backtesting engine, and Next.js monitoring dashboard integrated with Kiwoom Securities REST & WebSocket APIs (`openapi.kiwoom.com`) that defaults safely to paper/mock simulation and enforces pre-trade risk limits.

## Scope

- **In scope:**
  - Kiwoom REST (`au10001`, `kt10000`, `kt10001`, `kt10003`, `kt00018`, `ka10081`) and WebSocket (`LOGIN`, `REG`) adapter with OAuth token caching and 5 req/s rate limiting.
  - Deterministic `PaperBroker` with seeded KRX watchlist (`005930`, `000660`, `035420`, `035720`) and live tick simulation.
  - Pre-trade `RiskManager` and emergency Kill-Switch.
  - Pure Pandas quantitative strategies (SMA Crossover, RSI Mean Reversion) and KRX-cost-aware Backtest Engine (zero lookahead bias).
  - FastAPI REST + `/ws/live` WebSocket backend and Next.js TypeScript web dashboard.
- **Out of scope:**
  - Multi-user authentication, cloud deployment, options/futures/overseas markets, and unguarded live capital execution.

## Assumptions & Risk Controls

- Real Kiwoom credentials (`KIWOOM_APP_KEY`, `KIWOOM_SECRET_KEY`, `KIWOOM_ACCOUNT_NO`) are provided only at runtime via `.env` and never stored in source control or fixtures.
- When credentials are missing or `BROKER_MODE=paper`, the system operates cleanly offline using `PaperBroker` without external network calls.

## Acceptance Criteria

### AC-001: Kiwoom OAuth & TR Protocol Compliance
- **Scenario:** `KiwoomRestClient` is configured with synthetic test credentials and an `httpx.MockTransport` server.
- **Action:** Request an account summary (`kt00018`), daily chart (`ka10081`), buy/sell order (`kt10000` / `kt10001`), or cancel order (`kt10003`), including a burst of >5 concurrent calls.
- **Expected:** Client sends `POST /oauth2/token` (`grant_type=client_credentials`), caches the bearer token across calls, formats `ord_qty` and `ord_uv` as strings, sends required `api-id` and `authorization: Bearer <token>` headers, and throttles bursts to <= 5 requests/second.
- **Must not:** Re-request `/oauth2/token` on every TR call while token is fresh, or send secrets in query parameters or logs.
- **Verification:** Automated unit tests in `backend/tests/test_kiwoom_broker.py`.
- **Priority:** Required

### AC-002: Live-Trading Safety Lock & Paper Fallback
- **Scenario:** System boots with default settings, `KIWOOM_ENV=mock`, or `KIWOOM_ENV=live` without `LIVE_TRADING_ENABLED=true`.
- **Action:** Initialize settings/broker client or attempt to target `https://api.kiwoom.com`.
- **Expected:** Default config selects `BROKER_MODE=paper`; `KIWOOM_ENV=mock` targets `https://mockapi.kiwoom.com`; targeting `live` without `LIVE_TRADING_ENABLED=true` raises `LiveTradingDisabledError`.
- **Must not:** Silently route orders to `https://api.kiwoom.com` under any default or single-flag configuration.
- **Verification:** Automated unit tests in `backend/tests/test_kiwoom_broker.py`.
- **Priority:** Required

### AC-003: Pre-Trade Risk Guard & Emergency Kill-Switch
- **Scenario:** An account has configured `max_single_order_krw`, `max_position_weight_pct`, `max_daily_loss_pct`, and an active `RiskManager`.
- **Action:** Submit manual or bot-generated orders violating limits, duplicate `client_order_id`, invalid KRX symbol, or engage Kill-Switch.
- **Expected:** Violations are rejected with explicit error messages before reaching the broker; engaging Kill-Switch stops the auto-bot immediately and blocks new buy/sell orders (`403`), while still permitting order cancellation (`kt10003`).
- **Must not:** Mutate broker cash or positions on rejected orders.
- **Verification:** Automated unit & API integration tests in `backend/tests/test_risk_manager.py` and `backend/tests/test_api_and_bot.py`.
- **Priority:** Required

### AC-004: Real-Time WebSocket & Chart Pipeline
- **Scenario:** Clients subscribe to Kiwoom WebSocket packets or connect to FastAPI `/ws/live`.
- **Action:** Build Kiwoom `LOGIN` and `REG` packets (`0B`, `0D`), parse raw tick payloads, and connect a dashboard WebSocket client to `/ws/live`.
- **Expected:** `REG` rejects >200 symbols (`ValueError`), raw ticks normalize into `QuoteTick`, and `/ws/live` emits an initial `snapshot` containing quotes, account summary, bot status, and kill-switch state.
- **Must not:** Leak background tasks or open WebSocket connections on shutdown.
- **Verification:** Automated unit & integration tests in `backend/tests/test_kiwoom_broker.py` and `backend/tests/test_api_and_bot.py`.
- **Priority:** Required

### AC-005: Quant Strategies & KRX Backtest Engine
- **Scenario:** Historical daily OHLCV DataFrame (with at least 60 bars) is passed to `SmaCrossoverStrategy`, `RsiMeanReversionStrategy`, and `BacktestEngine`.
- **Action:** Run strategy signal generation and execute backtest simulation with KRX fees/taxes (`0.015%` commission each side, `0.15%` sell tax, `5` bps slippage).
- **Expected:** Signal at bar `t` executes at bar `t+1` open (no lookahead bias); result includes `total_return_pct`, `cagr_pct`, `max_drawdown_pct` (>= 0), `sharpe_ratio`, `win_rate_pct`, `total_trades`, `equity_curve`, and `trades`; higher fees strictly reduce final equity when trades occur.
- **Must not:** Use future bar prices in signal generation or entry execution.
- **Verification:** Automated unit tests in `backend/tests/test_strategies_and_backtest.py`.
- **Priority:** Required

### AC-006: Automated Trading Engine
- **Scenario:** User starts the automated trading engine on a watchlist (`["005930"]`) with a chosen strategy and `order_qty`.
- **Action:** Call `POST /api/v1/bot/start`, `POST /api/v1/bot/evaluate-once`, `GET /api/v1/bot/status`, and `POST /api/v1/bot/stop`.
- **Expected:** Bot evaluates latest candles, routes any non-HOLD signals through `RiskManager` -> `BrokerClient`, records structured evaluation logs, and stops cleanly on `stop` or Kill-Switch activation.
- **Must not:** Bypass `RiskManager` or crash on individual symbol fetch failure.
- **Verification:** Automated integration tests in `backend/tests/test_api_and_bot.py`.
- **Priority:** Required

### AC-007: Next.js Web Trading Dashboard & Backtesting UI
- **Scenario:** User opens the Next.js web dashboard (`/`).
- **Action:** Inspect status header, account holdings, candlestick + SMA chart, submit manual order ticket, toggle auto-bot or Kill-Switch, and run a strategy backtest.
- **Expected:** Mode badge, Kill-Switch toggle, Account/Positions cards, SVG candlestick/SMA chart, 6-digit KRX symbol validation in `OrderPanel`, and `BacktestPanel` KPIs/equity curve render cleanly with zero TypeScript errors.
- **Must not:** Submit malformed KRX codes or contain any `console.log` statements.
- **Verification:** Vitest + React Testing Library tests, `tsc --noEmit`, and `next build`.
- **Priority:** Required

### AC-008: Secrets & Code Quality Hygiene
- **Scenario:** Pre-completion verification across `backend/` and `frontend/`.
- **Action:** Run `pytest --cov` (>= 80%), `ruff check`, `tsc --noEmit`, `vitest run`, `next build`, and secret/`console.log` scans.
- **Expected:** All checks pass, `.env` and build artifacts are excluded by `.gitignore`, and `.stories/` ledger shows zero drift.
- **Must not:** Commit secrets, API keys, or unverified test claims.
- **Verification:** ECC 6-phase Verification Loop (`docs/tdd/mvp-evidence.tdd.md`).
- **Priority:** Required
