"""Zero-lookahead KRX backtest simulator with commission, sell tax, and slippage."""

from __future__ import annotations

import math

import pandas as pd

from app.models.schemas import (
    BacktestRequest,
    BacktestResult,
    BacktestTrade,
    EquityPoint,
    StrategyName,
)
from app.strategies.base import BaseStrategy
from app.strategies.rsi_mean_reversion import RsiMeanReversionStrategy
from app.strategies.sma_crossover import SmaCrossoverStrategy


def build_strategy(request: BacktestRequest) -> BaseStrategy:
    if request.strategy == StrategyName.SMA_CROSSOVER:
        return SmaCrossoverStrategy(
            short_window=request.short_window,
            long_window=request.long_window,
        )
    return RsiMeanReversionStrategy(
        period=request.rsi_period,
        oversold=request.rsi_oversold,
        overbought=request.rsi_overbought,
    )


class BacktestEngine:
    """Single-symbol long-only backtester executing bar t signals at bar t+1 open."""

    def run(self, df: pd.DataFrame, request: BacktestRequest) -> BacktestResult:
        if df.empty:
            raise ValueError("Cannot run backtest on an empty candle DataFrame")

        frame = df.reset_index(drop=True).copy()
        strategy = build_strategy(request)
        signals = strategy.generate_signals(frame).tolist()

        cash = float(request.initial_capital)
        shares = 0
        entry_price = 0.0
        entry_date = ""
        entry_cost_total = 0.0
        slip = request.slippage_bps / 10_000.0

        trades: list[BacktestTrade] = []
        equity_curve: list[EquityPoint] = []
        peak_equity = cash
        max_drawdown_pct = 0.0
        pending_signal = 0

        for idx, row in frame.iterrows():
            dt = str(row["date"])
            open_p = float(row["open"])
            close_p = float(row["close"])

            # Execute previous bar's signal at today's open (zero lookahead bias)
            if pending_signal == 1 and shares == 0 and open_p > 0:
                exec_price = open_p * (1.0 + slip)
                unit_cost = exec_price * (1.0 + request.commission_rate)
                qty = int(cash // unit_cost)
                if qty > 0:
                    gross = qty * exec_price
                    fee = gross * request.commission_rate
                    cash -= gross + fee
                    shares = qty
                    entry_price = exec_price
                    entry_date = dt
                    entry_cost_total = gross + fee
            elif pending_signal == -1 and shares > 0 and open_p > 0:
                exec_price = open_p * (1.0 - slip)
                gross = shares * exec_price
                fee = gross * (request.commission_rate + request.sell_tax_rate)
                proceeds = gross - fee
                cash += proceeds
                pnl = proceeds - entry_cost_total
                ret_pct = (pnl / entry_cost_total * 100.0) if entry_cost_total > 0 else 0.0
                trades.append(
                    BacktestTrade(
                        entry_date=entry_date,
                        exit_date=dt,
                        entry_price=round(entry_price, 2),
                        exit_price=round(exec_price, 2),
                        quantity=shares,
                        pnl=round(pnl, 2),
                        return_pct=round(ret_pct, 2),
                    )
                )
                shares = 0
                entry_price = 0.0
                entry_date = ""
                entry_cost_total = 0.0

            equity = cash + shares * close_p
            if equity > peak_equity:
                peak_equity = equity
            dd_pct = ((peak_equity - equity) / peak_equity * 100.0) if peak_equity > 0 else 0.0
            if dd_pct > max_drawdown_pct:
                max_drawdown_pct = dd_pct
            equity_curve.append(
                EquityPoint(
                    date=dt,
                    equity=round(equity, 2),
                    drawdown_pct=round(dd_pct, 2),
                )
            )

            pending_signal = int(signals[idx])

        # Mark-to-market close any open position on the final bar for realized stats
        final_equity = equity_curve[-1].equity
        total_return_pct = (
            (final_equity - request.initial_capital) / request.initial_capital * 100.0
        )

        years = max(len(frame) / 252.0, 1.0 / 252.0)
        if final_equity > 0 and request.initial_capital > 0:
            cagr_pct = ((final_equity / request.initial_capital) ** (1.0 / years) - 1.0) * 100.0
        else:
            cagr_pct = -100.0

        eq_series = pd.Series([p.equity for p in equity_curve], dtype=float)
        daily_returns = eq_series.pct_change().dropna()
        if len(daily_returns) > 1 and daily_returns.std(ddof=1) > 0:
            sharpe = float(
                (daily_returns.mean() / daily_returns.std(ddof=1)) * math.sqrt(252.0)
            )
        else:
            sharpe = 0.0

        wins = sum(1 for t in trades if t.pnl > 0)
        win_rate_pct = (wins / len(trades) * 100.0) if trades else 0.0

        return BacktestResult(
            symbol=request.symbol,
            strategy=request.strategy,
            initial_capital=round(request.initial_capital, 2),
            final_equity=round(final_equity, 2),
            total_return_pct=round(total_return_pct, 2),
            cagr_pct=round(cagr_pct, 2),
            max_drawdown_pct=round(max_drawdown_pct, 2),
            sharpe_ratio=round(sharpe, 2),
            win_rate_pct=round(win_rate_pct, 2),
            total_trades=len(trades),
            equity_curve=equity_curve,
            trades=trades,
        )
