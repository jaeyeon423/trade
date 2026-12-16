import numpy as np
import pandas as pd
import pytest

from app.backtest.engine import BacktestEngine
from app.models.schemas import (
    BacktestRequest,
    StrategyCompareRequest,
    StrategyName,
    WalkForwardRequest,
)
from app.strategies.dual_momentum import DualMomentumStrategy
from app.strategies.indicators import (
    compute_atr,
    compute_bollinger_bands,
    compute_ema,
    compute_momentum_return,
    compute_noise_ratio,
    compute_rsi,
    compute_sma,
)
from app.strategies.rsi_mean_reversion import RsiMeanReversionStrategy
from app.strategies.sma_crossover import SmaCrossoverStrategy
from app.strategies.volatility_breakout import VolatilityBreakoutStrategy


def _make_wave_df(n: int = 120) -> pd.DataFrame:
    dates = pd.bdate_range("2026-01-01", periods=n).strftime("%Y-%m-%d")
    x = np.linspace(0, 6 * np.pi, n)
    close = 70_000.0 + 7_000.0 * np.sin(x) + np.linspace(0, 3_000.0, n)
    open_p = np.roll(close, 1)
    open_p[0] = close[0]
    high = np.maximum(open_p, close) * 1.01
    low = np.minimum(open_p, close) * 0.99
    return pd.DataFrame(
        {
            "date": dates,
            "open": open_p,
            "high": high,
            "low": low,
            "close": close,
            "volume": np.full(n, 1_000_000, dtype=int),
        }
    )


def test_indicators_compute_expected_shapes_and_bounds() -> None:
    df = _make_wave_df(80)
    sma20 = compute_sma(df["close"], 20)
    ema12 = compute_ema(df["close"], 12)
    rsi14 = compute_rsi(df["close"], 14)
    upper, mid, lower = compute_bollinger_bands(df["close"], 20, 2.0)

    assert len(sma20) == 80
    assert sma20.isna().sum() == 19
    assert len(ema12) == 80
    valid_rsi = rsi14.dropna()
    assert ((valid_rsi >= 0.0) & (valid_rsi <= 100.0)).all()
    assert (upper.dropna() >= mid.dropna()).all()
    assert (mid.dropna() >= lower.dropna()).all()


def test_sma_crossover_and_rsi_strategies_emit_valid_signals() -> None:
    df = _make_wave_df(120)

    sma_strategy = SmaCrossoverStrategy(short_window=5, long_window=20)
    sma_signals = sma_strategy.generate_signals(df)
    assert len(sma_signals) == len(df)
    assert set(sma_signals.unique()).issubset({-1, 0, 1})
    assert (sma_signals == 1).any()
    assert (sma_signals == -1).any()

    rsi_strategy = RsiMeanReversionStrategy(period=14, oversold=35.0, overbought=65.0)
    rsi_signals = rsi_strategy.generate_signals(df)
    assert len(rsi_signals) == len(df)
    assert set(rsi_signals.unique()).issubset({-1, 0, 1})
    assert (rsi_signals == 1).any()
    assert (rsi_signals == -1).any()

    # Short dataframe does not crash
    short_df = df.iloc[:3].copy()
    assert (sma_strategy.generate_signals(short_df) == 0).all()


def test_backtest_engine_krx_costs_and_zero_lookahead() -> None:
    df = _make_wave_df(140)
    engine = BacktestEngine()

    low_fee_res = engine.run(
        df=df,
        request=BacktestRequest(
            symbol="005930",
            strategy=StrategyName.SMA_CROSSOVER,
            days=140,
            initial_capital=10_000_000.0,
            short_window=5,
            long_window=20,
            commission_rate=0.0,
            sell_tax_rate=0.0,
            slippage_bps=0.0,
        ),
    )
    krx_fee_res = engine.run(
        df=df,
        request=BacktestRequest(
            symbol="005930",
            strategy=StrategyName.SMA_CROSSOVER,
            days=140,
            initial_capital=10_000_000.0,
            short_window=5,
            long_window=20,
            commission_rate=0.00015,
            sell_tax_rate=0.0015,
            slippage_bps=5.0,
        ),
    )

    assert krx_fee_res.total_trades >= 1
    assert len(krx_fee_res.equity_curve) == len(df)
    assert krx_fee_res.max_drawdown_pct >= 0.0
    assert krx_fee_res.final_equity < low_fee_res.final_equity

    # Verify flat series produces zero trades and unchanged capital
    flat_df = pd.DataFrame(
        {
            "date": pd.bdate_range("2026-01-01", periods=50).strftime("%Y-%m-%d"),
            "open": np.full(50, 50_000.0),
            "high": np.full(50, 50_000.0),
            "low": np.full(50, 50_000.0),
            "close": np.full(50, 50_000.0),
            "volume": np.full(50, 100_000, dtype=int),
        }
    )
    flat_res = engine.run(
        df=flat_df,
        request=BacktestRequest(
            symbol="005930",
            strategy=StrategyName.SMA_CROSSOVER,
            days=50,
            initial_capital=10_000_000.0,
        ),
    )
    assert flat_res.total_trades == 0
    assert flat_res.final_equity == 10_000_000.0


def test_quant_indicators_and_new_strategies() -> None:
    df = _make_wave_df(220)
    atr = compute_atr(df, 14)
    noise = compute_noise_ratio(df, 20)
    mom = compute_momentum_return(df["close"], 20)

    assert len(atr) == len(df)
    assert (atr.dropna() > 0).all()
    valid_noise = noise.dropna()
    assert ((valid_noise >= 0.0) & (valid_noise <= 1.0)).all()
    assert mom.isna().sum() == 20

    # Zero-range flat candle fills noise ratio cleanly
    flat = df.iloc[:25].copy()
    flat["open"] = 50_000.0
    flat["high"] = 50_000.0
    flat["low"] = 50_000.0
    flat["close"] = 50_000.0
    assert (compute_noise_ratio(flat, 10).dropna() == 0.5).all()

    # Dedicated uptrend + breakout + breakdown test for VolatilityBreakoutStrategy
    up_close = np.linspace(50_000.0, 60_000.0, 45)
    vb_df = pd.DataFrame(
        {
            "date": pd.bdate_range("2026-01-01", periods=45).strftime("%Y-%m-%d"),
            "open": up_close * 0.998,
            "high": up_close * 1.005,
            "low": up_close * 0.995,
            "close": up_close,
            "volume": np.full(45, 500_000, dtype=int),
        }
    )
    vb_df.loc[30, "open"] = float(vb_df.loc[29, "close"])
    vb_df.loc[30, "close"] = float(vb_df.loc[30, "open"]) * 1.04
    vb_df.loc[30, "high"] = float(vb_df.loc[30, "close"]) * 1.005
    vb_df.loc[38, "close"] = float(vb_df.loc[37, "close"]) * 0.90
    vb_df.loc[38, "low"] = float(vb_df.loc[38, "close"]) * 0.99

    vb = VolatilityBreakoutStrategy(breakout_k=0.45, use_noise_filter=True)
    vb_signals = vb.generate_signals(vb_df)
    assert len(vb_signals) == len(vb_df)
    assert set(vb_signals.unique()).issubset({-1, 0, 1})
    assert (vb_signals == 1).any()
    assert (vb_signals == -1).any()

    dm = DualMomentumStrategy(
        momentum_window=20,
        trend_ma_window=20,
        short_window=5,
        long_window=15,
    )
    dm_signals = dm.generate_signals(df)
    assert len(dm_signals) == len(df)
    assert set(dm_signals.unique()).issubset({-1, 0, 1})
    assert (dm_signals == 1).any()

    assert (vb.generate_signals(df.iloc[:10]) == 0).all()
    assert (dm.generate_signals(df.iloc[:10]) == 0).all()


def test_atr_stop_loss_regime_filter_and_volatility_sizing() -> None:
    # Build sharp rally followed by crash so unprotected SMA holds too long while ATR stops cut loss
    n = 90
    dates = pd.bdate_range("2026-01-01", periods=n).strftime("%Y-%m-%d")
    prices = np.concatenate(
        [
            np.full(25, 50_000.0),
            np.linspace(50_500.0, 68_000.0, 25),
            np.linspace(67_000.0, 35_000.0, 40),
        ]
    )
    crash_df = pd.DataFrame(
        {
            "date": dates,
            "open": prices,
            "high": prices * 1.01,
            "low": prices * 0.99,
            "close": prices,
            "volume": np.full(n, 500_000, dtype=int),
        }
    )
    engine = BacktestEngine()
    unprotected = engine.run(
        crash_df,
        BacktestRequest(
            symbol="005930",
            strategy=StrategyName.SMA_CROSSOVER,
            days=n,
            initial_capital=10_000_000.0,
            short_window=5,
            long_window=20,
            stop_loss_atr_mult=0.0,
            trailing_stop_atr_mult=0.0,
        ),
    )
    protected = engine.run(
        crash_df,
        BacktestRequest(
            symbol="005930",
            strategy=StrategyName.SMA_CROSSOVER,
            days=n,
            initial_capital=10_000_000.0,
            short_window=5,
            long_window=20,
            stop_loss_atr_mult=1.5,
            trailing_stop_atr_mult=2.0,
            target_volatility_pct=15.0,
        ),
    )
    assert protected.stopped_out_trades >= 1
    assert any(t.exit_reason in {"STOP_LOSS", "TRAILING_STOP"} for t in protected.trades)
    assert protected.max_drawdown_pct < unprotected.max_drawdown_pct
    assert len(protected.equity_curve) == n
    assert protected.equity_curve[-1].benchmark_equity is not None

    # Monotonic downtrend with use_regime_filter=True suppresses all RSI oversold buys
    wave_adj = 1_500.0 * np.sin(np.linspace(0, 8 * np.pi, 80))
    down_prices = np.linspace(100_000.0, 45_000.0, 80) + wave_adj
    down_df = pd.DataFrame(
        {
            "date": pd.bdate_range("2026-01-01", periods=80).strftime("%Y-%m-%d"),
            "open": down_prices,
            "high": down_prices * 1.01,
            "low": down_prices * 0.99,
            "close": down_prices,
            "volume": np.full(80, 300_000, dtype=int),
        }
    )
    filtered_res = engine.run(
        down_df,
        BacktestRequest(
            symbol="005930",
            strategy=StrategyName.RSI_MEAN_REVERSION,
            days=80,
            initial_capital=10_000_000.0,
            trend_ma_window=20,
            use_regime_filter=True,
        ),
    )
    assert filtered_res.total_trades == 0


def test_walk_forward_and_strategy_comparison() -> None:
    df = _make_wave_df(240)
    engine = BacktestEngine()

    wf = engine.run_walk_forward(
        df,
        WalkForwardRequest(
            symbol="005930",
            strategy=StrategyName.VOLATILITY_BREAKOUT,
            days=240,
            n_splits=3,
            stop_loss_atr_mult=2.0,
            trailing_stop_atr_mult=2.5,
        ),
    )
    assert len(wf.folds) == 3
    assert wf.overfit_risk in {"LOW", "MODERATE", "HIGH"}
    assert len(wf.verdict_summary) > 10

    with pytest.raises(ValueError, match="90"):
        engine.run_walk_forward(
            df.iloc[:60],
            WalkForwardRequest(symbol="005930", strategy=StrategyName.SMA_CROSSOVER, days=60),
        )

    cmp = engine.compare_strategies(
        df,
        StrategyCompareRequest(
            symbol="005930",
            days=240,
            use_regime_filter=True,
            stop_loss_atr_mult=2.0,
            trailing_stop_atr_mult=2.5,
            target_volatility_pct=15.0,
        ),
    )
    assert len(cmp.entries) == 4
    assert cmp.recommended_strategy == cmp.entries[0].strategy
    assert cmp.entries[0].score >= cmp.entries[-1].score


def test_dual_momentum_emits_persistent_state_signal_and_vb_uses_trend_ma_window() -> None:
    from app.backtest.engine import create_strategy
    from app.strategies.volatility_breakout import VolatilityBreakoutStrategy

    # Persistent bull regime should keep emitting 1 rather than only on single crossover bar
    n = 75
    dates = pd.bdate_range("2026-01-01", periods=n).strftime("%Y-%m-%d")
    close = np.linspace(50_000.0, 90_000.0, n)
    bull_df = pd.DataFrame(
        {
            "date": dates,
            "open": close * 0.995,
            "high": close * 1.005,
            "low": close * 0.99,
            "close": close,
            "volume": np.full(n, 300_000, dtype=int),
        }
    )
    dm = DualMomentumStrategy(
        momentum_window=20,
        trend_ma_window=20,
        short_window=5,
        long_window=15,
    )
    sigs = dm.generate_signals(bull_df)
    assert int(sigs.iloc[-1]) == 1
    assert int((sigs == 1).sum()) >= 5

    # VolatilityBreakout wiring must use trend_ma_window, not long_window
    strat = create_strategy(
        BacktestRequest(
            symbol="005930",
            strategy=StrategyName.VOLATILITY_BREAKOUT,
            days=120,
            short_window=5,
            long_window=20,
            trend_ma_window=45,
        )
    )
    assert isinstance(strat, VolatilityBreakoutStrategy)
    assert strat.trend_ma_window == 45
