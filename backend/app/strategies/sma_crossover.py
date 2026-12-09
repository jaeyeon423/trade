"""Simple Moving Average (SMA) Golden/Dead Crossover strategy."""

from __future__ import annotations

import pandas as pd

from app.strategies.base import BaseStrategy
from app.strategies.indicators import compute_sma


class SmaCrossoverStrategy(BaseStrategy):
    name = "sma_crossover"

    def __init__(self, short_window: int = 5, long_window: int = 20) -> None:
        if short_window >= long_window:
            raise ValueError("short_window must be strictly less than long_window")
        self.short_window = short_window
        self.long_window = long_window

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals = pd.Series(0, index=df.index, dtype=int)
        if len(df) < self.long_window + 1:
            return signals

        close = df["close"].astype(float)
        short_ma = compute_sma(close, self.short_window)
        long_ma = compute_sma(close, self.long_window)

        prev_short = short_ma.shift(1)
        prev_long = long_ma.shift(1)

        golden_cross = (prev_short <= prev_long) & (short_ma > long_ma)
        dead_cross = (prev_short >= prev_long) & (short_ma < long_ma)

        signals = signals.mask(golden_cross, 1).mask(dead_cross, -1)
        return signals.fillna(0).astype(int)
