# CLAUDE.md — Kiwoom Stock Auto-Trading System

## Architecture & Stack
- **Backend**: Python 3.13, FastAPI, Pydantic v2, httpx, websockets, Pandas, NumPy (`backend/`)
- **Frontend**: Next.js 15 (App Router), React 19, TypeScript, Tailwind CSS (`frontend/`)
- **Broker Integration**: Kiwoom Securities REST & WebSocket API (`openapi.kiwoom.com`) + deterministic PaperBroker fallback (`BROKER_MODE=paper`)

## Verification & Quality Commands
- Backend tests & coverage: `backend/.venv/bin/pytest backend/tests --cov=backend/app --cov-report=term-missing --cov-fail-under=80`
- Backend lint: `backend/.venv/bin/ruff check backend`
- Frontend tests: `npm --prefix frontend test`
- Frontend typecheck: `npm --prefix frontend run typecheck`
- Frontend production build: `npm --prefix frontend run build`

## Safety Invariants (Mandatory)
1. **Default Safe Mode**: Default to `BROKER_MODE=paper` and `KIWOOM_ENV=mock` (`https://mockapi.kiwoom.com`).
2. **Two-Flag Live Lock**: Never allow REST/WS requests to `https://api.kiwoom.com` unless BOTH `KIWOOM_ENV=live` AND `LIVE_TRADING_ENABLED=true`.
3. **Kiwoom Rate Limit**: Enforce `<= 5` requests/second on Kiwoom REST calls via `AsyncTokenBucketLimiter`.
4. **Pre-Trade Risk Guard & Kill-Switch**: Every manual and automated order must pass `RiskManager.validate_order()` before reaching the broker. Engaging the Kill-Switch stops the auto-bot immediately and blocks new orders while still allowing order cancellations.
5. **Secrets & Hygiene**: Never hardcode API keys/tokens; never commit `.env`; write zero `console.log` calls in `frontend/`.
