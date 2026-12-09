# TDD & Verification Evidence Report — Kiwoom Stock Auto-Trading MVP

## 1. Source Plan & Acceptance Brief

- Acceptance Brief: [docs/acceptance-brief.md](../acceptance-brief.md) (`AC-001` through `AC-008`)
- Architecture & ADRs: [docs/architecture.md](../architecture.md), [ADR-0001](../adr/0001-kiwoom-rest-adapter-and-safety-lock.md), [ADR-0002](../adr/0002-fastapi-nextjs-split-architecture.md)
- Story Ledger: `.stories/` (`kiwoom-auto-trader-1` through `kiwoom-auto-trader-4`, all `done`, `drift: []`)

## 2. RED / GREEN Checkpoints

| Story | RED Commit | GREEN Commit | Summary |
| --- | --- | --- | --- |
| `kiwoom-auto-trader-1` | `c7288c8` | `bac9267` | Kiwoom OAuth/TR REST/WS adapter, 5 RPS limiter, dual-flag live lock, PaperBroker |
| `kiwoom-auto-trader-2` | `3c14cc7` | `7a477f7` | Pre-trade `RiskManager`, Kill-Switch, SMA/RSI strategies, KRX `BacktestEngine` |
| `kiwoom-auto-trader-3` | `ece1221` | `a103bc5` | FastAPI `/api/v1/*` routes, `AutoTrader` async loop, `/ws/live` hub |
| `kiwoom-auto-trader-4` | `d2d7c55` | `158fb45` | Next.js 15 TypeScript dashboard (`StatusHeader`, `AccountOverview`, `PriceChart`, `OrderPanel`, `BacktestPanel`) |

## 3. Specialist Review Findings Addressed

Three ECC review agents (`python-reviewer`, `react-reviewer`, `security-reviewer`) audited the codebase before final verification. Key fixes applied:

- **Security & Risk Integrity**:
  - Blocked caller-supplied `price` on `MARKET` orders in `OrderRequest` and forced `RiskManager.validate_order()` to value `MARKET` orders strictly at trusted market `reference_price`.
  - Added `AppContainer.order_lock` (`asyncio.Lock`) across manual orders, `AutoTrader`, and `toggle_kill_switch` with atomic `client_order_id` reservation before `place_order()`.
  - Froze `Settings`, converted keys to `SecretStr`, enforced dual-flag live checks inside `kiwoom_base_url` / `kiwoom_ws_url` / `KiwoomWebSocketClient` / `KiwoomRestClient`, and added optional `API_AUTH_TOKEN` Bearer authentication + WebSocket `Origin` check.
- **Kiwoom Protocol & Quant Precision**:
  - Added `asyncio.Lock` token guard, KST (`Asia/Seoul`) `expires_dt` parsing, HTTP 401 token refresh/retry, `tot_evlt_amt == 0` equity fallback, and FIFO sliding-window pacing in `AsyncTokenBucketLimiter`.
  - Eliminated `RsiMeanReversionStrategy` double-trigger, validated DataFrame columns/prices in `BacktestEngine`, and liquidated final-bar open positions cleanly for consistent trade stats.
- **Frontend Reliability & Accessibility**:
  - Separated persistent WebSocket lifecycle (handling `CONNECTING` cleanup and exponential backoff reconnect) from symbol-scoped `AbortController` chart fetches.
  - Prevented live WS ticks from overwriting user-edited `OrderPanel` inputs, added `try/catch/finally` + pending guards on header/bot/backtest actions, parsed FastAPI 422 `detail` arrays, memoized `PriceChart` SVG geometry, and added `aria-pressed` / `aria-current` / `role="alert"` / keyboard-focusable holding buttons.

## 4. Test & Verification Results (Post-Final Edit)

| Check | Command | Result |
| --- | --- | --- |
| Backend Lint | `backend/.venv/bin/ruff check backend` | PASS (`All checks passed!`) |
| Backend Tests & Coverage | `backend/.venv/bin/pytest backend/tests --cov=backend/app --cov-report=term-missing --cov-fail-under=80` | PASS (`21 passed`, `83.02%` coverage) |
| Frontend Unit/Component Tests | `npm --prefix frontend test` | PASS (`6 passed` in `src/__tests__/dashboard.test.tsx`) |
| Frontend Production Build | `npm --prefix frontend run build` | PASS (4/4 static pages generated) |
| Frontend Type Check | `npm --prefix frontend run typecheck` | PASS (`tsc --noEmit`, 0 errors) |
| Security & Hygiene Scan | `grep` scan on `frontend/src` & `backend/app` | PASS (0 `console.*`, 0 hardcoded secrets) |
| Story Ledger & E2E Smoke | `ledger.js status` + FastAPI/WS smoke script | PASS (4/4 `done`, `drift: []`, `E2E_SMOKE_OK`) |

## 5. Verification Report

```text
VERIFICATION REPORT
==================

Build:     PASS (next build: 4/4 static pages)
Types:     PASS (tsc --noEmit: 0 errors)
Lint:      PASS (ruff check: 0 errors)
Tests:     PASS (backend 21/21 passed, 83.02% coverage; frontend 6/6 passed)
Security:  PASS (0 console.log, 0 hardcoded secrets, dual-flag live lock verified)
Diff:      Clean workspace with .env / .venv / node_modules / .next gitignored

Overall:   READY
Target:    NOT PERFORMED (external live/mock Kiwoom credentials not connected in local test run; verified via MockTransport + PaperBroker)
Next permitted step: Configure backend/.env with Kiwoom mockapi keys (KIWOOM_ENV=mock) and run local Uvicorn + Next.js dev servers
```
