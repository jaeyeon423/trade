"""News-first, flow-confirmed, short-window adaptive strategy."""

from __future__ import annotations

import pandas as pd

from app.market_intel.models import SYMBOL_SECTOR_MAP, GlobalIntelSnapshot, InvestorFlow
from app.strategies.base import BaseStrategy
from app.strategies.indicators import compute_rsi, compute_sma


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


class NewsCatalystStrategy(BaseStrategy):
    """Combines latest per-stock news, foreign/inst flow, global macro, and 20d trend.

    In backtests (where historical RSS archives are unavailable), `generate_signals`
    evaluates only the short-term 5-20 day trend/volume baseline. In live execution,
    `evaluate_live_signal` weights real-time news & investor flow as the primary driver
    while using recent 20-day price action purely as confirmation.
    """

    name = "news_catalyst"

    def __init__(
        self,
        short_window: int = 5,
        long_window: int = 20,
        buy_threshold: float = 0.22,
        sell_threshold: float = -0.22,
        news_weight: float = 0.40,
        flow_weight: float = 0.25,
        global_weight: float = 0.20,
        price_weight: float = 0.15,
    ) -> None:
        self.short_window = max(2, short_window)
        self.long_window = max(self.short_window + 3, long_window)
        self.buy_threshold = buy_threshold
        self.sell_threshold = sell_threshold
        self.news_weight = news_weight
        self.flow_weight = flow_weight
        self.global_weight = global_weight
        self.price_weight = price_weight

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        """Emit short-window baseline signals (zero lookahead) from recent 5-20 bars."""
        if df.empty or len(df) < self.long_window + 2:
            return pd.Series(0, index=df.index, dtype=int)

        close = df["close"].astype(float)
        open_p = df["open"].astype(float)
        volume = (
            df["volume"].astype(float)
            if "volume" in df.columns
            else pd.Series(1.0, index=df.index, dtype=float)
        )

        sma_short = compute_sma(close, self.short_window)
        sma_long = compute_sma(close, self.long_window)
        rsi14 = compute_rsi(close, 14)
        ret_5d = close.pct_change(5)
        vol_ma = volume.rolling(self.long_window, min_periods=5).mean()

        signals = pd.Series(0, index=df.index, dtype=int)
        vol_surge = volume >= (vol_ma * 1.15)
        bull_candle = close > (open_p * 1.015)

        buy_cond = (
            (close >= sma_long)
            & (close > sma_short)
            & (ret_5d > 0.0)
            & (rsi14 < 88.0)
            & (vol_surge | bull_candle)
        )
        sell_cond = (
            (close < (sma_long * 0.985))
            | ((close < sma_short) & (ret_5d < -0.025))
            | ((rsi14 > 80.0) & (close < sma_short))
        )

        signals.loc[buy_cond.fillna(False)] = 1
        signals.loc[sell_cond.fillna(False)] = -1
        return signals

    def compute_short_price_score(self, df: pd.DataFrame) -> float:
        """Score recent 5-20 day price/volume confirmation in [-1.0, +1.0]."""
        if df.empty or len(df) < 6:
            return 0.0

        close = df["close"].astype(float)
        open_p = df["open"].astype(float)
        latest_close = float(close.iloc[-1])
        latest_open = float(open_p.iloc[-1]) if float(open_p.iloc[-1]) > 0 else latest_close

        ref_5d = float(close.iloc[-6])
        ret_5d = ((latest_close / ref_5d) - 1.0) if ref_5d > 0 else 0.0
        ret_5d_score = _clamp(ret_5d / 0.08, -1.0, 1.0)

        win = min(len(close), self.long_window)
        sma_long = float(close.tail(win).mean())
        sma_dist = ((latest_close / sma_long) - 1.0) if sma_long > 0 else 0.0
        sma_score = _clamp(sma_dist / 0.06, -1.0, 1.0)

        vol_score = 0.0
        if "volume" in df.columns and len(df) >= 5:
            volume = df["volume"].astype(float)
            avg_vol = float(volume.tail(win).mean())
            latest_vol = float(volume.iloc[-1])
            if avg_vol > 0:
                vol_ratio = latest_vol / avg_vol
                direction = 1.0 if latest_close >= latest_open else -1.0
                if vol_ratio >= 1.2:
                    vol_score = direction * min(1.0, (vol_ratio - 1.0) * 0.7)

        raw = 0.50 * ret_5d_score + 0.35 * sma_score + 0.15 * vol_score
        return round(_clamp(raw, -1.0, 1.0), 2)

    def compute_live_components(
        self,
        df: pd.DataFrame,
        intel: GlobalIntelSnapshot,
        symbol: str,
        *,
        flow: InvestorFlow | None = None,
        score_penalty: float = 0.0,
    ) -> tuple[int, float, str, dict[str, float | None]]:
        """Compute live signal, composite score, summary, and 4-factor component breakdown."""
        sym_news = intel.symbol_news.get(symbol)
        has_live_intel = (
            not intel.degraded
            and (
                bool(intel.macro_indicators)
                or bool(intel.headlines)
                or (sym_news is not None and sym_news.headline_count > 0)
            )
        )
        if not has_live_intel:
            baseline = int(self.generate_signals(df).iloc[-1]) if not df.empty else 0
            return (
                baseline,
                0.0,
                "외부 뉴스 미연결 — 최근 20일 기본 추세 학습 신호",
                {"news": 0.0, "flow": None, "global": 0.0, "price": 0.0},
            )

        sector = SYMBOL_SECTOR_MAP.get(symbol, "general")
        sector_score = intel.sector_scores.get(sector, intel.news_score)
        sym_news_score = (
            sym_news.sentiment_score
            if (sym_news is not None and sym_news.headline_count > 0)
            else sector_score
        )
        flow_score = flow.flow_score if flow is not None else None
        global_score = _clamp(0.5 * intel.combined_score + 0.5 * sector_score, -1.0, 1.0)
        price_score = self.compute_short_price_score(df)

        if flow_score is not None:
            w_sum = max(
                self.news_weight + self.flow_weight + self.global_weight + self.price_weight,
                1e-6,
            )
            composite = (
                self.news_weight * sym_news_score
                + self.flow_weight * flow_score
                + self.global_weight * global_score
                + self.price_weight * price_score
            ) / w_sum
        else:
            w_no_flow = max(self.news_weight + self.global_weight + self.price_weight, 1e-6)
            composite = (
                self.news_weight * sym_news_score
                + self.global_weight * global_score
                + self.price_weight * price_score
            ) / w_no_flow

        composite = round(_clamp(composite + score_penalty, -1.0, 1.0), 2)

        baseline_sig = int(self.generate_signals(df).iloc[-1]) if not df.empty else 0
        if intel.regime == "RISK_OFF" and (price_score >= 0.45 or baseline_sig == 1):
            # Surface raw bullish price breakout so downstream intel risk filter logs INTEL_BLOCKED
            signal = 1
        elif (
            composite >= self.buy_threshold
            and sym_news_score >= -0.05
            and price_score >= -0.35
        ):
            signal = 1
        elif (
            composite <= self.sell_threshold
            or sym_news_score <= -0.40
            or (flow_score is not None and flow_score <= -0.60 and price_score < 0.0)
        ):
            signal = -1
        else:
            signal = 0

        flow_txt = f"{flow_score:+.2f}" if flow_score is not None else "N/A"
        penalty_txt = f" · 전일 오판 교정 {score_penalty:+.2f}" if score_penalty != 0.0 else ""
        detail = (
            f"종합 {composite:+.2f} "
            f"[종목뉴스 {sym_news_score:+.2f} · 수급 {flow_txt} · "
            f"매크로 {global_score:+.2f} · 단기20일 {price_score:+.2f}]{penalty_txt}"
        )
        components: dict[str, float | None] = {
            "news": round(sym_news_score, 2),
            "flow": round(flow_score, 2) if flow_score is not None else None,
            "global": round(global_score, 2),
            "price": round(price_score, 2),
        }
        return signal, composite, detail, components

    def evaluate_live_signal(
        self,
        df: pd.DataFrame,
        intel: GlobalIntelSnapshot,
        symbol: str,
        *,
        flow: InvestorFlow | None = None,
        score_penalty: float = 0.0,
    ) -> tuple[int, float, str]:
        """Compute live signal driven primarily by latest news, global macro, and flows."""
        signal, composite, detail, _ = self.compute_live_components(
            df, intel, symbol, flow=flow, score_penalty=score_penalty
        )
        return signal, composite, detail
