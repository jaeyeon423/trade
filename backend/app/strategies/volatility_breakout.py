"""Noise-adaptive Larry Williams Volatility Breakout swing strategy for KRX."""

from __future__ import annotations

import pandas as pd

from app.strategies.base import BaseStrategy
from app.strategies.indicators import compute_noise_ratio, compute_sma


class VolatilityBreakoutStrategy(BaseStrategy):
    """Breakout entry scaled by adaptive candlestick noise ratio with MA swing exit."""

    name = "volatility_breakout"

    def __init__(
        self,
        breakout_k: float = 0.5,
        use_noise_filter: bool = True,
        noise_window: int = 20,
        trend_ma_window: int = 20,
        exit_ma_window: int = 5,
    ) -> None:
        if not (0.1 <= breakout_k <= 1.5):
            raise ValueError("breakout_k must be between 0.1 and 1.5")
        if noise_window < 2 or trend_ma_window < 2 or exit_ma_window < 2:
            raise ValueError("Window parameters must be at least 2")
        self.breakout_k = breakout_k
        self.use_noise_filter = use_noise_filter
        self.noise_window = noise_window
        self.trend_ma_window = trend_ma_window
        self.exit_ma_window = exit_ma_window

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals = pd.Series(0, index=df.index, dtype=int)
        min_bars = max(self.trend_ma_window, self.exit_ma_window) + 2
        if len(df) < min_bars:
            return signals

        open_p = df["open"].astype(float)
        high_p = df["high"].astype(float)
        low_p = df["low"].astype(float)
        close_p = df["close"].astype(float)

        prev_range = (high_p - low_p).shift(1)
        if self.use_noise_filter:
            dynamic_k = (
                compute_noise_ratio(df, self.noise_window)
                .shift(1)
                .fillna(self.breakout_k)
                .clip(lower=0.25, upper=0.85)
            )
        else:
            dynamic_k = pd.Series(self.breakout_k, index=df.index, dtype=float)

        breakout_target = open_p + dynamic_k * prev_range
        trend_ma = compute_sma(close_p, self.trend_ma_window)
        exit_ma = compute_sma(close_p, self.exit_ma_window)

        buy_cond = (
            (close_p > breakout_target)
            & (close_p.shift(1) >= trend_ma.shift(1))
            & (prev_range > 0.0)
        )
        exit_cross = (close_p < exit_ma) & (close_p.shift(1) >= exit_ma.shift(1))
        trend_cross = (close_p < trend_ma) & (close_p.shift(1) >= trend_ma.shift(1))
        sell_cond = (exit_cross | trend_cross) & ~buy_cond

        signals = signals.mask(buy_cond, 1).mask(sell_cond, -1)
        return signals.fillna(0).astype(int)
