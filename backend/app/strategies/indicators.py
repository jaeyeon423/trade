"""Pure Pandas/NumPy technical indicators (no external C-library bindings)."""

from __future__ import annotations

import numpy as np
import pandas as pd


def compute_sma(series: pd.Series, window: int) -> pd.Series:
    if window <= 0:
        raise ValueError("window must be positive")
    return series.astype(float).rolling(window=window, min_periods=window).mean()


def compute_ema(series: pd.Series, span: int) -> pd.Series:
    if span <= 0:
        raise ValueError("span must be positive")
    return series.astype(float).ewm(span=span, adjust=False).mean()


def compute_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    if period <= 0:
        raise ValueError("period must be positive")
    close = series.astype(float)
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # Where avg_loss == 0 and avg_gain > 0, RSI is 100; where both 0, RSI is 50
    both_zero = (avg_gain == 0.0) & (avg_loss == 0.0)
    only_gain = (avg_loss == 0.0) & (avg_gain > 0.0)
    rsi = rsi.mask(only_gain, 100.0).mask(both_zero, 50.0)
    return rsi


def compute_bollinger_bands(
    series: pd.Series, window: int = 20, num_std: float = 2.0
) -> tuple[pd.Series, pd.Series, pd.Series]:
    if window <= 0 or num_std <= 0:
        raise ValueError("window and num_std must be positive")
    close = series.astype(float)
    mid = compute_sma(close, window)
    std = close.rolling(window=window, min_periods=window).std(ddof=0)
    upper = mid + num_std * std
    lower = mid - num_std * std
    return upper, mid, lower


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Compute Wilder Average True Range (ATR) using high, low, and close."""
    if period <= 0:
        raise ValueError("period must be positive")
    required = {"high", "low", "close"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"DataFrame missing required ATR columns: {sorted(missing)}")

    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev_close = close.shift(1)

    tr_components = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    )
    true_range = tr_components.max(axis=1)
    return true_range.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()


def compute_noise_ratio(df: pd.DataFrame, window: int = 20) -> pd.Series:
    """Compute rolling candlestick noise ratio (1 - |close - open| / (high - low))."""
    if window <= 0:
        raise ValueError("window must be positive")
    required = {"open", "high", "low", "close"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"DataFrame missing required noise ratio columns: {sorted(missing)}")

    open_p = df["open"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)

    candle_range = (high - low).replace(0.0, np.nan)
    daily_noise = 1.0 - (close - open_p).abs() / candle_range
    daily_noise = daily_noise.fillna(0.5).clip(lower=0.0, upper=1.0)
    return daily_noise.rolling(window=window, min_periods=min(window, 5)).mean()


def compute_momentum_return(series: pd.Series, window: int = 60) -> pd.Series:
    """Compute trailing lookback return over `window` bars."""
    if window <= 0:
        raise ValueError("window must be positive")
    return series.astype(float).pct_change(periods=window)
