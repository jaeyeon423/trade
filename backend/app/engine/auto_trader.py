"""Async automated trading engine evaluating watchlist signals through RiskManager."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from uuid import uuid4

import pandas as pd

from app.broker.base import BrokerClient, BrokerError
from app.models.schemas import (
    BotEvaluationEvent,
    BotStartRequest,
    BotStatus,
    OrderRequest,
    OrderSide,
    OrderType,
    StrategyName,
    utc_now_iso,
)
from app.risk.manager import RiskManager, RiskViolationError
from app.strategies.base import BaseStrategy
from app.strategies.rsi_mean_reversion import RsiMeanReversionStrategy
from app.strategies.sma_crossover import SmaCrossoverStrategy

logger = logging.getLogger(__name__)


class AutoTrader:
    """Evaluates configured strategy across a KRX watchlist and submits risk-checked orders."""

    def __init__(
        self,
        broker: BrokerClient,
        risk: RiskManager,
        order_lock: asyncio.Lock | None = None,
    ) -> None:
        self._broker = broker
        self._risk = risk
        self._order_lock = order_lock or asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._eval_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._config = BotStartRequest()
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._last_evaluated_at: str | None = None
        self._recent_events: deque[BotEvaluationEvent] = deque(maxlen=50)

    @staticmethod
    def _build_strategy_for(config: BotStartRequest) -> BaseStrategy:
        if config.strategy == StrategyName.SMA_CROSSOVER:
            return SmaCrossoverStrategy(
                short_window=config.short_window,
                long_window=config.long_window,
            )
        return RsiMeanReversionStrategy(
            period=config.rsi_period,
            oversold=config.rsi_oversold,
            overbought=config.rsi_overbought,
        )

    def _record_event(self, event: BotEvaluationEvent) -> None:
        self._recent_events.appendleft(event)

    def status(self) -> BotStatus:
        return BotStatus(
            running=self._running,
            strategy=self._config.strategy,
            symbols=list(self._config.symbols),
            order_qty=self._config.order_qty,
            interval_seconds=self._config.interval_seconds,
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

            lookback = max(60, config.long_window + 10, config.rsi_period + 10)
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
                    signals = strategy.generate_signals(df)
                    latest_signal = int(signals.iloc[-1])

                    if latest_signal == 0:
                        self._record_event(
                            BotEvaluationEvent(
                                symbol=symbol,
                                strategy=strategy.name,
                                signal=0,
                                action="HOLD",
                                detail="No crossover/threshold trigger on latest bar",
                            )
                        )
                        continue

                    side = OrderSide.BUY if latest_signal == 1 else OrderSide.SELL
                    async with self._order_lock:
                        account = await self._broker.get_account_summary()
                        open_orders = await self._broker.list_orders()
                        held = next((p for p in account.positions if p.symbol == symbol), None)
                        if side == OrderSide.SELL and (
                            held is None or held.quantity < config.order_qty
                        ):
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

                        ref_price = candles[-1].close
                        client_order_id = f"bot-{symbol}-{uuid4().hex[:10]}"
                        order = OrderRequest(
                            symbol=symbol,
                            side=side,
                            order_type=OrderType.MARKET,
                            quantity=config.order_qty,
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
                            record = await self._broker.place_order(order)
                        except Exception:
                            self._risk.release_client_order_id(client_order_id)
                            raise
                        account = await self._broker.get_account_summary()

                    self._record_event(
                        BotEvaluationEvent(
                            symbol=symbol,
                            strategy=strategy.name,
                            signal=1 if side == OrderSide.BUY else -1,
                            action=f"ORDER_{side.value}",
                            detail=(
                                f"{record.order_id} qty={record.quantity} "
                                f"@ {record.filled_price:,.0f}"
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
