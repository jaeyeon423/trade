"""RSI Mean Reversion strategy."""

from __future__ import annotations

import pandas as pd

from app.strategies.base import BaseStrategy
from app.strategies.indicators import compute_rsi


class RsiMeanReversionStrategy(BaseStrategy):
    name = "rsi_mean_reversion"

    def __init__(
        self,
        period: int = 14,
        oversold: float = 30.0,
        overbought: float = 70.0,
    ) -> None:
        if oversold >= overbought:
            raise ValueError("oversold threshold must be less than overbought threshold")
        self.period = period
        self.oversold = oversold
        self.overbought = overbought

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        signals = pd.Series(0, index=df.index, dtype=int)
        if len(df) < self.period + 2:
            return signals

        rsi = compute_rsi(df["close"], self.period)
        prev_rsi = rsi.shift(1)

        # Single-edge mean reversion: buy on oversold recovery, sell on overbought entry
        buy_cond = (prev_rsi <= self.oversold) & (rsi > self.oversold)
        sell_cond = (prev_rsi < self.overbought) & (rsi >= self.overbought)

        signals = signals.mask(buy_cond, 1).mask(sell_cond, -1)
        return signals.fillna(0).astype(int)
