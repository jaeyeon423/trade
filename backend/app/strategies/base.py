"""Abstract base class for quantitative trading strategies."""

from __future__ import annotations

from abc import ABC, abstractmethod

import pandas as pd


class BaseStrategy(ABC):
    """Emits discrete bar-by-bar signals: 1 (BUY), -1 (SELL), 0 (HOLD)."""

    name: str

    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        """Return integer Series indexed like df with values in {-1, 0, 1}."""
