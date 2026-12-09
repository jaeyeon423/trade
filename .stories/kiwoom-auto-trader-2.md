# Story: Pre-Trade Risk Guard, Kill-Switch, and Strategy/Backtest Engine

**ID:** kiwoom-auto-trader-2
**Epic:** kiwoom-auto-trader
**Sprint:** 1
**Status:** todo
**Points:** 3

## Context

Protects capital before execution and evaluates quantitative strategies with KRX-realistic backtesting.

## Acceptance Criteria

- [ ] AC-003: RiskManager validates 6-digit symbol, max order KRW, max position weight %, max daily loss %, idempotency, and Kill-Switch
- [ ] AC-005: Pure Pandas SMA Crossover & RSI Mean Reversion strategies emit signals without lookahead bias
- [ ] AC-005: BacktestEngine applies KRX commission (0.015%), sell tax (0.15%), and slippage bps

## Definition of Done

- [ ] Tests written first cover the acceptance criteria
- [ ] Code review and verification loop passed
- [ ] Code merged to main
