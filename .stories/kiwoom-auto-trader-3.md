# Story: FastAPI Server, Auto-Trader Loop, and Live WebSocket Stream

**ID:** kiwoom-auto-trader-3
**Epic:** kiwoom-auto-trader
**Sprint:** 1
**Status:** todo
**Points:** 3

## Context

Exposes REST and live WebSocket endpoints and runs the automated trading loop over RiskManager and BrokerClient.

## Acceptance Criteria

- [ ] AC-004 & AC-006: FastAPI `/api/v1/*` routes and `/ws/live` stream work with full validation
- [ ] AC-006: Auto-trader start/stop/status/evaluate-once routes signals through RiskManager
- [ ] AC-003: Kill-Switch endpoint stops running bot immediately and blocks subsequent orders

## Definition of Done

- [ ] Tests written first cover the acceptance criteria
- [ ] Code review and verification loop passed
- [ ] Code merged to main
