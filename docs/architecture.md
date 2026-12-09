# System Architecture: Kiwoom REST API Stock Auto-Trading System

## High-Level Component Diagram

```
+-------------------------------------------------------------------+
|                   Next.js 15 Dashboard (frontend/)                |
|  StatusHeader | AccountOverview | PriceChart | OrderPanel | Backtest
+-----------------------+--------------------------+----------------+
                        | REST /api/v1/*           | WS /ws/live
                        v                          v
+-------------------------------------------------------------------+
|                  FastAPI Trading Server (backend/app/)            |
|  api/routes.py   |   main.py (Lifespan + WS Hub + Tick Loop)      |
+--------+-------------------------+-------------------------+------+
         |                         |                         |
         v                         v                         v
+-----------------+     +--------------------+     +----------------+
| engine/         |     | risk/manager.py    |     | backtest/      |
| auto_trader.py  |---->| Kill-Switch, Limits|     | engine.py      |
| (SMA / RSI)     |     | Idempotency Guard  |     | (KRX Fee/Tax)  |
+--------+--------+     +---------+----------+     +--------+-------+
         |                        |                         |
         +------------+-----------+                         |
                      v                                     |
+------------------------------------------+                |
|        BrokerClient Abstraction          |<---------------+
|  PaperBroker  |  KiwoomRestClient        |
|  (Offline Sim)|  (5 RPS Limiter + OAuth) |
|               |  KiwoomWebSocketClient   |
+---------------+--------------------------+
                      | HTTPS / WSS (mockapi or api.kiwoom.com)
                      v
         Kiwoom Securities REST & WebSocket API
```

## Module Responsibilities

- `backend/app/config.py`: `Settings` (`pydantic-settings`) enforcing default `paper` mode and dual-flag live safety lock (`KIWOOM_ENV=live` + `LIVE_TRADING_ENABLED=true`).
- `backend/app/broker/rate_limiter.py`: `AsyncTokenBucketLimiter` capping Kiwoom REST throughput at `<= 5` requests/second.
- `backend/app/broker/kiwoom_rest.py`: OAuth token issuance (`au10001`), caching, pre-expiry refresh, and TR requests (`kt10000`, `kt10001`, `kt10003`, `kt00018`, `ka10081`).
- `backend/app/broker/kiwoom_ws.py`: Kiwoom WebSocket `LOGIN` / `REG` packet builder (max 200 symbols) and real-time tick normalizer (`0B` 체결, `0D` 호가).
- `backend/app/broker/paper_broker.py`: Deterministic offline broker with 200-day seeded OHLCV candles for core KRX tickers (`005930`, `000660`, `035420`, `035720`), order matching, position accounting, and random-walk live ticks.
- `backend/app/risk/manager.py`: Pre-trade validation (6-digit symbol, max order KRW, max position weight %, max daily loss %, `client_order_id` idempotency, Kill-Switch enforcement).
- `backend/app/strategies/`: Pure Pandas/NumPy indicators (`SMA`, `EMA`, `RSI`, `Bollinger Bands`), `SmaCrossoverStrategy`, and `RsiMeanReversionStrategy`.
- `backend/app/backtest/engine.py`: Zero-lookahead KRX backtest simulator (`t` signal -> `t+1` open fill) deducting 0.015% commission per side, 0.15% sell transaction tax, and configurable slippage bps.
- `backend/app/engine/auto_trader.py`: Async strategy evaluation loop and manual single-step evaluator routing through `RiskManager` -> `BrokerClient`.

## API Endpoints (`/api/v1`) & Live Stream (`/ws/live`)

- `GET /api/v1/health`: Service status, mode, Kiwoom env, kill-switch, and bot state.
- `GET /api/v1/symbols`: Watchlist metadata + latest price quotes.
- `GET /api/v1/account`: Cash, total equity, realized/unrealized PnL, and holdings.
- `GET /api/v1/chart/{symbol}?days=90`: OHLCV candles with `sma20`, `sma60`, `rsi14`.
- `GET /api/v1/orders` | `POST /api/v1/orders` | `POST /api/v1/orders/{order_id}/cancel`: Order audit log, risk-checked submission, and cancellation.
- `POST /api/v1/bot/start` | `POST /api/v1/bot/stop` | `GET /api/v1/bot/status` | `POST /api/v1/bot/evaluate-once`: Automated strategy engine control.
- `POST /api/v1/risk/kill-switch`: Emergency toggle stopping the bot and blocking new orders.
- `POST /api/v1/backtest`: Run strategy simulation and return KPI metrics, equity curve, and trade log.
- `WS /ws/live`: Emits `snapshot` and periodic `tick` JSON events with quotes, account summary, bot status, and kill-switch state.
