"""Trend-filtered Dual Momentum strategy avoiding bear-market drawdowns."""

from __future__ import annotations

import pandas as pd

from app.strategies.base import BaseStrategy
from app.strategies.indicators import compute_ema, compute_momentum_return, compute_sma


class DualMomentumStrategy(BaseStrategy):
    """Combines absolute trailing momentum with trend SMA and EMA regime confirmation."""

    name = "dual_momentum"

    def __init__(
        self,
        momentum_window: int = 60,
        trend_ma_window: int = 60,
        short_window: int = 5,
        long_window: int = 20,
    ) -> None:
        if short_window >= long_window:
            raise ValueError("short_window must be strictly less than long_window")
        if (
            momentum_window < 2
            or trend_ma_window < 2
            or short_window < 2
            or long_window < 2
        ):
            raise ValueError("Window parameters must be at least 2")
        self.momentum_window = momentum_window
        self.trend_ma_window = trend_ma_window
        self.short_window = short_window
        self.long_window = long_window

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals = pd.Series(0, index=df.index, dtype=int)
        min_bars = max(self.momentum_window, self.trend_ma_window, self.long_window) + 2
        if len(df) < min_bars:
            return signals

        close_p = df["close"].astype(float)
        mom = compute_momentum_return(close_p, self.momentum_window)
        trend_ma = compute_sma(close_p, self.trend_ma_window)
        fast_ema = compute_ema(close_p, self.short_window)
        slow_ema = compute_ema(close_p, self.long_window)

        ready = mom.notna() & trend_ma.notna() & fast_ema.notna() & slow_ema.notna()
        is_bull = ready & (mom > 0.0) & (close_p > trend_ma) & (fast_ema > slow_ema)
        is_bear = ready & ((mom <= 0.0) | (close_p < trend_ma))

        prev_bull = is_bull.shift(1, fill_value=False).astype(bool)
        prev_bear = is_bear.shift(1, fill_value=True).astype(bool)

        buy_cond = is_bull & ~prev_bull
        sell_cond = is_bear & ~prev_bear & ~buy_cond

        signals = signals.mask(buy_cond, 1).mask(sell_cond, -1)
        return signals.fillna(0).astype(int)
