"""Hybrid mock broker: live Kiwoom market data paired with a persistent local ledger."""

from __future__ import annotations

import fcntl
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from app.broker.base import (
    BrokerClient,
    BrokerError,
    InsufficientFundsError,
    InsufficientSharesError,
    OrderNotFoundError,
)
from app.experiment.models import KOSPI8_NAME_MAP
from app.market_intel.models import InvestorFlow
from app.models.schemas import (
    AccountSummary,
    Candle,
    OrderRecord,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    QuoteTick,
    SymbolInfo,
)

KST = ZoneInfo("Asia/Seoul")
_MAX_LEDGER_ORDERS = 500


class HybridPositionEntry(BaseModel):
    symbol: str
    name: str
    quantity: int = Field(ge=0)
    avg_price: float = Field(ge=0.0)
    last_price: float = Field(ge=0.0)


class HybridMockLedger(BaseModel):
    account_no: str = "HYBRID-MOCK-01"
    initial_cash: float = 100_000_000.0
    cash: float = 100_000_000.0
    realized_pnl: float = 0.0
    total_fees_paid: float = 0.0
    daily_start_equity_by_day: dict[str, float] = Field(default_factory=dict)
    positions: dict[str, HybridPositionEntry] = Field(default_factory=dict)
    orders: list[OrderRecord] = Field(default_factory=list)


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class HybridMockBroker(BrokerClient):
    """Uses live market data for prices/candles/flows and local atomic JSON for orders."""

    def __init__(
        self,
        market_data_client: BrokerClient,
        ledger_path: Path,
        *,
        initial_cash: float = 100_000_000.0,
        account_no: str = "HYBRID-MOCK-01",
        commission_rate: float = 0.00015,
        sell_tax_rate: float = 0.0015,
        price_cache_ttl_sec: float = 2.5,
    ) -> None:
        self._market_data = market_data_client
        self._ledger_path = ledger_path
        self._commission_rate = commission_rate
        self._sell_tax_rate = sell_tax_rate
        self._price_cache_ttl_sec = price_cache_ttl_sec
        self._price_cache: dict[str, tuple[float, float]] = {}
        self._fallback_prices: dict[str, float] = {}
        self._account_no = account_no
        self._initial_cash = initial_cash
        self._lock_path = ledger_path.with_name(f"{ledger_path.name}.lock")
        self._ledger = self._read_ledger_from_disk()

    @contextmanager
    def _ledger_flock(self) -> Iterator[None]:
        self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _read_ledger_from_disk(self) -> HybridMockLedger:
        if self._ledger_path.exists():
            return HybridMockLedger.model_validate_json(
                self._ledger_path.read_text(encoding="utf-8")
            )
        return HybridMockLedger(
            account_no=self._account_no,
            initial_cash=self._initial_cash,
            cash=self._initial_cash,
        )

    def _save_ledger(self) -> None:
        _atomic_write_text(self._ledger_path, self._ledger.model_dump_json(indent=2))

    def _resolve_symbol_name(self, symbol: str) -> str:
        if symbol in KOSPI8_NAME_MAP:
            return KOSPI8_NAME_MAP[symbol]
        try:
            name = self._market_data.get_quote(symbol).name
            if name:
                return name
        except Exception:
            pass
        return symbol

    async def get_daily_candles(self, symbol: str, days: int = 90) -> list[Candle]:
        candles = await self._market_data.get_daily_candles(symbol, days=days)
        if candles and candles[-1].close > 0:
            self._fallback_prices[symbol] = float(candles[-1].close)
        return candles

    async def get_reference_price(self, symbol: str) -> float:
        now_mono = time.monotonic()
        cached = self._price_cache.get(symbol)
        if cached is not None and (now_mono - cached[1]) < self._price_cache_ttl_sec:
            return cached[0]

        ref_getter = getattr(self._market_data, "get_reference_price", None)
        if callable(ref_getter):
            price = float(await ref_getter(symbol))
        else:
            price = float(self._market_data.get_quote(symbol).price)

        if price <= 0:
            raise BrokerError(f"Invalid reference price resolved for {symbol}: {price}")

        self._price_cache[symbol] = (price, now_mono)
        self._fallback_prices[symbol] = price
        return price

    async def get_investor_flow(self, symbol: str) -> InvestorFlow | None:
        flow_getter: Any = getattr(self._market_data, "get_investor_flow", None)
        if callable(flow_getter):
            return await flow_getter(symbol)
        return None

    def list_symbols(self) -> list[SymbolInfo]:
        return self._market_data.list_symbols()

    def get_quote(self, symbol: str) -> QuoteTick:
        return self._market_data.get_quote(symbol)

    async def aclose(self) -> None:
        closer = getattr(self._market_data, "aclose", None)
        if callable(closer):
            await closer()

    async def get_account_summary(self) -> AccountSummary:
        with self._ledger_flock():
            self._ledger = self._read_ledger_from_disk()
            symbol_prices: dict[str, float] = {}
            for symbol, entry in self._ledger.positions.items():
                if entry.quantity > 0:
                    symbol_prices[symbol] = entry.last_price

        fetched_prices: dict[str, float] = {}
        for symbol, prev_px in symbol_prices.items():
            try:
                fetched_prices[symbol] = await self.get_reference_price(symbol)
            except BrokerError:
                if prev_px > 0:
                    fetched_prices[symbol] = prev_px

        with self._ledger_flock():
            self._ledger = self._read_ledger_from_disk()
            positions: list[Position] = []
            total_market_value = 0.0
            total_unrealized = 0.0
            changed = False

            for symbol, entry in self._ledger.positions.items():
                if entry.quantity <= 0:
                    continue
                cur_price = fetched_prices.get(
                    symbol, entry.last_price if entry.last_price > 0 else entry.avg_price
                )
                if cur_price != entry.last_price and symbol in fetched_prices:
                    entry.last_price = cur_price
                    changed = True

                mkt_val = round(entry.quantity * cur_price, 2)
                unrealized = round((cur_price - entry.avg_price) * entry.quantity, 2)
                ret_pct = (
                    ((cur_price - entry.avg_price) / entry.avg_price * 100.0)
                    if entry.avg_price > 0
                    else 0.0
                )
                total_market_value += mkt_val
                total_unrealized += unrealized
                positions.append(
                    Position(
                        symbol=symbol,
                        name=entry.name,
                        quantity=entry.quantity,
                        avg_price=round(entry.avg_price, 2),
                        current_price=round(cur_price, 2),
                        market_value=mkt_val,
                        unrealized_pnl=unrealized,
                        return_pct=round(ret_pct, 2),
                    )
                )

            cash_rounded = round(self._ledger.cash, 2)
            total_equity = round(cash_rounded + total_market_value, 2)
            today_kst = datetime.now(tz=KST).date().isoformat()
            if today_kst not in self._ledger.daily_start_equity_by_day:
                self._ledger.daily_start_equity_by_day[today_kst] = total_equity
                changed = True

            if changed or not self._ledger_path.exists():
                self._save_ledger()

            daily_start = self._ledger.daily_start_equity_by_day[today_kst]
            daily_pnl = round(total_equity - daily_start, 2)
            daily_pnl_pct = (
                round((daily_pnl / daily_start * 100.0), 2) if daily_start > 0 else 0.0
            )
            return AccountSummary(
                account_no=self._ledger.account_no,
                cash=cash_rounded,
                total_equity=total_equity,
                daily_start_equity=round(daily_start, 2),
                daily_pnl=daily_pnl,
                daily_pnl_pct=daily_pnl_pct,
                unrealized_pnl=round(total_unrealized, 2),
                positions=positions,
            )

    async def place_order(self, order: OrderRequest) -> OrderRecord:
        try:
            ref_price = await self.get_reference_price(order.symbol)
        except BrokerError:
            fallback = self._fallback_prices.get(order.symbol, 0.0)
            if fallback <= 0:
                raise
            ref_price = fallback

        symbol_name = self._resolve_symbol_name(order.symbol)

        with self._ledger_flock():
            self._ledger = self._read_ledger_from_disk()
            if order.order_type == OrderType.LIMIT and order.price is not None:
                is_marketable = (
                    (order.side == OrderSide.BUY and order.price >= ref_price)
                    or (order.side == OrderSide.SELL and order.price <= ref_price)
                )
                if not is_marketable:
                    if (
                        order.side == OrderSide.BUY
                        and order.price * order.quantity > self._ledger.cash
                    ):
                        raise InsufficientFundsError(
                            "Insufficient local mock cash for resting limit order."
                        )
                    if order.side == OrderSide.SELL:
                        pos = self._ledger.positions.get(order.symbol)
                        held_qty = pos.quantity if pos is not None else 0
                        if order.quantity > held_qty:
                            raise InsufficientSharesError(
                                f"Insufficient shares for {order.symbol}: "
                                f"need {order.quantity}, held {held_qty}"
                            )
                    record = OrderRecord(
                        order_id=f"HYB-{uuid4().hex[:8].upper()}",
                        client_order_id=order.client_order_id,
                        symbol=order.symbol,
                        symbol_name=symbol_name,
                        side=order.side,
                        order_type=order.order_type,
                        quantity=order.quantity,
                        requested_price=order.price,
                        filled_price=0.0,
                        status=OrderStatus.OPEN,
                        message="지정가 미체결 대기 (로컬 모의원장)",
                    )
                    self._ledger.orders.insert(0, record)
                    self._ledger.orders = self._ledger.orders[:_MAX_LEDGER_ORDERS]
                    self._save_ledger()
                    return record

            fill_price = ref_price
            gross = fill_price * order.quantity

            if order.side == OrderSide.BUY:
                fee = round(gross * self._commission_rate, 2)
                total_cost = round(gross + fee, 2)
                if total_cost > self._ledger.cash:
                    raise InsufficientFundsError(
                        f"Insufficient local mock cash: need {total_cost:,.0f} KRW, "
                        f"available {self._ledger.cash:,.0f} KRW"
                    )
                self._ledger.cash = round(self._ledger.cash - total_cost, 2)
                self._ledger.total_fees_paid = round(self._ledger.total_fees_paid + fee, 2)
                pos = self._ledger.positions.get(order.symbol)
                if pos is None:
                    self._ledger.positions[order.symbol] = HybridPositionEntry(
                        symbol=order.symbol,
                        name=symbol_name,
                        quantity=order.quantity,
                        avg_price=fill_price,
                        last_price=fill_price,
                    )
                else:
                    new_qty = pos.quantity + order.quantity
                    pos.avg_price = ((pos.quantity * pos.avg_price) + gross) / new_qty
                    pos.quantity = new_qty
                    pos.last_price = fill_price
            else:
                pos = self._ledger.positions.get(order.symbol)
                held_qty = pos.quantity if pos is not None else 0
                if order.quantity > held_qty or pos is None:
                    raise InsufficientSharesError(
                        f"Insufficient shares for {order.symbol}: "
                        f"need {order.quantity}, held {held_qty}"
                    )
                fee = round(gross * (self._commission_rate + self._sell_tax_rate), 2)
                proceeds = round(gross - fee, 2)
                self._ledger.cash = round(self._ledger.cash + proceeds, 2)
                self._ledger.total_fees_paid = round(self._ledger.total_fees_paid + fee, 2)
                self._ledger.realized_pnl = round(
                    self._ledger.realized_pnl + proceeds - (pos.avg_price * order.quantity),
                    2,
                )
                remaining = held_qty - order.quantity
                if remaining == 0:
                    self._ledger.positions.pop(order.symbol, None)
                else:
                    pos.quantity = remaining
                    pos.last_price = fill_price

            record = OrderRecord(
                order_id=f"HYB-{uuid4().hex[:8].upper()}",
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                symbol_name=symbol_name,
                side=order.side,
                order_type=order.order_type,
                quantity=order.quantity,
                requested_price=order.price,
                filled_price=fill_price,
                status=OrderStatus.FILLED,
                message=(
                    f"로컬 모의체결 완료 (키움 실시간가 {fill_price:,.0f}원 · "
                    f"수수료/세금 {fee:,.0f}원)"
                ),
            )
            self._ledger.orders.insert(0, record)
            self._ledger.orders = self._ledger.orders[:_MAX_LEDGER_ORDERS]
            self._save_ledger()
            return record

    async def cancel_order(
        self, order_id: str, symbol: str = "", quantity: int = 0
    ) -> OrderRecord:
        with self._ledger_flock():
            self._ledger = self._read_ledger_from_disk()
            for idx, existing in enumerate(self._ledger.orders):
                if existing.order_id == order_id:
                    if existing.status == OrderStatus.FILLED:
                        return existing
                    updated = existing.model_copy(
                        update={"status": OrderStatus.CANCELLED, "message": "Cancelled"}
                    )
                    self._ledger.orders[idx] = updated
                    self._save_ledger()
                    return updated
        raise OrderNotFoundError(f"Order {order_id} not found")

    async def list_orders(self) -> list[OrderRecord]:
        return list(self._ledger.orders)
