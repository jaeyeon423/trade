"""Zero-lookahead KRX quant backtest, risk-defense, and walk-forward validation engine."""

from __future__ import annotations

import math

import pandas as pd

from app.models.schemas import (
    BacktestRequest,
    BacktestResult,
    BacktestTrade,
    BotStartRequest,
    EquityPoint,
    StrategyCompareEntry,
    StrategyCompareRequest,
    StrategyCompareResult,
    StrategyName,
    WalkForwardFold,
    WalkForwardRequest,
    WalkForwardResult,
)
from app.strategies.base import BaseStrategy
from app.strategies.dual_momentum import DualMomentumStrategy
from app.strategies.indicators import compute_atr, compute_sma
from app.strategies.news_catalyst import NewsCatalystStrategy
from app.strategies.rsi_mean_reversion import RsiMeanReversionStrategy
from app.strategies.sma_crossover import SmaCrossoverStrategy
from app.strategies.volatility_breakout import VolatilityBreakoutStrategy

REQUIRED_COLUMNS = {"date", "open", "close"}

STRATEGY_LABELS: dict[StrategyName, str] = {
    StrategyName.NEWS_CATALYST: "최신 뉴스·수급 주도형",
    StrategyName.VOLATILITY_BREAKOUT: "변동성 돌파 + 노이즈 필터",
    StrategyName.DUAL_MOMENTUM: "듀얼 모멘텀 + 추세 필터",
    StrategyName.SMA_CROSSOVER: "SMA 골든/데드 크로스",
    StrategyName.RSI_MEAN_REVERSION: "RSI 평균회귀",
}


def create_strategy(config: BacktestRequest | BotStartRequest) -> BaseStrategy:
    """Instantiate the configured strategy cleanly for both backtester and live AutoTrader."""
    if config.strategy == StrategyName.NEWS_CATALYST:
        return NewsCatalystStrategy(
            short_window=config.short_window,
            long_window=config.long_window,
        )
    if config.strategy == StrategyName.SMA_CROSSOVER:
        return SmaCrossoverStrategy(
            short_window=config.short_window,
            long_window=config.long_window,
        )
    if config.strategy == StrategyName.RSI_MEAN_REVERSION:
        return RsiMeanReversionStrategy(
            period=config.rsi_period,
            oversold=config.rsi_oversold,
            overbought=config.rsi_overbought,
        )
    if config.strategy == StrategyName.VOLATILITY_BREAKOUT:
        return VolatilityBreakoutStrategy(
            breakout_k=config.breakout_k,
            use_noise_filter=config.use_noise_filter,
            trend_ma_window=config.trend_ma_window,
            exit_ma_window=config.short_window,
        )
    return DualMomentumStrategy(
        momentum_window=config.momentum_window,
        trend_ma_window=config.trend_ma_window,
        short_window=config.short_window,
        long_window=config.long_window,
    )


def build_strategy(request: BacktestRequest) -> BaseStrategy:
    return create_strategy(request)


def _compute_cagr(final_equity: float, initial_capital: float, n_bars: int) -> float:
    years = max(n_bars / 252.0, 1.0 / 252.0)
    if final_equity > 0 and initial_capital > 0:
        ratio = final_equity / initial_capital
        try:
            return (math.pow(ratio, 1.0 / years) - 1.0) * 100.0
        except OverflowError:
            return 9999.99
    return -100.0


def _compute_sharpe(raw_equities: list[float]) -> float:
    eq_series = pd.Series(raw_equities, dtype=float)
    daily_returns = eq_series.pct_change().dropna()
    if len(daily_returns) > 1 and daily_returns.std(ddof=1) > 0:
        return float((daily_returns.mean() / daily_returns.std(ddof=1)) * math.sqrt(252.0))
    return 0.0


class BacktestEngine:
    """Single-symbol long-only backtester executing bar t signals at bar t+1 open."""

    def run(
        self,
        df: pd.DataFrame,
        request: BacktestRequest,
        *,
        start_index: int = 0,
    ) -> BacktestResult:
        if df.empty:
            raise ValueError("Cannot run backtest on an empty candle DataFrame")
        missing = REQUIRED_COLUMNS - set(df.columns)
        if missing:
            raise ValueError(f"Candle DataFrame missing required columns: {sorted(missing)}")

        frame = df.sort_values("date").reset_index(drop=True).copy()
        if not (0 <= start_index < len(frame)):
            raise ValueError(f"start_index {start_index} out of bounds for {len(frame)} bars")

        strategy = create_strategy(request)
        signals = strategy.generate_signals(frame).tolist()

        close_series = frame["close"].astype(float)
        has_hl = {"high", "low"}.issubset(frame.columns)
        atr_series = compute_atr(frame, 14) if has_hl else (close_series * 0.02)
        regime_ma = compute_sma(close_series, request.trend_ma_window)
        realized_vol = close_series.pct_change().rolling(20, min_periods=10).std(
            ddof=1
        ) * math.sqrt(252.0)

        cash = float(request.initial_capital)
        shares = 0
        entry_price = 0.0
        entry_date = ""
        entry_cost_total = 0.0
        entry_atr = 0.0
        peak_since_entry = 0.0
        stopped_out_trades = 0
        slip = request.slippage_bps / 10_000.0

        # Buy & Hold benchmark state starting cleanly at start_index
        bm_cash = float(request.initial_capital)
        bm_shares = 0

        trades: list[BacktestTrade] = []
        raw_equities: list[float] = []
        equity_curve: list[EquityPoint] = []
        peak_equity = cash
        max_drawdown_pct = 0.0
        pending_signal = 0

        last_idx = len(frame) - 1
        for idx in range(start_index, len(frame)):
            row = frame.iloc[idx]
            dt = str(row["date"])
            open_p = float(row["open"])
            close_p = float(row["close"])
            if (
                not (math.isfinite(open_p) and math.isfinite(close_p))
                or open_p <= 0
                or close_p <= 0
            ):
                raise ValueError(f"Non-positive or non-finite OHLC price at bar {dt}")

            # Benchmark Buy & Hold initialized on first active bar open
            if idx == start_index:
                bm_exec = open_p * (1.0 + slip)
                bm_unit = bm_exec * (1.0 + request.commission_rate)
                bm_shares = int(bm_cash // bm_unit)
                while bm_shares > 0 and (bm_shares * bm_unit) > bm_cash + 1e-9:
                    bm_shares -= 1
                if bm_shares > 0:
                    bm_gross = bm_shares * bm_exec
                    bm_cash = max(0.0, bm_cash - bm_gross * (1.0 + request.commission_rate))

            exited_via_stop = False
            if shares > 0 and (
                request.stop_loss_atr_mult > 0 or request.trailing_stop_atr_mult > 0
            ):
                prev_atr_val = (
                    float(atr_series.iloc[idx - 1])
                    if idx > 0 and pd.notna(atr_series.iloc[idx - 1])
                    else open_p * 0.02
                )
                hard_stop = (
                    entry_price - request.stop_loss_atr_mult * entry_atr
                    if request.stop_loss_atr_mult > 0
                    else -1.0
                )
                trail_stop = (
                    peak_since_entry - request.trailing_stop_atr_mult * prev_atr_val
                    if request.trailing_stop_atr_mult > 0
                    else -1.0
                )
                active_stop = max(hard_stop, trail_stop)
                bar_low = (
                    float(row["low"])
                    if has_hl and pd.notna(row.get("low"))
                    else close_p
                )
                if active_stop > 0.0 and min(open_p, bar_low) <= active_stop:
                    raw_exit = min(open_p, active_stop)
                    exec_price = max(1.0, raw_exit) * (1.0 - slip)
                    gross = shares * exec_price
                    fee = gross * (request.commission_rate + request.sell_tax_rate)
                    proceeds = gross - fee
                    cash += proceeds
                    pnl = proceeds - entry_cost_total
                    ret_pct = (pnl / entry_cost_total * 100.0) if entry_cost_total > 0 else 0.0
                    stop_reason = (
                        "TRAILING_STOP"
                        if (request.trailing_stop_atr_mult > 0 and trail_stop >= hard_stop)
                        else "STOP_LOSS"
                    )
                    trades.append(
                        BacktestTrade(
                            entry_date=entry_date,
                            exit_date=dt,
                            entry_price=round(entry_price, 2),
                            exit_price=round(exec_price, 2),
                            quantity=shares,
                            pnl=round(pnl, 2),
                            return_pct=round(ret_pct, 2),
                            exit_reason=stop_reason,
                        )
                    )
                    shares = 0
                    entry_price = 0.0
                    entry_date = ""
                    entry_cost_total = 0.0
                    entry_atr = 0.0
                    peak_since_entry = 0.0
                    stopped_out_trades += 1
                    exited_via_stop = True

            # Execute previous bar's signal at today's open (zero lookahead bias)
            if not exited_via_stop:
                if pending_signal == 1 and shares == 0:
                    can_buy = True
                    if (
                        request.use_regime_filter
                        and idx > 0
                        and pd.notna(regime_ma.iloc[idx - 1])
                        and float(close_series.iloc[idx - 1]) < float(regime_ma.iloc[idx - 1])
                    ):
                        can_buy = False

                    if can_buy:
                        alloc = 1.0
                        if request.target_volatility_pct > 0:
                            prev_vol = (
                                float(realized_vol.iloc[idx - 1])
                                if idx > 0
                                and pd.notna(realized_vol.iloc[idx - 1])
                                and float(realized_vol.iloc[idx - 1]) > 0
                                else 0.25
                            )
                            alloc = min(
                                1.0,
                                max(
                                    0.15,
                                    (request.target_volatility_pct / 100.0) / max(prev_vol, 0.05),
                                ),
                            )
                        exec_price = open_p * (1.0 + slip)
                        unit_cost = exec_price * (1.0 + request.commission_rate)
                        invest_cash = cash * alloc
                        qty = int(invest_cash // unit_cost)
                        while qty > 0 and (qty * unit_cost) > cash + 1e-9:
                            qty -= 1
                        if qty > 0:
                            gross = qty * exec_price
                            fee = gross * request.commission_rate
                            cash = max(0.0, cash - (gross + fee))
                            shares = qty
                            entry_price = exec_price
                            entry_date = dt
                            entry_cost_total = gross + fee
                            entry_atr = (
                                float(atr_series.iloc[idx - 1])
                                if idx > 0 and pd.notna(atr_series.iloc[idx - 1])
                                else open_p * 0.02
                            )
                            peak_since_entry = exec_price
                elif pending_signal == -1 and shares > 0:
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
                            exit_reason="SIGNAL",
                        )
                    )
                    shares = 0
                    entry_price = 0.0
                    entry_date = ""
                    entry_cost_total = 0.0
                    entry_atr = 0.0
                    peak_since_entry = 0.0

            if shares > 0:
                peak_since_entry = max(peak_since_entry, close_p)

            # Liquidate any remaining open position at final bar close for consistent trade stats
            if idx == last_idx and shares > 0:
                exec_price = close_p * (1.0 - slip)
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
                        exit_reason="END_OF_PERIOD",
                    )
                )
                shares = 0

            if idx == last_idx and bm_shares > 0:
                bm_sell_price = close_p * (1.0 - slip)
                bm_gross = bm_shares * bm_sell_price
                bm_fee = bm_gross * (request.commission_rate + request.sell_tax_rate)
                bm_cash += bm_gross - bm_fee
                bm_shares = 0

            bm_equity = bm_cash + bm_shares * close_p
            equity = cash + shares * close_p
            if equity > peak_equity:
                peak_equity = equity
            dd_pct = ((peak_equity - equity) / peak_equity * 100.0) if peak_equity > 0 else 0.0
            if dd_pct > max_drawdown_pct:
                max_drawdown_pct = dd_pct
            raw_equities.append(equity)
            equity_curve.append(
                EquityPoint(
                    date=dt,
                    equity=round(equity, 2),
                    drawdown_pct=round(dd_pct, 2),
                    benchmark_equity=round(bm_equity, 2),
                )
            )

            pending_signal = int(signals[idx])

        final_equity = raw_equities[-1]
        bm_final_equity = equity_curve[-1].benchmark_equity or request.initial_capital
        total_return_pct = (
            (final_equity - request.initial_capital) / request.initial_capital * 100.0
        )
        benchmark_return_pct = (
            (bm_final_equity - request.initial_capital) / request.initial_capital * 100.0
        )
        excess_return_pct = total_return_pct - benchmark_return_pct

        active_bars = len(frame) - start_index
        cagr_pct = _compute_cagr(final_equity, request.initial_capital, active_bars)
        sharpe = _compute_sharpe(raw_equities)
        if max_drawdown_pct > 0:
            calmar_ratio = cagr_pct / max_drawdown_pct
        elif cagr_pct > 0:
            calmar_ratio = cagr_pct
        else:
            calmar_ratio = 0.0

        win_trades = [t for t in trades if t.pnl > 0]
        loss_trades = [t for t in trades if t.pnl <= 0]
        win_rate_pct = (len(win_trades) / len(trades) * 100.0) if trades else 0.0

        gross_wins = sum(t.pnl for t in win_trades)
        gross_losses = abs(sum(t.pnl for t in trades if t.pnl < 0))
        if gross_losses > 0:
            profit_factor = gross_wins / gross_losses
        elif gross_wins > 0:
            profit_factor = 99.99
        else:
            profit_factor = 0.0

        avg_win_pct = (
            sum(t.return_pct for t in win_trades) / len(win_trades) if win_trades else 0.0
        )
        avg_loss_pct = (
            sum(t.return_pct for t in loss_trades) / len(loss_trades) if loss_trades else 0.0
        )
        if trades:
            win_prob = len(win_trades) / len(trades)
            loss_prob = 1.0 - win_prob
            expectancy_pct = win_prob * avg_win_pct + loss_prob * avg_loss_pct
        else:
            expectancy_pct = 0.0

        return BacktestResult(
            symbol=request.symbol,
            strategy=request.strategy,
            initial_capital=round(request.initial_capital, 2),
            final_equity=round(final_equity, 2),
            total_return_pct=round(total_return_pct, 2),
            benchmark_return_pct=round(benchmark_return_pct, 2),
            excess_return_pct=round(excess_return_pct, 2),
            cagr_pct=round(cagr_pct, 2),
            max_drawdown_pct=round(max_drawdown_pct, 2),
            sharpe_ratio=round(sharpe, 2),
            calmar_ratio=round(calmar_ratio, 2),
            profit_factor=round(profit_factor, 2),
            win_rate_pct=round(win_rate_pct, 2),
            avg_win_pct=round(avg_win_pct, 2),
            avg_loss_pct=round(avg_loss_pct, 2),
            expectancy_pct=round(expectancy_pct, 2),
            total_trades=len(trades),
            stopped_out_trades=stopped_out_trades,
            equity_curve=equity_curve,
            trades=trades,
        )

    @staticmethod
    def _candidate_grid(strategy: StrategyName) -> list[dict[str, float | int | bool]]:
        if strategy == StrategyName.NEWS_CATALYST:
            return [
                {"short_window": 3, "long_window": 15},
                {"short_window": 5, "long_window": 20},
                {"short_window": 7, "long_window": 25},
            ]
        if strategy == StrategyName.VOLATILITY_BREAKOUT:
            return [
                {"breakout_k": 0.4, "use_noise_filter": True, "long_window": 20},
                {"breakout_k": 0.5, "use_noise_filter": True, "long_window": 20},
                {"breakout_k": 0.6, "use_noise_filter": True, "long_window": 20},
                {"breakout_k": 0.5, "use_noise_filter": False, "long_window": 15},
                {"breakout_k": 0.5, "use_noise_filter": True, "long_window": 30},
            ]
        if strategy == StrategyName.DUAL_MOMENTUM:
            return [
                {"momentum_window": 20, "trend_ma_window": 40},
                {"momentum_window": 40, "trend_ma_window": 60},
                {"momentum_window": 60, "trend_ma_window": 60},
                {"momentum_window": 60, "trend_ma_window": 90},
                {"momentum_window": 90, "trend_ma_window": 90},
            ]
        if strategy == StrategyName.SMA_CROSSOVER:
            return [
                {"short_window": 5, "long_window": 15},
                {"short_window": 5, "long_window": 20},
                {"short_window": 10, "long_window": 30},
                {"short_window": 10, "long_window": 50},
                {"short_window": 20, "long_window": 60},
            ]
        return [
            {"rsi_period": 14, "rsi_oversold": 25.0, "rsi_overbought": 65.0},
            {"rsi_period": 14, "rsi_oversold": 30.0, "rsi_overbought": 70.0},
            {"rsi_period": 14, "rsi_oversold": 35.0, "rsi_overbought": 65.0},
            {"rsi_period": 14, "rsi_oversold": 35.0, "rsi_overbought": 75.0},
            {"rsi_period": 14, "rsi_oversold": 40.0, "rsi_overbought": 70.0},
        ]

    def run_walk_forward(
        self, df: pd.DataFrame, request: WalkForwardRequest
    ) -> WalkForwardResult:
        """Evaluate In-Sample optimization vs unseen Out-of-Sample folds to detect overfitting."""
        if df.empty:
            raise ValueError("Cannot run Walk-Forward validation on an empty DataFrame")
        frame = df.sort_values("date").reset_index(drop=True).copy()
        if len(frame) < 90:
            raise ValueError("Walk-Forward validation requires at least 90 bars")

        n_splits = request.n_splits
        initial_train = max(50, int(len(frame) * 0.45))
        if len(frame) - initial_train < n_splits * 15:
            initial_train = max(45, len(frame) - n_splits * 15)
        test_size = (len(frame) - initial_train) // n_splits
        if test_size < 10:
            raise ValueError("Insufficient history for requested Walk-Forward splits")

        candidates = self._candidate_grid(request.strategy)
        folds: list[WalkForwardFold] = []

        for fold_idx in range(n_splits):
            train_end = initial_train + fold_idx * test_size
            test_end = len(frame) if fold_idx == n_splits - 1 else (train_end + test_size)
            train_df = frame.iloc[:train_end].reset_index(drop=True)

            best_score = float("-inf")
            best_params: dict[str, float | int | bool] = candidates[0]
            best_train_res: BacktestResult | None = None

            for cand in candidates:
                cand_req = BacktestRequest.model_validate(
                    {**request.model_dump(exclude={"n_splits"}), **cand}
                )
                res = self.run(train_df, cand_req)
                score = (
                    res.sharpe_ratio
                    - 0.04 * res.max_drawdown_pct
                    + (0.25 if res.total_trades >= 2 else -1.0)
                )
                if score > best_score:
                    best_score = score
                    best_params = cand
                    best_train_res = res

            assert best_train_res is not None
            oos_req = BacktestRequest.model_validate(
                {**request.model_dump(exclude={"n_splits"}), **best_params}
            )
            warmup_start = max(0, train_end - 120)
            oos_window_df = frame.iloc[warmup_start:test_end].reset_index(drop=True)
            oos_start_idx = train_end - warmup_start
            oos_res = self.run(oos_window_df, oos_req, start_index=oos_start_idx)

            folds.append(
                WalkForwardFold(
                    fold=fold_idx + 1,
                    train_start=str(train_df["date"].iloc[0]),
                    train_end=str(train_df["date"].iloc[-1]),
                    test_start=str(frame["date"].iloc[train_end]),
                    test_end=str(frame["date"].iloc[test_end - 1]),
                    selected_params=dict(best_params),
                    in_sample_return_pct=best_train_res.total_return_pct,
                    in_sample_sharpe=best_train_res.sharpe_ratio,
                    out_of_sample_return_pct=oos_res.total_return_pct,
                    out_of_sample_benchmark_pct=oos_res.benchmark_return_pct,
                    out_of_sample_sharpe=oos_res.sharpe_ratio,
                    out_of_sample_mdd_pct=oos_res.max_drawdown_pct,
                    out_of_sample_trades=oos_res.total_trades,
                )
            )

        avg_is_sharpe = sum(f.in_sample_sharpe for f in folds) / len(folds)
        avg_oos_sharpe = sum(f.out_of_sample_sharpe for f in folds) / len(folds)

        eq_mult = 1.0
        bm_mult = 1.0
        for fold in folds:
            eq_mult *= 1.0 + fold.out_of_sample_return_pct / 100.0
            bm_mult *= 1.0 + fold.out_of_sample_benchmark_pct / 100.0
        combined_oos_return_pct = (eq_mult - 1.0) * 100.0
        combined_oos_benchmark_pct = (bm_mult - 1.0) * 100.0
        combined_oos_excess_pct = combined_oos_return_pct - combined_oos_benchmark_pct
        worst_oos_mdd_pct = max(f.out_of_sample_mdd_pct for f in folds)
        total_oos_trades = sum(f.out_of_sample_trades for f in folds)

        if (
            avg_oos_sharpe <= 0.0
            or (avg_is_sharpe > 0.5 and avg_oos_sharpe < avg_is_sharpe * 0.4)
            or combined_oos_return_pct < -5.0
        ):
            overfit_risk = "HIGH"
            verdict_summary = (
                f"표본 외(OOS) 샤프 {avg_oos_sharpe:.2f}, "
                f"누적 수익 {combined_oos_return_pct:+.2f}%로 과최적화 또는 현재 국면 "
                f"부적합 위험이 높습니다. 파라미터 재조정이나 전략 변경이 필요합니다."
            )
        elif avg_oos_sharpe >= 0.5 and combined_oos_return_pct > 0.0:
            overfit_risk = "LOW"
            verdict_summary = (
                f"표본 외(OOS) 샤프 {avg_oos_sharpe:.2f}, "
                f"누적 수익 {combined_oos_return_pct:+.2f}%"
                f"(단순 보유 대비 {combined_oos_excess_pct:+.2f}%p)로 "
                f"미지 구간에서도 일관된 방어·수익성을 보였습니다."
            )
        else:
            overfit_risk = "MODERATE"
            verdict_summary = (
                f"표본 외(OOS) 샤프 {avg_oos_sharpe:.2f}, "
                f"누적 수익 {combined_oos_return_pct:+.2f}%로 보통 수준입니다. "
                f"실전 투입 전 모의투자 전진 검증(최소 2~4주)을 권장합니다."
            )

        return WalkForwardResult(
            symbol=request.symbol,
            strategy=request.strategy,
            n_splits=n_splits,
            avg_in_sample_sharpe=round(avg_is_sharpe, 2),
            avg_out_of_sample_sharpe=round(avg_oos_sharpe, 2),
            combined_oos_return_pct=round(combined_oos_return_pct, 2),
            combined_oos_benchmark_pct=round(combined_oos_benchmark_pct, 2),
            combined_oos_excess_pct=round(combined_oos_excess_pct, 2),
            worst_oos_mdd_pct=round(worst_oos_mdd_pct, 2),
            total_oos_trades=total_oos_trades,
            overfit_risk=overfit_risk,
            verdict_summary=verdict_summary,
            folds=folds,
        )

    def compare_strategies(
        self, df: pd.DataFrame, request: StrategyCompareRequest
    ) -> StrategyCompareResult:
        """Benchmark all 4 strategies under identical cost and risk-defense assumptions."""
        frame = df.sort_values("date").reset_index(drop=True).copy()
        entries: list[StrategyCompareEntry] = []
        benchmark_return_pct = 0.0

        for strat in (
            StrategyName.VOLATILITY_BREAKOUT,
            StrategyName.DUAL_MOMENTUM,
            StrategyName.SMA_CROSSOVER,
            StrategyName.RSI_MEAN_REVERSION,
        ):
            bt_req = BacktestRequest(
                symbol=request.symbol,
                strategy=strat,
                days=request.days,
                initial_capital=request.initial_capital,
                use_regime_filter=request.use_regime_filter,
                stop_loss_atr_mult=request.stop_loss_atr_mult,
                trailing_stop_atr_mult=request.trailing_stop_atr_mult,
                target_volatility_pct=request.target_volatility_pct,
                commission_rate=request.commission_rate,
                sell_tax_rate=request.sell_tax_rate,
                slippage_bps=request.slippage_bps,
            )
            res = self.run(frame, bt_req)
            benchmark_return_pct = res.benchmark_return_pct
            score = (
                res.sharpe_ratio * 0.5
                + res.calmar_ratio * 0.25
                + (res.excess_return_pct / 20.0) * 0.25
                - (0.5 if res.total_trades == 0 else 0.0)
            )
            entries.append(
                StrategyCompareEntry(
                    strategy=strat,
                    label=STRATEGY_LABELS[strat],
                    total_return_pct=res.total_return_pct,
                    benchmark_return_pct=res.benchmark_return_pct,
                    excess_return_pct=res.excess_return_pct,
                    cagr_pct=res.cagr_pct,
                    max_drawdown_pct=res.max_drawdown_pct,
                    sharpe_ratio=res.sharpe_ratio,
                    calmar_ratio=res.calmar_ratio,
                    profit_factor=res.profit_factor,
                    win_rate_pct=res.win_rate_pct,
                    expectancy_pct=res.expectancy_pct,
                    total_trades=res.total_trades,
                    stopped_out_trades=res.stopped_out_trades,
                    score=round(score, 3),
                )
            )

        entries.sort(key=lambda e: e.score, reverse=True)
        recommended = entries[0].strategy
        return StrategyCompareResult(
            symbol=request.symbol,
            days=len(frame),
            benchmark_return_pct=round(benchmark_return_pct, 2),
            recommended_strategy=recommended,
            entries=entries,
        )
