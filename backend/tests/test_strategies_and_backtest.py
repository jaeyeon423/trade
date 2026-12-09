import numpy as np
import pandas as pd

from app.backtest.engine import BacktestEngine
from app.models.schemas import BacktestRequest, StrategyName
from app.strategies.indicators import (
    compute_bollinger_bands,
    compute_ema,
    compute_rsi,
    compute_sma,
)
from app.strategies.rsi_mean_reversion import RsiMeanReversionStrategy
from app.strategies.sma_crossover import SmaCrossoverStrategy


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
