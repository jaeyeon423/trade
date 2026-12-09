# ADR-0001: Kiwoom REST/WebSocket Adapter with Dual-Flag Live Safety Lock

**Date**: 2026-12-09
**Status**: accepted
**Deciders**: System Owner, ECC Architect

## Context

Kiwoom Securities now provides a cross-platform REST and WebSocket API (`openapi.kiwoom.com` and `mockapi.kiwoom.com`) that runs natively on macOS/Linux without legacy Windows OCX controls. However, automated trading bugs or misconfigured environment variables can accidentally transmit real-money orders if production endpoints are enabled by default or by a single boolean flag.

## Decision

We implement a unified `BrokerClient` interface with a default `PaperBroker` for deterministic offline simulation and a `KiwoomRestClient` / `KiwoomWebSocketClient` adapter for Kiwoom REST/WS TRs. Requests to the live Kiwoom host (`https://api.kiwoom.com`) are rejected with `LiveTradingDisabledError` unless BOTH `KIWOOM_ENV=live` AND `LIVE_TRADING_ENABLED=true` are explicitly configured, and all Kiwoom REST calls pass through a 5-req/s `AsyncTokenBucketLimiter`.

## Alternatives Considered

### Alternative 1: Legacy Kiwoom OpenAPI+ (OCX / 32-bit COM)
- **Pros**: Historically documented in older Korean quant blogs.
- **Cons**: Windows-only 32-bit COM dependency; cannot run natively on macOS or containers.
- **Why not**: Incompatible with the host OS (macOS) and modern async FastAPI backend.

### Alternative 2: Single `KIWOOM_ENV=live` Switch Without Explicit Safety Gate
- **Pros**: Fewer environment variables.
- **Cons**: A single copy-paste mistake in `.env` could immediately send live market orders.
- **Why not**: Violates defense-in-depth requirements for automated financial execution.

## Consequences

### Positive
- Safe local development and automated TDD on macOS without real capital risk.
- Identical domain contracts (`OrderRequest`, `AccountSummary`, `Candle`) across paper, mock, and live execution.

### Negative
- Requires managing two environment flags before enabling live trading.

### Risks
- Kiwoom TR schema variations across API updates: mitigated by isolating TR serialization in `kiwoom_rest.py` and verifying with `httpx.MockTransport` contract tests.
