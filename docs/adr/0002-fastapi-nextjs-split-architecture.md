# ADR-0002: Split Python FastAPI Trading Engine and Next.js Dashboard

**Date**: 2026-12-09
**Status**: accepted
**Deciders**: System Owner, ECC Architect

## Context

The trading system requires numerical/time-series computation (Pandas/NumPy indicators and backtesting), concurrent async I/O (Kiwoom REST rate limiting and WebSocket streaming), and a responsive web UI for live monitoring, manual order entry, and strategy backtesting.

## Decision

We adopt a two-tier architecture: a Python 3.13 FastAPI + Pandas backend (`backend/`) exposing `/api/v1/*` and `/ws/live`, paired with a Next.js 15 TypeScript + Tailwind CSS frontend (`frontend/`) rendering custom SVG candlestick/equity charts and trading controls. Pure Pandas/NumPy indicator functions replace C-extension TA libraries to keep installation deterministic across macOS Python 3.13 environments.

## Alternatives Considered

### Alternative 1: Python + Streamlit Monolith
- **Pros**: Faster initial prototype with zero TypeScript.
- **Cons**: Full-script rerun model causes UX flicker during sub-second WebSocket ticks and limits custom interactive order ticket workflows.
- **Why not**: User requested a full web dashboard + automated trading server with Python FastAPI and React/Next.js.

### Alternative 2: TypeScript Fullstack (Node.js Only)
- **Pros**: Single runtime language.
- **Cons**: Weaker quantitative/dataframe ecosystem compared to Pandas/NumPy for vectorized indicators and backtesting.
- **Why not**: Python FastAPI + Pandas provides cleaner quantitative modeling and testability.

## Consequences

### Positive
- Clean separation between risk-checked execution engine and presentation layer.
- Independent testing via `pytest` (backend) and `vitest` + `tsc` (frontend).

### Negative
- Requires running two dev processes (`uvicorn` and `next dev`) and maintaining typed API contracts in both languages.

### Risks
- Schema drift between Pydantic models and TypeScript interfaces: mitigated by centralizing contracts in `schemas.py` and `frontend/src/lib/types.ts` and verifying via integration tests.
