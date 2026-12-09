# Story: Kiwoom REST/WS Adapter, Rate Limiter, and Paper Broker

**ID:** kiwoom-auto-trader-1
**Epic:** kiwoom-auto-trader
**Sprint:** 1
**Status:** todo
**Points:** 3

## Context

Provides a safe, rate-limited Kiwoom REST/WebSocket broker adapter alongside a deterministic offline PaperBroker.

## Acceptance Criteria

- [ ] AC-001: OAuth token caching, TR calls (`kt10000`, `kt10001`, `kt10003`, `kt00018`, `ka10081`), string order qty/price, and 5 req/s rate limiter verified
- [ ] AC-002: Dual-flag live safety lock refuses `api.kiwoom.com` unless `KIWOOM_ENV=live` and `LIVE_TRADING_ENABLED=true`
- [ ] AC-004: WebSocket `LOGIN` and `REG` packet builder enforces <=200 symbols and normalizes ticks
- [ ] PaperBroker seeds KRX stocks, simulates 200-day daily candles, and executes buy/sell orders

## Definition of Done

- [ ] Tests written first cover the acceptance criteria
- [ ] Code review and verification loop passed
- [ ] Code merged to main
