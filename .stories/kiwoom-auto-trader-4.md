# Story: Next.js Web Trading Dashboard & Backtesting UI

**ID:** kiwoom-auto-trader-4
**Epic:** kiwoom-auto-trader
**Sprint:** 1
**Status:** done
**Points:** 5

## Context

Gives the trader an interactive web terminal for monitoring positions, charts, manual/auto orders, and backtest results.

## Acceptance Criteria

- [x] AC-007: StatusHeader, AccountOverview, PriceChart (SVG candlestick + SMA), OrderPanel, and BacktestPanel implemented
- [x] AC-007: 6-digit KRX symbol validation and live `/ws/live` integration with REST fallback
- [x] AC-008: Vitest tests pass, `tsc --noEmit` exits 0, `next build` passes, zero `console.log`

## Definition of Done

- [x] Tests written first cover the acceptance criteria
- [x] Code review and verification loop passed
- [x] Code merged to main
