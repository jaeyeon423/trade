# ADR-0003: Rolling 5-Day Calibration, 1d/3d Blended Flow, VIX Relief, and Orthogonal 5-Arm Arena

- **Status**: accepted
- **Date**: 2026-12-20

## Context

Week 1 (`2026-12-14` ~ `2026-12-18`, Days 1–5) forensic review of the `mock-30d` 5-strategy arena revealed 4 structural flaws causing apparent "treading water" (`90.6%` cash, realized PnL `-3,118,824 KRW`, `+2.42%p` Alpha driven almost solely by sitting in cash):

1. **Daily 1-day noise thrashing + perverse weight rebalancing**: `adaptive_news` updated weights every session using only 8 single-day stock samples (`global` oscillated `20→18→14→18→20→22%`, threshold `0.20→0.18→0.20`). Worse, `_rebalance_factor_weights` redistributed `+0.04` freed by penalized factors (`flow`, `price`) into `news` even when `news` had negative alignment (`-0.017` on `12/17`, `-0.053` / `16.7%` hit rate on `12/18`), inflating `news_weight` `40% → 44%`.
2. **Daily macro regime mutation**: `_apply_guarded_tuning` persisted daily transient `RISK_OFF`/`CAUTION` adjustments directly into `config.json`, duplicating runtime gating in `evaluate_symbol_intel` and compounding oscillation.
3. **3-day lagged flow miss → top-chasing cycle**: Pure 3-day cumulative foreign/institutional flow blocked rebounds on `12/16`–`12/17` (SK Hynix `+1.82%`, `+4.08%`), then on `12/18 10:20` the `+2.0%` chase guard narrowly allowed a `+1.96%` spike entry (`1,248,000 KRW`), losing `-1.84%` by close. Permanent `VIX >= 20` `CAUTION` also kept size at `0.5x` even during `SOX +5.99%` / `+8.65%` sessions.
4. **Non-orthogonal, under-utilized arena arms**: `defensive_flow` generated 0 buys for 4 consecutive sessions, overlapping closely with `adaptive_news` and `intraday_flat` rather than testing a genuinely distinct market hypothesis.

## Decision

1. **Prior-aware, non-perverse rebalancing & rolling 5-day calibration (`post_mortem.py`, `manager.py`, `models.py`)**:
   - Introduce `_FACTOR_PRIOR` (`news 0.35 / flow 0.25 / global 0.20 / price 0.20`). Freed weight allocates strictly in 3 tiers: (1) positive-alignment non-penalized winners, (2) below-prior mean reversion, (3) last-resort fallback for exact `sum == 1.00`. Negative-alignment factors above prior never gain weight.
   - Default `calibration_interval_days=5`, `calibration_window_days=5` with `ExperimentState.last_calibration_date`. Between checkpoints, weights and thresholds hold steady while logging sample accumulation (`표본 누적 n/5일`). Rolling adjustments require directional hit-rate confirmation.
   - Remove daily transient macro mutation from `_apply_guarded_tuning`; keep only the drawdown circuit breaker (`DEFENSE_TIGHTEN`) and rolling calibration checkpoints.
2. **1d/3d blended investor flow & VIX rebound relief (`service.py`, `kiwoom_rest.py`)**:
   - Add `compute_investor_flow_score` blending 1-day flow inflection (`60%`) with 3-day persistence (`40%`), surfacing both windows in summaries. Only hard-block `3d dual sell` when 1-day institutional flow does not override foreign selling.
   - Allow `NEUTRAL` (`1.0x`, standard stops) when `20 <= VIX < 25`, `combined >= +0.20`, `SOX >= +1.5%` or `NASDAQ >= +0.8%`, and `VIX` 1-day change `<= +2.0%`.
   - Tighten default `max_intraday_chase_pct` from `2.0%` to `1.5%` and conviction override margin from `+0.08` to `+0.12`.
3. **Orthogonal 5-arm arena (`arena.py`)**:
   - Replace `defensive_flow` with `mean_reversion` (`RSI_MEAN_REVERSION`: `RSI(7)`, oversold `35`, overbought `68`, `use_regime_filter=False`, `use_global_intel=True`).
   - Align `adaptive_news` and `intraday_flat` on identical baseline parameters (`0.35/0.25/0.20/0.20`, `buy_threshold=0.18`, `max_intraday_chase_pct=1.5`) as a pure overnight-carry vs intraday-flat A/B test.
   - Fix offline `trade-status` Alpha fallback to reuse the latest recorded `benchmark_cum_return_pct` and render strategy-specific parameters via `_summarize_arm_params`.

## Alternatives Considered

- **Disable auto-tuning completely**: Rejected because the experiment's purpose is controlled adaptation once sufficient sample size accumulates.
- **Keep `defensive_flow` and lower thresholds further**: Rejected because it still duplicated the 4-factor `news_catalyst` family and gave no contrarian mean-reversion evidence.
- **Re-initialize the 500M KRW arena from scratch**: Rejected to preserve Week 1 live empirical records (`2026-12-14` ~ `2026-12-18`), exact equity (`496,209,172 KRW`), and open positions.

## Consequences

- Fewer, statistically meaningful parameter updates (weekly cadence instead of daily oscillation).
- Earlier detection of flow reversals and fewer forced `CAUTION` deadlocks during high-volatility rebounds.
- Five genuinely orthogonal empirical axes: (1) rolling adaptive news/flow carry, (2) identical-baseline intraday-flat A/B control, (3) `RSI(7)` oversold mean reversion, (4) volatility breakout, (5) 60-day dual momentum.
