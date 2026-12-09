"""Async automated trading engine evaluating watchlist signals and risk defense."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections import deque
from uuid import uuid4

import pandas as pd

from app.backtest.engine import create_strategy
from app.broker.base import BrokerClient, BrokerError
from app.broker.kiwoom_rest import KiwoomRestClient
from app.market_intel.models import GlobalIntelSnapshot, InvestorFlow
from app.market_intel.service import GlobalMarketIntelService, evaluate_symbol_intel
from app.models.schemas import (
    AccountSummary,
    BotEvaluationEvent,
    BotStartRequest,
    BotStatus,
    OrderRecord,
    OrderRequest,
    OrderSide,
    OrderType,
    utc_now_iso,
)
from app.risk.manager import RiskManager, RiskViolationError
from app.strategies.base import BaseStrategy
from app.strategies.indicators import compute_atr, compute_sma
from app.strategies.news_catalyst import NewsCatalystStrategy

logger = logging.getLogger(__name__)


class AutoTrader:
    """Evaluates configured strategy across a KRX watchlist and submits risk-checked orders."""

    def __init__(
        self,
        broker: BrokerClient,
        risk: RiskManager,
        order_lock: asyncio.Lock | None = None,
        intel_service: GlobalMarketIntelService | None = None,
    ) -> None:
        self._broker = broker
        self._risk = risk
        self._order_lock = order_lock or asyncio.Lock()
        self._intel_service = intel_service or GlobalMarketIntelService(enabled=False)
        self._lifecycle_lock = asyncio.Lock()
        self._eval_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._config = BotStartRequest()
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._last_evaluated_at: str | None = None
        self._recent_events: deque[BotEvaluationEvent] = deque(maxlen=50)
        self._position_peaks: dict[str, float] = {}

    @staticmethod
    def _build_strategy_for(config: BotStartRequest) -> BaseStrategy:
        return create_strategy(config)

    def _record_event(self, event: BotEvaluationEvent) -> None:
        self._recent_events.appendleft(event)

    def status(self) -> BotStatus:
        return BotStatus(
            running=self._running,
            strategy=self._config.strategy,
            symbols=list(self._config.symbols),
            order_qty=self._config.order_qty,
            interval_seconds=self._config.interval_seconds,
            use_regime_filter=self._config.use_regime_filter,
            use_global_intel=self._config.use_global_intel,
            stop_loss_atr_mult=self._config.stop_loss_atr_mult,
            trailing_stop_atr_mult=self._config.trailing_stop_atr_mult,
            target_volatility_pct=self._config.target_volatility_pct,
            last_evaluated_at=self._last_evaluated_at,
            recent_events=list(self._recent_events),
        )

    async def start(self, config: BotStartRequest) -> BotStatus:
        self._build_strategy_for(config)
        async with self._lifecycle_lock:
            if self._risk.status().kill_switch_active:
                raise RiskViolationError("Cannot start AutoTrader while Kill-Switch is active.")
            await self._stop_unlocked()
            async with self._eval_lock:
                self._config = config
            self._stop_event.clear()
            self._running = True
            self._task = asyncio.create_task(self._run_loop())
            return self.status()

    async def _stop_unlocked(self) -> None:
        self._running = False
        self._stop_event.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=2.0)
            except TimeoutError:
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def stop(self) -> BotStatus:
        async with self._lifecycle_lock:
            await self._stop_unlocked()
            return self.status()

    async def _run_loop(self) -> None:
        try:
            while self._running and not self._stop_event.is_set():
                try:
                    await self.evaluate_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("AutoTrader loop iteration failed")
                    self._record_event(
                        BotEvaluationEvent(
                            symbol="SYSTEM",
                            strategy=self._config.strategy.value,
                            signal=0,
                            action="ERROR",
                            detail=str(exc),
                        )
                    )
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(), timeout=self._config.interval_seconds
                    )
                except TimeoutError:
                    continue
        finally:
            self._running = False

    async def _submit_risk_checked_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        quantity: int,
        ref_price: float,
        account: AccountSummary,
        open_orders: list[OrderRecord],
    ) -> OrderRecord:
        client_order_id = f"bot-{symbol}-{uuid4().hex[:10]}"
        order = OrderRequest(
            symbol=symbol,
            side=side,
            order_type=OrderType.MARKET,
            quantity=quantity,
            client_order_id=client_order_id,
        )
        self._risk.validate_order(
            order,
            reference_price=ref_price,
            account=account,
            open_orders=open_orders,
        )
        self._risk.record_client_order_id(client_order_id)
        try:
            return await self._broker.place_order(order)
        except Exception:
            self._risk.release_client_order_id(client_order_id)
            raise

    @staticmethod
    def _compute_vol_scaled_qty(df: pd.DataFrame, config: BotStartRequest) -> int:
        if config.target_volatility_pct <= 0:
            return config.order_qty
        vol_series = df["close"].astype(float).pct_change().rolling(
            20, min_periods=10
        ).std(ddof=1) * math.sqrt(252.0)
        latest_vol = (
            float(vol_series.iloc[-1])
            if pd.notna(vol_series.iloc[-1]) and float(vol_series.iloc[-1]) > 0
            else 0.25
        )
        scale = min(
            1.0,
            max(0.15, (config.target_volatility_pct / 100.0) / max(latest_vol, 0.05)),
        )
        return max(1, min(config.order_qty, int(round(config.order_qty * scale))))

    async def evaluate_once(self) -> BotStatus:
        """Run one evaluation pass across all configured symbols."""
        async with self._eval_lock:
            config = self._config
            strategy = self._build_strategy_for(config)
            if self._risk.status().kill_switch_active:
                self._record_event(
                    BotEvaluationEvent(
                        symbol="SYSTEM",
                        strategy=strategy.name,
                        signal=0,
                        action="BLOCKED",
                        detail="Kill-Switch active; evaluation skipped",
                    )
                )
                self._last_evaluated_at = utc_now_iso()
                return self.status()

            lookback = max(
                80,
                config.long_window + 20,
                config.rsi_period + 20,
                config.momentum_window + 20,
                config.trend_ma_window + 20,
            )
            try:
                account = await self._broker.get_account_summary()
            except BrokerError as exc:
                self._record_event(
                    BotEvaluationEvent(
                        symbol="SYSTEM",
                        strategy=strategy.name,
                        signal=0,
                        action="ERROR",
                        detail=str(exc),
                    )
                )
                self._last_evaluated_at = utc_now_iso()
                return self.status()

            intel = (
                await self._intel_service.get_snapshot()
                if config.use_global_intel
                else GlobalIntelSnapshot(fetched_at=utc_now_iso())
            )

            for symbol in config.symbols:
                if self._risk.status().kill_switch_active:
                    break
                try:
                    candles = await self._broker.get_daily_candles(symbol, days=lookback)
                    if len(candles) < 5:
                        self._record_event(
                            BotEvaluationEvent(
                                symbol=symbol,
                                strategy=strategy.name,
                                signal=0,
                                action="SKIP",
                                detail="Insufficient candle history",
                            )
                        )
                        continue

                    df = pd.DataFrame([c.model_dump() for c in candles])
                    ref_price = float(candles[-1].close)
                    held_pre = next(
                        (p for p in account.positions if p.symbol == symbol), None
                    )
                    flow: InvestorFlow | None = None
                    if config.use_global_intel and isinstance(self._broker, KiwoomRestClient):
                        flow = await self._broker.get_investor_flow(symbol)
                    decision = (
                        evaluate_symbol_intel(
                            intel,
                            symbol,
                            flow=flow,
                            held_return_pct=held_pre.return_pct if held_pre else None,
                        )
                        if config.use_global_intel
                        else None
                    )
                    stop_mult = decision.stop_multiplier if decision else 1.0
                    eff_sl_mult = config.stop_loss_atr_mult * stop_mult
                    eff_ts_mult = config.trailing_stop_atr_mult * stop_mult

                    # 1) Check protective ATR Stop-Loss / Trailing Stop before new signals
                    if held_pre is None or held_pre.quantity <= 0:
                        self._position_peaks.pop(symbol, None)
                    elif eff_sl_mult > 0 or eff_ts_mult > 0 or (
                        decision is not None and decision.force_defensive_exit
                    ):
                        atr_s = compute_atr(df, 14)
                        atr_val = (
                            float(atr_s.iloc[-1])
                            if pd.notna(atr_s.iloc[-1]) and float(atr_s.iloc[-1]) > 0
                            else ref_price * 0.02
                        )
                        peak = max(
                            self._position_peaks.get(symbol, held_pre.avg_price),
                            held_pre.avg_price,
                            ref_price,
                        )
                        self._position_peaks[symbol] = peak
                        hard_stop = (
                            held_pre.avg_price - eff_sl_mult * atr_val
                            if eff_sl_mult > 0
                            else -1.0
                        )
                        trail_stop = (
                            peak - eff_ts_mult * atr_val
                            if eff_ts_mult > 0
                            else -1.0
                        )
                        active_stop = max(hard_stop, trail_stop)
                        trigger_atr = active_stop > 0 and ref_price <= active_stop
                        trigger_intel = bool(decision and decision.force_defensive_exit)
                        if trigger_atr or trigger_intel:
                            if trigger_atr:
                                stop_action = (
                                    "TRAILING_STOP"
                                    if (eff_ts_mult > 0 and trail_stop >= hard_stop)
                                    else "STOP_LOSS"
                                )
                                extra = f"(stop {active_stop:,.0f})"
                            else:
                                stop_action = "INTEL_RISK_EXIT"
                                assert decision is not None
                                extra = f"({decision.reason})"
                            async with self._order_lock:
                                account = await self._broker.get_account_summary()
                                open_orders = await self._broker.list_orders()
                                held_now = next(
                                    (p for p in account.positions if p.symbol == symbol),
                                    None,
                                )
                                if held_now is not None and held_now.quantity > 0:
                                    record = await self._submit_risk_checked_order(
                                        symbol=symbol,
                                        side=OrderSide.SELL,
                                        quantity=held_now.quantity,
                                        ref_price=ref_price,
                                        account=account,
                                        open_orders=open_orders,
                                    )
                                    account = await self._broker.get_account_summary()
                                    self._position_peaks.pop(symbol, None)
                                    self._record_event(
                                        BotEvaluationEvent(
                                            symbol=symbol,
                                            strategy=strategy.name,
                                            signal=-1,
                                            action=stop_action,
                                            detail=(
                                                f"{record.order_id} qty={record.quantity} "
                                                f"@ {record.filled_price:,.0f} {extra}"
                                            ),
                                        )
                                    )
                            continue

                    # 2) Evaluate strategy signal
                    live_detail: str | None = None
                    if isinstance(strategy, NewsCatalystStrategy) and config.use_global_intel:
                        latest_signal, _score, live_detail = strategy.evaluate_live_signal(
                            df, intel, symbol, flow=flow
                        )
                    else:
                        signals = strategy.generate_signals(df)
                        latest_signal = int(signals.iloc[-1])

                    if latest_signal == 0:
                        hold_detail = live_detail or "No crossover/threshold trigger on latest bar"
                        self._record_event(
                            BotEvaluationEvent(
                                symbol=symbol,
                                strategy=strategy.name,
                                signal=0,
                                action="HOLD",
                                detail=hold_detail,
                            )
                        )
                        continue

                    # 3) Downtrend Regime Filter & Global Intel Buy Block
                    effective_trend_win = (
                        min(config.trend_ma_window, 20)
                        if isinstance(strategy, NewsCatalystStrategy)
                        else config.trend_ma_window
                    )
                    if latest_signal == 1 and config.use_regime_filter:
                        regime_sma = compute_sma(df["close"], effective_trend_win)
                        latest_sma = regime_sma.iloc[-1]
                        if pd.notna(latest_sma) and ref_price < float(latest_sma):
                            self._record_event(
                                BotEvaluationEvent(
                                    symbol=symbol,
                                    strategy=strategy.name,
                                    signal=0,
                                    action="REGIME_BLOCKED",
                                    detail=(
                                        f"Close {ref_price:,.0f} < SMA{effective_trend_win} "
                                        f"{float(latest_sma):,.0f}; buy suppressed"
                                    ),
                                )
                            )
                            continue

                    if latest_signal == 1 and decision is not None and not decision.allow_buy:
                        self._record_event(
                            BotEvaluationEvent(
                                symbol=symbol,
                                strategy=strategy.name,
                                signal=0,
                                action="INTEL_BLOCKED",
                                detail=decision.reason,
                            )
                        )
                        continue

                    side = OrderSide.BUY if latest_signal == 1 else OrderSide.SELL
                    async with self._order_lock:
                        account = await self._broker.get_account_summary()
                        open_orders = await self._broker.list_orders()
                        held = next((p for p in account.positions if p.symbol == symbol), None)
                        if side == OrderSide.SELL and (held is None or held.quantity <= 0):
                            self._record_event(
                                BotEvaluationEvent(
                                    symbol=symbol,
                                    strategy=strategy.name,
                                    signal=-1,
                                    action="SKIP_SELL",
                                    detail="SELL signal ignored (insufficient position)",
                                )
                            )
                            continue

                        if side == OrderSide.BUY:
                            base_qty = self._compute_vol_scaled_qty(df, config)
                            size_mult = decision.size_multiplier if decision else 1.0
                            qty = max(
                                1,
                                min(
                                    max(config.order_qty, int(round(config.order_qty * 1.2))),
                                    int(round(base_qty * size_mult)),
                                ),
                            )
                        else:
                            assert held is not None
                            qty = min(held.quantity, config.order_qty)

                        record = await self._submit_risk_checked_order(
                            symbol=symbol,
                            side=side,
                            quantity=qty,
                            ref_price=ref_price,
                            account=account,
                            open_orders=open_orders,
                        )
                        account = await self._broker.get_account_summary()
                        if side == OrderSide.BUY and record.filled_price > 0:
                            self._position_peaks[symbol] = max(
                                self._position_peaks.get(symbol, 0.0), record.filled_price
                            )
                        elif side == OrderSide.SELL:
                            remaining = next(
                                (p for p in account.positions if p.symbol == symbol), None
                            )
                            if remaining is None or remaining.quantity <= 0:
                                self._position_peaks.pop(symbol, None)

                    self._record_event(
                        BotEvaluationEvent(
                            symbol=symbol,
                            strategy=strategy.name,
                            signal=1 if side == OrderSide.BUY else -1,
                            action=f"ORDER_{side.value}",
                            detail=(
                                f"{record.order_id} qty={record.quantity} "
                                f"@ {record.filled_price:,.0f}"
                                + (f" · {live_detail}" if live_detail else "")
                            ),
                        )
                    )
                except (RiskViolationError, BrokerError) as exc:
                    self._record_event(
                        BotEvaluationEvent(
                            symbol=symbol,
                            strategy=strategy.name,
                            signal=0,
                            action="BLOCKED",
                            detail=str(exc),
                        )
                    )

            self._last_evaluated_at = utc_now_iso()
            return self.status()
