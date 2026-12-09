# Story: Pre-Trade Risk Guard, Kill-Switch, and Strategy/Backtest Engine

**ID:** kiwoom-auto-trader-2
**Epic:** kiwoom-auto-trader
**Sprint:** 1
**Status:** done
**Points:** 3

## Context

Protects capital before execution and evaluates quantitative strategies with KRX-realistic backtesting.

## Acceptance Criteria

- [x] AC-003: RiskManager validates 6-digit symbol, max order KRW, max position weight %, max daily loss %, idempotency, and Kill-Switch
- [x] AC-005: Pure Pandas SMA Crossover & RSI Mean Reversion strategies emit signals without lookahead bias
- [x] AC-005: BacktestEngine applies KRX commission (0.015%), sell tax (0.15%), and slippage bps

## Definition of Done

- [x] Tests written first cover the acceptance criteria
- [x] Code review and verification loop passed
- [x] Code merged to main
