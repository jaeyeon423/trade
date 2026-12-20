# TDD Evidence Report: Arena v2 Principled Architecture & Zero-Thrashing Calibration

- **Date**: 2026-12-20
- **ADR**: [0003-rolling-calibration-and-orthogonal-5arm-arena.md](../adr/0003-rolling-calibration-and-orthogonal-5arm-arena.md)
- **Checkpoints**:
  - RED commit: `67ff152` (`test: add RED tests for rolling calibration, 1d/3d flow, VIX relief, and orthogonal arena`)
  - GREEN commit: `a9b85f3` (`feat: implement rolling 5-day calibration, 1d/3d flow, VIX relief, and orthogonal 5-arm arena`)

## User Journeys

1. As a quant researcher, I want factor weight rebalancing to never reward negative-alignment factors above their balanced prior when other factors are penalized, so autonomous tuning stops amplifying noise.
2. As a quant researcher, I want `adaptive_news` parameters held steady during a 5-session sample accumulation window and updated only on pooled 5-day rolling evidence, with zero persistent daily macro regime mutation.
3. As a trader, I want foreign/institutional flow scoring to blend 1-day inflections (60%) with 3-day persistence (40%), and VIX `20–25` rebound sessions to relax to `NEUTRAL`, so strong turnarounds are not deadlocked by lagged filters.
4. As a trader, I want the default intraday chase guard at `+1.5%` (with `+0.12` conviction override) so marginal `+1.96%` spikes are blocked.
5. As an experimenter, I want an orthogonal 5-arm arena where `defensive_flow` is replaced by `RSI(7)` `mean_reversion`, `adaptive_news` and `intraday_flat` share identical A/B baseline parameters, and offline `trade-status` preserves the recorded benchmark Alpha.

## RED → GREEN Evidence

- **RED command**: `cd backend && .venv/bin/pytest --tb=short -q`
  - **Result**: `11 failed, 68 passed in 8.48s` (exit code 1)
  - All 11 failures targeted the exact new/updated contracts across `test_arena.py` (5), `test_experiment_manager.py` (2), `test_market_intel.py` (2), and `test_post_mortem.py` (2).
- **GREEN command**: `cd backend && .venv/bin/pytest --cov=app --cov-report=term-missing -q`
  - **Result**: `81 passed` (after ECC `python-reviewer` fixes: IEEE-754 `>= 0.005` threshold, Tier 2b least-negative sorting, `historical_post_mortems` date dedup, symmetric 1d/3d flow block, rolling `root_causes` wording, and `min_samples` guard), **TOTAL coverage 87%** (`post_mortem.py` **91%**, `market_intel/service.py` **90%**, `arena.py` **88%**, `models.py` **100%**).
- **Lint command**: `cd backend && .venv/bin/ruff check .`
  - **Result**: `All checks passed!`

## Test Specification

| # | Guarantee | Test Target | Type | Result |
|---|-----------|-------------|------|--------|
| 1 | `_rebalance_factor_weights` never rewards negative-alignment factors above prior and preserves exact `sum == 1.00` | `test_post_mortem.py::test_rebalance_never_rewards_negative_alignment_factor_above_prior` | unit | PASS |
| 2 | Negative residuals still distribute evenly round-robin across underperforming factors | `test_post_mortem.py::test_rebalance_factor_weights_distributes_residuals_round_robin` | unit | PASS |
| 3 | Default 5-day cadence holds weights Days 1–4 and calibrates on Day 5 rolling pool | `test_post_mortem.py::test_post_mortem_holds_parameters_during_5_day_window_and_calibrates_on_day_5` | unit | PASS |
| 4 | 1d/3d blended flow scores `+0.16` on 1d dual-buy flip; 1d inst buy prevents hard block | `test_market_intel.py::test_investor_flow_score_blends_1d_inflection_and_3d_persistence` | unit/integration | PASS |
| 5 | VIX `20–25` with falling VIX + strong SOX/NASDAQ rebound relaxes to `NEUTRAL` (`1.0x`); `VIX >= 25` and flat tape stay `CAUTION` | `test_market_intel.py::test_vix_20_to_25_rebound_relief_classifies_neutral` | unit/integration | PASS |
| 6 | Daily `RISK_OFF` does not persist threshold/stop mutations; `DEFENSE_TIGHTEN` fires once; Day 5 sets `last_calibration_date` | `test_experiment_manager.py::test_auto_tune_relaxes_threshold_on_neutral_and_avoids_defense_runaway` | integration | PASS |
| 7 | Default `+1.5%` chase guard blocks `+1.96%` marginal spike and passes high conviction (`>= thr + 0.12`) | `test_experiment_manager.py::test_intraday_chase_guard_default_blocks_1_96_pct_spike` | integration | PASS |
| 8 | Orthogonal 5-arm arena preset configures `mean_reversion` (`RSI(7) 35/68`) and clean A/B parity between `adaptive_news` & `intraday_flat` | `test_arena.py::test_arena_technical_arms_bypass_risk_off_and_single_arm_run_preserves_unified_state` | integration | PASS |
| 9 | `mean_reversion` buys oversold recovery below `SMA20` in `NEUTRAL`, blocks in `RISK_OFF`, and renders `RSI(7)` in CLI detail | `test_arena.py::test_arena_mean_reversion_arm_buys_oversold_recovery_and_respects_risk_off` | integration | PASS |
| 10 | Offline `trade-status` preserves last recorded `benchmark_cum_return_pct` for Alpha | `test_arena.py::test_arena_offline_summary_preserves_recorded_benchmark_alpha` | unit/integration | PASS |

## Live Migration Check (`experiments/mock-30d/`, gitignored)

- Rollback backup saved at `experiments/mock-30d/backups/pre-v2-20261220/`.
- Verified via `./trade-status --no-color`, `--arm mean_reversion`, and `--arm adaptive_news`:
  - Total equity: `496,209,172 KRW` (seed `500,000,000 KRW`, cash `449,413,672 KRW` / `90.6%`)
  - Alpha: `+2.42%p`, MDD: `-0.83%`, realized `-3,118,824 KRW`, unrealized `-648,000 KRW`, fees `204,928 KRW`
  - All 3 open positions preserved intact (`dual_momentum` 068270 117주, `adaptive_news` 000660 8주, `volatility_breakout` 000660 10주).
  - `adaptive_news` `state.last_calibration_date = "2026-12-18"` with reset prior `0.35 / 0.25 / 0.20 / 0.20` and `news_buy_threshold = 0.18`.

## Coverage Notes

- Overall backend coverage: `87%` (target `>= 80%`).
- `models.py`: `100%`, `market_intel/service.py`: `90%`, `post_mortem.py`: `89%`, `arena.py`: `88%`, `cli_summary.py`: `88%`, `manager.py`: `82%`, `kiwoom_rest.py`: `80%`.
- No live orders placed; no Sunday `2026-12-20` report generated. Next natural run is Monday `2026-12-21 08:30 KST`.
