"""Async automated trading engine evaluating watchlist signals through RiskManager."""

from __future__ import annotations

import asyncio
import contextlib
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


class AutoTrader:
    """Evaluates configured strategy across a KRX watchlist and submits risk-checked orders."""

    def __init__(self, broker: BrokerClient, risk: RiskManager) -> None:
        self._broker = broker
        self._risk = risk
        self._config = BotStartRequest()
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._last_evaluated_at: str | None = None
        self._recent_events: list[BotEvaluationEvent] = []
        self._eval_lock = asyncio.Lock()

    def _build_strategy(self) -> BaseStrategy:
        if self._config.strategy == StrategyName.SMA_CROSSOVER:
            return SmaCrossoverStrategy(
                short_window=self._config.short_window,
                long_window=self._config.long_window,
            )
        return RsiMeanReversionStrategy(
            period=self._config.rsi_period,
            oversold=self._config.rsi_oversold,
            overbought=self._config.rsi_overbought,
        )

    def _record_event(self, event: BotEvaluationEvent) -> None:
        self._recent_events.insert(0, event)
        if len(self._recent_events) > 50:
            self._recent_events = self._recent_events[:50]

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
        if self._risk.status().kill_switch_active:
            raise RiskViolationError("Cannot start AutoTrader while Kill-Switch is active.")
        await self.stop()
        self._config = config
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        return self.status()

    async def stop(self) -> BotStatus:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        return self.status()

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self.evaluate_once()
                await asyncio.sleep(self._config.interval_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive loop guard
                self._record_event(
                    BotEvaluationEvent(
                        symbol="SYSTEM",
                        strategy=self._config.strategy.value,
                        signal=0,
                        action="ERROR",
                        detail=str(exc),
                    )
                )
                await asyncio.sleep(self._config.interval_seconds)

    async def evaluate_once(self) -> BotStatus:
        """Run one evaluation pass across all configured symbols."""
        async with self._eval_lock:
            strategy = self._build_strategy()
            lookback = max(60, self._config.long_window + 10, self._config.rsi_period + 10)
            account = await self._broker.get_account_summary()

            for symbol in self._config.symbols:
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
                    held = next((p for p in account.positions if p.symbol == symbol), None)
                    if side == OrderSide.SELL and (
                        held is None or held.quantity < self._config.order_qty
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
                    order = OrderRequest(
                        symbol=symbol,
                        side=side,
                        order_type=OrderType.MARKET,
                        quantity=self._config.order_qty,
                        client_order_id=f"bot-{symbol}-{uuid4().hex[:10]}",
                    )
                    self._risk.validate_order(order, reference_price=ref_price, account=account)
                    record = await self._broker.place_order(order)
                    self._risk.record_client_order_id(order.client_order_id)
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
